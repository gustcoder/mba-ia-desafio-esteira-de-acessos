# 🚀 Desafio MBA Engenharia de Software com IA - Full Cycle

![Status](https://img.shields.io/badge/Status-Concluido-green?style=for-the-badge&logo=github)
![IA](https://img.shields.io/badge/Focus-AI%20Engineering-blueviolet?style=for-the-badge&logo=openai)
![FullCycle](https://img.shields.io/badge/School-FullCycle-yellow?style=for-the-badge)

# Esteira de acessos da Nimbus

Esta é a minha solução para a esteira de acessos da Nimbus. O RH escreve o
pedido de admissão ou de desligamento em texto livre, um agente com Gemini
entende o que foi pedido, e a partir daí o código assume: confere os dados no
diretório, aplica a política, pede aprovação ao gestor quando há acesso
sensível e cria (ou revoga) os acessos nos quatro sistemas, uma vez só.

Foi usado o Google ADK na sua versão 2.2.0 com o workflow em grafo, Gemini para o agente e MCP para
falar com o diretório.

- [Arquitetura](#arquitetura)
- [Garantias](#garantias)
- [Como rodar](#como-rodar)

## Arquitetura

O código fica todo no pacote `esteira/`, separado em camadas:

```text
esteira/
├── api/            FastAPI (app.py) e os corpos de requisição (esquemas.py)
├── servicos/       regras de negócio: pedidos, conferência, provisionamento e trilha
├── repositorios/   acesso ao SQLite: pedidos e trilha
├── integracoes/    clientes do diretório (MCP) e dos quatro sistemas (HTTP)
├── workflow/       o que é do ADK: grafo, nós, agente, plugin de auditoria e execução
├── dominio.py      modelos, política de acessos e regra do e-mail
└── config.py       variáveis de ambiente
```

Os serviços não sabem nada de HTTP, SQL ou eventos do ADK. Quem liga as peças
é a função `montar_servico`, em [esteira/api/app.py](esteira/api/app.py): ela
abre o banco, cria os repositórios, os serviços e o workflow, e entrega tudo
pronto para a API. O pacote `nimbus/` não é importado em lugar nenhum. Os
sistemas são chamados por HTTP e o diretório só pelo MCP, como se fossem
serviços de verdade.

### O grafo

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

O grafo é montado em `criar_workflow`
([esteira/workflow/grafo.py](esteira/workflow/grafo.py)) e os nós de código
estão em `NosDoWorkflow` ([esteira/workflow/nos.py](esteira/workflow/nos.py)).
Os nós são finos: cada um só traduz a entrada do grafo para uma chamada de
serviço.

O pedido começa em `receber_pedido`, que guarda o texto original no estado da
sessão. Assim ele não se perde quando o fluxo volta ao agente depois de uma
pergunta ao RH.

`interpretar_pedido` é o único lugar onde entra um modelo. É um `LlmAgent` com
`output_schema` que devolve tipo, pessoa, time, cargo e nível. Ele usa as
ferramentas MCP do diretório para chegar aos ids oficiais (por exemplo,
"engenheira de software plena" vira `engenheiro-de-software` e `pleno`). Na
instrução, o agente é proibido de inventar: se o texto não traz um dado, o
campo volta nulo, e se cita um time que não existe, o nome volta do jeito que
o RH escreveu.

`conferir_pedido` não confia no agente e refaz a conferência por código,
também pelo MCP: time, cargo, nível e, no desligamento, se a pessoa existe e
está ativa. É aqui que o e-mail é gerado. O nó escolhe a rota seguinte: se
faltar algo ou algo não existir, vai para `perguntar_ao_rh`, que pausa o
pedido com uma pendência e, quando o RH responde, devolve o fluxo ao agente
com a conversa toda. Por isso dá para perguntar quantas vezes for preciso
(primeiro "Jurídico", que não existe; depois "Dados"). Se o modelo devolver
uma resposta vazia, o que às vezes acontece depois de chamar ferramentas, o
nó manda o pedido de volta ao agente e desiste na terceira vez.

Na admissão, `planejar_acessos` aplica a política e monta a lista de acessos.
Daí o grafo se abre em cinco ramos paralelos: um nó de provisionamento por
sistema, que cria os acessos comuns, e `pedir_aprovacao`, que pausa só o
próprio ramo enquanto o gestor não responde. Depois da resposta,
`provisionar_sensiveis` cria os sensíveis se o gestor aprovou, ou não faz
nada se ele recusou. No desligamento, o grafo abre quatro ramos de revogação,
um por sistema. Nos dois casos, um `JoinNode` espera todos os ramos e
`concluir` junta o resultado.

Fora do grafo, `ExecutorWorkflow`
([esteira/workflow/execucao.py](esteira/workflow/execucao.py)) conversa com o
`Runner` do ADK. Cada pedido é uma sessão guardada em SQLite pelo
`SqliteSessionService`. Uma chamada à API só devolve quando o Runner termina,
seja porque o pedido concluiu, seja porque parou esperando alguém. A resposta
a uma pendência volta ao Runner como `FunctionResponse` com o id dela, e o ADK
retoma só o nó que estava esperando, sem rodar de novo o que já tinha
terminado.

### Escolhas e o que foi necessário contornar no ADK

**Dois modelos.** A cota gratuita do Gemini é diária e por modelo. Se usássemos o mesmo modelo da validação, corria o risco de chegar na
correção sem cota. Por isso `ESTEIRA_PERFIL` escolhe entre o modelo de
validação (`gemini-2.5-flash`, o padrão) e o de desenvolvimento
(`gemini-2.5-flash-lite`). A mesma chave serve para os dois. Escolhi o flash
para validar porque, nos meus testes, ele usou bem as ferramentas junto com a
saída estruturada sem demorar demais. Modelos menores às vezes trocam cargo e
nível, mas aqui o pior que isso causa é uma pergunta a mais para o RH, já que
o código confere tudo no diretório.

**A saída do agente não chega ao plugin.** O Runner limpa o `event.output`
quando a mensagem do modelo já é a saída do nó, então o plugin de auditoria
não enxerga o pedido extraído como saída de nó. Resolvi lendo o texto da
resposta do modelo no plugin e, além disso, registrando o pedido já conferido,
que sai de um nó de código.

**Retentativa por operação, não por nó.** O `RetryConfig` do ADK repete o nó
inteiro, e a contagem de tentativas não sobrevive a uma retomada. Preferi
repetir cada operação dentro do cliente HTTP: cada canal ou papel tem as suas
cinco tentativas, e cada tentativa aparece na trilha.

**Responder uma pausa fora do `adk web`.** Usei o mesmo formato que o ADK usa
internamente (`create_request_input_response`) e envio a resposta ao
`runner.run_async`. O Runner encontra a execução pausada pelo id da pendência.

**Ids de pendência previsíveis.** Um nó com `rerun_on_resume=True` roda de
novo desde o início quando é retomado. Se o id da pendência fosse um UUID
aleatório, ele mudaria a cada vez. Por isso o id vem do `run_id` do nó
(`dado_faltante-1`, `aprovacao-1`).

## Garantias

### 1. Quem decide o acesso é a política

A lista de acessos é calculada por `calcular_acessos`, em
[esteira/dominio.py](esteira/dominio.py), somando os três blocos de
`dados/politica.json`:

```python
camadas = (politica.get("todos", {}), politica["por_time"][time], politica["por_nivel"][nivel])
```

Essa função só é chamada por `ProvisionamentoService.planejar`
([esteira/servicos/provisionamento.py](esteira/servicos/provisionamento.py)),
a partir do nó `planejar_acessos`. O modelo não tem como interferir: o
`PedidoExtraido` que ele devolve nem tem campo de acesso, só tipo, pessoa,
time, cargo e nível. E mesmo esses passam pelo `ConferenciaService`
([esteira/servicos/conferencia.py](esteira/servicos/conferencia.py)) antes de
chegar à política. Os nós de provisionamento só executam o plano que sai
dali.

### 2. Nada sensível sem o gestor

O que é sensível vem da própria política. Os quatro nós de provisionamento
pegam só os acessos comuns
(`_acessos(node_input, sensiveis=False)`, em
[esteira/workflow/nos.py](esteira/workflow/nos.py)). O único nó que cria
sensíveis é `provisionar_sensiveis`, e ele vem depois de `pedir_aprovacao`
no grafo ([esteira/workflow/grafo.py](esteira/workflow/grafo.py)):

```python
(planejar, (*provisionar, aprovacao)),
```

`pedir_aprovacao` só termina quando chega a resposta do gestor. Se for
`{"aprovado": true}`, os sensíveis são criados; se for `false`, o pedido
conclui sem eles e sem erro. Como a aprovação é um ramo irmão dos quatro
provisionamentos, a pausa não segura o resto: quando a pendência aparece, os
acessos comuns já existem. A pendência traz o gestor do time, que vem do
diretório pelo MCP.

A pausa fica gravada nas sessões do ADK em SQLite
(`var/esteira-sessoes-adk.db`), então sobrevive a um reinício da API. Se a
mesma resposta chegar duas vezes, `PedidoService.responder`
([esteira/servicos/pedidos.py](esteira/servicos/pedidos.py)) devolve `409`,
porque só aceita o id da pendência que está aberta e a fecha antes de
retomar o fluxo.

### 3. Cada acesso acontece uma vez só

Os clientes dos sistemas ficam em
[esteira/integracoes/sistemas.py](esteira/integracoes/sistemas.py). Toda
operação passa por `Transporte.reconciliar`, que lê o estado do sistema antes
de escrever e só escreve se ainda for preciso:

```python
if await presente(tentativa) == desejado:
    ...  # já está como deveria: não escreve de novo
escreveu = True
await aplicar(tentativa)
```

Quando dá erro (5xx ou falha de rede), `Transporte.com_retentativa` repete a
operação inteira, com a leitura incluída: até cinco tentativas, esperando de
0,5 s a 8 s entre elas. É isso que resolve o caso mais chato, o da nuvem, que
não tem chave de idempotência e às vezes grava e responde `504`. Na tentativa
seguinte, a leitura encontra o papel já atribuído e não cria outro. No chat,
além de ler antes, mando uma `Idempotency-Key` fixa por pedido, canal e
e-mail. No e-mail, `409` e `404` contam como "já está certo". O GitHub já é
idempotente, mas também passa pela leitura.

Nada disso envolve o modelo. E nada é criado antes da hora: o grafo só chega
aos provisionamentos pela rota `admissao`, depois que todas as perguntas ao
RH foram respondidas.

### 4. Os quatro sistemas em paralelo

O paralelismo está no próprio grafo
([esteira/workflow/grafo.py](esteira/workflow/grafo.py)):

```python
(planejar, (*provisionar, aprovacao)),
((*provisionar, sensiveis), JoinNode(name="juntar_admissao"), concluir),
```

A tupla é o *fan-out* do ADK: cada nó dela vira um ramo, e os ramos rodam ao
mesmo tempo. O `JoinNode` só segue quando todos terminam. O desligamento usa
o mesmo padrão, com a rota `"desligamento": revogar` e o
`juntar_desligamento`. Dá para conferir no `GET /admin/registro` dos
sistemas: as chamadas a sistemas diferentes aparecem com horários que se
sobrepõem.

### 5. Desligamento não deixa sobra

A revogação fica em `ProvisionamentoService.revogar`
([esteira/servicos/provisionamento.py](esteira/servicos/provisionamento.py)),
chamado por um nó por sistema. A pessoa é conferida no diretório e o e-mail
vem de lá, não do modelo. No GitHub e no chat, a revogação passa por todos os
times e canais que aparecem em qualquer bloco da política (a lista sai de
`recursos_conhecidos`, em [esteira/dominio.py](esteira/dominio.py)),
incluindo os sensíveis. Na nuvem, remove todas as atribuições daquele e-mail,
até as que não estão na política.

Ninguém mais é afetado porque toda remoção é feita pelo e-mail da pessoa, e a
lista da nuvem ainda é filtrada de novo no cliente
(`a["email"] == email`). Se um sistema estiver fora do ar, a mesma
retentativa da garantia 3 insiste até conseguir.

### Trilha de auditoria

A trilha é montada por um plugin do ADK, o `AuditoriaPlugin`
([esteira/workflow/auditoria.py](esteira/workflow/auditoria.py)), que
acompanha a execução e registra:

- o texto recebido;
- as consultas do agente ao diretório;
- o pedido extraído e o pedido conferido;
- as pendências abertas e as respostas;
- a decisão do gestor;
- a política aplicada;
- o resultado de cada sistema.

As chamadas HTTP aos sistemas não passam pelo ADK. Quem registra cada
tentativa, com status e resultado, é o próprio cliente, por meio de
`TrilhaService.registrador_de_chamadas`
([esteira/servicos/trilha.py](esteira/servicos/trilha.py)).

Tudo vai para a tabela `trilha` em `var/esteira.db`, então continua lá depois
de reiniciar a API. A consulta é por `GET /pedidos/{id}/trilha`.

## Como rodar

Você vai precisar de Python 3.12 ou mais novo, do [uv](https://docs.astral.sh/uv/)
e de uma chave do [Google AI Studio](https://aistudio.google.com/apikey).

### Configuração

Copie o arquivo de exemplo e preencha a chave:

```bash
cp .env.example .env
```

| Variável | Padrão | Para que serve |
|---|---|---|
| `GOOGLE_API_KEY` | (obrigatória) | Chave do Google AI Studio |
| `GOOGLE_GENAI_USE_VERTEXAI` | `FALSE` | Usa o AI Studio, e não a Vertex AI |
| `ESTEIRA_PERFIL` | `validacao` | Escolhe o modelo: `validacao` ou `desenvolvimento` |
| `ESTEIRA_MODELO_VALIDACAO` | `gemini-2.5-flash` | Modelo usado no perfil `validacao` |
| `ESTEIRA_MODELO_DESENVOLVIMENTO` | `gemini-2.5-flash-lite` | Modelo usado no perfil `desenvolvimento` |
| `NIMBUS_SISTEMAS_URL` | `http://localhost:8100` | Endereço dos sistemas simulados |
| `NIMBUS_DIRETORIO_URL` | `http://localhost:8765/mcp` | Endereço do diretório (MCP) |
| `ESTEIRA_DB` | `var/esteira.db` | Banco de pedidos e trilha; as sessões do ADK ficam ao lado, em `var/esteira-sessoes-adk.db` |

### Subindo

Na raiz do projeto, abra três terminais:

```bash
uv sync

uv run nimbus-sistemas     # terminal 1: sistemas simulados em http://localhost:8100
uv run nimbus-diretorio    # terminal 2: diretório em http://localhost:8765/mcp
uv run esteira-api         # terminal 3: a API em http://localhost:8000
```

Ao subir, a API mostra qual perfil e qual modelo está usando.

### Um exemplo

A Beatriz entra no time de Plataforma como sênior, e isso inclui dois acessos
sensíveis. O pedido para esperando a gestora, mas os acessos comuns já são
criados nesse meio tempo:

```bash
curl -s -X POST localhost:8000/pedidos -H 'content-type: application/json' \
  -d '{"texto": "Admissão da Beatriz Nunes, engenheira de software sênior no time de Plataforma, entra dia 01/04."}'
# {"pedido_id": "...", "situacao": "aguardando_resposta",
#  "pendencia": {"id": "aprovacao-1", "tipo": "aprovacao", "gestor": {"nome": "Sofia Arantes", ...}, ...}, ...}
```

A gestora recusa:

```bash
curl -s -X POST localhost:8000/pedidos/<pedido_id>/respostas -H 'content-type: application/json' \
  -d '{"pendencia_id": "aprovacao-1", "resposta": {"aprovado": false}}'
```

A recusa vale só para os acessos sensíveis (`github: infraestrutura` e
`nuvem: deploy-producao`), não para a admissão. É o que diz a regra de
negócio 2: o pedido termina concluído, sem erro, com os outros acessos
criados. A resposta fica assim (a ordem de `criados` pode mudar, porque os
sistemas são atendidos em paralelo):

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

Se ela tivesse aprovado, `github: infraestrutura` e `nuvem: deploy-producao`
também estariam em `criados`. De um jeito ou de outro, a decisão fica na
trilha:

```bash
curl -s localhost:8000/pedidos/<pedido_id>/trilha
# [..., {"horario": "...", "etapa": "decisao_do_gestor",
#        "detalhe": {"no": "pedir_aprovacao", "saida": {"decisao": "recusado", "gestor": {"nome": "Sofia Arantes", ...}, ...}}}, ...]
```

### Derrubando

Aperte `Ctrl+C` em cada um dos três terminais, começando pela API.

### Começando do zero

Com a API parada e o `nimbus-sistemas` no ar, apague os bancos da esteira e
devolva os sistemas ao estado inicial:

```bash
rm -f var/esteira*.db*
curl -s -X POST localhost:8100/admin/reset
```
