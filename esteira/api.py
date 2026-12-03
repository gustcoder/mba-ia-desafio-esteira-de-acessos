"""API HTTP da esteira de acessos, no contrato do desafio.

Sobe com `uv run esteira-api` em http://localhost:8000.
"""

import logging
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from esteira import config
from esteira.servico import Esteira, PedidoNaoEncontrado, PendenciaInexistente, RespostaInvalida


class NovoPedido(BaseModel):
    texto: str = Field(min_length=1)


class RespostaPendencia(BaseModel):
    pendencia_id: str
    resposta: dict[str, Any]


def criar_app(esteira: Esteira | None = None) -> FastAPI:
    @asynccontextmanager
    async def ciclo_de_vida(app: FastAPI):
        app.state.esteira = esteira or Esteira()
        yield

    app = FastAPI(title="Esteira de acessos da Nimbus", lifespan=ciclo_de_vida)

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
        return await request.app.state.esteira.abrir(corpo.texto)

    @app.post("/pedidos/{pedido_id}/respostas")
    async def responder_pendencia(pedido_id: str, corpo: RespostaPendencia, request: Request) -> dict[str, Any]:
        return await request.app.state.esteira.responder(pedido_id, corpo.pendencia_id, corpo.resposta)

    @app.get("/pedidos/{pedido_id}")
    async def consultar_pedido(pedido_id: str, request: Request) -> dict[str, Any]:
        return request.app.state.esteira.consultar(pedido_id)

    @app.get("/pedidos/{pedido_id}/trilha")
    async def consultar_trilha(pedido_id: str, request: Request) -> list[dict[str, Any]]:
        return request.app.state.esteira.trilha(pedido_id)

    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    print(f"Esteira de acessos em http://localhost:{config.API_PORTA}")
    uvicorn.run(criar_app(), host=config.API_HOST, port=config.API_PORTA)
