"""O agente que lê o pedido do RH e devolve um pedido estruturado.

O agente só *interpreta*: transforma o texto livre em tipo, pessoa, time,
cargo e nível, usando as ferramentas MCP do diretório para chegar aos ids
oficiais ("engenheira de software plena" → `engenheiro-de-software`/`pleno`).
Ele não escolhe acesso nenhum, e o que ele devolve ainda é conferido por
código, também pelo MCP, em `esteira/servicos/conferencia.py`.
"""

from typing import Literal

from google.adk.agents import LlmAgent
from google.adk.tools.mcp_tool.mcp_session_manager import StreamableHTTPConnectionParams
from google.adk.tools.mcp_tool.mcp_toolset import McpToolset
from google.genai import types
from pydantic import Field

from esteira import config
from esteira.dominio import DadosPedido


class PedidoExtraido(DadosPedido):
    """Saída estruturada do agente: os campos de `DadosPedido`, descritos para o modelo.

    Campo ausente no texto fica nulo.
    """

    tipo: Literal["admissao", "desligamento"] | None = Field(
        default=None, description="admissao ou desligamento; nulo se o texto não deixar claro"
    )
    pessoa: str | None = Field(default=None, description="nome completo da pessoa, como escrito pelo RH")
    time: str | None = Field(
        default=None,
        description="id do time no diretório; se o time citado não existir, o nome como escrito; nulo se não citado",
    )
    cargo: str | None = Field(
        default=None,
        description="id do cargo no diretório; se o cargo citado não existir, o nome como escrito; nulo se não citado",
    )
    nivel: str | None = Field(
        default=None,
        description="id do nível no diretório (junior, pleno ou senior); se não existir, como escrito; nulo se não citado",
    )


INSTRUCAO = """\
Você interpreta pedidos do RH da Nimbus, escritos em português, e devolve um
pedido estruturado. Você NÃO decide acessos: só extrai os dados do texto.

Campos:
- tipo: "admissao" (contratação, entrada, admissão) ou "desligamento"
  (saída, demissão, desligamento, último dia).
- pessoa: nome completo da pessoa, exatamente como o RH escreveu.
- time, cargo e nivel: só na admissão. No desligamento, deixe os três nulos.

Use as ferramentas do diretório para converter o que o RH escreveu nos ids
oficiais:
- consultar_time ou listar_times para o time (ex.: "time de Risco" → "risco");
- listar_cargos para o cargo e o nível. Cargos e níveis podem vir no
  feminino ou com acento: "engenheira de software plena" é o cargo
  "engenheiro-de-software" com nível "pleno"; "analista de produto júnior" é
  "analista-de-produto" com nível "junior"; "sênior" é "senior".

Regras que não podem ser quebradas:
- Nunca invente nem deduza um valor que o texto não traz. Se o time, o
  cargo, o nível, o tipo ou a pessoa não aparecem no texto nem nas
  respostas do RH, devolva o campo como nulo. A data de início não importa.
- Se o RH citou um time, cargo ou nível que NÃO existe no diretório, devolva
  o valor exatamente como o RH escreveu (não troque por um parecido).
- As respostas do RH a perguntas anteriores complementam ou corrigem o
  pedido original: use a resposta mais recente para cada campo.
"""


def criar_agente_interpretador() -> LlmAgent:
    diretorio = McpToolset(
        connection_params=StreamableHTTPConnectionParams(url=config.DIRETORIO_URL),
        tool_filter=["listar_times", "consultar_time", "listar_cargos", "consultar_colaborador"],
    )
    return LlmAgent(
        name="interpretar_pedido",
        model=config.MODELO,
        description="Lê o pedido do RH em texto livre e devolve o pedido estruturado.",
        instruction=INSTRUCAO,
        tools=[diretorio],
        output_schema=PedidoExtraido,
        generate_content_config=types.GenerateContentConfig(temperature=0),
    )
