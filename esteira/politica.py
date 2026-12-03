"""Garantia 1: quem decide o acesso é a política, aplicada em código.

A lista de acessos de uma pessoa sai de `dados/politica.json` somando os
blocos `todos`, `por_time[time]` e `por_nivel[nivel]`. Nenhum dado vindo do
modelo entra aqui além do time e do nível, que já foram conferidos no
diretório pelo MCP antes de chegar a este módulo.
"""

import json
from functools import lru_cache
from typing import Any

from pydantic import BaseModel

from esteira.config import CAMINHO_POLITICA

# Ordem fixa dos sistemas, usada nas listas devolvidas pela API e na trilha.
SISTEMAS = ("email", "github", "chat", "nuvem")

# Chave de cada bloco da política e o sistema que ela alimenta.
CHAVE_PARA_SISTEMA = {"times_github": "github", "canais": "chat", "papeis_nuvem": "nuvem"}


class Acesso(BaseModel):
    """Um acesso concreto: o sistema e o recurso dentro dele."""

    sistema: str
    recurso: str
    sensivel: bool = False

    def identificacao(self) -> dict[str, str]:
        return {"sistema": self.sistema, "recurso": self.recurso}


@lru_cache(maxsize=1)
def carregar_politica() -> dict[str, Any]:
    with CAMINHO_POLITICA.open(encoding="utf-8") as arquivo:
        return json.load(arquivo)


def _sem_repetir(itens: list[str]) -> list[str]:
    return list(dict.fromkeys(itens))


def calcular_acessos(time: str, nivel: str, email: str) -> list[Acesso]:
    """Aplica a política ao time e ao nível e devolve os acessos da pessoa.

    `time` e `nivel` precisam existir na política: um valor desconhecido é
    erro de programação, porque o workflow só chega aqui depois de conferir os
    dois no diretório.
    """
    politica = carregar_politica()
    if time not in politica["por_time"]:
        raise ValueError(f"time sem bloco na política: {time}")
    if nivel not in politica["por_nivel"]:
        raise ValueError(f"nível sem bloco na política: {nivel}")

    camadas = (politica.get("todos", {}), politica["por_time"][time], politica["por_nivel"][nivel])
    sensiveis = politica.get("sensiveis", {})

    acessos: list[Acesso] = []
    if any(camada.get("email", False) for camada in camadas):
        acessos.append(Acesso(sistema="email", recurso=email))
    for chave, sistema in CHAVE_PARA_SISTEMA.items():
        recursos = _sem_repetir([r for camada in camadas for r in camada.get(chave, [])])
        for recurso in recursos:
            acessos.append(
                Acesso(sistema=sistema, recurso=recurso, sensivel=recurso in sensiveis.get(chave, []))
            )
    return acessos


def recursos_conhecidos() -> dict[str, list[str]]:
    """Todos os times do GitHub e canais que aparecem em qualquer bloco da política.

    É o universo varrido no desligamento: a pessoa pode ter mudado de time ou
    de nível ao longo do tempo, então não basta olhar o bloco do time atual.
    """
    politica = carregar_politica()
    blocos = [politica.get("todos", {}), *politica["por_time"].values(), *politica["por_nivel"].values()]
    return {
        "times_github": _sem_repetir([r for b in blocos for r in b.get("times_github", [])]),
        "canais": _sem_repetir([r for b in blocos for r in b.get("canais", [])]),
    }
