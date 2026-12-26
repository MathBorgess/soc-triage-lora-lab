#!/usr/bin/env bash
# Entrada desacoplada. O diretório da VM é exclusivo desta execução.
set -euo pipefail
cd "$(dirname "$0")"
if [[ ${1:-} == --lancar || ${1:-} == --parar ]]; then
  exec 8>.disparo.lock
  flock -w 5 -x 8
  rodada=${PWD##*/}
  [[ "$rodada" =~ ^sft-(smoke|run2|run0|run2-bf16|recuperar-bf16|dapo-smoke|aquecimento-dapo)-[0-9a-f]{12}$ ]]
  if [[ $1 == --lancar ]]; then
    [[ ! -e .encerrar && ! -e grupo.pid ]] || exit 0
    [[ $2 =~ ^[0-9]+$ ]]
    segundos=$(( $2 - $(date +%s) ))
    (( segundos > 0 )) || exit 70
    shift 2
    # KILL atinge até filhos que ignoram TERM quando o shell principal já está terminando.
    SFT_RODADA="$rodada" setsid nohup timeout --signal=KILL "${segundos}s" \
      bash "$PWD/na_vm.sh" "$@" 8>&- >>vm.log 2>&1 </dev/null &
    echo "$!" > grupo.pid
    exit 0
  fi
  touch .encerrar
  [[ -s grupo.pid ]] || exit 0
  grupo=$(cat grupo.pid)
  [[ "$grupo" =~ ^[1-9][0-9]*$ && "$grupo" != 1 ]]
  ativos() { ps -eo pid=,pgid=,stat= | awk -v g="$grupo" '$2==g && $3 !~ /^Z/ {print $1}'; }
  for sinal in TERM KILL; do
    pids=$(ativos)
    [[ -n "$pids" ]] || exit 0
    # Um PGID reciclado ou alheio nunca autoriza sinal. Confira a marca em um membro vivo.
    proprio=0
    for pid in $pids; do
      if [[ -r /proc/$pid/environ ]] && grep -zFxq "SFT_RODADA=$rodada" "/proc/$pid/environ"; then proprio=1; break; fi
    done
    [[ "$proprio" == 1 ]] || { [[ -z "$(ativos)" ]] && exit 0; exit 68; }
    kill -s "$sinal" -- "-$grupo" || { [[ -z "$(ativos)" ]] && exit 0; exit 69; }
    sleep 2
  done
  [[ -z "$(ativos)" ]]
  exit
fi
[[ ! -e .encerrar ]] || exit 0
mkdir .iniciado 2>/dev/null || exit 0
mkdir -p saida
trap 'echo "$?" > retorno.tmp; mv retorno.tmp retorno' EXIT
estado() { echo "$*" > etapa.tmp && mv etapa.tmp etapa; }
modo=$1
shift
if [[ $modo == recuperar-bf16 ]]; then export HF_HUB_DISABLE_IMPLICIT_TOKEN=1; fi
case "$modo" in
  run0|run2-bf16|recuperar-bf16)
    [[ $# == 0 && -s dados/valid.jsonl && ! -e dados/train.jsonl && ! -e dados/test.jsonl ]] || exit 64
    ;;
  aquecimento-dapo) [[ $# == 0 && -s dados/train.jsonl && -s dados/manifesto.json && -s dados/treino-aprovado.jsonl && ! -e dados/valid.jsonl && ! -e dados/test.jsonl ]] || exit 64 ;;
  dapo-smoke) [[ $# == 0 && ! -e dados/test.jsonl && ! -e dados/valid.jsonl ]] || exit 64 ;;
  smoke|run2) ;;
  *) exit 64 ;;
esac
estado instalacao
presets=(presets/*.yaml)
[[ ${#presets[@]} == 1 && -f "${presets[0]}" ]]
if [[ -n ${SFT_RODADA:-} ]]; then
  python -m venv --without-pip --system-site-packages "$PWD/.venv"
  # Use o Python do notebook para aquecer o cache compartilhado durante a instalação no venv.
  python - "${presets[0]}" <<'PY' >>vm.log 2>&1 &
import sys
import yaml
from huggingface_hub import snapshot_download

with open(sys.argv[1]) as f:
    preset = yaml.safe_load(f)
snapshot_download(
    repo_id=preset["pissa_source_model"],
    revision=preset["pissa_source_revision"],
    allow_patterns=[
        "config.json", "generation_config.json", "tokenizer.json", "tokenizer_config.json",
        "special_tokens_map.json", "chat_template*.jinja", "chat_templates/*.jinja",
        "model*.safetensors", "model*.safetensors.index.json",
    ],
    token=False,
)
PY
  busca=$!
  export PATH="$PWD/.venv/bin:$PATH"
fi
instalacao=0
python -m pip install --disable-pip-version-check -q -r requirements-hf.txt || instalacao=$?
if [[ -n ${busca:-} ]]; then
  if (( instalacao != 0 )); then kill "$busca" 2>/dev/null || true; fi
  busca_rc=0
  wait "$busca" || busca_rc=$?
  (( instalacao == 0 )) || exit "$instalacao"
  (( busca_rc == 0 )) || exit "$busca_rc"
fi
(( instalacao == 0 )) || exit "$instalacao"
gpu=$(nvidia-smi --query-gpu=name --format=csv,noheader)
[[ "$gpu" == *L4* ]]
export PYTHONPATH="$PWD/src"
if [[ $modo == recuperar-bf16 ]]; then
  estado recuperando_adaptador
  adaptador=$(python recuperacao.py baixar adaptador-publicado)
  set -- --adaptador "$adaptador" --recuperacao plano-recuperacao.json
  modo=run2-bf16
elif [[ $modo == run2-bf16 ]]; then
  estado conferindo_adaptador
  adaptador=$(python3 lancador.py conferir-adaptador)
  set -- --adaptador "$adaptador"
fi
if [[ $modo == run0 || $modo == run2-bf16 ]]; then estado avaliacao; else estado treino; fi
if [[ $modo == aquecimento-dapo ]]; then
  estado aquecimento
  python -u colab/sft/aquecimento_v2.py --treino dados/train.jsonl --manifesto dados/manifesto.json --saida saida/aquecimento
  tar -czf adaptadores.tar.gz -C saida aquecimento/config-efetiva.json aquecimento/metricas.json \
    aquecimento/adaptador/adapter_config.json aquecimento/adaptador/adapter_model.safetensors
  split -b 12M -d -a 4 adaptadores.tar.gz adaptador-parte-
  ls adaptador-parte-* > partes.txt
  sha256sum adaptadores.tar.gz > adaptadores.sha256.tmp
  mv adaptadores.sha256.tmp adaptadores.sha256
fi
if [[ $modo == dapo-smoke || $modo == aquecimento-dapo ]]; then
  estado dapo
  opcoes=(--saida saida --passos 3)
  if [[ -f dados/treino-aprovado.jsonl ]]; then opcoes+=(--treino-aprovado dados/treino-aprovado.jsonl); fi
  if [[ $modo == aquecimento-dapo ]]; then opcoes+=(--adaptador-sft saida/aquecimento); fi
  if [[ -d aquecimento-recolhido ]]; then opcoes+=(--adaptador-sft aquecimento-recolhido); fi
  python -u colab/rl/00_smoke_dapo.py "${opcoes[@]}"
  (cd saida && sha256sum metricas.json config-efetiva.json episodios.jsonl) > resultados.sha256
  exit 0
fi
resultado=0
python -u 00_sft_peft.py --modo "$modo" --preset "${presets[0]}" --dados dados --saida saida "$@" || resultado=$?
estado empacotando
if [[ $modo == run0 || $modo == run2-bf16 ]]; then
  (( resultado == 0 )) || exit "$resultado"
  [[ ! -e saida/adaptadores ]] || exit 65
  arquivos=(metricas.json config-efetiva.json predicoes-valid.jsonl)
  for nome in "${arquivos[@]}"; do [[ -s saida/$nome ]] || exit 65; done
  (cd saida && sha256sum "${arquivos[@]}") > resultados.sha256
  exit 0
fi
if [[ -d saida/adaptadores ]]; then
  tar -czf adaptadores.tar.gz -C saida adaptadores
  # Arquivos pequenos cabem nas transferências pela API de conteúdo do notebook.
  split -b 12M -d -a 4 adaptadores.tar.gz adaptador-parte-
  sha256sum adaptadores.tar.gz > adaptadores.sha256
  ls adaptador-parte-* > partes.txt
fi
if [[ "$resultado" == 0 ]]; then
  test -s saida/metricas.json && test -s saida/config-efetiva.json && test -s saida/predicoes-valid.jsonl && test -s partes.txt || exit 65
fi
exit "$resultado"
