"""Repositório da trilha de auditoria: só acrescenta e lista, em ordem."""

import json
import sqlite3
from typing import Any

from esteira.dominio import EntradaTrilha
from esteira.repositorios.conexao import agora


class TrilhaRepository:
    def __init__(self, conexao: sqlite3.Connection) -> None:
        self._con = conexao

    def adicionar(self, pedido_id: str, etapa: str, detalhe: Any) -> None:
        self._con.execute(
            "INSERT INTO trilha (pedido_id, horario, etapa, detalhe) VALUES (?, ?, ?, ?)",
            (pedido_id, agora(), etapa, json.dumps(detalhe, ensure_ascii=False, default=str)),
        )

    def listar(self, pedido_id: str) -> list[EntradaTrilha]:
        linhas = self._con.execute(
            "SELECT horario, etapa, detalhe FROM trilha WHERE pedido_id = ? ORDER BY seq", (pedido_id,)
        ).fetchall()
        return [EntradaTrilha(horario=l["horario"], etapa=l["etapa"], detalhe=json.loads(l["detalhe"])) for l in linhas]
