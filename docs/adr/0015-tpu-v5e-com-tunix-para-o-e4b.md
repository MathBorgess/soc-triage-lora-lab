---
status: accepted
---

# O E4B passa a treinar na TPU v5e-1 com o Tunix, se o teste de pré-quantização passar

Em 30/11/2026, o responsável pelo estudo pediu para usar as TPUs do Colab no lugar das GPUs e
aceitou as recomendações da rodada 13. Desde 22/11, as GPUs grandes respondem `503` com
frequência. No teste de 30/11, a V5E1 alocou em 3 de 10 tentativas, e a V6E1 em nenhuma
(`colab/tpu/README.md`).

## Decisão

- **Teste de pré-quantização.**
  - O E4B é carregado e quantizado em NF4 na RAM da VM, e só os pesos quantizados vão à TPU.
  - Um teste único na V5E1, com teto de 3 unidades, decide a plataforma.
- **Plataforma do E4B.**
  - Se o teste passar, o SFT e o RL do E4B rodam no Tunix (JAX), na V5E1. O TRL na L4 vira só
    alternativa.
  - Os números oficiais saem todos de uma só plataforma.
  - Se o teste falhar, tudo continua na GPU, como no ADR 0005.
- **Algoritmo.** O RL do E4B usa o DAPO, que o Tunix já traz (emenda 10 do ADR 0005).
- **Ablação na TPU.** O 4 bits passa a ser o NF4 do Qwix, e o PiSSA sai, porque o Qwix não o
  oferece. O artigo declara as duas mudanças. O PiSSA não é um dos fatores da ablação.
- **MoE.** O 26B-A4B fica na GPU e só é testado se uma A100 for alocada (emenda de 30/11 do
  ADR 0014).

## Fatos conferidos em 30/11/2026

- **Runtime de TPU do Colab:**
  - Python 3.13.18, jax 0.11.2, libtpu 0.0.50;
  - 48 GB de RAM e 226 GB de disco;
  - V5E1 com 15,75 GiB de HBM, a 3,26 unidades por hora.
- **Instalação do Tunix.**
  - O `google-tunix` 0.1.8 do PyPI exige `jax<0.11.1` e não instala.
  - O Tunix do GitHub, no commit `d6adddf`, instala com o Flax 0.12.12 e o Qwix 0.1.10.
- **Falta de memória.**
  - O Tunix carrega o E4B em BF16 na TPU, ocupando 14,0 GiB.
  - A quantização NF4 do Qwix pede mais 1,56 GB e falha.
  - O Qwix substitui o peso original pelo quantizado (`create_quantized_param`). Por isso,
    quantizar fora da TPU reduz a memória.
- **Algoritmos do Tunix.** Ele oferece `grpo`, `drgrpo`, `gspo-token`, `ppo` e `dapo`. Não tem
  SAPO.
- **Agentes.** Ele treina agentes com várias chamadas de ferramenta no Gemma 4.

## Considered Options

- **Manter tudo na GPU.** Rejeitada pelo responsável enquanto as GPUs seguirem escassas. Volta a
  valer se o teste falhar.
- **Esperar a V6E1, de 32 GB.** Rejeitada. Ela não alocou em nenhuma tentativa.
- **Escrever o SAPO no Tunix.** Rejeitada. O E4B é denso, e o DAPO já vem pronto.

## Consequences

- O RL na TPU troca o `GRPOTrainer` do TRL pelo pipeline agêntico do Tunix. O Ambiente de treino
  e as Ferramentas de leitura precisam de um adaptador para as interfaces do Tunix.
- O AGENTS.md só muda a matriz de ablação depois que o teste passar.
- Se a V5E1 voltar a faltar, a plataforma oficial não muda no meio de uma comparação. As rodadas
  esperam a máquina.
