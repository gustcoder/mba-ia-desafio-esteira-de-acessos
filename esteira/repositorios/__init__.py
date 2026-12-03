"""Acesso ao SQLite: um repositório por agregado."""

from esteira.repositorios.conexao import abrir_conexao
from esteira.repositorios.pedidos import PedidoRepository
from esteira.repositorios.trilha import TrilhaRepository

__all__ = ["PedidoRepository", "TrilhaRepository", "abrir_conexao"]
