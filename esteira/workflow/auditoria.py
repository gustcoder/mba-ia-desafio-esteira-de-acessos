"""Trilha de auditoria: plugin do ADK que observa a execução do workflow.

Grava na trilha do pedido (o id do pedido é o id da sessão do ADK):

- a mensagem do RH e cada resposta a uma pendência (`on_user_message_callback`);
- cada consulta do agente ao diretório pelo MCP (`after_tool_callback`);
- o pedido extraído pelo agente, as pendências abertas, a saída dos nós e
  os erros (`on_event_callback`).

A saída de um `LlmAgent` não chega ao plugin como saída de nó (o Runner limpa
`event.output` quando a mensagem do modelo já é a saída): o pedido extraído é
lido do texto da resposta do modelo, e o pedido conferido chega como saída do
nó de código `conferir_pedido`. As chamadas HTTP aos sistemas não passam pelo
ADK: quem as grava é o `ProvisionamentoService`, pelo mesmo `TrilhaService`.
"""

import json
from typing import Any

from google.adk.agents.invocation_context import InvocationContext
from google.adk.events.event import Event
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.adk.workflow.utils._workflow_hitl_utils import REQUEST_INPUT_FUNCTION_CALL_NAME
from google.genai import types

from esteira.servicos.trilha import TrilhaService
from esteira.workflow.grafo import NOME_AGENTE, nome_do_no

ETAPA_POR_NO = {
    "conferir_pedido": "pedido_conferido",
    "perguntar_ao_rh": "resposta_incorporada",
    "planejar_acessos": "politica_aplicada",
    "pedir_aprovacao": "decisao_do_gestor",
    "concluir": "workflow_concluido",
}


def _etapa(no: str) -> str | None:
    if no.startswith(("provisionar_", "revogar_")):
        return "sistema_concluido"
    return ETAPA_POR_NO.get(no)


class AuditoriaPlugin(BasePlugin):
    def __init__(self, trilha: TrilhaService) -> None:
        super().__init__(name="auditoria")
        self._trilha = trilha

    async def on_user_message_callback(
        self, *, invocation_context: InvocationContext, user_message: types.Content
    ) -> types.Content | None:
        pedido_id = invocation_context.session.id
        for parte in user_message.parts or []:
            if parte.text:
                self._trilha.registrar(pedido_id, "pedido_recebido", {"texto": parte.text})
            if parte.function_response:
                resposta = {"pendencia_id": parte.function_response.id, "resposta": parte.function_response.response}
                self._trilha.registrar(pedido_id, "resposta_recebida", resposta)
        return None

    async def after_tool_callback(
        self, *, tool: BaseTool, tool_args: dict[str, Any], tool_context: ToolContext, result: dict
    ) -> dict | None:
        if tool.name != "set_model_response":
            consulta = {"ferramenta": tool.name, "argumentos": tool_args, "resultado": _resumir(result)}
            self._trilha.registrar(tool_context.session.id, "agente_consultou_diretorio", consulta)
        return None

    async def on_event_callback(self, *, invocation_context: InvocationContext, event: Event) -> Event | None:
        pedido_id = invocation_context.session.id
        no = nome_do_no(event)

        for chamada in event.get_function_calls():
            if chamada.name == REQUEST_INPUT_FUNCTION_CALL_NAME:
                argumentos = chamada.args or {}
                pendencia = {"pendencia_id": chamada.id, "mensagem": argumentos.get("message"), **(argumentos.get("payload") or {})}
                self._trilha.registrar(pedido_id, "pendencia_aberta", pendencia)

        if no == NOME_AGENTE and event.content and event.content.role == "model" and not event.get_function_calls():
            texto = "".join(p.text for p in event.content.parts or [] if p.text and not p.thought)
            if texto.strip():
                try:
                    extraido: Any = json.loads(texto)
                except ValueError:
                    extraido = {"texto": texto}
                self._trilha.registrar(pedido_id, "pedido_extraido_pelo_agente", extraido)

        if event.output is not None and (etapa := _etapa(no)):
            self._trilha.registrar(pedido_id, etapa, {"no": no, "saida": event.output})

        if event.error_code:
            erro = {"no": no, "codigo": event.error_code, "mensagem": event.error_message}
            self._trilha.registrar(pedido_id, "erro", erro)
        return None


def _resumir(resultado: Any) -> Any:
    """Evita gravar respostas enormes de ferramenta na trilha."""
    texto = json.dumps(resultado, ensure_ascii=False, default=str)
    return resultado if len(texto) <= 2000 else texto[:2000] + "…"
