#!/usr/bin/env bash
# Roda na VM de TPU do Colab, desacoplado do terminal: instala o Tunix, baixa o E4B e roda os modos.
# O andamento fica em /content/estado.txt. Uso (na VM): bash 02_teste_na_vm.sh "<modos>" "<extra>"
set -uo pipefail

MODOS="$1"
EXTRA="${2:-}"
MODELO="google/gemma-4-E4B-it"
REVISAO="4ecc2ba63bcac23ba4a767fc87025b1450f84c9c"

estado() { printf '%s %s\n' "$(date -u +%H:%M:%S)" "$*" >> /content/estado.txt; }

if ! mkdir /content/.iniciado 2> /dev/null; then
  exit 0
fi

estado "conferindo a VM"
{
  python -V
  ls /dev/accel* /dev/vfio 2>&1 | head
  free -m
  df -h /content
  pip list 2>/dev/null | grep -i -E "^(jax|jaxlib|libtpu|flax|torch|torch_xla|transformers) "
} > /content/vm-antes.txt 2>&1

estado "instalando"
pip install -q -r /content/requirements.txt > /content/instalacao.log 2>&1
pip list 2>/dev/null | grep -i -E "^(jax|jaxlib|libtpu|flax|qwix|google-tunix|optax|transformers) " >> /content/instalacao.log
# Sem a stack, para antes de baixar o modelo e gastar unidades.
if ! python -c "import jax, qwix, tunix; print(jax.devices())" >> /content/instalacao.log 2>&1; then
  estado "falha na instalação"
  estado "FIM"
  exit 0
fi

estado "baixando o modelo"
if ! python -c "from huggingface_hub import snapshot_download as s; print(s('$MODELO', revision='$REVISAO', local_dir='/content/e4b'))" \
  > /content/download.log 2>&1; then
  estado "falha no download"
fi

for modo in $MODOS; do
  estado "modo $modo"
  python /content/00_teste_tpu.py --modo "$modo" --modelo-dir /content/e4b \
    --dados /content/amostra.jsonl --saida "/content/$modo.json" $EXTRA > "/content/$modo.log" 2>&1
  estado "modo $modo terminou com código $?"
done
estado "FIM"
