"""Criação e revogação de acessos nos sistemas da Nimbus.

Dentro de um sistema, os acessos vão um a um; sistemas diferentes vão em
paralelo. A idempotência e a retentativa ficam nos clientes
(`esteira/integracoes/sistemas.py`); cada chamada HTTP vai para a trilha.
"""

import asyncio
from collections.abc import Callable

from esteira.dominio import Acesso, PedidoConferido, Recurso, calcular_acessos, recursos_conhecidos
from esteira.integracoes.sistemas import Resultado, Sistemas
from esteira.servicos.trilha import TrilhaService


class ProvisionamentoService:
    def __init__(self, trilha: TrilhaService, sistemas: Callable[..., Sistemas] = Sistemas) -> None:
        self._trilha = trilha
        self._sistemas = sistemas

    def _abrir(self, pedido_id: str) -> Sistemas:
        return self._sistemas(pedido_id, self._trilha.registrador_de_chamadas(pedido_id))

    @staticmethod
    def planejar(pedido: PedidoConferido) -> list[Acesso]:
        """Garantia 1: os acessos saem da política, em código, a partir do time e do nível."""
        return calcular_acessos(pedido.time, pedido.nivel, pedido.email)

    async def criar(self, pedido_id: str, email: str, acessos: list[Acesso]) -> dict[str, Resultado]:
        """Cria os acessos: em sequência dentro de cada sistema, em paralelo entre sistemas."""
        por_sistema: dict[str, list[Acesso]] = {}
        for acesso in acessos:
            por_sistema.setdefault(acesso.sistema, []).append(acesso)

        async with self._abrir(pedido_id) as sistemas:

            async def criar_em_sequencia(lista: list[Acesso]) -> dict[str, Resultado]:
                return {f"{a.sistema}:{a.recurso}": await self._garantir(sistemas, a, email) for a in lista}

            resultados = await asyncio.gather(*(criar_em_sequencia(lista) for lista in por_sistema.values()))
        return {chave: valor for parcial in resultados for chave, valor in parcial.items()}

    @staticmethod
    async def _garantir(sistemas: Sistemas, acesso: Acesso, email: str) -> Resultado:
        if acesso.sistema == "email":
            return await sistemas.email.garantir(email)
        if acesso.sistema == "github":
            return await sistemas.github.garantir(acesso.recurso, email)
        if acesso.sistema == "chat":
            return await sistemas.chat.garantir(acesso.recurso, email)
        if acesso.sistema == "nuvem":
            return await sistemas.nuvem.garantir(email, acesso.recurso)
        raise ValueError(f"sistema desconhecido: {acesso.sistema}")

    async def revogar(self, pedido_id: str, email: str, sistema: str) -> list[Recurso]:
        """Garantia 5: tira da pessoa tudo o que ela tem no sistema, sem tocar em mais ninguém.

        GitHub e chat são varridos em todos os times e canais que aparecem na
        política; na nuvem saem todas as atribuições do e-mail.
        """
        conhecidos = recursos_conhecidos()
        async with self._abrir(pedido_id) as sistemas:
            if sistema == "email":
                removidos = [email] if await sistemas.email.remover(email) == "removido" else []
            elif sistema == "github":
                removidos = [t for t in conhecidos["times_github"] if await sistemas.github.remover(t, email) == "removido"]
            elif sistema == "chat":
                removidos = [c for c in conhecidos["canais"] if await sistemas.chat.remover(c, email) == "removido"]
            elif sistema == "nuvem":
                removidos = await sistemas.nuvem.remover_todos(email)
            else:
                raise ValueError(f"sistema desconhecido: {sistema}")
        return [Recurso(sistema=sistema, recurso=r) for r in removidos]
