# Handoff de 30/11/2026: dataset v2, ablação no Colab e volta à L4

Você continua o trabalho do laboratório `soc-triage-lora-lab`, em
`/Users/matheusborges/github/soc-triage-lora-lab`. O repositório é **público**.

**Antes de qualquer mudança, leia:**
- `AGENTS.md` (o protocolo);
- `GLOSSARY.md` (os termos);
- a seção "Próximos passos" do `README.md`;
- os ADRs citados em cada tarefa, em `docs/adr/`.

Escreva em português, com os termos do glossário.

## Estado em 30/11/2026

- **Main e PRs.** A `main` está em `f5f9513`, sem PR aberto. A main passa no ruff e nos 455 testes.
- **Contrato v2 em código** (ADR 0001):
  - em `src/soc_triage/guardiao/`: `relato.py`, `portao.py`, `recompensa.py`, `tier.py` e
    `prompt_v2.py`;
  - também lá: o Projetor, o Ambiente de treino e as 6 Ferramentas de leitura.
- **Reprojeção da v12** (ADR 0012), em `data/processed/guardiao-v2-r01/`:
  - 674 Recortes ao todo;
  - 73 sem mudança;
  - 348 em `fila-de-revisao.csv`;
  - 253 em `fora-do-contrato.csv`;
  - nenhum rótulo aprovado ainda.
- **Algoritmos.** O RL do E4B usa DAPO, e o do 26B-A4B usa SAPO (emenda 10 do ADR 0005).
- **MoE.** Só é testado se uma A100 alocar (ADR 0014).
- **TPU.** A TPU V5E1 não comporta o treino do E4B (ADR 0015).
- **Google Cloud.** O caminho por VM spot está pronto em `gce/` (ADR 0016), mas espera o
  responsável rodar `gce/00_configurar_gcp.sh`. O responsável relata ter créditos no Google Cloud,
  ainda não conferidos. Se forem o crédito de teste de US$ 300, a conta precisa passar a paga para
  usar GPU, e o saldo vale só até 90 dias depois do cadastro.
- **Disponibilidade do Colab.** Desde 22/11, as GPUs grandes respondem `503` com frequência
  (`googlecolab/colabtools#6289` e `#6333`). A L4 voltou a alocar em 30/11.
- **A L4 do responsável.** Ele tem uma L4 (22,5 GB) aberta **pelo navegador**. O `colab` CLI não
  envia comandos a ela: `colab exec` e `colab ssh` respondem "No active sessions". Para usar uma
  L4, aloque pelo CLI (tarefa 3).

## Tarefa 0: branch e worktree certos

Nunca trabalhe no checkout principal. Crie dois worktrees a partir da `origin/main`:

```bash
git -C /Users/matheusborges/github/soc-triage-lora-lab fetch origin
```

```bash
git -C /Users/matheusborges/github/soc-triage-lora-lab worktree add /Users/matheusborges/github/.worktrees/soc-triage-dataset-v2 -b feat/dataset-v2 origin/main
```

```bash
git -C /Users/matheusborges/github/soc-triage-lora-lab worktree add /Users/matheusborges/github/.worktrees/soc-triage-ablacao-peft -b feat/ablacao-peft-colab origin/main
```

- **Dados.** O `data/` fica fora do Git e existe só no checkout principal. Leia os dados pelo
  caminho absoluto `/Users/matheusborges/github/soc-triage-lora-lab/data/processed/`, passado como
  argumento de linha de comando, em vez de copiar.
