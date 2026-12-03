"""Modelos do domínio da esteira e a política de acessos.

Garantia 1: quem decide o acesso é a política, aplicada em código. A lista de
acessos de uma pessoa sai de `dados/politica.json` somando os blocos `todos`,
`por_time[time]` e `por_nivel[nivel]`. Do modelo só chegam aqui o time e o
nível, e mesmo assim depois de conferidos no diretório pelo MCP.
"""

import json
import re
import unicodedata
from enum import StrEnum
from functools import lru_cache
from typing import Any, Literal

from pydantic import BaseModel, Field

from esteira.config import CAMINHO_POLITICA

# Ordem fixa dos sistemas da Nimbus.
SISTEMAS = ("email", "github", "chat", "nuvem")

# Modelos


class Recurso(BaseModel):
    """Identifica um acesso na API: o sistema e o recurso dentro dele."""

    sistema: str
    recurso: str


class Acesso(Recurso):
    sensivel: bool = False

    def recurso_publico(self) -> Recurso:
        return Recurso(sistema=self.sistema, recurso=self.recurso)


class Acessos(BaseModel):
    criados: list[Recurso] = Field(default_factory=list)
    revogados: list[Recurso] = Field(default_factory=list)

    def somar(self, criados: list[Recurso] = (), revogados: list[Recurso] = ()) -> None:
        self.criados += [r for r in criados if r not in self.criados]
        self.revogados += [r for r in revogados if r not in self.revogados]


class Gestor(BaseModel):
    id: str
    nome: str
    email: str


class DadosPedido(BaseModel):
    """O pedido estruturado, como a API mostra."""

    tipo: Literal["admissao", "desligamento"] | None = None
    pessoa: str | None = None
    time: str | None = None
    cargo: str | None = None
    nivel: str | None = None


class PedidoConferido(DadosPedido):
    """O pedido depois de conferido no diretório: pronto para o workflow."""

    email: str
    gestor: Gestor | None = None


class Pendencia(BaseModel):
    id: str
    tipo: Literal["dado_faltante", "aprovacao"]
    mensagem: str
    gestor: Gestor | None = None
    acessos_sensiveis: list[Recurso] | None = None


class Situacao(StrEnum):
    EM_ANDAMENTO = "em_andamento"
    AGUARDANDO_RESPOSTA = "aguardando_resposta"
    CONCLUIDO = "concluido"
    FALHOU = "falhou"


class Pedido(BaseModel):
    pedido_id: str
    situacao: Situacao = Situacao.EM_ANDAMENTO
    pendencia: Pendencia | None = None
    pedido: DadosPedido | None = None
    acessos: Acessos = Field(default_factory=Acessos)

    def contrato(self) -> dict[str, Any]:
        """Os cinco campos que as rotas devolvem."""
        return {
            "pedido_id": self.pedido_id,
            "situacao": self.situacao.value,
            "pendencia": self.pendencia.model_dump(exclude_none=True) if self.pendencia else None,
            "pedido": self.pedido.model_dump() if self.pedido else None,
            "acessos": self.acessos.model_dump(),
        }


class EntradaTrilha(BaseModel):
    horario: str
    etapa: str
    detalhe: Any


# Regras

def normalizar(texto: str) -> str:
    """Minúsculas, sem acentos e sem espaços nas pontas, para comparar nomes."""
    decomposto = unicodedata.normalize("NFKD", texto.strip().casefold())
    return "".join(c for c in decomposto if not unicodedata.combining(c))


def gerar_email(nome_completo: str) -> str:
    """Regra 3: primeiro nome e último sobrenome, minúsculos, sem acentos, com ponto."""
    partes = [re.sub(r"[^a-z]", "", normalizar(p)) for p in nome_completo.split()]
    partes = [p for p in partes if p]
    if len(partes) < 2:
        raise ValueError(f"nome sem sobrenome: {nome_completo!r}")
    return f"{partes[0]}.{partes[-1]}@nimbus.dev"


# Política

CHAVE_PARA_SISTEMA = {"times_github": "github", "canais": "chat", "papeis_nuvem": "nuvem"}


@lru_cache(maxsize=1)
def carregar_politica() -> dict[str, Any]:
    with CAMINHO_POLITICA.open(encoding="utf-8") as arquivo:
        return json.load(arquivo)


def _sem_repetir(itens: list[str]) -> list[str]:
    return list(dict.fromkeys(itens))


def calcular_acessos(time: str, nivel: str, email: str) -> list[Acesso]:
    """Aplica a política ao time e ao nível e devolve os acessos da pessoa."""
    politica = carregar_politica()
    if time not in politica["por_time"] or nivel not in politica["por_nivel"]:
        raise ValueError(f"time ou nível sem bloco na política: {time}/{nivel}")

    camadas = (politica.get("todos", {}), politica["por_time"][time], politica["por_nivel"][nivel])
    sensiveis = politica.get("sensiveis", {})

    acessos: list[Acesso] = []
    if any(camada.get("email", False) for camada in camadas):
        acessos.append(Acesso(sistema="email", recurso=email))
    for chave, sistema in CHAVE_PARA_SISTEMA.items():
        for recurso in _sem_repetir([r for camada in camadas for r in camada.get(chave, [])]):
            acessos.append(Acesso(sistema=sistema, recurso=recurso, sensivel=recurso in sensiveis.get(chave, [])))
    return acessos


def recursos_conhecidos() -> dict[str, list[str]]:
    """Todos os times do GitHub e canais que aparecem em qualquer bloco da política.

    É o universo varrido no desligamento: não basta olhar o bloco do time atual.
    """
    politica = carregar_politica()
    blocos = [politica.get("todos", {}), *politica["por_time"].values(), *politica["por_nivel"].values()]
    return {
        "times_github": _sem_repetir([r for b in blocos for r in b.get("times_github", [])]),
        "canais": _sem_repetir([r for b in blocos for r in b.get("canais", [])]),
    }
