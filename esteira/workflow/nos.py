"""Os nós de código do workflow: finos, só traduzem entre o grafo e os serviços.

O modelo aparece só no nó `interpretar_pedido` (o agente). Conferência,
política, aprovação e provisionamento são código, nos serviços.
"""

from typing import Any

from google.adk.agents.context import Context
from google.adk.events.event import Event
from google.adk.events.request_input import RequestInput

from esteira.dominio import Acesso, DadosPedido, PedidoConferido
from esteira.servicos.conferencia import ConferenciaService
from esteira.servicos.provisionamento import ProvisionamentoService

MAX_RESPOSTAS_VAZIAS = 3

# Chaves do estado da sessão (persistido pelo ADK junto com os eventos).
TEXTO = "texto_original"
CONVERSA = "conversa_com_rh"
RESPOSTAS_VAZIAS = "respostas_vazias_do_agente"
PLANO = "plano_de_acessos"


def montar_entrada_do_agente(texto: str, conversa: list[dict[str, str]]) -> str:
    linhas = [f"Pedido do RH:\n{texto}"]
    if conversa:
        linhas.append("\nPerguntas feitas ao RH e respostas recebidas, em ordem:")
        linhas += [f"- Pergunta: {t['pergunta']}\n  Resposta: {t['resposta']}" for t in conversa]
    return "\n".join(linhas)


def _acessos(plano: dict[str, Any], *, sensiveis: bool) -> list[Acesso]:
    return [a for a in map(Acesso.model_validate, plano["acessos"]) if a.sensivel == sensiveis]


def _publicos(acessos: list[Acesso]) -> list[dict[str, str]]:
    return [a.recurso_publico().model_dump() for a in acessos]


