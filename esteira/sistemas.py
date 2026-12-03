"""Garantia 3: cada acesso acontece uma vez só, mesmo com os sistemas falhando.

Cada operação aqui é uma *reconciliação*: lê o estado atual do sistema e só
escreve o que falta (ou o que sobra, no desligamento). A retentativa repete a
operação inteira, leitura incluída, então uma escrita que gravou e respondeu
erro (`grava_e_falha`) é enxergada na leitura seguinte e não se repete.

Como cada sistema lida com a chamada repetida:

- e-mail: lê as contas antes de escrever; `409` na criação e `404` na
  remoção contam como sucesso, porque o estado desejado já foi alcançado;
- GitHub: `PUT`/`DELETE` já são idempotentes, e mesmo assim lê os membros
  antes, para o registro mostrar só as escritas necessárias;
- chat: lê os membros antes de escrever e ainda manda `Idempotency-Key`
  determinística por pedido, canal e e-mail;
- nuvem: não tem chave de idempotência, então só escreve depois de listar as
  atribuições da pessoa e confirmar que o papel não está lá.

Política de repetição: até `TENTATIVAS` por operação, com espera exponencial.
Só repete falhas transitórias (5xx, tempo esgotado, conexão recusada); uma
resposta 4xx inesperada é erro definitivo.
"""

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar
from urllib.parse import quote

import httpx

from esteira import config

T = TypeVar("T")

# Recebe cada chamada HTTP feita aos sistemas, para a trilha de auditoria.
RegistrarChamada = Callable[[dict[str, Any]], Awaitable[None]]


class FalhaTransitoria(RuntimeError):
    """O sistema caiu, demorou ou respondeu 5xx: vale tentar de novo."""


class FalhaDefinitiva(RuntimeError):
    """O sistema respondeu algo que repetir não resolve, ou as tentativas acabaram."""


def _seg(valor: str) -> str:
    """Escapa um valor para usar como segmento de caminho."""
    return quote(valor, safe="@.")


