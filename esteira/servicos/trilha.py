"""Serviço da trilha de auditoria: o ponto único por onde tudo é registrado."""

from typing import Any

from esteira.dominio import EntradaTrilha
from esteira.repositorios import TrilhaRepository

ETAPA_CHAMADA_SISTEMA = "chamada_sistema"


class TrilhaService:
    def __init__(self, repositorio: TrilhaRepository) -> None:
        self._repositorio = repositorio

    def registrar(self, pedido_id: str, etapa: str, detalhe: Any) -> None:
        self._repositorio.adicionar(pedido_id, etapa, detalhe)

    def listar(self, pedido_id: str) -> list[EntradaTrilha]:
        return self._repositorio.listar(pedido_id)

    def registrador_de_chamadas(self, pedido_id: str):
        """Callback que grava cada chamada HTTP aos sistemas na trilha do pedido."""

        async def registrar(chamada: dict[str, Any]) -> None:
            self.registrar(pedido_id, ETAPA_CHAMADA_SISTEMA, chamada)

        return registrar
