"""Adaptador entre o serviço de pedidos e o Runner do ADK.

Cada pedido é uma sessão do ADK (o id do pedido é o id da sessão), guardada no
`SqliteSessionService`. Quando o workflow pausa num `RequestInput`, o evento
de pausa fica gravado na sessão. Ao receber a resposta, mesmo depois de
reiniciar a API, o Runner recebe um `FunctionResponse` com o id da pendência,
reconstrói o grafo a partir dos eventos e continua só o ramo que esperava.

O serviço de pedidos só enxerga o `Desfecho`; nada de eventos do ADK.
"""

import logging
from typing import Any

from google.adk import Runner
from google.adk.sessions.base_session_service import BaseSessionService
from google.adk.workflow.utils._workflow_hitl_utils import (
    REQUEST_INPUT_FUNCTION_CALL_NAME,
    create_request_input_response,
)
from google.genai import types
from pydantic import BaseModel, Field

from esteira.dominio import DadosPedido, Pendencia, Recurso
from esteira.workflow.grafo import nome_do_no

logger = logging.getLogger(__name__)

USUARIO = "rh"


class Desfecho(BaseModel):
    """O que aconteceu numa execução do workflow, até concluir ou pausar."""

    pedido: DadosPedido | None = None
    criados: list[Recurso] = Field(default_factory=list)
    revogados: list[Recurso] = Field(default_factory=list)
    pendencia: Pendencia | None = None
    concluido: bool = False
    erro: str | None = None


class ExecutorWorkflow:
    def __init__(self, runner: Runner, sessoes: BaseSessionService) -> None:
        self._runner = runner
        self._sessoes = sessoes

    async def iniciar(self, pedido_id: str, texto: str) -> Desfecho:
        await self._sessoes.create_session(app_name=self._runner.app_name, user_id=USUARIO, session_id=pedido_id)
        return await self._executar(pedido_id, types.Content(role="user", parts=[types.Part(text=texto)]))

    async def retomar(self, pedido_id: str, pendencia_id: str, resposta: dict[str, Any]) -> Desfecho:
        parte = create_request_input_response(pendencia_id, resposta)
        return await self._executar(pedido_id, types.Content(role="user", parts=[parte]))

    async def _executar(self, pedido_id: str, mensagem: types.Content) -> Desfecho:
        desfecho = Desfecho()
        try:
            async for evento in self._runner.run_async(user_id=USUARIO, session_id=pedido_id, new_message=mensagem):
                for chamada in evento.get_function_calls():
                    if chamada.name == REQUEST_INPUT_FUNCTION_CALL_NAME:
                        desfecho.pendencia = _pendencia(chamada)
                if evento.output is not None:
                    _absorver(desfecho, nome_do_no(evento), evento.output)
        except Exception as erro:  # noqa: BLE001 - qualquer falha encerra o pedido como falhou
            logger.exception("pedido %s falhou", pedido_id)
            desfecho.erro = f"{type(erro).__name__}: {erro}"
        return desfecho


def _pendencia(chamada: types.FunctionCall) -> Pendencia:
    argumentos = chamada.args or {}
    payload = argumentos.get("payload") or {}
    return Pendencia(
        id=chamada.id,
        tipo=payload.get("tipo", "dado_faltante"),
        mensagem=argumentos.get("message") or "",
        gestor=payload.get("gestor"),
        acessos_sensiveis=payload.get("acessos_sensiveis"),
    )


def _absorver(desfecho: Desfecho, no: str, saida: Any) -> None:
    if no == "conferir_pedido" and isinstance(saida, dict):
        desfecho.pedido = DadosPedido.model_validate(saida.get("pedido", saida))
    elif no.startswith(("provisionar_", "revogar_")) or no == "concluir":
        desfecho.criados += [Recurso.model_validate(r) for r in saida.get("criados", [])]
        desfecho.revogados += [Recurso.model_validate(r) for r in saida.get("revogados", [])]
        desfecho.concluido = desfecho.concluido or no == "concluir"
