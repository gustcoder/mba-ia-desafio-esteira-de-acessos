"""Corpos de requisição aceitos pela API."""

from typing import Any

from pydantic import BaseModel, Field


class NovoPedido(BaseModel):
    texto: str = Field(min_length=1)


class RespostaPendencia(BaseModel):
    pendencia_id: str
    resposta: dict[str, Any]
