---
status: accepted
---

# O SFT usa QLoRA no Colab, e o GPT-6 Sol no Daybreak Blue é a Referência de fronteira

Em 29/11/2026, o responsável pelo estudo decidiu três coisas:
- a técnica do SFT do Guardião;
- o modelo de nuvem com que o Guardião se compara;
- os trabalhos da literatura que situam o resultado.

## Decisão

- **SFT no Colab com QLoRA.** O SFT do Gemma 4 E4B no Colab usa QLoRA: a base fica em NF4 do
  `bitsandbytes`, o adaptador é LoRA e a computação é em BF16.
- **SFT no Mac com QDoRA.** No Mac, o treino local usa QDoRA, isto é, DoRA sobre a base
  quantizada do MLX.
- **Sem comparação de técnicas.** O estudo não compara LoRA, QLoRA, DoRA e QDoRA entre si. Os
  números oficiais saem do Colab. O QDoRA do Mac serve para iterar e não entra nas tabelas do
  artigo.
- **Referência de fronteira.** O GPT-6 Sol, pelo Daybreak Blue da OpenAI, é o modelo de nuvem
  mais capaz disponível para trabalho de defesa. Ele roda no Teste real como teto de qualidade.
  O artigo mede quanto dessa qualidade o Guardião alcança, a que custo por alerta e com quanto
  dado saindo da máquina.
- **Trabalhos que situam o resultado:**
  - **Tsegai et al. (ALERT-BENCH e AIDA):** o melhor agente usa o GPT-4.1 na nuvem. O Guardião
    tenta chegar perto com um modelo local.
  - **Khanna et al.:** RL em triagem com 82,6% de acurácia, num MoE de 30B sem ferramentas. O
    Guardião usa um modelo menor, Ferramentas de leitura e outro algoritmo de RL.
  - **OpenSec (Barnes):** RL direto num modelo de 4B terminou com 70% de falso positivo. Esse
    resultado motiva fazer o SFT antes do RL.

## Fatos conferidos em 29/11/2026

- **O Daybreak Blue é um nível de acesso, não um modelo.**
  - Ele dá acesso a modelos gerais de fronteira, com salvaguardas ajustadas para defesa
    autorizada.
  - Só pessoas e organizações aprovadas entram, com verificação de identidade.
  - Desde 01/09/2026, contas individuais precisam de chave de segurança física.
- **Preço da API.** `gpt-6.2-sol` e `gpt-6.1-sol` custam US$ 2 por milhão de tokens de entrada
  e US$ 10 por milhão de tokens de saída. O nome `gpt-6-sol` não aparece na tabela principal de
  preços.
- **Termos da OpenAI.** O OpenAI Services Agreement, em vigor desde 01/01/2026, proíbe usar a
  saída para desenvolver modelos de IA que concorram com os produtos da OpenAI.
- **Khanna et al. medem outra tarefa.**
  - Eles tratam a triagem como classificação binária, malicious ou benign.
  - Os dados são detecções Windows privadas de um SOC comercial.
  - Por isso, os 82,6% não se comparam direto com o Teste real, que tem 4 classes e outras
    Fontes.
- **O ALERT-BENCH não está disponível.** Os dados e o código não foram publicados. Os cenários
  dele, russellmitchell e wardbeck, estão no treino da v12 ([ADR 0007](0007-ambiente-ait-segue-os-splits-da-v12.md)).
- **O MLX aceita QDoRA.** O `mlx-lm` 0.32.2, instalado no projeto, aplica DoRA sobre camadas
  quantizadas (`fine_tune_type: dora`).

## Considered Options

- **Comparar LoRA, QLoRA, DoRA e QDoRA.** Rejeitada pelo responsável. O artigo é sobre o
  Guardião, não sobre a técnica de adaptador.
- **Gemini como única referência de nuvem.** Superada. O GPT-6 Sol no Daybreak Blue é o modelo
  usado para esse tipo de trabalho. O papel do Gemini ([ADR 0010](0010-gemini-so-na-avaliacao.md))
  será revisto na rodada 11.

## Consequences

- **Precisão dos números oficiais.** A emenda 7 do [ADR 0005](0005-rl-com-custo-multiplicativo.md)
  fixava os números oficiais em `bf16-hf`. Com o SFT em QLoRA, ela muda se o RL também usar a base
  NF4. Essa decisão fica para a rodada 11.
- **Acesso e orçamento.** A Referência de fronteira usa API paga. Antes da primeira chamada, o
  responsável:
  - pede o acesso ao Daybreak Blue;
  - aprova o orçamento.

  Nenhuma dessas etapas pode ser feita por um agente.
- **Uso só na avaliação.** A saída da Referência de fronteira nunca entra no treino, como no
  ADR 0010.
- **Dados enviados.** Só Recortes de datasets públicos vão à API. O volume enviado e o custo por
  chamada são registrados em `runs/`.
- **Comparação com Khanna et al.** O artigo reporta a acurácia binária no Teste real, juntando
  malicious com suspicious e benign com expected_admin. Ele declara que os dados e a tarefa são
  diferentes dos de Khanna et al.

## Emenda de 29/11/2026: rodada 11

- **Modelo da Referência de fronteira.** É o `gpt-6-sol`, pelo Daybreak, que é o acesso do
  responsável.
  - Ele custa US$ 2 por milhão de tokens de entrada, US$ 0,20 com cache e US$ 10 por milhão de
    saída.
  - Prompts acima de 272 mil tokens custam o dobro na entrada.
  - O `reasoning.effort` padrão é `medium`. O valor usado é registrado em `runs/`.
  - Esses dados foram conferidos na página do modelo em 29/11/2026.
- **Como a Referência de fronteira roda.** Ela roda dentro do AIDA, com as mesmas 6 Ferramentas
  de leitura do Guardião.
- **Orçamento.** O teto é de US$ 75 para o Teste real, com 3 repetições: 166 × 3 alertas, a cerca
  de US$ 0,10 cada. É uma estimativa, porque os tokens de raciocínio são desconhecidos.
- **Só o GPT na nuvem.** O responsável decidiu usar apenas o GPT, por ser o mais capaz. O Gemini
  sai do estudo, e o [ADR 0010](0010-gemini-so-na-avaliacao.md) fica superado.
- **Reprodução do ALERT-BENCH.**
  - Três estratégias do artigo são reimplementadas: Direct, ReAct e AIDA.
  - Elas rodam com o Gemma E4B sem treino e as 6 Ferramentas de leitura, no Teste real.
  - Self-Refine, CoVe e Self-Consistency ficam de fora, porque foram piores no artigo.
- **Sem meta de 82,6%.** A acurácia binária e a de 4 classes entram como descrição. Os critérios
  de sucesso são três:
  - vencer o Rival;
  - vencer os Comparadores com o mesmo custo de investigação;
  - a fração da qualidade da Referência de fronteira que o Guardião alcança.
- **Ablação.** O Run 3 (BF16) continua, porque é a evidência para a escolha do QLoRA. A frase
  "não precisamos testar os 4 métodos" se refere a LoRA, QLoRA, DoRA e QDoRA.

## Emenda de 29/11/2026: rodada 12

O GPT-6 Sol assume os três usos de nuvem do antigo [ADR 0010](0010-gemini-so-na-avaliacao.md):
- ler o log bruto numa amostra de 50 Recortes do Teste real, como contraste de governança;
- ser o juiz do ExCyTIn-Bench;
- propor moldes de injeção para a Suíte adversarial, que o responsável revisa.

Esses usos têm um teto extra de US$ 25, além dos US$ 75 do Teste real. Nada disso entra no treino.
