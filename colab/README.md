# Treino no Google Colab

Esta pasta guarda os scripts e as dependências que rodam no Colab (ADR 0005, emendas de
26/11/2026). Nada daqui roda no projeto principal: `bitsandbytes`, `vllm` e CUDA ficam só na VM.

## Regras

- Use o Colab CLI (`google-colab-cli`) e dê sempre um nome à sessão com `-s`.
- Encerre a sessão com `colab stop -s <nome>` ao fim de cada etapa. VM ociosa continua
  consumindo unidades.
- Confira o saldo e a taxa com `colab usage` antes e depois de cada etapa.
- Nenhum token entra na VM por este repositório. O modelo base é público.
- Resultados e checkpoints voltam para `runs/` com `colab download`, fora do Git.

## Teste de encaixe

`00_teste_de_encaixe.py` mede memória, tempo e tokens de alguns passos de GRPO com o Gemma 4
E4B, em quatro montagens: `bf16-vllm`, `4bit-vllm`, `bf16-hf` e `4bit-hf`. Cada montagem roda
num processo próprio. Antes do treino, ele gera uma resposta gulosa para conferir a saída.

`01_rodar_encaixe.sh` faz tudo numa sessão nova e sempre encerra a VM no fim:

```bash
colab/01_rodar_encaixe.sh A100 runs/<execucao>/prompts.jsonl runs/<execucao>/a100 0.5
```

A T4 não tem BF16 e tem 16 GB. Nela, só a montagem `4bit-hf` em FP16 faz sentido, sem vLLM:

```bash
MODOS=4bit-hf REQUISITOS=requirements-hf.txt PRECISAO=fp16 colab/01_rodar_encaixe.sh T4 runs/<execucao>/prompts.jsonl runs/<execucao>/t4
```

O arquivo de prompts tem uma linha JSON por prompt, com o campo `prompt` na forma de mensagens
de chat. Ele sai dos Recortes da v12 e não entra no Git.

## Resultado do teste de encaixe (26/11/2026)

L4, A100 e T4 com RAM alta receberam "503 Service Unavailable" do Colab. Só a T4 padrão alocou.
Resultados da montagem `4bit-hf` em FP16 na T4, com 3 passos de DAPO e LoRA r16 em 258 módulos
(34,9 M parâmetros treináveis):

| Medida | 1 prompt por passo | 2 prompts por passo |
| --- | --- | --- |
| Pico de memória da GPU (nvidia-smi) | 13,3 GB de 15,4 GB | 14,3 GB de 15,4 GB |
| Tempo por passo | 78 a 86 s | 96 a 108 s |
| Respostas por passo | 8, com ~180 tokens | 16, com ~175 tokens |
| RAM da VM | ~2,7 GB de 12,9 GB | ~3,3 GB de 12,9 GB |
| NaN | não | não |

- **FP16:** a resposta gulosa antes do treino saiu em JSON válido, com triagem plausível. O FP16
  não estragou a saída.
- **Gradiente real:** com a recompensa variada, o `grad_norm` ficou entre 0,27 e 0,33.
- **Pesos do LoRA:** nasceram em BF16 e precisaram ir para FP32, por causa do GradScaler do FP16.
- **Custo:** a T4 custou 1,24 unidade por hora. Os testes de 26/11 gastaram 5,63 unidades no
  total, incluindo duas quedas de conexão e uma VM ociosa por uma consulta travada.
- **Limites:** o teste usou respostas curtas, de turno único. Episódios com ferramentas serão
  mais longos, e a folga de memória da T4 é de ~1 GB. A T4 não cabe o E4B em 16 bits, então a
  Run 3 da ablação (BF16) não roda nela.

## Resultado na L4, em BF16 (26/11/2026)

A L4 voltou a alocar às 17:13 UTC, a 2,33 unidades por hora. Com 2 prompts por passo, 8
respostas por prompt, recompensa variada e DAPO:

| Montagem | Resultado | Pico de memória (nvidia-smi) | Tempo por passo |
| --- | --- | --- | --- |
| `bf16-hf` | coube | 21,5 GB de 23,0 GB | 54 a 60 s (163 s no primeiro) |
| `4bit-hf` | coube | 15,5 GB de 23,0 GB | 65 a 77 s |
| `bf16-vllm` | não iniciou | o vLLM achou 6,9 GB livres e pediu 15,4 GB | — |
| `4bit-vllm` | não iniciou | o vLLM achou 12,9 GB livres; os pesos em BF16 têm ~16 GB | — |

