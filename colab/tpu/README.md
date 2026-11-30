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
