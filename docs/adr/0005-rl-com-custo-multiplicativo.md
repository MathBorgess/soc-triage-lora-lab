---
status: accepted
---

# O Guardião aprende quando investigar por RL com custo multiplicativo

Em 26/11/2026, o responsável pelo estudo aceitou o desenho do RL do Guardião com Ferramentas de
leitura (ADR 0004). A base está na [revisão 03](../pesquisa/03-rl-ferramentas-e-medicao.md).

## Decisão

**Recompensa.**

- **Gate:** o Relato precisa ser JSON válido no contrato v2, e toda Evidência precisa estar
  literalmente no Recorte ou numa resposta que as ferramentas realmente devolveram no episódio.
  Sem isso, a recompensa é −1.
- **Acerto:** a utilidade vem de uma Matriz de custo pré-registrada. Perder um malicious é o erro
  mais caro. `suspicious` custa menos que um erro completo, mas nunca zero.
- **Custo de investigação:** só multiplica a recompensa de Relatos corretos, com fator entre 0,5
  e 1. Os tokens contados são só os que o modelo gera.
- **Chamada desnecessária:** definida por regra. Conta a chamada duplicada, inválida ou fora da
  janela permitida, e a que passa do mínimo de chamadas visto entre os Relatos corretos do mesmo
  Recorte.
- **Busca vazia:** uma resposta de ferramenta sem linhas nunca serve como Evidência de benigno.
- **Pré-registro:** a Matriz de custo e 2 ou 3 razões entre o custo de um malicious perdido e o
  de um Falso positivo são fixadas antes do primeiro treino.

**Fronteira de custo.** Uma única política recebe o Peso de custo no prompt, sorteado a cada
episódio do treino. Na avaliação, o Peso de custo varia para traçar a fronteira inteira. Duas ou
três políticas de peso fixo servem para conferir a política condicionada.

**Algoritmo.** Dr. GRPO ou DAPO, nunca o GRPO original. As respostas das ferramentas ficam fora
da loss. Grupos sem variância de recompensa são descartados. O KL fica pequeno e entra só como
ablação. Cada Recorte gera 8 trajetórias.

**Stack.**

- No Mac, com MLX: Ambiente de treino, recompensas, Comparadores, SFT de partida e um piloto de
  turno único.
- No Colab L4, com TRL e vLLM: o GRPO com várias chamadas por episódio. O código fica em
  `colab/`. Esta decisão vale como a implementação aprovada que o AGENTS.md exige para a stack
  do Colab.

**Comparadores.** Com o mesmo custo de investigação, o Guardião treinado por RL precisa superar:

1. o Guardião sem ferramentas;
2. o Direct-Prompt com até 3 chamadas;
3. um controlador externo sem treino, no estilo do HESP;
4. regras ou TF-IDF;
5. a mesma receita de RL com recompensa embaralhada.

**Calibração.** O Risco de falso positivo continua um enum. A calibração dele é medida na
validação. Um calibrador separado fica fora do escopo e entra como limitação declarada.

## Considered Options

- **Custo de chamadas aditivo.** Rejeitada. Colapsa: o modelo aprende a cortar chamadas sem
  acertar (OTC e L1, notas F-15 e F-16).
- **Sem custo de investigação.** Rejeitada. O uso de ferramenta cresce durante o treino até
  quase toda pergunta (ReSearch e ReTool, F-9 e F-11).
- **Uma política por Peso de custo.** Rejeitada. Multiplica o custo de treino, e a política
  condicionada cobre a fronteira inteira (F-16).
- **GRPO original.** Rejeitada. Alonga as respostas erradas (F-3, F-4).
- **RL com várias chamadas no MLX.** Rejeitada. O `mlx-lm-lora` 5.10.2 só faz GRPO de turno
  único, e uma época levaria de 3 a 5 dias no M1 Max, contra 7 a 8 h estimadas numa L4.
- **Calibrador separado.** Adiada. Seria outro modelo a treinar, assinar e auditar.

## Consequences

- O primeiro treino de RL espera o pré-registro da Matriz de custo.
- O diretório `colab/` passa a existir, com dependências próprias. `bitsandbytes`, `unsloth` e
  CUDA continuam fora do projeto principal.
- O treino consome unidades de computação do plano do Colab. Comprar unidades extras é um gasto
  e exige aprovação.
- Uma Matriz de custo mal calibrada pode levar o modelo a responder `suspicious` para tudo
  (F-21). A distribuição dos Vereditos é acompanhada em cada checkpoint.
- O controle com recompensa embaralhada separa o ganho da recompensa do ganho de formato (F-7).
- O Runtime agêntico precisa passar o Peso de custo ao Guardião também em produção.

## Emenda de 26/11/2026: orçamento e uso do Colab