- **vLLM:** na L4, ele não cabe junto do treino. O RL na L4 gera pelo transformers.
- **`bf16-hf`:** é a montagem mais rápida, com cerca de 28 s por Recorte. A folga é de ~1,5 GB
  com respostas curtas.
- **`4bit-hf`:** é a montagem dos números oficiais desde 29/11/2026, porque o SFT usa QLoRA e o
  RL continua na mesma base (emenda 9 do ADR 0005). Os passos medidos aqui usaram DAPO; o RL
  oficial usa SAPO.
- **Estabilidade:** não houve NaN, e o gradiente foi real (`grad_norm` de 0,27 a 0,45).
- **Custo:** a rodada gastou 0,77 unidade. Os testes de 26/11 somaram 9,53 unidades, incluindo
  as falhas de conexão e de disparo já corrigidas no script.


## Encaixe do 26B-A4B (ADR 0014)

O mesmo script testa o MoE com `MODELO=26b-a4b`. Nele, a atenção e o MLP denso ficam em NF4. Os
especialistas ficam em BF16, e o roteador fica fora da quantização e congelado. O LoRA entra nos
especialistas pelo `target_parameters`. O RL usa SAPO, com 4 atualizações por geração:

```bash
MODOS=4bit-hf REQUISITOS=requirements-hf.txt MODELO=26b-a4b MIN_GPU_MIB=75000 TETO_UNIDADES=10 \
  EXTRA="--passos 4 --mini-lotes 4 --loss sapo" \
  colab/01_rodar_encaixe.sh G4 runs/<execucao>/prompts.jsonl runs/<execucao>/g4
```

- `MIN_GPU_MIB` encerra a VM antes de instalar se a GPU tiver menos de 75 GB, como a A100 de 40 GB.
- `TETO_UNIDADES` lê a taxa no `colab usage` e encerra a VM antes de passar do teto.

**Tentativa de 29/11/2026, às 22:33 UTC:**
- a G4, a A100 com RAM alta e a A100 padrão responderam `503 Service Unavailable`;
- nenhuma VM foi alocada, e nenhuma unidade foi gasta;
- o caminho do MoE no script ainda não rodou numa GPU.

## Ablação do contrato v1

O lançador recebe a pasta dos splits aprovados da v12. Confira o comprimento com `scripts/02_inspect_tokens.py`, o tokenizer da revisão do preset e `enable_thinking=false`. A execução também confere o prefixo e a máscara nos IDs de tokens de cada exemplo antes de carregar os pesos. O smoke e o Run 2 enviam à VM os splits de treino e validação.

```bash
colab/sft/01_rodar_sft.sh smoke --dados "$SPLITS_V12" --runs runs
colab/sft/01_rodar_sft.sh run2 --dados "$SPLITS_V12" --runs runs
```

Rode o segundo comando depois que o primeiro concluir duas atualizações, reduzir a loss nos mesmos oito exemplos e produzir as métricas. O teto padrão do smoke é 0,49 unidade, e o do Run 2 é 6. `TETO_UNIDADES` aceita um valor menor. A trava impede dois lançamentos locais simultâneos. Após alocar a L4 por CLI, o responsável pode encerrar a sessão que abriu no navegador.

Para aproveitar a L4 aberta no navegador, use o alias da sessão e o arquivo de configuração privado do CLI que a identifica. Nesta sequência, o smoke preserva a VM mesmo se atingir o teto ou falhar. O Run 2 preserva a sessão para a avaliação zero-shot. No último comando, o lançador confirma o `colab stop` após recolher os resultados.

```bash
colab/sft/01_rodar_sft.sh smoke --dados "$SPLITS_V12" --runs runs \
  --sessao-existente "$SESSAO" --config-colab "$CONFIG_COLAB" --preservar-sessao
colab/sft/01_rodar_sft.sh run2 --dados "$SPLITS_V12" --runs runs \
  --sessao-existente "$SESSAO" --config-colab "$CONFIG_COLAB" --preservar-sessao
colab/sft/01_rodar_sft.sh run0 --dados "$SPLITS_V12" --runs runs \
  --sessao-existente "$SESSAO" --config-colab "$CONFIG_COLAB" --preservar-sessao
colab/sft/01_rodar_sft.sh run2-bf16 --origem-run2 "$RESULTADO_RUN2" --dados "$SPLITS_V12" --runs runs \
  --sessao-existente "$SESSAO" --config-colab "$CONFIG_COLAB"
```

