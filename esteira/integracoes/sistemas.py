"""Clientes dos quatro sistemas da Nimbus. Garantia 3: cada acesso acontece uma vez só.

Toda operação é uma *reconciliação* (`Transporte.reconciliar`): lê o estado
atual e só escreve se ele ainda não é o desejado. A retentativa repete a
operação inteira, leitura incluída, então uma escrita que gravou e respondeu
erro (`grava_e_falha`) é enxergada na leitura seguinte e não se repete.
Criar o repetido e limpar depois nunca acontece.

Cada sistema só diz como ler e como escrever:

- e-mail: lista as contas; `409`/`404` contam como estado alcançado;
- GitHub: `PUT`/`DELETE` já são idempotentes, mas lê antes mesmo assim;
- chat: lê os membros e ainda manda `Idempotency-Key` determinística;
- nuvem: sem chave de idempotência, só escreve depois de listar as atribuições.

Política de repetição: até `TENTATIVAS` por operação, com espera exponencial,
só para falhas transitórias (5xx, tempo esgotado, conexão recusada).
"""

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from typing import Any, Literal, TypeVar
from urllib.parse import quote

import httpx

from esteira import config

T = TypeVar("T")
Resultado = Literal["criado", "ja_existia", "removido", "nao_encontrado"]

# Recebe cada chamada HTTP feita aos sistemas, para a trilha de auditoria.
RegistrarChamada = Callable[[dict[str, Any]], Awaitable[None]]


class FalhaTransitoria(RuntimeError):
    """O sistema caiu, demorou ou respondeu 5xx: vale tentar de novo."""


class FalhaDefinitiva(RuntimeError):
    """O sistema respondeu algo que repetir não resolve, ou as tentativas acabaram."""


def _seg(valor: str) -> str:
    """Escapa um valor para usar como segmento de caminho."""
    return quote(valor, safe="@.")


class Transporte:
    """HTTP com registro na trilha, classificação de falhas, retentativa e reconciliação."""

    def __init__(self, http: httpx.AsyncClient, registrar: RegistrarChamada | None) -> None:
        self._http = http
        self._registrar = registrar

    async def chamar(
        self,
        sistema: str,
        operacao: str,
        metodo: str,
        caminho: str,
        *,
        tentativa: int,
        esperados: tuple[int, ...],
        **kwargs: Any,
    ) -> httpx.Response:
        """Uma chamada, sem repetição. Levanta `FalhaTransitoria` (5xx, rede) ou `FalhaDefinitiva`."""
        inicio = time.monotonic()
        registro: dict[str, Any] = {
            "sistema": sistema,
            "operacao": operacao,
            "metodo": metodo,
            "caminho": caminho,
            "tentativa": tentativa,
        }
        if kwargs.get("json") is not None:
            registro["corpo"] = kwargs["json"]
        if kwargs.get("params"):
            registro["parametros"] = kwargs["params"]
        if "Idempotency-Key" in (kwargs.get("headers") or {}):
            registro["idempotency_key"] = kwargs["headers"]["Idempotency-Key"]

        try:
            resposta = await self._http.request(metodo, caminho, **kwargs)
        except httpx.TransportError as erro:
            registro.update(resultado="erro_de_rede", erro=f"{type(erro).__name__}: {erro}")
            await self._anotar(registro, inicio)
            raise FalhaTransitoria(f"{sistema} {operacao}: {erro!r}") from erro

        status = resposta.status_code
        registro["status"] = status
        registro["resultado"] = "ok" if status in esperados else "falha_transitoria" if status >= 500 else "falha_definitiva"
        if status >= 400 and resposta.content:
            registro["resposta"] = resposta.text[:500]
        await self._anotar(registro, inicio)

        if registro["resultado"] == "falha_transitoria":
            raise FalhaTransitoria(f"{sistema} {operacao}: status {status}")
        if registro["resultado"] == "falha_definitiva":
            raise FalhaDefinitiva(f"{sistema} {operacao}: status {status} {resposta.text[:200]}")
        return resposta

    async def _anotar(self, registro: dict[str, Any], inicio: float) -> None:
        registro["duracao_ms"] = round((time.monotonic() - inicio) * 1000)
        if self._registrar is not None:
            await self._registrar(registro)

    async def com_retentativa(self, operacao: Callable[[int], Awaitable[T]]) -> T:
        """Executa a operação (que recebe o número da tentativa) até dar certo ou acabarem as tentativas."""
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

    async def reconciliar(
        self,
        *,
        presente: Callable[[int], Awaitable[bool]],
        aplicar: Callable[[int], Awaitable[Any]],
        desejado: bool,
    ) -> Resultado:
        """Leva o recurso ao estado desejado (presente ou ausente), escrevendo só se preciso.

        Se uma tentativa anterior chegou a escrever, o resultado é `criado` ou
        `removido` mesmo que a leitura seguinte já encontre o estado desejado.
        """
        escreveu = False

        async def operacao(tentativa: int) -> Resultado:
            nonlocal escreveu
            if await presente(tentativa) == desejado:
                if escreveu:
                    return "criado" if desejado else "removido"
                return "ja_existia" if desejado else "nao_encontrado"
            escreveu = True
            await aplicar(tentativa)
            return "criado" if desejado else "removido"

        return await self.com_retentativa(operacao)