class NosDoWorkflow:
    def __init__(self, conferencia: ConferenciaService, provisionamento: ProvisionamentoService) -> None:
        self._conferencia = conferencia
        self._provisionamento = provisionamento

    # Entrada, conferência e perguntas ao RH

    def receber_pedido(self, ctx: Context, node_input: str) -> str:
        """Guarda o texto original no estado e monta a entrada do agente."""
        ctx.state[TEXTO] = node_input
        ctx.state[CONVERSA] = []
        ctx.state[RESPOSTAS_VAZIAS] = 0
        return montar_entrada_do_agente(node_input, [])

    async def conferir_pedido(self, ctx: Context, node_input: Any) -> Event:
        """Confere o pedido no diretório e escolhe a rota: perguntar, admissao, desligamento ou reinterpretar."""
        if not node_input:  # modelos às vezes devolvem vazio depois de chamar ferramenta
            ctx.state[RESPOSTAS_VAZIAS] = ctx.state.get(RESPOSTAS_VAZIAS, 0) + 1
            if ctx.state[RESPOSTAS_VAZIAS] >= MAX_RESPOSTAS_VAZIAS:
                raise RuntimeError("o agente devolveu resposta vazia repetidas vezes")
            return Event(output=montar_entrada_do_agente(ctx.state[TEXTO], ctx.state[CONVERSA]), route="reinterpretar")

        resultado = await self._conferencia.conferir(DadosPedido.model_validate(node_input))
        if resultado.pergunta:
            return Event(output={"pedido": resultado.pedido.model_dump(), "pergunta": resultado.pergunta}, route="perguntar")
        return Event(output=resultado.conferido.model_dump(), route=resultado.conferido.tipo)

    async def perguntar_ao_rh(self, ctx: Context, node_input: dict[str, Any]):
        """Pausa até o RH responder; depois devolve a nova entrada do agente (laço de perguntas)."""
        pendencia_id = f"dado_faltante-{ctx.run_id}"  # estável: o nó roda de novo na retomada
        if pendencia_id not in ctx.resume_inputs:
            yield RequestInput(
                interrupt_id=pendencia_id,
                message=node_input["pergunta"],
                payload={"tipo": "dado_faltante", "pedido_parcial": node_input["pedido"]},
            )
            return
        resposta = ctx.resume_inputs[pendencia_id]
        conversa = [*ctx.state[CONVERSA], {"pergunta": node_input["pergunta"], "resposta": resposta.get("texto", "")}]
        ctx.state[CONVERSA] = conversa
        yield montar_entrada_do_agente(ctx.state[TEXTO], conversa)

    # Admissão

    def planejar_acessos(self, ctx: Context, node_input: PedidoConferido) -> dict[str, Any]:
        """Garantia 1: a lista de acessos sai da política, em código."""
        acessos = self._provisionamento.planejar(node_input)
        plano = {"pedido": node_input.model_dump(), "acessos": [a.model_dump() for a in acessos]}
        ctx.state[PLANO] = plano
        return plano

    async def provisionar(self, ctx: Context, node_input: dict[str, Any], sistema: str) -> dict[str, Any]:
        """Um nó por sistema (em paralelo no grafo): cria os acessos não sensíveis daquele sistema."""
        alvo = [a for a in _acessos(node_input, sensiveis=False) if a.sistema == sistema]
        resultados = await self._provisionamento.criar(ctx.session.id, node_input["pedido"]["email"], alvo)
        return {"sistema": sistema, "criados": _publicos(alvo), "resultados": resultados}

    async def pedir_aprovacao(self, ctx: Context, node_input: dict[str, Any]):
        """Garantia 2: pausa só este ramo até o gestor do time decidir sobre os sensíveis."""
        sensiveis = _acessos(node_input, sensiveis=True)
        if not sensiveis:
            yield {"decisao": "nao_necessaria"}
            return

        gestor = node_input["pedido"]["gestor"]
        pendencia_id = f"aprovacao-{ctx.run_id}"
        if pendencia_id in ctx.resume_inputs:
            aprovado = ctx.resume_inputs[pendencia_id].get("aprovado") is True
            yield {"decisao": "aprovado" if aprovado else "recusado", "gestor": gestor, "sensiveis": _publicos(sensiveis)}
            return

        lista = ", ".join(f"{a.sistema}: {a.recurso}" for a in sensiveis)
        yield RequestInput(
            interrupt_id=pendencia_id,
            message=f"{gestor['nome']}, gestor(a) do time, precisa aprovar os acessos sensíveis de "
            f"{node_input['pedido']['pessoa']}: {lista}.",
            payload={"tipo": "aprovacao", "gestor": gestor, "acessos_sensiveis": _publicos(sensiveis)},
        )

    async def provisionar_sensiveis(self, ctx: Context, node_input: dict[str, Any]) -> dict[str, Any]:
        """Cria os sensíveis só se o gestor aprovou."""
        if node_input["decisao"] != "aprovado":
            return {"sistema": "sensiveis", "criados": [], "decisao": node_input["decisao"]}
        plano = ctx.state[PLANO]
        sensiveis = _acessos(plano, sensiveis=True)
        resultados = await self._provisionamento.criar(ctx.session.id, plano["pedido"]["email"], sensiveis)
        return {"sistema": "sensiveis", "criados": _publicos(sensiveis), "decisao": "aprovado", "resultados": resultados}

    # Desligamento

    async def revogar(self, ctx: Context, node_input: PedidoConferido, sistema: str) -> dict[str, Any]:
        """Um nó por sistema (em paralelo no grafo): tira da pessoa tudo o que ela tem nele."""
        revogados = await self._provisionamento.revogar(ctx.session.id, node_input.email, sistema)
        return {"sistema": sistema, "revogados": [r.model_dump() for r in revogados]}

    # Conclusão

    @staticmethod
    def concluir(node_input: dict[str, Any]) -> dict[str, Any]:
        """Junta a saída dos ramos (o JoinNode entrega um dict por ramo)."""
        saidas = node_input.values()
        return {
            "criados": [r for s in saidas for r in s.get("criados", [])],
            "revogados": [r for s in saidas for r in s.get("revogados", [])],
        }