O Run 0 avalia o E4B original em BF16 na mesma L4 do Run 2, com teto adicional de 2 unidades.
O único split enviado é `valid.jsonl`. O lançador confere o SHA-256 de `config-efetiva.json`,
`predicoes-valid.jsonl` e `metricas.json` antes de publicá-los na pasta privada da rodada.

A última avaliação, `run2-bf16`, usa o adaptador do Run 2 convertido para o E4B original em
BF16. Tem teto próprio de 2 unidades. Aponte `RESULTADO_RUN2` para o diretório local completo
do Run 2. O lançador confere o término do treino, a identidade do preset, da validação e da
sessão, além do SHA-256 do arquivo de adaptadores. O worker compara os pesos e a configuração
já presentes na L4 com os dois membros correspondentes do arquivo local. Só a validação segue
como split. Ao terminar, o CLI confere as três saídas da avaliação e confirma o encerramento
da L4.

### Retomar a avaliação convertida em uma L4 substituta

A primeira VM terminou a avaliação com código zero. O Mac recuperou as predições de 0 a 151. Para completar a validação aprovada da v12 com o orçamento restante, use a pasta `recuperado` daquela execução.

```bash
TETO_UNIDADES=1.22 colab/sft/01_rodar_sft.sh recuperar-bf16 \
  --recuperado "$RESULTADO_BF16/recuperado" --dados "$SPLITS_V12" --runs runs \
  --sessao-existente "$SESSAO" --config-colab "$CONFIG_COLAB"
```

O lançador reavalia localmente as 152 respostas e confere a proveniência, o preset e o SHA-256 da validação. O pacote leva o split de validação e quatro assinaturas de conferência. Na nova L4, o worker baixa o adaptador público na revisão `41314379f0b87ce1238da66641776cc0a1b109df` com acesso anônimo e confere os SHA-256 dos pesos e da configuração. Ele verifica modelo, tokenizer, versões, GPU e configuração de geração contra o registro original. Repete o lote 148 a 151 e compara resposta, contagens de tokens e encerramento das quatro gerações antes de gerar 152 a 176, mantendo os lotes originais de quatro e o último lote unitário.

A pasta privada `segmento/` guarda as 29 gerações da nova L4 e seus hashes. A pasta `composicao/` reúne as 152 respostas originais e as 25 novas, com ordem e métricas conferidas sobre 177 exemplos. As métricas separam o tempo e o pico medidos na segunda L4. Os totais das duas VMs ficam desconhecidos porque a primeira coleta perdeu essas medições. Após a coleta, o lançador confirma a parada da sessão, salvo quando o responsável indicar `--preservar-sessao`.

Com sessão existente, o CLI envia os arquivos para uma pasta exclusiva da rodada, confere a GPU por SSH e instala os requisitos num ambiente virtual que reutiliza o PyTorch do notebook. A busca dos pesos, tokenizer e configuração da revisão do preset ocorre durante a instalação. O temporizador remoto limita o grupo de processos da rodada mesmo se a conexão SSH cair. O encerramento local verifica esse grupo e registra em `controle.json` se o endpoint foi mantido ou encerrado. A VM preservada continua consumindo unidades durante a ociosidade e entre rodadas. O teto limita a janela de trabalho, e a cobrança da sessão segue até o `colab stop`. Sem `--preservar-sessao`, um smoke bem-sucedido também mantém a VM para o Run 2, e uma falha aciona o encerramento.

Cada execução gera uma pasta própria em `runs/`. O arquivo privado `controle.json` registra o pedido de alocação, as leituras de consumo da conta e a confirmação da parada. Sessões simultâneas também afetam o saldo da conta. O tempo da sessão e a tarifa permitem estimar sua parcela. Os adaptadores inicial, treinado sobre o resíduo e convertido para a base original chegam em um arquivo `.tar.gz` verificado por SHA-256. As predições, os logs e os saldos ficam fora do Git.

Na sessão existente, a transferência do adaptador usa um único comando SSH. Se o comando falhar ou o hash divergir, o lançador tenta recompor o arquivo pelas partes da API enquanto houver orçamento. O arquivo final aparece no disco depois da verificação. O diagnóstico do canal fica em `ssh-download.log` na pasta privada da rodada.

O treinador usa os alvos e a revisão de `configs/mlx/`. A inicialização PiSSA usa SVD completa em BF16. O Run 2 quantiza o resíduo em NF4 com quantização dupla e treina o adaptador por 125 atualizações com acumulação de 16 lotes. A inspeção e as métricas são gravadas em `config-efetiva.json`, `predicoes-valid.jsonl` e `metricas.json`.
