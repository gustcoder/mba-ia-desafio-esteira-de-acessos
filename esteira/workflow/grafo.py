"""O grafo do workflow da esteira (Google ADK 2, `google.adk.workflow`).

    START ─> receber_pedido ─> interpretar_pedido (LlmAgent + MCP) ─> conferir_pedido (código + MCP)
      conferir_pedido ─┬─ "perguntar"     ─> perguntar_ao_rh ─> interpretar_pedido (laço)
                       ├─ "reinterpretar" ─> interpretar_pedido (resposta vazia do modelo)
                       ├─ "admissao"      ─> planejar_acessos
                       └─ "desligamento"  ─> revogar_{email,github,chat,nuvem} (paralelo) ─> juntar_desligamento ─> concluir

    planejar_acessos ─> provisionar_{email,github,chat,nuvem} (paralelo) ─────────────┐
                    └─> pedir_aprovacao (pausa só este ramo) ─> provisionar_sensiveis ─┴─> juntar_admissao ─> concluir
"""

from functools import partial

from google.adk.events.event import Event
from google.adk.workflow import BaseNode, FunctionNode, JoinNode, Workflow

from esteira.dominio import SISTEMAS
from esteira.workflow.nos import NosDoWorkflow

NOME_WORKFLOW = "esteira_de_acessos"
NOME_AGENTE = "interpretar_pedido"


def nome_do_no(event: Event) -> str:
    """Nome do nó que emitiu o evento: último segmento do caminho, sem o `@run_id`."""
    return (event.node_info.path or "").rsplit("/", 1)[-1].split("@", 1)[0]


def criar_workflow(nos: NosDoWorkflow, interpretar: BaseNode) -> Workflow:
    """Monta o grafo. `interpretar` é o agente (ou um substituto em testes) e precisa se chamar `interpretar_pedido`."""
    if interpretar.name != NOME_AGENTE:
        raise ValueError(f"o interpretador precisa se chamar {NOME_AGENTE}")

    receber = FunctionNode(func=nos.receber_pedido)
    conferir = FunctionNode(func=nos.conferir_pedido)
    perguntar = FunctionNode(func=nos.perguntar_ao_rh, rerun_on_resume=True)

    planejar = FunctionNode(func=nos.planejar_acessos)
    provisionar = tuple(FunctionNode(func=partial(nos.provisionar, sistema=s), name=f"provisionar_{s}") for s in SISTEMAS)
    aprovacao = FunctionNode(func=nos.pedir_aprovacao, rerun_on_resume=True)
    sensiveis = FunctionNode(func=nos.provisionar_sensiveis)

    revogar = tuple(FunctionNode(func=partial(nos.revogar, sistema=s), name=f"revogar_{s}") for s in SISTEMAS)
    concluir = FunctionNode(func=nos.concluir)

    return Workflow(
        name=NOME_WORKFLOW,
        edges=[
            ("START", receber, interpretar, conferir),
            (conferir, {"perguntar": perguntar, "reinterpretar": interpretar, "admissao": planejar, "desligamento": revogar}),
            (perguntar, interpretar),
            (planejar, (*provisionar, aprovacao)),
            (aprovacao, sensiveis),
            ((*provisionar, sensiveis), JoinNode(name="juntar_admissao"), concluir),
            (revogar, JoinNode(name="juntar_desligamento"), concluir),
        ],
    )