- **Worktrees antigos.** `.worktrees/soc-triage-propostas-l12` (PR #1) e
  `.claude/worktrees/unruffled-gauss-b524ca` (PR #6) já foram mesclados e são de outras sessões.
  Não os apague sem o OK do responsável.
- **Pronto quando:** cada worktree está na sua branch, e `uv run pytest` passa nos dois.

## Tarefa 1: pendências do dataset v2 (worktree `feat/dataset-v2`)

O agente **nunca aprova nem muda rótulos**. Ele prepara o material, e o responsável decide.

### 1.1 Ferramentas de revisão (ADR 0012)

- **Pacotes de revisão.** Um script que divide a `fila-de-revisao.csv` em pacotes por grupo ou
  incidente. Cada item do pacote traz:
  - o Recorte reprojetado;
  - as linhas que sustentavam o rótulo na v12;
  - o motivo da fila;
  - as colunas de decisão já existentes: `decisao` (aprovar, corrigir ou descartar),
    `veredito_revisado`, `severidade_revisada`, `contexto_curado` e `nota`.

  Os pacotes ficam fora do Git, em `data/processed/`, porque trazem trechos de log.
- **Aplicação das decisões.** Um script que lê as decisões, recusa linhas sem decisão ou com valor
  fora dos enums, e grava o conjunto aprovado com hash.
- **Os 253 fora do contrato.** Tente recuperar um localizador para cada um, pela linha nativa, por
  hash ou por horário. O que não tiver localizador vira perda declarada, e a fração entra no
  relatório.
- **Pronto quando:**
  - os scripts têm testes, e o ruff e o pytest passam;
  - o primeiro pacote foi gerado;
  - `docs/curadoria/14-revisao-do-dataset-v2.md` explica ao responsável como revisar;
  - nenhum rótulo mudou.

### 1.2 Construtor do dataset v2 (ADRs 0001, 0007 e 0009)

- **Trajetórias derivadas.**
  - Cada linha de Contexto que corresponde a uma ferramenta do catálogo vira uma chamada,
    executada de verdade no Ambiente de treino.
  - Se a resposta da ferramenta divergir do Contexto curado, o Recorte vai para revisão.
  - A Cadeia de evidências, o Handoff e o Tier são montados **por regras** (emendas de 29 e 30/11
    do ADR 0001 e do ADR 0009).
- **Validação.**
  - 100% dos alvos passam no schema do Relato v2 e no portão (`portao.py`).
  - Os IoCs são conferidos no log bruto.
  - A recompensa precisa ser calculável para cada alvo.
- **Splits.** Os da v12. O teste nunca entra em treino nem em seleção.
- **Inspeção de tokens.** Use o tokenizer do E4B com `enable_thinking=false`. Os exemplos com
  ferramenta são mais longos que 1.024 tokens. Meça o histograma e **proponha** o
  `max_seq_length`, que é decisão do responsável.
- **Saída.**
  - O dataset vai para `data/processed/<versao>/`, com manifesto, versões e hashes.
  - As contagens vão para `docs/curadoria/15-dataset-v2.md`.
- **Pronto quando:** o construtor roda, como simulação, sobre os 73 Recortes sem mudança, com
  testes passando e contagens relatadas. Os itens da fila só entram depois da decisão do
  responsável.

### 1.3 Documentos

- Atualize o "Estado" e os "Próximos passos" do `README.md`.
- Mudanças no `AGENTS.md` são decisão do responsável. Proponha-as no PR, separadas.

## Tarefa 2: ablação do contrato v1 no Colab com PEFT (worktree `feat/ablacao-peft-colab`)

A matriz roda no Colab com PEFT: 4 bits é o NF4 do `bitsandbytes`, e o PiSSA vem do PEFT
(`AGENTS.md`). Hoje só existe o treino em MLX (`scripts/08_train.py`), e o MLX serve só de
referência. Crie `colab/sft/`.

### `00_sft_peft.py`

Ele lê os presets `configs/mlx/run*.yaml`, que são a fonte única dos hiperparâmetros.

**Mapeamento do Run 2** (`run2_qlora_all_linear.yaml`):

| MLX | PEFT / transformers |
| --- | --- |
| `rank: 16`, `scale: 2.0` | `r=16`, `lora_alpha = scale × rank = 32` |
| `dropout: 0.05` | `lora_dropout=0.05` |
| `keys`: q, k, v, o, gate, up e down | `target_modules` só no modelo de texto; sem visão, áudio, embeddings e `per_layer_*`; `k_proj` e `v_proj` ausentes nos blocos com KV compartilhado são dispensados |
| `learning_rate: 1e-4`, sem schedule | AdamW com `weight_decay=0`, LR constante e sem warmup |
| `batch_size: 1`, `grad_accumulation_steps: 16`, `iters: 2000` | `per_device_train_batch_size=1`, `gradient_accumulation_steps=16`, `max_steps=125`; o MLX conta lotes, e o HF conta atualizações |
| `max_seq_length: 1024`, `mask_prompt: true` | rótulos `-100` no prompt; a inspeção da v12 deu zero truncamentos |
| `grad_checkpoint: false` | sem checkpointing; se faltar memória, ligue e declare |
| `seed: 42` | `seed=42` |

**PiSSA com QLoRA, em duas etapas:**
1. Carregue o original em BF16 (revisão `4ecc2ba63bcac23ba4a767fc87025b1450f84c9c`) e aplique
   `LoraConfig(init_lora_weights="pissa")`, com SVD completo, igual ao `np.linalg.svd` do MLX.
2. Salve o adaptador inicial, com `init_lora_weights=True`.
3. Faça `unload()` e salve o resíduo em disco.
4. Recarregue o resíduo em NF4, com quantização dupla e cálculo em BF16.
5. Carregue o adaptador inicial com `PeftModel.from_pretrained(..., is_trainable=True)`.
6. No fim, salve o adaptador e também a versão convertida para a base original
   (`save_pretrained(..., path_initial_model_for_weight_conversion=...)`).

**Prompt.** Use `apply_chat_template` com `enable_thinking=False`. O prompt de geração precisa ser
o prefixo exato do texto de treino; conte as divergências e aborte se houver alguma.

**Avaliação.**
- Calcule a `eval_loss` na validação a cada 25 atualizações.
- No fim, gere respostas gulosas na validação, com `max_new_tokens=512` e as mensagens `[:2]`.
- Pontue com `soc_triage.evaluation` (`score_response`, `summarize` e `meets_targets`).
- Grave `predicoes-valid.jsonl` e `metricas.json` no **mesmo formato** do
  `scripts/03_evaluate.py`.
- **Não envie o `test.jsonl` à VM.**

**Registro.** Grave `config-efetiva.json` com:
- o preset e o mapeamento;
- as revisões e os sha256 dos dados;
- as versões da stack e a GPU;
- o pico de memória, os tempos, os tokens por segundo e o log do treino.

### `01_rodar_sft.sh`

Siga o padrão do `colab/01_rodar_encaixe.sh`:
- o trabalho roda desacoplado na VM, e o script local só faz consultas curtas;
- trava contra disparo duplo;
- teto `TETO_UNIDADES`;
- `trap` que baixa os resultados (com o adaptador em `.tar.gz`) e faz `colab stop`.

Envie à VM:
- os splits de treino e validação;
- o preset;
- `src/soc_triage/`, para a avaliação;
- `colab/requirements-hf.txt`.

### Ordem

1. **Smoke na L4:** 2 atualizações e avaliação limitada a 8 exemplos, por menos de 0,5 unidade.
2. **Run 2 completo:** estimativa de 1 a 1,5 hora e 3 a 4 unidades, com teto de 6.
3. **Run 0 no Colab:** o Run 0 de hoje rodou em MLX no Mac. Proponha ao responsável refazê-lo no
   Colab, na mesma plataforma, para a comparação com o Run 2 ser justa.

**Pronto quando:**
- o smoke passa, com a loss caindo e o `metricas.json` gerado;
- o Run 2 completo tem métricas em `runs/<id>/`;
- o resultado está no PR.

## Tarefa 3: voltar à L4

- **Alocar.** Aloque pelo CLI, dentro do `01_rodar_sft.sh` (`colab new -s <nome> --gpu L4`).
  Quando alocar, peça ao responsável para desconectar a L4 do navegador
  (`Runtime > Disconnect and delete runtime`). Parada, ela custa 2,33 unidades por hora.
- **Se der `503`.** Tente de novo com espera, porque a recusa não custa nada. Ou use o perfil
  `e4b-l4` do `gce/`, depois que o responsável configurar o Google Cloud (ADR 0016).
- **Sempre** faça `colab stop` e relate as unidades gastas (`colab usage`).

## Regras que não podem quebrar

- **Repositório público.** Nada de dados pessoais, ID de projeto ou de faturamento, saldo ou logs
  reais. O `gce/.env` fica local.
- **Rótulos, gasto e mudanças no `AGENTS.md`** são decisões do responsável.
- **Checagens.** Depois de mexer em `src/` ou `tests/`, rode `uv run ruff check .`,
  `uv run ruff format --check .` e `uv run pytest`.
- **Execuções.** Cada uma vai para um diretório único em `runs/`, e as anteriores são preservadas.
- **Commits e PRs.** Termine cada commit com a linha de coautoria. O PR segue o modelo
  Summary, Evidence e Merge Danger.
- **Wiki.** Consolide as decisões no `MathBorgess/mathai-wiki` por branch e PR, na nota
  `wiki/projects/soc-triage-lora-lab/2026-11-26-guardiao-com-ferramentas-rl-e-medicao.md`.
  Rode `python3 scripts/lint.py --changed origin/main` antes do PR.

## Decisões que só o responsável toma

- Revisar a fila de 348 Recortes.
- Definir o `max_seq_length` do dataset v2.
- Refazer o Run 0 no Colab.
- Configurar o Google Cloud e confirmar se o crédito é de teste.
- Aprovar gastos acima do plano.
