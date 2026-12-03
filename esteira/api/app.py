"""API HTTP da esteira e montagem das dependências.

Sobe com `uv run esteira-api` em http://localhost:8000.
"""

import logging
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from google.adk import Runner
from google.adk.apps import App
from google.adk.sessions.sqlite_session_service import SqliteSessionService
from google.adk.workflow import BaseNode

from esteira import config
from esteira.api.esquemas import NovoPedido, RespostaPendencia
from esteira.repositorios import PedidoRepository, TrilhaRepository, abrir_conexao
from esteira.repositorios.conexao import caminho_sessoes_adk
from esteira.servicos.conferencia import ConferenciaService
from esteira.servicos.pedidos import PedidoNaoEncontrado, PedidoService, PendenciaInexistente, RespostaInvalida
from esteira.servicos.provisionamento import ProvisionamentoService
from esteira.servicos.trilha import TrilhaService
from esteira.workflow.agente import criar_agente_interpretador
from esteira.workflow.auditoria import AuditoriaPlugin
from esteira.workflow.execucao import ExecutorWorkflow
from esteira.workflow.grafo import criar_workflow
from esteira.workflow.nos import NosDoWorkflow

NOME_APP = "esteira"


def montar_servico(interpretador: BaseNode | None = None) -> PedidoService:
    """Raiz de composição: cria e liga repositórios, serviços, workflow e Runner.

    `interpretador` permite trocar o agente do Gemini por um substituto em testes.
    """
    conexao = abrir_conexao(config.CAMINHO_DB)
    trilha = TrilhaService(TrilhaRepository(conexao))
    nos = NosDoWorkflow(ConferenciaService(), ProvisionamentoService(trilha))
    workflow = criar_workflow(nos, interpretador or criar_agente_interpretador())

    sessoes = SqliteSessionService(db_path=str(caminho_sessoes_adk(config.CAMINHO_DB)))
    app = App(name=NOME_APP, root_agent=workflow, plugins=[AuditoriaPlugin(trilha)])
    executor = ExecutorWorkflow(Runner(app=app, session_service=sessoes), sessoes)
    return PedidoService(PedidoRepository(conexao), trilha, executor)


def criar_app(servico: PedidoService | None = None) -> FastAPI:
    @asynccontextmanager
    async def ciclo_de_vida(app: FastAPI):
        app.state.servico = servico or montar_servico()
        yield

    app = FastAPI(title="Esteira de acessos da Nimbus", lifespan=ciclo_de_vida)

    def _servico(request: Request) -> PedidoService:
        return request.app.state.servico

    @app.exception_handler(PedidoNaoEncontrado)
    async def _nao_encontrado(_: Request, erro: PedidoNaoEncontrado) -> JSONResponse:
        return JSONResponse(status_code=404, content={"erro": f"pedido não encontrado: {erro}"})

    @app.exception_handler(PendenciaInexistente)
    async def _sem_pendencia(_: Request, erro: PendenciaInexistente) -> JSONResponse:
        return JSONResponse(status_code=409, content={"erro": f"não existe pendência {erro} esperando resposta"})

    @app.exception_handler(RespostaInvalida)
    async def _resposta_invalida(_: Request, erro: RespostaInvalida) -> JSONResponse:
        return JSONResponse(status_code=422, content={"erro": str(erro)})

    @app.post("/pedidos", status_code=201)
    async def abrir_pedido(corpo: NovoPedido, request: Request) -> dict[str, Any]:
        return (await _servico(request).abrir(corpo.texto)).contrato()

    @app.post("/pedidos/{pedido_id}/respostas")
    async def responder_pendencia(pedido_id: str, corpo: RespostaPendencia, request: Request) -> dict[str, Any]:
        return (await _servico(request).responder(pedido_id, corpo.pendencia_id, corpo.resposta)).contrato()

    @app.get("/pedidos/{pedido_id}")
    async def consultar_pedido(pedido_id: str, request: Request) -> dict[str, Any]:
        return _servico(request).consultar(pedido_id).contrato()

    @app.get("/pedidos/{pedido_id}/trilha")
    async def consultar_trilha(pedido_id: str, request: Request) -> list[dict[str, Any]]:
        return [entrada.model_dump() for entrada in _servico(request).trilha(pedido_id)]

    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    print(f"Esteira de acessos em http://localhost:{config.API_PORTA} (perfil {config.PERFIL}, modelo {config.MODELO})")
    uvicorn.run(criar_app(), host=config.API_HOST, port=config.API_PORTA)
