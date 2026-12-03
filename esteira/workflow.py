"""O workflow da esteira de acessos (Google ADK 2, `google.adk.workflow`).

Grafo:

    START
      └─> receber_pedido
            └─> interpretar_pedido (LlmAgent + MCP)
                  └─> conferir_pedido (código + MCP) ──┬─ "perguntar"    ─> perguntar_ao_rh ─> interpretar_pedido (laço)
                                                       ├─ "reinterpretar" ─> interpretar_pedido (resposta vazia do modelo)
                                                       ├─ "admissao"     ─> planejar_acessos
                                                       └─ "desligamento" ─> revogar_email | revogar_github | revogar_chat | revogar_nuvem
                                                                              └─> juntar_desligamento ─> concluir

    planejar_acessos ─> provisionar_email | provisionar_github | provisionar_chat | provisionar_nuvem | pedir_aprovacao
                        (ramos paralelos)                                                           └─> provisionar_sensiveis
                        └──────────────────────────────> juntar_admissao <─────────────────────────────┘
                                                              └─> concluir

O modelo só aparece no nó `interpretar_pedido`. Daí em diante tudo é código:
a conferência no diretório, a política, a aprovação e o provisionamento.
"""

import asyncio
import re
import unicodedata
from typing import Any

from google.adk.agents import LlmAgent
from google.adk.agents.context import Context
from google.adk.events.event import Event
from google.adk.events.request_input import RequestInput
from google.adk.workflow import BaseNode, FunctionNode, JoinNode, Workflow

from esteira.agente import PedidoExtraido, criar_agente_interpretador
from esteira.auditoria import registrador_de_chamadas
from esteira.diretorio import Diretorio, abrir_diretorio
from esteira.politica import Acesso, calcular_acessos, recursos_conhecidos
from esteira.sistemas import ClienteSistemas

NOME_WORKFLOW = "esteira_de_acessos"
MAX_RESPOSTAS_VAZIAS = 3

# Chaves do estado da sessão (persistido pelo ADK junto com os eventos).
TEXTO = "texto_original"
CONVERSA = "conversa_com_rh"
RESPOSTAS_VAZIAS = "respostas_vazias_do_agente"
PLANO = "plano_de_acessos"


# Funções puras


def _sem_acentos(texto: str) -> str:
    decomposto = unicodedata.normalize("NFKD", texto)
    return "".join(c for c in decomposto if not unicodedata.combining(c))


def _normalizar(texto: str) -> str:
    return _sem_acentos(texto).strip().casefold()


def gerar_email(nome_completo: str) -> str:
    """Regra 3: primeiro nome e último sobrenome, minúsculos, sem acentos, com ponto."""
    partes = [re.sub(r"[^a-z]", "", _normalizar(p)) for p in nome_completo.split()]
    partes = [p for p in partes if p]
    if len(partes) < 2:
        raise ValueError(f"nome sem sobrenome: {nome_completo!r}")
    return f"{partes[0]}.{partes[-1]}@nimbus.dev"


def montar_entrada_do_agente(texto: str, conversa: list[dict[str, Any]]) -> str:
    linhas = [f"Pedido do RH:\n{texto}"]
    if conversa:
        linhas.append("\nPerguntas feitas ao RH e respostas recebidas, em ordem:")
        for troca in conversa:
            linhas.append(f"- Pergunta: {troca['pergunta']}\n  Resposta: {troca['resposta']}")
    return "\n".join(linhas)


def _acessos(dados: list[dict[str, Any]]) -> list[Acesso]:
    return [Acesso.model_validate(a) for a in dados]


def _ident(acessos: list[Acesso]) -> list[dict[str, str]]:
    return [a.identificacao() for a in acessos]


# Nós: entrada, agente e conferência


def receber_pedido(ctx: Context, node_input: str) -> str:
    """Guarda o texto original e monta a entrada do agente."""
    ctx.state[TEXTO] = node_input
    ctx.state[CONVERSA] = []
    ctx.state[RESPOSTAS_VAZIAS] = 0
    return montar_entrada_do_agente(node_input, [])