- O teto é o saldo de unidades de computação do plano do Colab do responsável.
- A ordem de execução é:
  1. um piloto curto, para medir a vazão e o consumo reais;
  2. a política condicionada ao Peso de custo;
  3. o controle com recompensa embaralhada;
  4. as políticas de peso fixo, só se sobrar saldo.
- O treino grava checkpoints no Drive a cada cerca de 50 passos, porque a sessão pode cair.
- Nenhuma compra de unidades sem aprovação do responsável.
- A GPU padrão é a L4. A A100 40 GB só entra se o Guardião com vLLM não couber nos 24 GB da L4.
  G4 e H100 ficam fora, porque custam mais por trabalho, e a T4 também, porque não tem BF16.
- O Mac faz o SFT, a avaliação e os Comparadores. O Colab faz só o RL. Outras plataformas, como
  o Kaggle, ficam fora enquanto o saldo bastar.
- As sessões usam `colab new`, `colab exec` e `colab stop`. O checkpoint do adaptador sai da VM
  a cada 30 a 60 minutos com `colab download` para `runs/`, fora do Git. O Drive fica como
  reserva manual.
- O Gemini não gera rótulos, Trajetórias, recompensas nem julgamentos que entrem no treino, porque
  os Termos de Serviço do Google proíbem usar conteúdo gerado pela IA deles para desenvolver
  modelos (H-25). Os créditos de Google Cloud e o pré-pagamento da Gemini API não são ativados.
- Os valores, os limites e as alternativas gratuitas estão na nota
  [H](../pesquisa/notas/H-ai-pro-e-custos-de-computacao.md).

## Emenda 2 de 26/11/2026: treino no Colab, Hugging Face e Gemini

Mais tarde no mesmo dia, o responsável mudou três pontos da emenda anterior:

- **Treino.** Todo o treino do Guardião roda no Colab: o SFT e o RL. O Mac fica com o Ambiente
  de treino, as recompensas, a avaliação local e os Comparadores locais. Isso também evita
  converter o adaptador do SFT do MLX para o PEFT antes do RL.
- **Armazenamento.** Datasets e modelos ficam no Hugging Face Hub, fora do Git. A visibilidade
  de cada repositório é decisão do responsável.
- **Gemini e créditos.** O Gemini e os créditos de Google Cloud do AI Pro passam a poder ser
  usados, e os US$ 10 mensais devem ser usados por inteiro. Isso substitui o item da emenda
  anterior que não ativava os créditos. Os termos continuam valendo: os Termos de Serviço do
  Google proíbem usar conteúdo gerado pela IA do Google para desenvolver modelos (H-25), e os
  termos da Gemini API proíbem desenvolver modelos que concorram com o serviço (H-21). A Gemini
  API paga exige conta de faturamento e pré-pagamento mínimo de US$ 5 (H-20). O uso exato fica
  registrado em ADR próprio.

## Emenda 3 de 26/11/2026: A100 nos testes e ablação no Colab

- As duas tentativas de alocar uma L4 receberam "503 Service Unavailable". O responsável decidiu
  seguir os testes na A100 40 GB enquanto a L4 estiver indisponível. A L4 continua sendo a padrão
  quando voltar e quando o modelo couber.
- A primeira tentativa na A100, às 12:24 UTC, também recebeu "503 Service Unavailable". A falha
  coincide com a issue googlecolab/colabtools#6289, aberta por assinantes que perderam acesso a
  L4, A100 e G4 desde cerca de 16/11/2026, sem resposta do Google em 26/11/2026.
- A matriz de ablação também passa para o Colab, com PEFT. O 4-bit passa a ser o NF4 do
  `bitsandbytes`, e o PiSSA vem do PEFT. O MLX fica para smoke tests e inferência local, e os
  smoke runs antigos do MLX deixam de ser comparáveis com as rodadas novas.
- O uso do Gemini está no ADR 0010, e a publicação no Hugging Face está no ADR 0011.

## Emenda 4 de 26/11/2026: o algoritmo é o DAPO

O responsável escolheu o DAPO, que a decisão original deixava como alternativa ao Dr. GRPO. O
DAPO roda no `GRPOTrainer` do TRL 1.19.0, que já implementa:

- a loss por token (`loss_type="dapo"`);
- o corte assimétrico, com `epsilon_high` de 0,28;
- a exclusão das respostas cortadas da loss (`mask_truncated_completions`);
- a ausência de KL (`beta` 0).

O TRL não repõe os grupos sem variância, como faz a amostragem dinâmica do artigo do DAPO. Esses
grupos não contribuem para o gradiente, e a fração deles é registrada em cada passo.

## Emenda 5 de 26/11/2026: a T4 serve para desenvolvimento

