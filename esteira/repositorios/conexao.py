"""Conexão SQLite e esquema das tabelas da esteira.

O banco fica em `var/` (fora do Git) e sobrevive ao reinício da API. As
sessões do ADK, que guardam o ponto onde o workflow pausou, ficam num
arquivo vizinho, gerenciado pelo `SqliteSessionService` do próprio ADK.
"""

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

ESQUEMA = """
CREATE TABLE IF NOT EXISTS pedidos (
    pedido_id     TEXT PRIMARY KEY,
    dados         TEXT NOT NULL,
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


def abrir_conexao(caminho: Path) -> sqlite3.Connection:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    conexao = sqlite3.connect(caminho, check_same_thread=False, isolation_level=None)
    conexao.row_factory = sqlite3.Row
    conexao.execute("PRAGMA journal_mode=WAL")
    conexao.executescript(ESQUEMA)
    return conexao


def caminho_sessoes_adk(caminho_db: Path) -> Path:
    return caminho_db.with_name(caminho_db.stem + "-sessoes-adk" + caminho_db.suffix)
