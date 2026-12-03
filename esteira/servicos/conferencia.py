"""Conferência do pedido extraído no diretório, por código e pelo MCP.

Não confia na conferência que o agente fez: tudo é refeito aqui. Se faltar
dado, ou se algum dado não existir no diretório, o resultado traz a pergunta
para o RH, e nada é criado antes da resposta.
"""

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager

from pydantic import BaseModel

from esteira.dominio import DadosPedido, Gestor, PedidoConferido, gerar_email, normalizar
from esteira.integracoes.diretorio import Diretorio, abrir_diretorio


class ResultadoConferencia(BaseModel):
    pedido: DadosPedido
    """O pedido como ficou depois da conferência (parcial, se houver pergunta)."""
    conferido: PedidoConferido | None = None
    pergunta: str | None = None


class ConferenciaService:
    def __init__(self, abrir: Callable[[], AbstractAsyncContextManager[Diretorio]] = abrir_diretorio) -> None:
        self._abrir_diretorio = abrir

    async def conferir(self, extraido: DadosPedido) -> ResultadoConferencia:
        pedido = DadosPedido(tipo=extraido.tipo, pessoa=extraido.pessoa)
        faltas: list[str] = []
        email: str | None = None
        gestor: Gestor | None = None

        if extraido.tipo is None:
            faltas.append("O pedido é de admissão ou de desligamento?")
        if not extraido.pessoa:
            faltas.append("Qual é o nome completo da pessoa?")

        async with self._abrir_diretorio() as diretorio:
            if extraido.tipo == "admissao":
                gestor = await self._conferir_admissao(diretorio, extraido, pedido, faltas)
                if extraido.pessoa:
                    try:
                        email = gerar_email(extraido.pessoa)
                    except ValueError:
                        faltas.append(f"Qual é o nome completo (nome e sobrenome) de {extraido.pessoa}?")
            elif extraido.tipo == "desligamento" and extraido.pessoa:
                colaborador = await diretorio.consultar_colaborador(extraido.pessoa)
                if colaborador.get("encontrado") and colaborador.get("situacao") == "ativo":
                    pedido.pessoa, email = colaborador["nome"], colaborador["email"]
                else:
                    faltas.append(
                        f"Não encontrei '{extraido.pessoa}' entre os colaboradores ativos no diretório. "
                        "Qual é o nome completo ou o e-mail da pessoa a desligar?"
                    )

        if faltas:
            return ResultadoConferencia(pedido=pedido, pergunta=" ".join(faltas))
        conferido = PedidoConferido(**pedido.model_dump(), email=email, gestor=gestor)
        return ResultadoConferencia(pedido=pedido, conferido=conferido)

    @staticmethod
    async def _conferir_admissao(
        diretorio: Diretorio, extraido: DadosPedido, pedido: DadosPedido, faltas: list[str]
    ) -> Gestor | None:
        pessoa = extraido.pessoa or "a pessoa"
        gestor = None

        if not extraido.time:
            faltas.append(f"Qual é o time de {pessoa}?")
        else:
            time = await diretorio.consultar_time(extraido.time)
            if time.get("encontrado"):
                pedido.time, gestor = time["id"], Gestor.model_validate(time["gestor"])
            else:
                nomes = ", ".join(t["nome"] for t in await diretorio.listar_times())
                faltas.append(
                    f"O time '{extraido.time}' não existe no diretório. Qual é o time de {pessoa}? Times existentes: {nomes}."
                )

        catalogo = await diretorio.listar_cargos()
        if not extraido.cargo:
            faltas.append(f"Qual é o cargo de {pessoa}?")
        else:
            procurado = normalizar(extraido.cargo)
            cargo = next((c for c in catalogo["cargos"] if procurado in (normalizar(c["id"]), normalizar(c["nome"]))), None)
            if cargo:
                pedido.cargo = cargo["id"]
            else:
                nomes = ", ".join(c["nome"] for c in catalogo["cargos"])
                faltas.append(
                    f"O cargo '{extraido.cargo}' não existe no diretório. Qual é o cargo de {pessoa}? Cargos existentes: {nomes}."
                )

        if not extraido.nivel:
            faltas.append(f"Qual é o nível de {pessoa} (júnior, pleno ou sênior)?")
        else:
            nivel = next((n for n in catalogo["niveis"] if normalizar(n) == normalizar(extraido.nivel)), None)
            if nivel:
                pedido.nivel = nivel
            else:
                faltas.append(
                    f"O nível '{extraido.nivel}' não existe no diretório. Qual é o nível de {pessoa}? "
                    f"Níveis existentes: {', '.join(catalogo['niveis'])}."
                )
        return gestor
