# Aquecimento supervisionado para o smoke DAPO

Use esta rodada de uma época se o smoke DAPO direto nos episódios curados mostrar grupos sem variação de recompensa e gradiente nulo. Confira antes a máscara, o limite de geração e a execução das ferramentas. Se o smoke já tem variação de recompensa e gradiente, preserve o resultado desse braço. A decisão de iniciar a L4 e o teto de unidades pertencem ao responsável pela rodada.

O aquecimento parte do decodificador `google/gemma-4-E4B-it`, revisão `4ecc2ba63bcac23ba4a767fc87025b1450f84c9c`, com base NF4, quantização dupla e cálculo BF16 nativo da L4. As 258 projeções textuais recebem LoRA com rank 16, alpha 32 e dropout zero. O otimizador AdamW usa LR constante de `1e-4`, decaimento zero e corte da norma do gradiente em 1. Uma época consome os 21 exemplos em ordem embaralhada com seed 42. Os microbatches têm uma trajetória, com acumulação de três e sete atualizações. Cada atualização calcula a média da perda sobre todos os tokens supervisionados de seus três exemplos.

## Entrada e máscaras

Separe `train.jsonl` e `manifesto.json` do lote oficial `guardiao-v2-oficial-r01`. O entrypoint confere o SHA-256 integral de ambos, o split, o estado oficial e a identidade dos 21 exemplos. Ele lê somente esses dois arquivos. O template nativo declara as duas Ferramentas de leitura da Modalidade, com `enable_thinking=False`. A janela de 4.096 tokens comporta a trajetória mais longa do treino, com 3.847 tokens.

| Tipo de token | Total na época | Entra na loss |
| --- | ---: | --- |
| Instrução, catálogo e Recorte | 45.794 | Não |
| Chamadas do assistente, incluindo o pedido de resposta | 305 | Sim |
| Observações do Ambiente | 3.316 | Não |
| Relato e fim do turno | 9.147 | Sim |
| Quebra de linha após o fim do turno | 21 | Não |
| Total | 58.583 | 9.452 |

Cinco das 21 trajetórias têm chamadas, nove ao todo. A loss usa as posições causais que predizem os tokens do assistente. As observações mascaradas continuam disponíveis como contexto para o Relato.

## Execução

Para conferir as máscaras em CPU, aponte `DADOS_V2` para o diretório local da edição oficial e `TOKENIZER_E4B` para o snapshot pinado. O modo de inspeção imprime contagens e não inicializa o modelo.

```sh
PYTHONPATH=src HF_HUB_OFFLINE=1 python colab/sft/aquecimento_v2.py \
  --treino "$DADOS_V2/train.jsonl" --manifesto "$DADOS_V2/manifesto.json" \
  --tokenizer-local "$TOKENIZER_E4B" --inspecionar

SOC_V2_DATASET="$DADOS_V2" SOC_V2_TOKENIZER="$TOKENIZER_E4B" \
  PYTHONPATH=src HF_HUB_OFFLINE=1 python -m pytest -q tests/test_aquecimento_sft_v2.py
```

Na L4, use as versões do ambiente `colab/requirements-hf.txt` e uma pasta de saída nova. O lançador da sessão faz a medição do saldo e controla o ciclo da VM.

```sh
PYTHONPATH=src python colab/sft/aquecimento_v2.py \
  --treino "$DADOS_V2/train.jsonl" --manifesto "$DADOS_V2/manifesto.json" \
  --saida "$RESULTADO_SFT"
```

O diretório `adaptador/` guarda os 516 fatores BF16, com 34.881.536 parâmetros e aproximadamente 69,8 MB de pesos antes dos cabeçalhos do formato. `config-efetiva.json` identifica base, revisão, dados, hiperparâmetros e versões. `metricas.json` registra NLL de treino, norma do gradiente por atualização, duração, pico de memória CUDA e hashes do adaptador final. Esses números medem o procedimento de ajuste. A validação e o teste ficam fora deste aquecimento.

O Run 2 do contrato v1 mediu 530,4 tokens de entrada por segundo na L4. Nessa vazão, 58.583 tokens corresponderiam a 110 segundos ou 0,07 unidade a 2,33 unidades/hora **somente para o treino**. A rodada v2 usa sequências maiores e outro cálculo da loss. A estimativa extrapola o Run 2 e exclui alocação, instalação, carga de pesos e transferência. A cobrança real deve vir da sessão.

