"""Execução dos pedidos: liga a API ao Runner do ADK.

Cada pedido é uma sessão do ADK (o id do pedido é o id da sessão), guardada
no `SqliteSessionService`. Quando o workflow pausa num `RequestInput`, a
sessão fica com o evento de pausa gravado; ao receber a resposta, mesmo
depois de reiniciar a API, o Runner recebe um `FunctionResponse` com o id
da pendência, reconstrói o estado do grafo a partir dos eventos e continua
só o ramo que estava esperando.
"""

import asyncio
import logging
import uuid
from typing import Any

from google.adk import Runner
from google.adk.apps import App
from google.adk.workflow import BaseNode
from google.adk.workflow.utils._workflow_hitl_utils import (
    REQUEST_INPUT_FUNCTION_CALL_NAME,
    create_request_input_response,
)
from google.genai import types

from esteira.armazenamento import Armazenamento, armazenamento, caminho_sessoes_adk
from esteira.auditoria import AuditoriaPlugin, nome_do_no
from esteira.workflow import criar_workflow

logger = logging.getLogger(__name__)

NOME_APP = "esteira"
USUARIO = "rh"
CAMPOS_PEDIDO = ("tipo", "pessoa", "time", "cargo", "nivel")


class PedidoNaoEncontrado(LookupError):
    pass


class PendenciaInexistente(LookupError):
    """Não existe pendência com esse id esperando resposta nesse pedido."""


class RespostaInvalida(ValueError):
    pass


def _pedido_publico(pedido: dict[str, Any] | None) -> dict[str, Any] | None:
    if not pedido:
        return None
    return {campo: pedido.get(campo) for campo in CAMPOS_PEDIDO}


def _pendencia_de(chamada: types.FunctionCall) -> dict[str, Any]:
    argumentos = chamada.args or {}
    payload = dict(argumentos.get("payload") or {})
    tipo = payload.pop("tipo", "dado_faltante")
    payload.pop("pedido_parcial", None)
    return {"id": chamada.id, "tipo": tipo, "mensagem": argumentos.get("message"), **payload}


def _somar(acessos: list[dict[str, str]], novos: list[dict[str, str]]) -> list[dict[str, str]]:
    resultado = list(acessos)
    for acesso in novos:
        if acesso not in resultado:
            resultado.append(acesso)
    return resultado


