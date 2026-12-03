"""Cliente MCP do diretório da Nimbus, usado pelos nós de código do workflow.

O diretório só é consultado por aqui (e pelas ferramentas MCP do agente),
nunca lendo `dados/diretorio.json`: cada consulta fica registrada pelo
próprio servidor em `var/diretorio-consultas.log`.
"""

import json
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from esteira.config import DIRETORIO_URL


class ErroDiretorio(RuntimeError):
    """O diretório não respondeu ou respondeu algo que não dá para interpretar."""


class Diretorio:
    """Sessão MCP aberta com o diretório, com uma função por ferramenta."""

    def __init__(self, sessao: ClientSession) -> None:
        self._sessao = sessao

    async def _chamar(self, ferramenta: str, **argumentos: Any) -> dict[str, Any]:
        resultado = await self._sessao.call_tool(ferramenta, argumentos)
        if resultado.isError:
            raise ErroDiretorio(f"{ferramenta} falhou: {resultado.content}")
        if resultado.structuredContent is not None:
            return resultado.structuredContent
        texto = "".join(getattr(parte, "text", "") for parte in resultado.content)
        try:
            return json.loads(texto)
        except ValueError as erro:
            raise ErroDiretorio(f"{ferramenta} devolveu conteúdo inesperado: {texto!r}") from erro

    async def consultar_time(self, nome_ou_id: str) -> dict[str, Any]:
        return await self._chamar("consultar_time", nome_ou_id=nome_ou_id)

    async def listar_times(self) -> list[dict[str, Any]]:
        return (await self._chamar("listar_times"))["times"]

    async def listar_cargos(self) -> dict[str, Any]:
        return await self._chamar("listar_cargos")

    async def consultar_colaborador(self, nome_ou_email: str) -> dict[str, Any]:
        return await self._chamar("consultar_colaborador", nome_ou_email=nome_ou_email)


@asynccontextmanager
async def abrir_diretorio(url: str = DIRETORIO_URL) -> AsyncIterator[Diretorio]:
    """Abre uma sessão MCP com o diretório pelo transporte streamable HTTP."""
    async with streamable_http_client(url) as (leitura, escrita, _):
        async with ClientSession(leitura, escrita) as sessao:
            await sessao.initialize()
            yield Diretorio(sessao)
