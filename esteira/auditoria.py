"""Trilha de auditoria: um plugin do ADK que observa a execução do workflow.

O plugin grava na trilha do pedido (o id do pedido é o id da sessão do ADK):

- a mensagem do RH e cada resposta a uma pendência (`on_user_message_callback`);
- cada consulta do agente ao diretório pelo MCP (`after_tool_callback`);
- o pedido extraído pelo agente, as pendências abertas, a saída de cada nó
  do workflow e os erros (`on_event_callback`).

A saída de um `LlmAgent` não chega ao plugin como saída de nó (o Runner
limpa `event.output` quando a mensagem do modelo já é a saída), então o
pedido extraído é lido do texto da resposta do modelo, e o pedido conferido
chega como saída do nó de código `conferir_pedido`.

As chamadas HTTP aos sistemas não passam pelo ADK; quem as grava é o cliente
em `esteira/sistemas.py`, pelo `registrador_de_chamadas` abaixo.
"""

import json
from typing import Any

from google.adk.agents.invocation_context import InvocationContext
from google.adk.events.event import Event
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types

from esteira.armazenamento import Armazenamento, armazenamento
from esteira.sistemas import RegistrarChamada

NOME_AGENTE = "interpretar_pedido"
PEDIDO_DE_INPUT = "adk_request_input"

# Etapa da trilha para a saída de cada nó do workflow.
ETAPA_POR_NO = {
    "conferir_pedido": "pedido_conferido",
    "perguntar_ao_rh": "resposta_incorporada",
    "planejar_acessos": "politica_aplicada",
    "pedir_aprovacao": "decisao_do_gestor",
    "provisionar_email": "sistema_concluido",
    "provisionar_github": "sistema_concluido",
    "provisionar_chat": "sistema_concluido",
    "provisionar_nuvem": "sistema_concluido",
    "provisionar_sensiveis": "sistema_concluido",
    "revogar_email": "sistema_concluido",
    "revogar_github": "sistema_concluido",
    "revogar_chat": "sistema_concluido",
    "revogar_nuvem": "sistema_concluido",
    "concluir": "workflow_concluido",
}


def nome_do_no(event: Event) -> str:
    """Último segmento do caminho do nó, sem o `@run_id`."""
    caminho = event.node_info.path or ""
    return caminho.rsplit("/", 1)[-1].split("@", 1)[0]


def registrador_de_chamadas(pedido_id: str, destino: Armazenamento | None = None) -> RegistrarChamada:
    """Função que grava cada chamada HTTP aos sistemas na trilha do pedido."""
    banco = destino or armazenamento()

    async def registrar(chamada: dict[str, Any]) -> None:
        banco.registrar(pedido_id, "chamada_sistema", chamada)

    return registrar


class AuditoriaPlugin(BasePlugin):
    def __init__(self, destino: Armazenamento | None = None) -> None:
        super().__init__(name="auditoria")
        self._destino = destino

    @property
    def _banco(self) -> Armazenamento:
        return self._destino or armazenamento()

    async def on_user_message_callback(
        self, *, invocation_context: InvocationContext, user_message: types.Content
    ) -> types.Content | None:
        pedido_id = invocation_context.session.id
        for parte in user_message.parts or []:
            if parte.text:
                self._banco.registrar(pedido_id, "pedido_recebido", {"texto": parte.text})
            if parte.function_response:
                self._banco.registrar(
                    pedido_id,
                    "resposta_recebida",
                    {"pendencia_id": parte.function_response.id, "resposta": parte.function_response.response},
                )
        return None

    async def after_tool_callback(
        self, *, tool: BaseTool, tool_args: dict[str, Any], tool_context: ToolContext, result: dict
    ) -> dict | None:
        if tool.name in ("set_model_response",):
            return None
        self._banco.registrar(
            tool_context.session.id,
            "agente_consultou_diretorio",
            {"ferramenta": tool.name, "argumentos": tool_args, "resultado": _resumir(result)},
        )
        return None

    async def on_event_callback(self, *, invocation_context: InvocationContext, event: Event) -> Event | None:
        pedido_id = invocation_context.session.id
        no = nome_do_no(event)

        for chamada in event.get_function_calls():
            if chamada.name == PEDIDO_DE_INPUT:
                argumentos = chamada.args or {}
                self._banco.registrar(
                    pedido_id,
                    "pendencia_aberta",
                    {"pendencia_id": chamada.id, "mensagem": argumentos.get("message"), **(argumentos.get("payload") or {})},
                )

        if no == NOME_AGENTE and event.content and event.content.role == "model" and not event.get_function_calls():
            texto = "".join(p.text for p in event.content.parts or [] if p.text and not p.thought)
            if texto.strip():
                try:
                    extraido: Any = json.loads(texto)
                except ValueError:
                    extraido = {"texto": texto}
                self._banco.registrar(pedido_id, "pedido_extraido_pelo_agente", extraido)

        if event.output is not None and no in ETAPA_POR_NO:
            self._banco.registrar(pedido_id, ETAPA_POR_NO[no], {"no": no, "saida": event.output})

        if event.error_code:
            self._banco.registrar(
                pedido_id, "erro", {"no": no, "codigo": event.error_code, "mensagem": event.error_message}
            )
        return None


def _resumir(resultado: Any) -> Any:
    """Evita gravar respostas enormes de ferramenta na trilha."""
    texto = json.dumps(resultado, ensure_ascii=False, default=str)
    return resultado if len(texto) <= 2000 else texto[:2000] + "…"