async def _conferir_admissao(
    diretorio: Diretorio, extraido: PedidoExtraido, faltas: list[str]
) -> dict[str, Any] | None:
    pessoa = extraido.pessoa or "a pessoa"
    resultado: dict[str, Any] = {}

    if not extraido.time:
        faltas.append(f"Qual é o time de {pessoa}?")
    else:
        time = await diretorio.consultar_time(extraido.time)
        if time.get("encontrado"):
            resultado["time"] = time["id"]
            resultado["gestor"] = time["gestor"]
        else:
            nomes = ", ".join(t["nome"] for t in await diretorio.listar_times())
            faltas.append(
                f"O time '{extraido.time}' não existe no diretório. Qual é o time de {pessoa}? Times existentes: {nomes}."
            )

    cargos_e_niveis = await diretorio.listar_cargos()
    if not extraido.cargo:
        faltas.append(f"Qual é o cargo de {pessoa}?")
    else:
        procurado = _normalizar(extraido.cargo)
        cargo = next(
            (c for c in cargos_e_niveis["cargos"] if procurado in (_normalizar(c["id"]), _normalizar(c["nome"]))),
            None,
        )
        if cargo:
            resultado["cargo"] = cargo["id"]
        else:
            nomes = ", ".join(c["nome"] for c in cargos_e_niveis["cargos"])
            faltas.append(f"O cargo '{extraido.cargo}' não existe no diretório. Qual é o cargo de {pessoa}? Cargos existentes: {nomes}.")

    if not extraido.nivel:
        faltas.append(f"Qual é o nível de {pessoa} (júnior, pleno ou sênior)?")
    else:
        nivel = next((n for n in cargos_e_niveis["niveis"] if _normalizar(n) == _normalizar(extraido.nivel)), None)
        if nivel:
            resultado["nivel"] = nivel
        else:
            faltas.append(
                f"O nível '{extraido.nivel}' não existe no diretório. Qual é o nível de {pessoa}? "
                f"Níveis existentes: {', '.join(cargos_e_niveis['niveis'])}."
            )
    return resultado


async def conferir_pedido(ctx: Context, node_input: Any) -> Event:
    """Confere o pedido extraído no diretório, pelo MCP, e decide a rota.

    Nada é criado antes daqui: se faltar dado ou se algum dado não existir no
    diretório, a rota é `perguntar` e o workflow para esperando o RH.
    """
    if not node_input:
        ctx.state[RESPOSTAS_VAZIAS] = ctx.state.get(RESPOSTAS_VAZIAS, 0) + 1
        if ctx.state[RESPOSTAS_VAZIAS] >= MAX_RESPOSTAS_VAZIAS:
            raise RuntimeError("o agente devolveu resposta vazia repetidas vezes")
        entrada = montar_entrada_do_agente(ctx.state[TEXTO], ctx.state.get(CONVERSA, []))
        return Event(output=entrada, route="reinterpretar")

    extraido = PedidoExtraido.model_validate(node_input)
    faltas: list[str] = []
    pedido: dict[str, Any] = {"tipo": extraido.tipo, "pessoa": extraido.pessoa}

    if extraido.tipo is None:
        faltas.append("O pedido é de admissão ou de desligamento?")
    if not extraido.pessoa:
        faltas.append("Qual é o nome completo da pessoa?")

    async with abrir_diretorio() as diretorio:
        if extraido.tipo == "admissao":
            pedido.update(time=None, cargo=None, nivel=None)
            pedido.update(await _conferir_admissao(diretorio, extraido, faltas))
            if extraido.pessoa:
                try:
                    pedido["email"] = gerar_email(extraido.pessoa)
                except ValueError:
                    faltas.append(f"Qual é o nome completo (nome e sobrenome) de {extraido.pessoa}?")
        elif extraido.tipo == "desligamento" and extraido.pessoa:
            colaborador = await diretorio.consultar_colaborador(extraido.pessoa)
            if colaborador.get("encontrado") and colaborador.get("situacao") == "ativo":
                pedido.update(pessoa=colaborador["nome"], email=colaborador["email"])
            else:
                faltas.append(
                    f"Não encontrei '{extraido.pessoa}' entre os colaboradores ativos no diretório. "
                    "Qual é o nome completo ou o e-mail da pessoa a desligar?"
                )

    if faltas:
        return Event(output={"pedido": pedido, "pergunta": " ".join(faltas)}, route="perguntar")
    return Event(output=pedido, route=extraido.tipo)


async def perguntar_ao_rh(ctx: Context, node_input: dict[str, Any]):
    """Para o ramo até o RH responder; depois devolve a nova entrada do agente."""
    pendencia_id = f"dado_faltante-{ctx.run_id}"
    if pendencia_id in ctx.resume_inputs:
        resposta = ctx.resume_inputs[pendencia_id]
        texto = resposta.get("texto", "") if isinstance(resposta, dict) else str(resposta)
        conversa = list(ctx.state.get(CONVERSA, []))
        conversa.append({"pergunta": node_input["pergunta"], "resposta": texto})
        ctx.state[CONVERSA] = conversa
        yield montar_entrada_do_agente(ctx.state[TEXTO], conversa)
        return
    yield RequestInput(
        interrupt_id=pendencia_id,
        message=node_input["pergunta"],
        payload={"tipo": "dado_faltante", "pedido_parcial": node_input["pedido"]},
    )


# Nós: admissão


