"""Ciclo de vida dos pedidos: abrir, responder pendência e consultar.

Não conhece HTTP, SQL nem eventos do ADK: usa o repositório de pedidos, a
trilha e o executor do workflow, e aplica o `Desfecho` de cada execução ao
agregado `Pedido`.
"""

import asyncio
import uuid
from typing import Any, Protocol

from esteira.dominio import EntradaTrilha, Pedido, Pendencia, Situacao
from esteira.repositorios import PedidoRepository
from esteira.servicos.trilha import TrilhaService


class PedidoNaoEncontrado(LookupError):
    pass


class PendenciaInexistente(LookupError):
    """Não existe pendência com esse id esperando resposta nesse pedido."""


class RespostaInvalida(ValueError):
    pass


class Executor(Protocol):
    """O que o serviço precisa do workflow (implementado por `workflow.execucao.ExecutorWorkflow`)."""

    async def iniciar(self, pedido_id: str, texto: str) -> Any: ...

    async def retomar(self, pedido_id: str, pendencia_id: str, resposta: dict[str, Any]) -> Any: ...


class PedidoService:
    def __init__(self, pedidos: PedidoRepository, trilha: TrilhaService, executor: Executor) -> None:
        self._pedidos = pedidos
        self._trilha = trilha
        self._executor = executor
        # O avaliador abre um pedido por vez; a trava só impede execuções sobrepostas.
        self._trava = asyncio.Lock()

    def consultar(self, pedido_id: str) -> Pedido:
        pedido = self._pedidos.obter(pedido_id)
        if pedido is None:
            raise PedidoNaoEncontrado(pedido_id)
        return pedido

    def trilha(self, pedido_id: str) -> list[EntradaTrilha]:
        self.consultar(pedido_id)
        return self._trilha.listar(pedido_id)

    async def abrir(self, texto: str) -> Pedido:
        async with self._trava:
            pedido = Pedido(pedido_id=uuid.uuid4().hex)
            self._pedidos.salvar(pedido)
            return self._aplicar(pedido, await self._executor.iniciar(pedido.pedido_id, texto))

    async def responder(self, pedido_id: str, pendencia_id: str, resposta: Any) -> Pedido:
        async with self._trava:
            pedido = self.consultar(pedido_id)
            if pedido.situacao != Situacao.AGUARDANDO_RESPOSTA or not pedido.pendencia or pedido.pendencia.id != pendencia_id:
                raise PendenciaInexistente(pendencia_id)
            conteudo = self._validar_resposta(pedido.pendencia, resposta)

            # Tira a pendência antes de retomar: uma segunda resposta igual recebe 409.
            pedido.situacao, pedido.pendencia = Situacao.EM_ANDAMENTO, None
            self._pedidos.salvar(pedido)
            return self._aplicar(pedido, await self._executor.retomar(pedido_id, pendencia_id, conteudo))

    @staticmethod
    def _validar_resposta(pendencia: Pendencia, resposta: Any) -> dict[str, Any]:
        if not isinstance(resposta, dict):
            raise RespostaInvalida("a resposta deve ser um objeto JSON")
        if pendencia.tipo == "aprovacao":
            if not isinstance(resposta.get("aprovado"), bool):
                raise RespostaInvalida('a resposta de aprovação deve ser {"aprovado": true} ou {"aprovado": false}')
            return {"aprovado": resposta["aprovado"]}
        texto = resposta.get("texto")
        if not isinstance(texto, str) or not texto.strip():
            raise RespostaInvalida('a resposta deve ser {"texto": "..."}')
        return {"texto": texto.strip()}

    def _aplicar(self, pedido: Pedido, desfecho: Any) -> Pedido:
        """Atualiza o pedido com o que a execução produziu e define a situação."""
        if desfecho.pedido is not None:
            pedido.pedido = desfecho.pedido
        pedido.acessos.somar(desfecho.criados, desfecho.revogados)

        if desfecho.erro:
            pedido.situacao, pedido.pendencia = Situacao.FALHOU, None
            self._trilha.registrar(pedido.pedido_id, "pedido_falhou", {"erro": desfecho.erro})
        elif desfecho.pendencia is not None:
            pedido.situacao, pedido.pendencia = Situacao.AGUARDANDO_RESPOSTA, desfecho.pendencia
        elif desfecho.concluido:
            pedido.situacao, pedido.pendencia = Situacao.CONCLUIDO, None
            self._trilha.registrar(pedido.pedido_id, "pedido_concluido", pedido.acessos.model_dump())
        else:
            pedido.situacao, pedido.pendencia = Situacao.FALHOU, None
            self._trilha.registrar(pedido.pedido_id, "pedido_falhou", {"erro": "o workflow terminou sem resultado"})
        self._pedidos.salvar(pedido)
        return pedido
