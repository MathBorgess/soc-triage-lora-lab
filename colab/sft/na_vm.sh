#!/usr/bin/env bash
# Entrada desacoplada. O diretório da VM é exclusivo desta execução.
set -euo pipefail
cd /content/sft
mkdir .iniciado 2>/dev/null || exit 0
mkdir -p saida
trap 'echo "$?" > retorno.tmp; mv retorno.tmp retorno' EXIT
estado() { echo "$*" > etapa.tmp && mv etapa.tmp etapa; }
estado instalacao
python -m pip install --disable-pip-version-check -q -r requirements-hf.txt
gpu=$(nvidia-smi --query-gpu=name --format=csv,noheader)
[[ "$gpu" == *L4* ]]
modo=$1
shift
estado treino
export PYTHONPATH=/content/sft/src
treino=0
presets=(presets/*.yaml)
[[ ${#presets[@]} == 1 && -f "${presets[0]}" ]]
python -u 00_sft_peft.py --modo "$modo" --preset "${presets[0]}" --dados dados --saida saida "$@" || treino=$?
estado empacotando
if [[ -d saida/adaptadores ]]; then
  tar -czf adaptadores.tar.gz -C saida adaptadores
  # Arquivos pequenos cabem nas transferências pela API de conteúdo do notebook.
  split -b 12M -d -a 4 adaptadores.tar.gz adaptador-parte-
  sha256sum adaptadores.tar.gz > adaptadores.sha256
  ls adaptador-parte-* > partes.txt
fi
if [[ "$treino" == 0 ]]; then
  test -s saida/metricas.json && test -s saida/config-efetiva.json && test -s saida/predicoes-valid.jsonl && test -s partes.txt || exit 65
fi
exit "$treino"