class Esteira:
    def __init__(self, agente: BaseNode | None = None, banco: Armazenamento | None = None) -> None:
        from google.adk.sessions.sqlite_session_service import SqliteSessionService

        self.banco = banco or armazenamento()
        self.sessoes = SqliteSessionService(db_path=str(caminho_sessoes_adk()))
        self.app = App(name=NOME_APP, root_agent=criar_workflow(agente), plugins=[AuditoriaPlugin(self.banco)])
        self.runner = Runner(app=self.app, session_service=self.sessoes)
        # O avaliador abre um pedido por vez; a trava só impede execuções sobrepostas.
        self._trava = asyncio.Lock()

    def consultar(self, pedido_id: str) -> dict[str, Any]:
        pedido = self.banco.obter_pedido(pedido_id)
        if pedido is None:
            raise PedidoNaoEncontrado(pedido_id)
        return {**pedido, "pedido": _pedido_publico(pedido["pedido"])}

    def trilha(self, pedido_id: str) -> list[dict[str, Any]]:
        self.consultar(pedido_id)
        return self.banco.trilha(pedido_id)

    async def abrir(self, texto: str) -> dict[str, Any]:
        pedido_id = uuid.uuid4().hex
        async with self._trava:
            self.banco.criar_pedido(pedido_id)
            await self.sessoes.create_session(app_name=NOME_APP, user_id=USUARIO, session_id=pedido_id)
            mensagem = types.Content(role="user", parts=[types.Part(text=texto)])
            await self._executar(pedido_id, mensagem)
        return self.consultar(pedido_id)

    async def responder(self, pedido_id: str, pendencia_id: str, resposta: Any) -> dict[str, Any]:
        async with self._trava:
            pedido = self.consultar(pedido_id)
            pendencia = pedido["pendencia"]
            if pedido["situacao"] != "aguardando_resposta" or not pendencia or pendencia["id"] != pendencia_id:
                raise PendenciaInexistente(pendencia_id)
            conteudo = self._validar_resposta(pendencia, resposta)

            # Tira a pendência antes de retomar: uma segunda resposta igual recebe 409.
            self.banco.atualizar_pedido(pedido_id, situacao="em_andamento", pendencia=None)
            mensagem = types.Content(role="user", parts=[create_request_input_response(pendencia_id, conteudo)])
            await self._executar(pedido_id, mensagem)
        return self.consultar(pedido_id)

    @staticmethod
    def _validar_resposta(pendencia: dict[str, Any], resposta: Any) -> dict[str, Any]:
        if not isinstance(resposta, dict):
            raise RespostaInvalida("a resposta deve ser um objeto JSON")
        if pendencia["tipo"] == "aprovacao":
            if not isinstance(resposta.get("aprovado"), bool):
                raise RespostaInvalida('a resposta de aprovação deve ser {"aprovado": true} ou {"aprovado": false}')
            return {"aprovado": resposta["aprovado"]}
        texto = resposta.get("texto")
        if not isinstance(texto, str) or not texto.strip():
            raise RespostaInvalida('a resposta deve ser {"texto": "..."}')
        return {"texto": texto.strip()}

    async def _executar(self, pedido_id: str, mensagem: types.Content) -> None:
        """Roda o workflow até concluir ou pausar e grava o resultado do pedido."""
        pendencia: dict[str, Any] | None = None
        concluido: dict[str, Any] | None = None
        try:
            async for evento in self.runner.run_async(user_id=USUARIO, session_id=pedido_id, new_message=mensagem):
                for chamada in evento.get_function_calls():
                    if chamada.name == REQUEST_INPUT_FUNCTION_CALL_NAME:
                        pendencia = _pendencia_de(chamada)
                if evento.output is not None:
                    concluido = self._absorver_saida(pedido_id, nome_do_no(evento), evento.output) or concluido
        except Exception as erro:  # noqa: BLE001 - qualquer falha encerra o pedido como falhou
            logger.exception("pedido %s falhou", pedido_id)
            self.banco.registrar(pedido_id, "pedido_falhou", {"erro": f"{type(erro).__name__}: {erro}"})
            self.banco.atualizar_pedido(pedido_id, situacao="falhou", pendencia=None)
            return

        if pendencia is not None:
            self.banco.atualizar_pedido(pedido_id, situacao="aguardando_resposta", pendencia=pendencia)
        elif concluido is not None:
            self.banco.atualizar_pedido(pedido_id, situacao="concluido", pendencia=None, acessos=concluido["acessos"])
            self.banco.registrar(pedido_id, "pedido_concluido", concluido["acessos"])
        else:
            self.banco.registrar(pedido_id, "pedido_falhou", {"erro": "o workflow terminou sem resultado"})
            self.banco.atualizar_pedido(pedido_id, situacao="falhou", pendencia=None)

    def _absorver_saida(self, pedido_id: str, no: str, saida: Any) -> dict[str, Any] | None:
        """Atualiza o pedido com a saída de um nó; devolve a saída final, se for ela."""
        if no == "conferir_pedido" and isinstance(saida, dict):
            self.banco.atualizar_pedido(pedido_id, pedido=saida.get("pedido", saida))
        elif (no.startswith("provisionar_") or no.startswith("revogar_")) and isinstance(saida, dict):
            acessos = self.banco.obter_pedido(pedido_id)["acessos"]
            acessos["criados"] = _somar(acessos["criados"], saida.get("criados", []))
            acessos["revogados"] = _somar(acessos["revogados"], saida.get("revogados", []))
            self.banco.atualizar_pedido(pedido_id, acessos=acessos)
        elif no == "concluir":
            return saida
        return None
