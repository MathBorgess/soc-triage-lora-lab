# Teste em TPU do Colab

`01_rodar_teste_tpu.sh` aloca uma TPU de um chip (`V6E1` ou `V5E1`), sobe o teste e roda tudo
desacoplado na VM (`02_teste_na_vm.sh`). No fim, ele baixa os resultados e encerra a VM, sempre
antes de passar de `TETO_UNIDADES`. O teste (`00_teste_tpu.py`) faz cinco coisas:
- carrega o Gemma 4 E4B com o Tunix (JAX);
- aplica QLoRA NF4 pelo Qwix, ou LoRA em BF16;
- treina 20 passos sobre 40 exemplos da v12, com loss só na resposta;
- gera uma saída curta;
- grava memória, tempos e loss.

```bash
MODOS=qlora TETO_UNIDADES=5 colab/tpu/01_rodar_teste_tpu.sh V5E1 runs/<execucao>/amostra.jsonl runs/<execucao>/v5e1
```

## Resultado de 30/11/2026 (00:40 a 01:40 UTC)

**Alocação.**
- A V5E1 alocou em 3 de 10 tentativas, a 3,26 unidades por hora. A V6E1 não alocou em nenhuma.
- As recusas foram `503 Service Unavailable` ou tempo esgotado, e não gastam unidades.
- O issue [#6333](https://github.com/googlecolab/colabtools/issues/6333) relata o mesmo padrão em 27/11: v5e-1 com 88% de sucesso e v6e-1 com 14%.

**Runtime da TPU.**
- Python 3.13.18, jax 0.11.2, libtpu 0.0.50 e transformers 5.22.1.
- 48 GB de RAM, 226 GB de disco e 15,75 GiB de HBM na v5e-1.
- O download do E4B (16 GB) levou cerca de 2 min 20 s.

**Instalação.**
- O `google-tunix` 0.1.8 do PyPI exige `jax<0.11.1` e não instala.
- O Tunix do GitHub (commit `d6adddf`) com o Flax 0.12.12 e o Qwix 0.1.10 instala e enxerga a TPU.

**Memória.**
- O Tunix carrega o E4B em BF16 direto na TPU: 14,0 GiB dos 15,75 GiB.
- Ao quantizar em NF4, o Qwix pede 1,56 GB a mais e falha por falta de memória.
- Pôr `jax.default_device` na CPU não muda onde o carregador grava os pesos.

**Conclusão.**
- Na V5E1, o QLoRA do E4B com o Tunix não cabe como está. Ele exige uma destas saídas:
  - a V6E1, com 32 GB, hoje quase indisponível;
  - quantizar num processo só de CPU (`JAX_PLATFORMS=cpu`) e restaurar os pesos quantizados na TPU, o que ainda não foi implementado.
- O 26B-A4B tem 51,6 GB em BF16 e não cabe em nenhuma TPU de um chip do Colab.

**Custo.** 0,52 unidade nas três VMs alocadas. Os registros estão em `runs/2026-11-29-teste-tpu/`.

## Pré-quantização e remat (30/11/2026, 01:56 a 02:21 UTC)

Na V5E1, carregar e quantizar o modelo na CPU da VM resolve a memória do carregamento. O treino
continua sem caber.

| Rodada | Mudança | Resultado |
| --- | --- | --- |
| `malha-t1` | carga numa malha de CPU e quantização NF4 na RAM (102 s) | o modelo quantizado ocupa **8,81 GiB** na TPU; o passo de treino pede 43,4 GB de temporários |
| `remat-t1` | remat do Tunix ligado na construção | o LoRA não é aplicado (0 parâmetros): o remat roda em `jax.checkpoint`, e os parâmetros que o Qwix cria ali se perdem |
| `decoder-t1` | LoRA aplicado sem remat; remat por camada do decoder ligado depois; cálculo em BF16; lote 1 | LoRA com 33,9 M de parâmetros e modelo com 8,69 GiB; o passo de treino pede **21,8 GB** de temporários, contra 15,75 GiB do chip |

**O que isso mostra.**
- O E4B em QLoRA cabe na V5E1 para inferência, mas não para treinar com 1.024 tokens.
- O Guardião vai precisar de sequências maiores, por causa das chamadas de ferramenta.
- A V6E1, com 32 GB, comportaria cerca de 8,7 + 21,8 GB, com pouca folga, mas não alocou em
  nenhuma tentativa.
- Para caber na V5E1, seria preciso engenharia que este teste não fez, como calcular a loss em
  blocos para não materializar os 262 mil logits do vocabulário.

**Custo total do teste em TPU.** 1,67 unidade, de 590,31 para 588,64.
