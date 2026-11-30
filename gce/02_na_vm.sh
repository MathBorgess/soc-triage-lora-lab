#!/usr/bin/env bash
# Script de inicialização da VM spot no Compute Engine. Roda como root a cada boot.
# Lê os parâmetros dos metadados, baixa a entrada do bucket, instala a stack, baixa o modelo,
# roda o teste de encaixe e grava tudo em gs://<bucket>/<execucao>/saida/. No fim, desliga a VM;
# o lançador (01_rodar_teste.sh) apaga a VM e o disco.
set -uo pipefail
export HOME=/root

META=http://metadata.google.internal/computeMetadata/v1/instance/attributes
meta() { curl -sf -H "Metadata-Flavor: Google" "$META/$1"; }
BUCKET=$(meta bucket)
EXECUCAO=$(meta execucao)
MODELO_CHAVE=$(meta modelo)
MODOS=$(meta modos)
EXTRA=$(meta extra || true)
MIN_GPU_MIB=$(meta min-gpu-mib || echo 0)
DESTINO="gs://$BUCKET/$EXECUCAO"

mkdir -p /content
cd /content || exit 1
estado() {
  printf '%s %s\n' "$(date -u +%H:%M:%S)" "$*" >> /content/estado.txt
  gcloud storage cp -q /content/estado.txt "$DESTINO/saida/estado.txt" > /dev/null 2>&1 || true
}
enviar() {
  for arquivo in /content/*.json /content/*.log /content/*.txt; do
    [ -f "$arquivo" ] && gcloud storage cp -q "$arquivo" "$DESTINO/saida/" > /dev/null 2>&1
  done
  return 0
}
encerrar() {
  estado "FIM"
  enviar
  shutdown -h now
  exit 0
}

# Um boot repetido (por exemplo, depois de uma manutenção) não roda o trabalho de novo.
if ! mkdir /content/.iniciado 2> /dev/null; then
  exit 0
fi

estado "VM no ar"
for _ in $(seq 1 60); do
  nvidia-smi > /dev/null 2>&1 && break
  sleep 10
done
{
  nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv
  free -m
  df -h /content
} > /content/gpu.txt 2>&1
total_mib=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2> /dev/null | head -1)
if [ "${total_mib:-0}" -lt "$MIN_GPU_MIB" ]; then
  estado "GPU pequena ou ausente: ${total_mib:-0} MiB, mínimo $MIN_GPU_MIB MiB"
  encerrar
fi

estado "baixando a entrada"
if ! gcloud storage cp -q "$DESTINO/entrada/*" /content/ > /content/entrada.log 2>&1; then
  estado "falha ao baixar a entrada"
  encerrar
fi

estado "instalando"
{
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
  uv venv /opt/venv --python 3.12
} > /content/instalacao.log 2>&1
export PATH="$HOME/.local/bin:$PATH"
# shellcheck disable=SC1091
source /opt/venv/bin/activate
if ! uv pip install "torch==2.14.0" -r /content/requirements-hf.txt >> /content/instalacao.log 2>&1; then
  estado "falha na instalação"
  encerrar
fi
python -c "import torch; print(torch.__version__, torch.cuda.is_available())" >> /content/instalacao.log 2>&1
uv pip list 2> /dev/null | grep -E "^(torch|trl|transformers|peft|bitsandbytes) " >> /content/instalacao.log

case "$MODELO_CHAVE" in
  26b-a4b)
    REPO="google/gemma-4-26B-A4B-it"
    REVISAO="4d7ae4984b7db7de8f8457170b3f1a419ee76d52"
    ;;
  *)
    REPO="google/gemma-4-E4B-it"
    REVISAO="4ecc2ba63bcac23ba4a767fc87025b1450f84c9c"
    ;;
esac

estado "baixando o modelo"
if ! python -c "from huggingface_hub import snapshot_download as s; print(s('$REPO', revision='$REVISAO'))" \
  > /content/download.log 2>&1; then
  estado "falha no download"
  encerrar
fi

for modo in $MODOS; do
  estado "montagem $modo"
  # shellcheck disable=SC2086 # EXTRA traz vários argumentos
  python /content/00_teste_de_encaixe.py --modo "$modo" --dados /content/prompts.jsonl \
    --saida "/content/$modo.json" --precisao bf16 --modelo "$MODELO_CHAVE" $EXTRA \
    > "/content/$modo.log" 2>&1
  estado "montagem $modo terminou com código $?"
  enviar
done
encerrar