class Email:
    def __init__(self, t: Transporte) -> None:
        self._t = t

    async def _existe(self, email: str, tentativa: int) -> bool:
        resposta = await self._t.chamar("email", "listar_contas", "GET", "/email/contas", tentativa=tentativa, esperados=(200,))
        return email in resposta.json()["contas"]

    async def garantir(self, email: str) -> Resultado:
        return await self._t.reconciliar(
            presente=lambda t: self._existe(email, t),
            aplicar=lambda t: self._t.chamar(
                "email", "criar_conta", "POST", "/email/contas", tentativa=t, esperados=(201, 409), json={"email": email}
            ),
            desejado=True,
        )

    async def remover(self, email: str) -> Resultado:
        return await self._t.reconciliar(
            presente=lambda t: self._existe(email, t),
            aplicar=lambda t: self._t.chamar(
                "email", "remover_conta", "DELETE", f"/email/contas/{_seg(email)}", tentativa=t, esperados=(204, 404)
            ),
            desejado=False,
        )


class Github:
    def __init__(self, t: Transporte) -> None:
        self._t = t

    async def _membro(self, time_github: str, email: str, tentativa: int) -> bool:
        resposta = await self._t.chamar(
            "github", "listar_membros", "GET", f"/github/times/{_seg(time_github)}/membros", tentativa=tentativa, esperados=(200,)
        )
        return email in resposta.json()["membros"]

    def _caminho(self, time_github: str, email: str) -> str:
        return f"/github/times/{_seg(time_github)}/membros/{_seg(email)}"

    async def garantir(self, time_github: str, email: str) -> Resultado:
        return await self._t.reconciliar(
            presente=lambda t: self._membro(time_github, email, t),
            aplicar=lambda t: self._t.chamar(
                "github", "adicionar_membro", "PUT", self._caminho(time_github, email), tentativa=t, esperados=(200,)
            ),
            desejado=True,
        )

    async def remover(self, time_github: str, email: str) -> Resultado:
        return await self._t.reconciliar(
            presente=lambda t: self._membro(time_github, email, t),
            aplicar=lambda t: self._t.chamar(
                "github", "remover_membro", "DELETE", self._caminho(time_github, email), tentativa=t, esperados=(204,)
            ),
            desejado=False,
        )


