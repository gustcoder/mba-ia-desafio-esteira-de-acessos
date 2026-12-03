"""Configuração da esteira, lida do ambiente (e do arquivo .env, se existir)."""

import os
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent.parent
load_dotenv(RAIZ / ".env")

MODELO = os.environ.get("ESTEIRA_MODELO", "gemini-2.5-flash")
SISTEMAS_URL = os.environ.get("NIMBUS_SISTEMAS_URL", "http://localhost:8100").rstrip("/")
DIRETORIO_URL = os.environ.get("NIMBUS_DIRETORIO_URL", "http://localhost:8765/mcp")
CAMINHO_POLITICA = RAIZ / "dados" / "politica.json"
CAMINHO_DB = RAIZ / os.environ.get("ESTEIRA_DB", "var/esteira.db")

API_HOST = os.environ.get("ESTEIRA_API_HOST", "127.0.0.1")
API_PORTA = int(os.environ.get("ESTEIRA_API_PORTA", "8000"))

# Política de repetição das chamadas aos sistemas: 5 tentativas no total por
# operação, com espera exponencial entre elas (0,5 s, 1 s, 2 s, 4 s; teto de 8 s).
TENTATIVAS = 5
ESPERA_INICIAL_S = 0.5
ESPERA_MAXIMA_S = 8.0
TIMEOUT_HTTP_S = 30.0