def planejar_acessos(ctx: Context, node_input: dict[str, Any]) -> dict[str, Any]:
    """Garantia 1: os acessos saem da política, em código, a partir do time e do nível."""
    acessos = calcular_acessos(node_input["time"], node_input["nivel"], node_input["email"])
    plano = {"pedido": node_input, "acessos": [a.model_dump() for a in acessos]}
    ctx.state[PLANO] = plano
    return plano


async def _garantir(cliente: ClienteSistemas, acesso: Acesso, email: str) -> str:
    if acesso.sistema == "email":
        return await cliente.garantir_conta_email(email)
    if acesso.sistema == "github":
        return await cliente.garantir_membro_github(acesso.recurso, email)
    if acesso.sistema == "chat":
        return await cliente.garantir_membro_chat(acesso.recurso, email)
    if acesso.sistema == "nuvem":
        return await cliente.garantir_papel_nuvem(email, acesso.recurso)
    raise ValueError(f"sistema desconhecido: {acesso.sistema}")


async def _provisionar(ctx: Context, plano: dict[str, Any], sistema: str) -> dict[str, Any]:
    """Cria, um a um, os acessos não sensíveis de um sistema."""
    email = plano["pedido"]["email"]
    alvo = [a for a in _acessos(plano["acessos"]) if a.sistema == sistema and not a.sensivel]
    resultados = []
    async with ClienteSistemas(ctx.session.id, registrador_de_chamadas(ctx.session.id)) as cliente:
        for acesso in alvo:
            resultados.append({**acesso.identificacao(), "resultado": await _garantir(cliente, acesso, email)})
    return {"sistema": sistema, "criados": _ident(alvo), "resultados": resultados}


async def provisionar_email(ctx: Context, node_input: dict[str, Any]) -> dict[str, Any]:
    return await _provisionar(ctx, node_input, "email")


async def provisionar_github(ctx: Context, node_input: dict[str, Any]) -> dict[str, Any]:
    return await _provisionar(ctx, node_input, "github")


async def provisionar_chat(ctx: Context, node_input: dict[str, Any]) -> dict[str, Any]:
    return await _provisionar(ctx, node_input, "chat")


async def provisionar_nuvem(ctx: Context, node_input: dict[str, Any]) -> dict[str, Any]:
    return await _provisionar(ctx, node_input, "nuvem")


async def pedir_aprovacao(ctx: Context, node_input: dict[str, Any]):
    """Garantia 2: os acessos sensíveis esperam a decisão do gestor do time.

    Pausa só este ramo: os ramos irmãos de provisionamento seguem até o fim.
    """
    sensiveis = [a for a in _acessos(node_input["acessos"]) if a.sensivel]
    gestor = node_input["pedido"]["gestor"]
    if not sensiveis:
        yield {"decisao": "nao_necessaria", "sensiveis": []}
        return

    pendencia_id = f"aprovacao-{ctx.run_id}"
    if pendencia_id in ctx.resume_inputs:
        resposta = ctx.resume_inputs[pendencia_id]
        aprovado = resposta.get("aprovado") is True if isinstance(resposta, dict) else False
        yield {
            "decisao": "aprovado" if aprovado else "recusado",
            "gestor": gestor,
            "sensiveis": _ident(sensiveis),
        }
        return

    pessoa = node_input["pedido"]["pessoa"]
    lista = ", ".join(f"{a.sistema}: {a.recurso}" for a in sensiveis)
    yield RequestInput(
        interrupt_id=pendencia_id,
        message=f"{gestor['nome']}, gestor(a) do time, precisa aprovar os acessos sensíveis de {pessoa}: {lista}.",
        payload={"tipo": "aprovacao", "gestor": gestor, "acessos_sensiveis": _ident(sensiveis)},
    )


async def provisionar_sensiveis(ctx: Context, node_input: dict[str, Any]) -> dict[str, Any]:
    """Cria os sensíveis só se o gestor aprovou; os sistemas envolvidos vão em paralelo."""
    if node_input["decisao"] != "aprovado":
        return {"sistema": "sensiveis", "criados": [], "decisao": node_input["decisao"]}
    plano = ctx.state[PLANO]
    email = plano["pedido"]["email"]
    sensiveis = [a for a in _acessos(plano["acessos"]) if a.sensivel]
    async with ClienteSistemas(ctx.session.id, registrador_de_chamadas(ctx.session.id)) as cliente:
        resultados = await asyncio.gather(*(_garantir(cliente, a, email) for a in sensiveis))
    return {
        "sistema": "sensiveis",
        "criados": _ident(sensiveis),
        "decisao": "aprovado",
        "resultados": [{**a.identificacao(), "resultado": r} for a, r in zip(sensiveis, resultados)],
    }


# Nós: desligamento


