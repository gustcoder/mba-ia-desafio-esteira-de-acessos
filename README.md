# 🚀 Desafio MBA Engenharia de Software com IA - Full Cycle

![Status](https://img.shields.io/badge/Status-Concluido-green?style=for-the-badge&logo=github)
![IA](https://img.shields.io/badge/Focus-AI%20Engineering-blueviolet?style=for-the-badge&logo=openai)
![FullCycle](https://img.shields.io/badge/School-FullCycle-yellow?style=for-the-badge)

# Esteira de acessos da Nimbus

Um pedido do RH em texto livre vira **exatamente** os acessos previstos na
política, criados **uma única vez**, com **aprovação do gestor** para o que é
sensível. Feito com **Google ADK 2.2.0** (workflow em grafo), **Gemini** e
**MCP**.

> O modelo lê o pedido, a política decide o acesso e o código garante que ele
> aconteça uma vez só.

## Sumário

- [Arquitetura](#arquitetura)
- [Garantias](#garantias)
- [Como rodar](#como-rodar)

---

## Arquitetura

```text
esteira/
├── api/
│   ├── app.py            FastAPI no contrato do desafio + montar_servico (raiz de composição)
│   └── esquemas.py       Corpos de requisição
├── servicos/             Regras, sem HTTP, SQL nem eventos do ADK
│   ├── pedidos.py        Ciclo de vida do pedido: abrir, responder, consultar
│   ├── conferencia.py    Confere o pedido extraído no diretório (MCP)
│   ├── provisionamento.py Cria e revoga acessos nos sistemas
│   └── trilha.py         Ponto único de registro da trilha
├── repositorios/         SQLite (var/esteira.db)
│   ├── conexao.py        Conexão e esquema
│   ├── pedidos.py        PedidoRepository
│   └── trilha.py         TrilhaRepository
├── integracoes/          Mundo externo
│   ├── diretorio.py      Cliente MCP do diretório
│   └── sistemas.py       Clientes dos 4 sistemas: reconciliação + retentativa
├── workflow/             Google ADK
│   ├── grafo.py          O grafo (criar_workflow)
│   ├── nos.py            Nós de código finos, que delegam aos serviços
│   ├── agente.py         LlmAgent que interpreta o texto do RH (output_schema + MCP)
│   ├── auditoria.py      Plugin do ADK que monta a trilha
│   └── execucao.py       Adaptador do Runner: eventos do ADK → Desfecho
├── dominio.py            Modelos Pydantic, política (dados/politica.json) e regra do e-mail
└── config.py             Variáveis de ambiente (.env)
```

As dependências são montadas explicitamente em `montar_servico`
([esteira/api/app.py](esteira/api/app.py)): os repositórios recebem a conexão,
os serviços recebem os repositórios e as integrações, e os nós do workflow
recebem os serviços. Não há estado global.

O pacote `nimbus/` não é importado em lugar nenhum: os sistemas são
chamados por HTTP e o diretório só por MCP.

### O grafo do workflow

```mermaid
flowchart TD
    START([START]) --> receber_pedido
    receber_pedido --> interpretar_pedido[["interpretar_pedido<br/>(LlmAgent + MCP)"]]
    interpretar_pedido --> conferir_pedido{"conferir_pedido<br/>(código + MCP)"}
    conferir_pedido -- perguntar --> perguntar_ao_rh[/"perguntar_ao_rh<br/>(RequestInput)"/]
    perguntar_ao_rh --> interpretar_pedido
    conferir_pedido -- reinterpretar --> interpretar_pedido
    conferir_pedido -- admissao --> planejar_acessos["planejar_acessos<br/>(política em código)"]
    conferir_pedido -- desligamento --> revogar_email & revogar_github & revogar_chat & revogar_nuvem

    planejar_acessos --> provisionar_email & provisionar_github & provisionar_chat & provisionar_nuvem & pedir_aprovacao
    pedir_aprovacao[/"pedir_aprovacao<br/>(RequestInput ao gestor)"/] --> provisionar_sensiveis
    provisionar_email & provisionar_github & provisionar_chat & provisionar_nuvem & provisionar_sensiveis --> juntar_admissao(("juntar_admissao<br/>JoinNode"))
    revogar_email & revogar_github & revogar_chat & revogar_nuvem --> juntar_desligamento(("juntar_desligamento<br/>JoinNode"))
    juntar_admissao --> concluir
    juntar_desligamento --> concluir
```

O grafo é montado em `criar_workflow` ([esteira/workflow/grafo.py](esteira/workflow/grafo.py)), e os nós de código ficam em `NosDoWorkflow` ([esteira/workflow/nos.py](esteira/workflow/nos.py)). Os nós de provisionamento e revogação são gerados por sistema, a partir dos métodos `provisionar` e `revogar` com `functools.partial`.

| Nó | Tipo | O que faz e por quê |
|---|---|---|
| `receber_pedido` | `FunctionNode` | Guarda o texto original no estado da sessão e monta a entrada do agente. Assim o texto original não se perde nas voltas do laço de perguntas. |
| `interpretar_pedido` | `LlmAgent` (Gemini) | **Único ponto com modelo.** Transforma o texto em `PedidoExtraido` (tipo, pessoa, time, cargo, nível) com `output_schema`, usando as ferramentas MCP do diretório (`consultar_time`, `listar_cargos`...) para chegar aos ids oficiais ("engenheira de software plena" → `engenheiro-de-software`/`pleno`). Ele só *extrai*: um campo ausente fica nulo e um valor que não existe volta como escrito. |
| `conferir_pedido` | `FunctionNode` + cliente MCP | Confere **por código, pelo MCP**, tudo o que o agente devolveu: time (`consultar_time`), cargo e nível (`listar_cargos`) e, no desligamento, a pessoa (`consultar_colaborador`). Gera o e-mail pela regra 3 e escolhe a rota: `perguntar`, `admissao`, `desligamento` ou `reinterpretar` (quando o modelo devolve vazio). Não confio na conferência feita pelo modelo: ela é refeita aqui. |
| `perguntar_ao_rh` | `FunctionNode` com `RequestInput` | Pausa o pedido com uma pendência `dado_faltante`. Quando o RH responde, a resposta entra no histórico e o fluxo volta ao agente, então dá para perguntar quantas vezes for preciso (por exemplo, "Jurídico" → nova pergunta). |
| `planejar_acessos` | `FunctionNode` | Aplica `dados/politica.json` ao time e ao nível (`calcular_acessos`). A lista de acessos nasce aqui, em código. |
| `provisionar_{email,github,chat,nuvem}` | 4 `FunctionNode` em paralelo | Cada um cria os acessos **não sensíveis** do seu sistema. São ramos irmãos do grafo, então rodam ao mesmo tempo. |
| `pedir_aprovacao` | `FunctionNode` com `RequestInput` | Ramo irmão dos quatro acima. Se há acessos sensíveis, pausa **só este ramo** com uma pendência `aprovacao` que traz o gestor do time e os acessos em questão. Sem sensíveis, segue direto. |
| `provisionar_sensiveis` | `FunctionNode` | Só cria os sensíveis se a decisão foi `aprovado`. GitHub e nuvem vão em paralelo (`asyncio.gather`). |
| `revogar_{email,github,chat,nuvem}` | 4 `FunctionNode` em paralelo | Desligamento: cada um varre o seu sistema e remove tudo o que é da pessoa. |
| `juntar_admissao` / `juntar_desligamento` | `JoinNode` | Esperam **todos** os ramos terminarem. |
| `concluir` | `FunctionNode` | Consolida os acessos criados e revogados. É o único nó terminal. |

**Fora do grafo:**

- `ExecutorWorkflow` ([esteira/workflow/execucao.py](esteira/workflow/execucao.py)) usa o `Runner` com `App` e `SqliteSessionService`, de modo que cada pedido é uma sessão do ADK. Ele traduz os eventos num `Desfecho` (pedido conferido, acessos, pendência, erro), que o `PedidoService` aplica ao agregado `Pedido`.
- Uma chamada à API devolve quando o Runner termina, seja porque o pedido concluiu, seja porque ele parou em um `RequestInput`.
- A resposta a uma pendência volta ao Runner como `FunctionResponse` com o id da pendência. O ADK reconstrói o grafo a partir dos eventos gravados e retoma só o nó que esperava, sem reexecutar os que já tinham concluído.

### Escolhas e limitações do framework (e como contornei)

- **Modelos:** um para validar e outro para desenvolver, escolhidos por `ESTEIRA_PERFIL` ([esteira/config.py](esteira/config.py)).
  - A cota gratuita do Gemini é diária e **por modelo**: desenvolver com o mesmo modelo da validação pode esgotar a cota no meio do fluxo do avaliador. Uma única `GOOGLE_API_KEY` serve aos dois modelos.
  - `validacao` (padrão) usa `ESTEIRA_MODELO_VALIDACAO`, que vem como `gemini-2.5-flash`. Ele equilibra latência, cota gratuita e acerto ao usar ferramentas com saída estruturada.
  - `desenvolvimento` usa `ESTEIRA_MODELO_DESENVOLVIMENTO`, que vem como `gemini-2.5-flash-lite`: mais barato, para gastar a cota dele nas iterações.
  - Modelos menores trocam cargo e nível. Mesmo assim, o pior que podem fazer aqui é gerar uma pergunta ao RH, porque o código confere tudo no diretório.
  - A API mostra o perfil e o modelo em uso ao subir.
- **Resposta vazia do modelo depois de chamar ferramenta:** acontece de vez em quando. `conferir_pedido` trata saída vazia com a rota `reinterpretar`, um laço condicional de volta ao agente, e desiste depois de 3 respostas vazias.
- **A saída do agente não chega ao plugin como saída de nó:** o Runner limpa `event.output` quando a mensagem do modelo já é a saída. O plugin lê o pedido extraído do texto da resposta do modelo (`pedido_extraido_pelo_agente`), e o pedido conferido chega como saída do nó de código `conferir_pedido` (`pedido_conferido`).
- **`RetryConfig` do ADK repete o nó inteiro, e a contagem não persiste entre retomadas.** Preferi a retentativa por operação, dentro do cliente HTTP (`Transporte.com_retentativa`). Assim cada canal ou papel tem as suas 5 tentativas e cada tentativa aparece na trilha.
- **Responder uma pausa fora do `adk web`:** usei o mesmo formato do ADK, `create_request_input_response(interrupt_id, resposta)`, dentro de um `types.Content` enviado ao `runner.run_async`. O Runner descobre a invocação pausada pelo id.
- **Ids de pendência estáveis:** um nó com `rerun_on_resume=True` roda de novo do zero na retomada. Por isso o id da pendência é derivado do `run_id` do nó (`dado_faltante-1`, `aprovacao-1`), e não de um UUID aleatório.

---

## Garantias

### 1. Quem decide o acesso é a política

- **Onde:** `calcular_acessos` em [esteira/dominio.py](esteira/dominio.py), chamado só por `ProvisionamentoService.planejar` ([esteira/servicos/provisionamento.py](esteira/servicos/provisionamento.py)), a partir do nó `planejar_acessos`.

  ```python
  camadas = (politica.get("todos", {}), politica["por_time"][time], politica["por_nivel"][nivel])
  ```

- **Por que não depende do modelo:**
  - O agente devolve apenas tipo, pessoa, time, cargo e nível, e não existe campo de acesso no `PedidoExtraido`.
  - Time, cargo e nível ainda são conferidos por código no diretório, via MCP (`ConferenciaService`, em [esteira/servicos/conferencia.py](esteira/servicos/conferencia.py)), antes de chegar à política.
  - A lista de acessos é a soma `todos + por_time[time] + por_nivel[nivel]`, lida de `dados/politica.json`, e os provisionadores só executam o plano que sai de `planejar_acessos`.

### 2. Nada sensível sem o gestor

- **Onde:**
  - `pedir_aprovacao` e `provisionar_sensiveis` em [esteira/workflow/nos.py](esteira/workflow/nos.py);
  - as arestas `(planejar, (*provisionar, aprovacao))` e `(aprovacao, sensiveis)` em `criar_workflow` ([esteira/workflow/grafo.py](esteira/workflow/grafo.py));
  - a retomada em `PedidoService.responder` ([esteira/servicos/pedidos.py](esteira/servicos/pedidos.py)).
- **Por que não depende do modelo:**
  - Ser sensível é um dado da política (`sensiveis`).
  - Os provisionadores dos quatro sistemas pegam só `_acessos(plano, sensiveis=False)`.
  - Só `provisionar_sensiveis` cria sensíveis, e ele roda **depois** de `pedir_aprovacao`, que só termina com a resposta do gestor (`{"aprovado": true}` vira `aprovado`; qualquer outra coisa, `recusado`).
- **A admissão não para:** a aprovação é um ramo irmão dos quatro provisionadores, e um `RequestInput` pausa só o próprio ramo.
- **A pendência diz quem é o gestor:** ela traz o gestor do time, vindo de `consultar_time` pelo MCP.
- **Sobrevive a reinício:** a pausa fica gravada nas sessões SQLite do ADK (`var/esteira-sessoes-adk.db`). Responder de novo a mesma pendência devolve `409`, porque `responder` só aceita o id da pendência que está aberta e a apaga antes de retomar.

### 3. Cada acesso acontece uma vez só

- **Onde:** [esteira/integracoes/sistemas.py](esteira/integracoes/sistemas.py), em `Transporte.reconciliar` e nas classes `Email`, `Github`, `Chat` e `Nuvem`.
- **Como:** cada operação é uma reconciliação que **lê antes de escrever**, e a retentativa (`Transporte.com_retentativa`: 5 tentativas, backoff exponencial de 0,5 s até 8 s, só para 5xx e erros de rede) repete a operação inteira, leitura incluída.

  ```python
  async def operacao(tentativa: int) -> Resultado:
      nonlocal escreveu
      if await presente(tentativa) == desejado:
          ...  # estado já alcançado: não escreve de novo
      escreveu = True
      await aplicar(tentativa)
  ```

- **Por sistema:**
  - **Nuvem**, que não tem idempotência: lista as atribuições da pessoa antes de cada tentativa. Quando o `POST` grava e responde `504`, a tentativa seguinte encontra o papel e não escreve de novo.
  - **Chat:** lê os membros do canal e ainda manda `Idempotency-Key` determinística (`pedido:canal:email`).
  - **E-mail:** lista as contas, e `409` ou `404` contam como estado alcançado.
  - **GitHub:** já é idempotente, e mesmo assim lê antes.
- **Por que não depende do modelo:** o modelo não participa de nenhuma chamada aos sistemas. A idempotência vem da leitura antes da escrita, nunca de "criar e limpar depois".
- **Nada é criado antes da hora:** o grafo só chega aos provisionadores pela rota `admissao` de `conferir_pedido`, depois de todas as perguntas ao RH respondidas.

### 4. Os quatro sistemas em paralelo

- **Onde:** em `criar_workflow` ([esteira/workflow/grafo.py](esteira/workflow/grafo.py)).

  ```python
  (planejar, (*provisionar, aprovacao)),
  ((*provisionar, sensiveis), JoinNode(name="juntar_admissao"), concluir),
  ```

- **Como:**
  - A tupla é o *fan-out* do ADK: cada nó vira um ramo, e os ramos são agendados juntos como tarefas `asyncio`.
  - O `JoinNode` só dispara quando **todos** os predecessores concluem.
  - O desligamento usa o mesmo padrão: `{"desligamento": revogar}` (a tupla dos quatro nós `revogar_*`) seguido de `juntar_desligamento`.
  - No `GET /admin/registro`, as escritas de sistemas diferentes aparecem com intervalos sobrepostos.
- **Por que não depende do modelo:** é a estrutura estática do grafo.

### 5. Desligamento não deixa sobra

- **Onde:** os nós `revogar_{email,github,chat,nuvem}` (gerados de `NosDoWorkflow.revogar`), `ProvisionamentoService.revogar` em [esteira/servicos/provisionamento.py](esteira/servicos/provisionamento.py), `recursos_conhecidos` em [esteira/dominio.py](esteira/dominio.py) e os métodos `remover`/`remover_todos` de [esteira/integracoes/sistemas.py](esteira/integracoes/sistemas.py).
- **Como:**
  - A pessoa é conferida no diretório por MCP e o e-mail vem do diretório, não do modelo.
  - Os nós varrem **todos** os times do GitHub e canais que aparecem em qualquer bloco da política, inclusive os sensíveis, e removem a pessoa onde ela estiver.
  - Na nuvem, removem **todas** as atribuições do e-mail, inclusive papéis que não estão na política.
  - Toda remoção usa o e-mail da pessoa, e a lista da nuvem é filtrada de novo por `a["email"] == email`, então ninguém mais é tocado.
  - Se um sistema está fora do ar, a retentativa da Garantia 3 insiste.
- **Por que não depende do modelo:** a lista do que revogar vem da política e do estado real dos sistemas.

### Trilha de auditoria

- **Onde:** `AuditoriaPlugin` em [esteira/workflow/auditoria.py](esteira/workflow/auditoria.py) (plugin do ADK registrado no `App`) e `TrilhaService.registrador_de_chamadas` ([esteira/servicos/trilha.py](esteira/servicos/trilha.py)), usado pelos clientes dos sistemas. Tudo passa pelo `TrilhaService`, é gravado pelo `TrilhaRepository` em SQLite (`var/esteira.db`, tabela `trilha`) e lido por `GET /pedidos/{id}/trilha`.
- **Etapas registradas:**
  - `pedido_recebido`;
  - `agente_consultou_diretorio`;
  - `pedido_extraido_pelo_agente`;
  - `pedido_conferido` (o pedido estruturado);
  - `pendencia_aberta` (pergunta ao RH ou pedido de aprovação);
  - `resposta_recebida`;
  - `decisao_do_gestor`;
  - `politica_aplicada`;
  - `chamada_sistema` (cada tentativa, com status e resultado);
  - `sistema_concluido`;
  - `pedido_concluido` ou `pedido_falhou`.

---

## Como rodar

### Pré-requisitos

- Python 3.12 ou superior e [uv](https://docs.astral.sh/uv/).
- Uma chave do [Google AI Studio](https://aistudio.google.com/apikey).

### Variáveis do `.env`

```bash
cp .env.example .env   # e preencha GOOGLE_API_KEY
```

| Variável | Padrão | Para quê |
|---|---|---|
| `GOOGLE_API_KEY` | (obrigatória) | Chave do Google AI Studio |
| `GOOGLE_GENAI_USE_VERTEXAI` | `FALSE` | Usa o AI Studio, não a Vertex AI |
| `ESTEIRA_PERFIL` | `validacao` | Qual modelo o agente usa: `validacao` ou `desenvolvimento` |
| `ESTEIRA_MODELO_VALIDACAO` | `gemini-2.5-flash` | Modelo do perfil `validacao` (o da correção) |
| `ESTEIRA_MODELO_DESENVOLVIMENTO` | `gemini-2.5-flash-lite` | Modelo do perfil `desenvolvimento`, para não gastar a cota do de validação |
| `NIMBUS_SISTEMAS_URL` | `http://localhost:8100` | Sistemas simulados |
| `NIMBUS_DIRETORIO_URL` | `http://localhost:8765/mcp` | Diretório (MCP) |
| `ESTEIRA_DB` | `var/esteira.db` | SQLite de pedidos e trilha (as sessões do ADK ficam em `var/esteira-sessoes-adk.db`) |

### Subindo tudo

A partir da raiz do projeto, em três terminais:

```bash
uv sync

uv run nimbus-sistemas     # terminal 1: sistemas simulados em http://localhost:8100
uv run nimbus-diretorio    # terminal 2: diretório em http://localhost:8765/mcp
uv run esteira-api         # terminal 3: a API em http://localhost:8000
```

Para derrubar tudo, veja [Derrubando tudo](#derrubando-tudo).

### Exemplo

Admissão com acesso sensível. O pedido para esperando a gestora do time, e os
acessos comuns já são criados enquanto ela não responde:

```bash
curl -s -X POST localhost:8000/pedidos -H 'content-type: application/json' \
  -d '{"texto": "Admissão da Beatriz Nunes, engenheira de software sênior no time de Plataforma, entra dia 01/04."}'
# → {"pedido_id": "...", "situacao": "aguardando_resposta",
#    "pendencia": {"id": "aprovacao-1", "tipo": "aprovacao", "gestor": {"nome": "Sofia Arantes", ...}, ...}, ...}
```

A gestora recusa:

```bash
curl -s -X POST localhost:8000/pedidos/<pedido_id>/respostas -H 'content-type: application/json' \
  -d '{"pendencia_id": "aprovacao-1", "resposta": {"aprovado": false}}'
```

`"aprovado": false` recusa **só os acessos sensíveis** da pendência
(`github: infraestrutura` e `nuvem: deploy-producao`), não o pedido. Pela regra
de negócio 2, o pedido termina **concluído, sem erro**, com os demais acessos
criados e sem os sensíveis. A ordem de `criados` pode variar, porque os
sistemas são atendidos em paralelo:

```json
{
  "pedido_id": "...",
  "situacao": "concluido",
  "pendencia": null,
  "pedido": {"tipo": "admissao", "pessoa": "Beatriz Nunes", "time": "plataforma", "cargo": "engenheiro-de-software", "nivel": "senior"},
  "acessos": {
    "criados": [
      {"sistema": "email", "recurso": "beatriz.nunes@nimbus.dev"},
      {"sistema": "github", "recurso": "plataforma"},
      {"sistema": "chat", "recurso": "geral"},
      {"sistema": "chat", "recurso": "avisos"},
      {"sistema": "chat", "recurso": "plataforma"},
      {"sistema": "nuvem", "recurso": "leitura-basica"},
      {"sistema": "nuvem", "recurso": "infra-leitura"},
      {"sistema": "nuvem", "recurso": "deploy-homolog"}
    ],
    "revogados": []
  }
}
```

Com `{"aprovado": true}`, o retorno é o mesmo, com `github: infraestrutura` e
`nuvem: deploy-producao` também em `criados`. A decisão fica registrada na
trilha:

```bash
curl -s localhost:8000/pedidos/<pedido_id>/trilha
# → [..., {"horario": "...", "etapa": "decisao_do_gestor",
#          "detalhe": {"no": "pedir_aprovacao", "saida": {"decisao": "recusado", "gestor": {"nome": "Sofia Arantes", ...}, ...}}}, ...]
```

### Derrubando tudo

Em cada um dos três terminais, aperte `Ctrl+C`. Derrube primeiro a API e
depois os serviços da Nimbus:

```bash
# terminal 3 (esteira-api)        → Ctrl+C
# terminal 2 (nimbus-diretorio)   → Ctrl+C
# terminal 1 (nimbus-sistemas)    → Ctrl+C
```

O que sobrevive a cada parada:

| Processo | O que se perde ao parar | O que fica |
|---|---|---|
| `esteira-api` | Nada | Pedidos, pendências e trilha em `var/esteira.db`, e as sessões do ADK em `var/esteira-sessoes-adk.db`. Ao subir de novo com o mesmo comando, os pedidos que esperavam resposta continuam de onde pararam. |
| `nimbus-sistemas` | **Todo o estado dos sistemas simulados**: contas, membros, canais, papéis, registro de chamadas e falhas configuradas. Tudo vive na memória do processo e volta ao estado inicial ao subir. | Nada |
| `nimbus-diretorio` | Nada (é somente leitura) | O log `var/diretorio-consultas.log` |

> [!IMPORTANT]
> Para testar a retomada depois de um reinício (passo 7 do avaliador), pare
> **só a API**. Se `nimbus-sistemas` também cair, os acessos já criados somem
> da memória dele, e o verificador acusa o que estiver faltando.

Se os terminais foram fechados e algum processo ficou preso na porta,
confira o que está em cada uma e só então envie o mesmo sinal do `Ctrl+C`:

```bash
fuser -v 8000/tcp 8100/tcp 8765/tcp      # mostra quem está em cada porta
fuser -k -INT 8000/tcp 8100/tcp 8765/tcp # envia SIGINT (igual ao Ctrl+C)
```

### Começando do zero

Com a API parada, apague os bancos da esteira e devolva os sistemas ao
estado inicial (com `nimbus-sistemas` no ar):

```bash
rm -f var/esteira*.db*
curl -s -X POST localhost:8100/admin/reset
```