Com L4 e A100 indisponíveis, o responsável pediu para seguir numa VM que funcionasse. Só a T4
padrão alocou. O teste de encaixe mostrou que o E4B treina nela com a base em 4 bits (NF4),
cálculo em FP16 e geração pelo transformers, sem vLLM. O pico de memória foi de 14,3 GB de
15,4 GB, sem NaN, com gradiente real e cerca de 50 s por Recorte com 8 respostas curtas.
Os números estão em `colab/README.md`. A T4 não tem BF16 e não cabe o E4B em 16 bits.

## Emenda 6 de 26/11/2026: números oficiais só em BF16

O responsável decidiu que a T4 serve para desenvolver e depurar o pipeline de SFT e RL, com
rodadas curtas. Os números oficiais da ablação e do RL saem todos da mesma GPU com BF16, L4 ou
A100. Misturar T4 em FP16 com A100 em BF16 confundiria precisão e hardware com o efeito da
quantização. A disponibilidade da L4 e da A100 é testada uma vez por dia. Uma tentativa recusada
não gasta unidades.

## Emenda 7 de 26/11/2026: na L4, o RL gera sem vLLM

O teste de encaixe na L4, em BF16, mostrou que o vLLM em modo colocate não cabe junto do treino
em 24 GB: depois de carregar o modelo de treino, sobram 6,9 GB, e os pesos do E4B em BF16 têm
~16 GB. O treino com geração pelo transformers coube: pico de 21,5 GB, cerca de 28 s por Recorte
com 8 respostas curtas, sem NaN. A taxa medida da L4 foi de 2,33 unidades por hora. A
estimativa de 7 a 8 h por época na L4 se mantém para respostas curtas, mas os episódios com
ferramentas precisam ser medidos quando o Ambiente de treino estiver pronto. Os números estão em
`colab/README.md`.

O responsável decidiu que os números oficiais do RL saem da montagem `bf16-hf` na L4, com geração
pelo transformers. O vLLM só volta se uma A100 de 80 GB for alocada.


## Emenda 8 de 29/11/2026: o algoritmo é o SAPO

O responsável trocou o DAPO pelo SAPO (Gao et al., arXiv:2511.20347). Esta emenda substitui a
emenda 4.

- A loss segue a equação 5 do artigo, com τ+ de 1,0 e τ− de 1,05 e normalização por sequência.
  No TRL 1.19.0, é o `loss_type="sapo"`.
- Cada lote de rollout é dividido em 4 mini-lotes, como no artigo. Assim, cada geração alimenta 4
  atualizações, e o portão suave do SAPO passa a atuar.
- Continuam a exclusão das respostas cortadas da loss e a ausência de KL (`beta` 0).
- O comprimento das respostas erradas é registrado a cada passo. Se ele crescer, a agregação muda
  para a normalização por token, e a mudança é declarada no artigo.
- O GSPO fica de fora, para não gastar um segundo treino de RL.

## Emenda 9 de 29/11/2026: o RL usa a base em 4 bits

Com o SFT em QLoRA ([ADR 0013](0013-sft-em-qlora-e-referencia-de-fronteira.md)), o responsável
decidiu que o RL continua sobre a mesma base NF4, com computação em BF16. Assim, o adaptador não
muda de base entre o SFT e o RL.

- Esta emenda substitui a montagem `bf16-hf` da emenda 7 pela `4bit-hf`. Na L4, a `4bit-hf`
  usou 15,5 GB e levou de 65 a 77 s por passo. A `bf16-hf` levou de 54 a 60 s.
- Na emenda 6, "BF16" passa a significar computação em BF16. A comparação entre bases em 16 e em
  4 bits fica no Run 3 da ablação.
- O estudo compara três braços no Teste real: RL sem SFT, só SFT e SFT seguido de RL. As medidas
  são o FPR no conjunto benigno e os malicious perdidos. O OpenSec (Barnes, 2026), em que um
  modelo de 4B treinado direto por RL terminou com 70% de falso positivo, motiva o braço sem SFT.

## Emenda 10 de 30/11/2026: DAPO no E4B

O responsável decidiu voltar ao DAPO no E4B, porque ele é denso, e manter o SAPO só no 26B-A4B,
que é MoE ([ADR 0014](0014-moe-26b-a4b-num-coletor.md)). Esta emenda substitui a emenda 8 no E4B.

- No TRL, o DAPO segue a emenda 4.
- No Tunix, o DAPO é o `algo_variant="dapo"`, que já vem pronto. O Tunix também implementa a
  amostragem dinâmica do artigo do DAPO, que o TRL não tem. Isso ainda precisa ser conferido no
  código antes do primeiro RL.
- Os três braços da emenda 9 continuam: RL sem SFT, só SFT e SFT seguido de RL.