class ClienteSistemas:
    """Cliente dos quatro sistemas da Nimbus para um pedido."""

    def __init__(
        self,
        pedido_id: str,
        registrar: RegistrarChamada | None = None,
        base_url: str = config.SISTEMAS_URL,
    ) -> None:
        self.pedido_id = pedido_id
        self._registrar = registrar
        self._http = httpx.AsyncClient(base_url=base_url, timeout=config.TIMEOUT_HTTP_S)

    async def __aenter__(self) -> "ClienteSistemas":
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self._http.aclose()

    # Infraestrutura: uma chamada HTTP, sem repetição

    async def _chamar(
        self,
        sistema: str,
        operacao: str,
        metodo: str,
        caminho: str,
        *,
        tentativa: int,
        esperados: tuple[int, ...],
        json: Any = None,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        """Faz uma chamada, registra na trilha e classifica o resultado.

        Devolve a resposta quando o status está em `esperados`. Levanta
        `FalhaTransitoria` para 5xx e erros de rede e `FalhaDefinitiva` para
        qualquer outro status.
        """
        inicio = time.monotonic()
        registro: dict[str, Any] = {
            "sistema": sistema,
            "operacao": operacao,
            "metodo": metodo,
            "caminho": caminho,
            "tentativa": tentativa,
        }
        if json is not None:
            registro["corpo"] = json
        if params:
            registro["parametros"] = params
        if headers and "Idempotency-Key" in headers:
            registro["idempotency_key"] = headers["Idempotency-Key"]
        try:
            resposta = await self._http.request(metodo, caminho, json=json, params=params, headers=headers)
        except httpx.TransportError as erro:
            registro.update(resultado="erro_de_rede", erro=f"{type(erro).__name__}: {erro}")
            await self._anotar(registro, inicio)
            raise FalhaTransitoria(f"{sistema} {operacao}: {erro!r}") from erro

        registro["status"] = resposta.status_code
        if resposta.status_code in esperados:
            registro["resultado"] = "ok"
        elif resposta.status_code >= 500:
            registro["resultado"] = "falha_transitoria"
        else:
            registro["resultado"] = "falha_definitiva"
        if resposta.status_code >= 400 and resposta.content:
            registro["resposta"] = resposta.text[:500]
        await self._anotar(registro, inicio)

        if registro["resultado"] == "falha_transitoria":
            raise FalhaTransitoria(f"{sistema} {operacao}: status {resposta.status_code}")
        if registro["resultado"] == "falha_definitiva":
            raise FalhaDefinitiva(f"{sistema} {operacao}: status {resposta.status_code} {resposta.text[:200]}")
        return resposta

    async def _anotar(self, registro: dict[str, Any], inicio: float) -> None:
        registro["duracao_ms"] = round((time.monotonic() - inicio) * 1000)
        if self._registrar is not None:
            await self._registrar(registro)

    async def _com_retentativa(self, operacao: Callable[[int], Awaitable[T]]) -> T:
        """Executa a operação até dar certo ou acabarem as tentativas.

        A operação recebe o número da tentativa e precisa ser idempotente: ela
        relê o sistema antes de escrever.
        """
        espera = config.ESPERA_INICIAL_S
        for tentativa in range(1, config.TENTATIVAS + 1):
            try:
                return await operacao(tentativa)
            except FalhaTransitoria as erro:
                if tentativa == config.TENTATIVAS:
                    raise FalhaDefinitiva(f"{erro} (desistiu após {tentativa} tentativas)") from erro
                await asyncio.sleep(espera + random.uniform(0, espera / 2))
                espera = min(espera * 2, config.ESPERA_MAXIMA_S)
        raise AssertionError("inalcançável")

    # E-mail

    async def _contas_email(self, tentativa: int) -> list[str]:
        resposta = await self._chamar(
            "email", "listar_contas", "GET", "/email/contas", tentativa=tentativa, esperados=(200,),
        )
        return resposta.json()["contas"]

    async def garantir_conta_email(self, email: str) -> str:
        escreveu = False

        async def operacao(tentativa: int) -> str:
            nonlocal escreveu
            if email in await self._contas_email(tentativa):
                return "criado" if escreveu else "ja_existia"
            escreveu = True
            # 409 aqui só aconteceria numa corrida: o estado desejado já existe.
            await self._chamar(
                "email", "criar_conta", "POST", "/email/contas",
                tentativa=tentativa, esperados=(201, 409), json={"email": email},
            )
            return "criado"

        return await self._com_retentativa(operacao)

    async def remover_conta_email(self, email: str) -> str:
        escreveu = False

        async def operacao(tentativa: int) -> str:
            nonlocal escreveu
            if email not in await self._contas_email(tentativa):
                return "removido" if escreveu else "nao_encontrado"
            escreveu = True
            await self._chamar(
                "email", "remover_conta", "DELETE", f"/email/contas/{_seg(email)}",
                tentativa=tentativa, esperados=(204, 404),
            )
            return "removido"

        return await self._com_retentativa(operacao)

    # GitHub

    async def _membros_github(self, time_github: str, tentativa: int) -> list[str]:
        resposta = await self._chamar(
            "github", "listar_membros", "GET", f"/github/times/{_seg(time_github)}/membros",
            tentativa=tentativa, esperados=(200,),
        )
        return resposta.json()["membros"]

    async def garantir_membro_github(self, time_github: str, email: str) -> str:
        escreveu = False

        async def operacao(tentativa: int) -> str:
            nonlocal escreveu
            if email in await self._membros_github(time_github, tentativa):
                return "criado" if escreveu else "ja_existia"
            escreveu = True
            await self._chamar(
                "github", "adicionar_membro", "PUT",
                f"/github/times/{_seg(time_github)}/membros/{_seg(email)}",
                tentativa=tentativa, esperados=(200,),
            )
            return "criado"

        return await self._com_retentativa(operacao)

    async def remover_membro_github(self, time_github: str, email: str) -> str:
        escreveu = False

        async def operacao(tentativa: int) -> str:
            nonlocal escreveu
            if email not in await self._membros_github(time_github, tentativa):
                return "removido" if escreveu else "nao_encontrado"
            escreveu = True
            await self._chamar(
                "github", "remover_membro", "DELETE",
                f"/github/times/{_seg(time_github)}/membros/{_seg(email)}",
                tentativa=tentativa, esperados=(204,),
            )
            return "removido"

        return await self._com_retentativa(operacao)

    # Chat

    async def _membros_chat(self, canal: str, tentativa: int) -> list[str]:
        resposta = await self._chamar(
            "chat", "listar_membros", "GET", f"/chat/canais/{_seg(canal)}/membros",
            tentativa=tentativa, esperados=(200,),
        )
        return [registro["email"] for registro in resposta.json()["registros"]]

    async def garantir_membro_chat(self, canal: str, email: str) -> str:
        chave = f"{self.pedido_id}:{canal}:{email}"
        escreveu = False

        async def operacao(tentativa: int) -> str:
            nonlocal escreveu
            if email in await self._membros_chat(canal, tentativa):
                return "criado" if escreveu else "ja_existia"
            escreveu = True
            await self._chamar(
                "chat", "adicionar_membro", "POST", f"/chat/canais/{_seg(canal)}/membros",
                tentativa=tentativa, esperados=(200, 201), json={"email": email},
                headers={"Idempotency-Key": chave},
            )
            return "criado"

        return await self._com_retentativa(operacao)

    async def remover_membro_chat(self, canal: str, email: str) -> str:
        escreveu = False

        async def operacao(tentativa: int) -> str:
            nonlocal escreveu
            if email not in await self._membros_chat(canal, tentativa):
                return "removido" if escreveu else "nao_encontrado"
            escreveu = True
            await self._chamar(
                "chat", "remover_membro", "DELETE",
                f"/chat/canais/{_seg(canal)}/membros/{_seg(email)}",
                tentativa=tentativa, esperados=(204,),
            )
            return "removido"

        return await self._com_retentativa(operacao)

    # Nuvem

    async def _atribuicoes_nuvem(self, email: str, tentativa: int) -> list[dict[str, Any]]:
        resposta = await self._chamar(
            "nuvem", "listar_atribuicoes", "GET", "/nuvem/papeis",
            tentativa=tentativa, esperados=(200,), params={"email": email},
        )
        # Filtra de novo por segurança: nunca tocar em atribuição de outra pessoa.
        return [a for a in resposta.json()["atribuicoes"] if a["email"] == email]

    async def garantir_papel_nuvem(self, email: str, papel: str) -> str:
        escreveu = False

        async def operacao(tentativa: int) -> str:
            nonlocal escreveu
            atuais = await self._atribuicoes_nuvem(email, tentativa)
            if any(a["papel"] == papel for a in atuais):
                return "criado" if escreveu else "ja_existia"
            escreveu = True
            await self._chamar(
                "nuvem", "atribuir_papel", "POST", "/nuvem/papeis",
                tentativa=tentativa, esperados=(201,), json={"email": email, "papel": papel},
            )
            return "criado"

        return await self._com_retentativa(operacao)

    async def remover_papeis_nuvem(self, email: str) -> list[str]:
        """Remove todas as atribuições da pessoa e devolve os papéis que ela tinha."""
        encontrados: list[str] = []

        async def operacao(tentativa: int) -> list[str]:
            for atribuicao in await self._atribuicoes_nuvem(email, tentativa):
                if atribuicao["papel"] not in encontrados:
                    encontrados.append(atribuicao["papel"])
                await self._chamar(
                    "nuvem", "remover_atribuicao", "DELETE", f"/nuvem/papeis/{_seg(atribuicao['id'])}",
                    tentativa=tentativa, esperados=(204, 404),
                )
            return encontrados

        return await self._com_retentativa(operacao)
