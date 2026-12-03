"""Configuração da esteira, lida do ambiente (e do arquivo .env, se existir)."""

import os
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent.parent
load_dotenv(RAIZ / ".env")

# Um modelo para desenvolver e outro para validar: a cota gratuita do Gemini é
# diária e por modelo, então desenvolver com o modelo de validação pode esgotar
# a cota dele antes da correção. ESTEIRA_PERFIL escolhe qual dos dois usar.
PERFIS = ("validacao", "desenvolvimento")
PERFIL = (os.environ.get("ESTEIRA_PERFIL") or "validacao").strip().lower()
if PERFIL not in PERFIS:
    raise ValueError(f"ESTEIRA_PERFIL inválido: {PERFIL!r}. Use {' ou '.join(PERFIS)}.")
MODELOS = {
    "validacao": os.environ.get("ESTEIRA_MODELO_VALIDACAO") or "gemini-2.5-flash",
    "desenvolvimento": os.environ.get("ESTEIRA_MODELO_DESENVOLVIMENTO") or "gemini-2.5-flash-lite",
}
MODELO = MODELOS[PERFIL]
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
