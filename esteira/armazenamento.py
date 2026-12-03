"""Persistência dos pedidos e da trilha de auditoria em SQLite.

Fica em `var/` (fora do Git) e sobrevive ao reinício da API. As sessões do
ADK, que guardam o ponto onde o workflow pausou, ficam num arquivo SQLite
vizinho, gerenciado pelo próprio `SqliteSessionService` do ADK.
"""

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from esteira.config import CAMINHO_DB

ESQUEMA = """
CREATE TABLE IF NOT EXISTS pedidos (
    pedido_id     TEXT PRIMARY KEY,
    situacao      TEXT NOT NULL,
    pendencia     TEXT,
    pedido        TEXT,
    acessos       TEXT NOT NULL,
    criado_em     TEXT NOT NULL,
    atualizado_em TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS trilha (
    seq       INTEGER PRIMARY KEY AUTOINCREMENT,
    pedido_id TEXT NOT NULL,
    horario   TEXT NOT NULL,
    etapa     TEXT NOT NULL,
    detalhe   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS trilha_por_pedido ON trilha (pedido_id, seq);
"""


def agora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def caminho_sessoes_adk(caminho_db: Path = CAMINHO_DB) -> Path:
    return caminho_db.with_name(caminho_db.stem + "-sessoes-adk" + caminho_db.suffix)


class Armazenamento:
    def __init__(self, caminho: Path = CAMINHO_DB) -> None:
        caminho.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(caminho, check_same_thread=False, isolation_level=None)
        self._con.row_factory = sqlite3.Row
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.executescript(ESQUEMA)

    # Pedidos

    def criar_pedido(self, pedido_id: str) -> None:
        momento = agora()
        self._con.execute(
            "INSERT INTO pedidos (pedido_id, situacao, pendencia, pedido, acessos, criado_em, atualizado_em)"
            " VALUES (?, 'em_andamento', NULL, NULL, ?, ?, ?)",
            (pedido_id, json.dumps({"criados": [], "revogados": []}), momento, momento),
        )

    def obter_pedido(self, pedido_id: str) -> dict[str, Any] | None:
        linha = self._con.execute("SELECT * FROM pedidos WHERE pedido_id = ?", (pedido_id,)).fetchone()
        if linha is None:
            return None
        return {
            "pedido_id": linha["pedido_id"],
            "situacao": linha["situacao"],
            "pendencia": json.loads(linha["pendencia"]) if linha["pendencia"] else None,
            "pedido": json.loads(linha["pedido"]) if linha["pedido"] else None,
            "acessos": json.loads(linha["acessos"]),
        }

    def atualizar_pedido(self, pedido_id: str, **campos: Any) -> None:
        permitidos = {"situacao", "pendencia", "pedido", "acessos"}
        if not campos or set(campos) - permitidos:
            raise ValueError(f"campos inválidos: {sorted(set(campos) - permitidos)}")
        valores = {
            chave: (valor if chave == "situacao" else (json.dumps(valor, ensure_ascii=False) if valor is not None else None))
            for chave, valor in campos.items()
        }
        atribuicoes = ", ".join(f"{chave} = :{chave}" for chave in valores)
        self._con.execute(
            f"UPDATE pedidos SET {atribuicoes}, atualizado_em = :atualizado_em WHERE pedido_id = :pedido_id",
            {**valores, "atualizado_em": agora(), "pedido_id": pedido_id},
        )

    # Trilha

    def registrar(self, pedido_id: str, etapa: str, detalhe: Any) -> None:
        self._con.execute(
            "INSERT INTO trilha (pedido_id, horario, etapa, detalhe) VALUES (?, ?, ?, ?)",
            (pedido_id, agora(), etapa, json.dumps(detalhe, ensure_ascii=False, default=str)),
        )

    def trilha(self, pedido_id: str) -> list[dict[str, Any]]:
        linhas = self._con.execute(
            "SELECT horario, etapa, detalhe FROM trilha WHERE pedido_id = ? ORDER BY seq", (pedido_id,)
        ).fetchall()
        return [
            {"horario": linha["horario"], "etapa": linha["etapa"], "detalhe": json.loads(linha["detalhe"])}
            for linha in linhas
        ]


_armazenamento: Armazenamento | None = None


def armazenamento() -> Armazenamento:
    """Instância única do processo, criada na primeira chamada."""
    global _armazenamento
    if _armazenamento is None:
        _armazenamento = Armazenamento()
    return _armazenamento
