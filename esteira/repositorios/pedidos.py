"""Repositório dos pedidos: grava e lê o agregado `Pedido` inteiro."""

import sqlite3

from esteira.dominio import Pedido
from esteira.repositorios.conexao import agora


class PedidoRepository:
    def __init__(self, conexao: sqlite3.Connection) -> None:
        self._con = conexao

    def obter(self, pedido_id: str) -> Pedido | None:
        linha = self._con.execute("SELECT dados FROM pedidos WHERE pedido_id = ?", (pedido_id,)).fetchone()
        return Pedido.model_validate_json(linha["dados"]) if linha else None

    def salvar(self, pedido: Pedido) -> None:
        momento = agora()
        self._con.execute(
            "INSERT INTO pedidos (pedido_id, dados, criado_em, atualizado_em) VALUES (?, ?, ?, ?)"
            " ON CONFLICT (pedido_id) DO UPDATE SET dados = excluded.dados, atualizado_em = excluded.atualizado_em",
            (pedido.pedido_id, pedido.model_dump_json(), momento, momento),
        )