async def revogar_email(ctx: Context, node_input: dict[str, Any]) -> dict[str, Any]:
    email = node_input["email"]
    async with ClienteSistemas(ctx.session.id, registrador_de_chamadas(ctx.session.id)) as cliente:
        resultado = await cliente.remover_conta_email(email)
    revogados = [{"sistema": "email", "recurso": email}] if resultado == "removido" else []
    return {"sistema": "email", "revogados": revogados}


async def revogar_github(ctx: Context, node_input: dict[str, Any]) -> dict[str, Any]:
    """Varre todos os times do GitHub que aparecem na política."""
    email = node_input["email"]
    revogados = []
    async with ClienteSistemas(ctx.session.id, registrador_de_chamadas(ctx.session.id)) as cliente:
        for time in recursos_conhecidos()["times_github"]:
            if await cliente.remover_membro_github(time, email) == "removido":
                revogados.append({"sistema": "github", "recurso": time})
    return {"sistema": "github", "revogados": revogados}


async def revogar_chat(ctx: Context, node_input: dict[str, Any]) -> dict[str, Any]:
    """Varre todos os canais que aparecem na política."""
    email = node_input["email"]
    revogados = []
    async with ClienteSistemas(ctx.session.id, registrador_de_chamadas(ctx.session.id)) as cliente:
        for canal in recursos_conhecidos()["canais"]:
            if await cliente.remover_membro_chat(canal, email) == "removido":
                revogados.append({"sistema": "chat", "recurso": canal})
    return {"sistema": "chat", "revogados": revogados}


async def revogar_nuvem(ctx: Context, node_input: dict[str, Any]) -> dict[str, Any]:
    """Remove todas as atribuições da pessoa, inclusive papéis fora da política."""
    email = node_input["email"]
    async with ClienteSistemas(ctx.session.id, registrador_de_chamadas(ctx.session.id)) as cliente:
        papeis = await cliente.remover_papeis_nuvem(email)
    return {"sistema": "nuvem", "revogados": [{"sistema": "nuvem", "recurso": p} for p in papeis]}


# Junção e conclusão


def concluir(node_input: dict[str, Any]) -> dict[str, Any]:
    """Junta o resultado dos ramos paralelos (o JoinNode entrega um dict por ramo)."""
    criados: list[dict[str, str]] = []
    revogados: list[dict[str, str]] = []
    for saida in node_input.values():
        criados.extend(saida.get("criados", []))
        revogados.extend(saida.get("revogados", []))
    return {"situacao": "concluido", "acessos": {"criados": criados, "revogados": revogados}}


def criar_workflow(agente: LlmAgent | BaseNode | None = None) -> Workflow:
    """Monta o grafo. `agente` permite trocar o interpretador (ex.: em testes);
    ele precisa se chamar `interpretar_pedido` e devolver um `PedidoExtraido`."""
    interpretar = agente or criar_agente_interpretador()

    n_receber = FunctionNode(func=receber_pedido)
    n_conferir = FunctionNode(func=conferir_pedido)
    n_perguntar = FunctionNode(func=perguntar_ao_rh, rerun_on_resume=True)

    n_planejar = FunctionNode(func=planejar_acessos)
    n_email = FunctionNode(func=provisionar_email)
    n_github = FunctionNode(func=provisionar_github)
    n_chat = FunctionNode(func=provisionar_chat)
    n_nuvem = FunctionNode(func=provisionar_nuvem)
    n_aprovacao = FunctionNode(func=pedir_aprovacao, rerun_on_resume=True)
    n_sensiveis = FunctionNode(func=provisionar_sensiveis)
    juntar_admissao = JoinNode(name="juntar_admissao")

    n_rev_email = FunctionNode(func=revogar_email)
    n_rev_github = FunctionNode(func=revogar_github)
    n_rev_chat = FunctionNode(func=revogar_chat)
    n_rev_nuvem = FunctionNode(func=revogar_nuvem)
    juntar_desligamento = JoinNode(name="juntar_desligamento")

    n_concluir = FunctionNode(func=concluir)

    return Workflow(
        name=NOME_WORKFLOW,
        edges=[
            ("START", n_receber, interpretar, n_conferir),
            (
                n_conferir,
                {
                    "perguntar": n_perguntar,
                    "reinterpretar": interpretar,
                    "admissao": n_planejar,
                    "desligamento": (n_rev_email, n_rev_github, n_rev_chat, n_rev_nuvem),
                },
            ),
            (n_perguntar, interpretar),
            (n_planejar, (n_email, n_github, n_chat, n_nuvem, n_aprovacao)),
            (n_aprovacao, n_sensiveis),
            ((n_email, n_github, n_chat, n_nuvem, n_sensiveis), juntar_admissao, n_concluir),
            ((n_rev_email, n_rev_github, n_rev_chat, n_rev_nuvem), juntar_desligamento, n_concluir),
        ],
    )