## Inicialização do DAPO

Depois de uma execução supervisionada concluída, passe a pasta da rodada ao smoke DAPO. O carregador confere os dois hashes PEFT e a revisão da base, reabre os fatores como treináveis e registra o SHA do adaptador. O comando abaixo exige autorização de execução e os mesmos episódios privados usados no braço DAPO direto.

```sh
PYTHONPATH=src python colab/rl/00_smoke_dapo.py --saida "$RESULTADO_DAPO" \
  --passos 3 --treino-aprovado "$EPISODIOS/treino-aprovado.jsonl" \
  --adaptador-sft "$RESULTADO_SFT"
```

Para comparar as inicializações, mantenha o catálogo, os episódios, os seeds, os pesos de custo e os limites de geração iguais nas duas execuções de DAPO. A revisão do worker usa as mesmas duas ferramentas por Modalidade e conserva o CR dos dados nativos ao conferir os hashes. O replay do episódio SSH requer 1.274 tokens de continuação, sendo 657 gerados e 617 fornecidos pelo Ambiente.

O teste em CPU compara a loss esparsa e cada gradiente do LoRA com a entropia cruzada integral em um Gemma 4 reduzido. Também percorre uma atualização e a gravação/recarga do adaptador. A inspeção da configuração E4B usa parâmetros no dispositivo `meta` para conferir a geometria sem carregar o checkpoint completo.

## Lançador da sessão existente

O modo `aquecimento-dapo` envia a lista fechada de três arquivos de dados. São os 21 alvos oficiais de treino, o manifesto de sua edição e os dois episódios privados de treino. Antes do envio, confere os hashes da curadoria. A VM confere o hash do pacote recebido antes de abrir o arquivo. O lançador identifica a L4 pelo endpoint do alias e mede o prazo e o saldo do Colab durante o trabalho.

Quando o smoke direto justificar o aquecimento e o responsável aprovar o teto, use o comando abaixo no Mac. Defina `TETO_UNIDADES` com o valor aprovado para a operação completa, incluindo a instalação, as duas etapas e as transferências. `RESULTADOS` deve ficar fora do Git ou em uma pasta ignorada, como `runs/`. O comando usa o alias e o arquivo de configuração da sessão já existente.

```sh
: "${TETO_UNIDADES:?Informe o teto autorizado para as duas etapas}"
export TETO_UNIDADES
bash colab/sft/01_rodar_sft.sh aquecimento-dapo \
  --dados "$DADOS_V2" --episodios "$EPISODIOS/treino-aprovado.jsonl" \
  --runs "$RESULTADOS" --sessao-existente "$SESSAO_L4" --config-colab "$CONFIG_COLAB"
```

O comando encerra a L4 ao terminar ou ao interromper a rodada. Se houver autorização para manter a sessão disponível entre experimentos, acrescente `--preservar-sessao`. O custo da VM continua enquanto ela estiver alocada. O saldo observado pelo CLI agrega as sessões da conta e pode atualizar em degraus. O controlador combina a queda observada com a tarifa temporal e reserva tempo para coleta e encerramento.

O adaptador é recolhido assim que o smoke começa. A pasta local da rodada recebe `aquecimento/` com as métricas e os fatores, o arquivo de transporte `adaptadores.tar.gz` com seu SHA-256 e os resultados de DAPO na raiz. Se a segunda etapa falhar, o lançador tenta recuperar o adaptador já fechado e as métricas parciais antes de aplicar a opção de encerramento da sessão.

Para retomar apenas o DAPO depois de recolher um SFT concluído, passe a pasta
`aquecimento/` em `--origem-aquecimento` e a pasta dos episódios aprovados em
`--dados`. Defina `TETO_UNIDADES` com o orçamento que sobrou da primeira tentativa.
O lançador envia o pacote em partes e confere seu SHA-256 antes de abrir na L4.
O worker resolve os nomes compactados pelo PEFT e exige o conjunto exato de projeções.

```sh
bash colab/sft/01_rodar_sft.sh dapo-smoke \
  --dados "$EPISODIOS" --origem-aquecimento "$RESULTADO_SFT" \
  --runs "$RESULTADOS" --sessao-existente "$SESSAO_L4" --config-colab "$CONFIG_COLAB"
```