class Chat:
    def __init__(self, t: Transporte, prefixo_chave: str) -> None:
        self._t = t
        self._prefixo_chave = prefixo_chave

    async def _membro(self, canal: str, email: str, tentativa: int) -> bool:
        resposta = await self._t.chamar(
            "chat", "listar_membros", "GET", f"/chat/canais/{_seg(canal)}/membros", tentativa=tentativa, esperados=(200,)
        )
        return any(registro["email"] == email for registro in resposta.json()["registros"])

    async def garantir(self, canal: str, email: str) -> Resultado:
        chave = f"{self._prefixo_chave}:{canal}:{email}"
        return await self._t.reconciliar(
            presente=lambda t: self._membro(canal, email, t),
            aplicar=lambda t: self._t.chamar(
                "chat", "adicionar_membro", "POST", f"/chat/canais/{_seg(canal)}/membros", tentativa=t,
                esperados=(200, 201), json={"email": email}, headers={"Idempotency-Key": chave},
            ),
            desejado=True,
        )

    async def remover(self, canal: str, email: str) -> Resultado:
        """Remove todos os registros da pessoa no canal (o DELETE do chat já faz isso)."""
        return await self._t.reconciliar(
            presente=lambda t: self._membro(canal, email, t),
            aplicar=lambda t: self._t.chamar(
                "chat", "remover_membro", "DELETE", f"/chat/canais/{_seg(canal)}/membros/{_seg(email)}",
                tentativa=t, esperados=(204,),
            ),
            desejado=False,
        )


class Nuvem:
    def __init__(self, t: Transporte) -> None:
        self._t = t

    async def _atribuicoes(self, email: str, tentativa: int) -> list[dict[str, Any]]:
        resposta = await self._t.chamar(
            "nuvem", "listar_atribuicoes", "GET", "/nuvem/papeis", tentativa=tentativa, esperados=(200,), params={"email": email}
        )
        # Filtra de novo por segurança: nunca tocar em atribuição de outra pessoa.
        return [a for a in resposta.json()["atribuicoes"] if a["email"] == email]

    async def garantir(self, email: str, papel: str) -> Resultado:
        async def presente(t: int) -> bool:
            return any(a["papel"] == papel for a in await self._atribuicoes(email, t))

        return await self._t.reconciliar(
            presente=presente,
            aplicar=lambda t: self._t.chamar(
                "nuvem", "atribuir_papel", "POST", "/nuvem/papeis", tentativa=t, esperados=(201,),
                json={"email": email, "papel": papel},
            ),
            desejado=True,
        )

    async def remover_todos(self, email: str) -> list[str]:
        """Remove todas as atribuições da pessoa e devolve os papéis que ela tinha."""
        papeis: list[str] = []
        atuais: list[dict[str, Any]] = []

        async def presente(t: int) -> bool:
            atuais[:] = await self._atribuicoes(email, t)
            papeis.extend(a["papel"] for a in atuais if a["papel"] not in papeis)
            return bool(atuais)

        async def aplicar(t: int) -> None:
            for atribuicao in atuais:
                await self._t.chamar(
                    "nuvem", "remover_atribuicao", "DELETE", f"/nuvem/papeis/{_seg(atribuicao['id'])}",
                    tentativa=t, esperados=(204, 404),
                )

        await self._t.reconciliar(presente=presente, aplicar=aplicar, desejado=False)
        return papeis


class Sistemas:
    """Os quatro sistemas da Nimbus para um pedido, sobre um mesmo cliente HTTP."""

    def __init__(self, pedido_id: str, registrar: RegistrarChamada | None = None, base_url: str = config.SISTEMAS_URL) -> None:
        self._http = httpx.AsyncClient(base_url=base_url, timeout=config.TIMEOUT_HTTP_S)
        transporte = Transporte(self._http, registrar)
        self.email = Email(transporte)
        self.github = Github(transporte)
        self.chat = Chat(transporte, prefixo_chave=pedido_id)
        self.nuvem = Nuvem(transporte)

    async def __aenter__(self) -> "Sistemas":
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self._http.aclose()
