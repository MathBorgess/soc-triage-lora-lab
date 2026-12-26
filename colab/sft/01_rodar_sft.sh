#!/usr/bin/env bash
# Usa a L4 pelo CLI e recolhe a execução ao sair, inclusive após interrupção.
set -euo pipefail
umask 077
aqui=$(cd "$(dirname "$0")" && pwd)
if [[ $# -lt 1 || ( "$1" != smoke && "$1" != run2 && "$1" != run0 && "$1" != run2-bf16 && "$1" != recuperar-bf16 && "$1" != dapo-smoke && "$1" != aquecimento-dapo ) ]]; then
  echo "Uso: $0 smoke|run2|run0|run2-bf16|recuperar-bf16|dapo-smoke|aquecimento-dapo [--episodios JSONL] [--dados DIR] --runs DIR [--preset YAML] [--checkpointing] [--origem-run2 DIR] [--origem-aquecimento DIR] [--recuperado DIR] [--sessao-existente NOME --config-colab ARQUIVO [--preservar-sessao]]" >&2
  exit 2
fi
modo=$1
# flock é herdado pela descrição de arquivo aberta no shell até o fim do trap.
lockdir="${TMPDIR:-/tmp}/soc-triage-sft-$(id -u)"
mkdir -p "$lockdir"
exec 9>"$lockdir/l4.lock"
python3 -c 'import fcntl, sys
try:
    fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    sys.exit("Já há um lançador de ablação ativo.")'
# Uma execução tem nome exclusivo mesmo quando reutiliza uma VM.
sessao="sft-${modo}-$(python3 -c 'import uuid; print(uuid.uuid4().hex[:12])')"
saida=$(python3 "$aqui/lancador.py" preparar "$sessao" "$@")
echo "Resultados locais: $saida"
encerrar() {
  codigo=$?
  trap - EXIT
  trap '' INT TERM HUP
  python3 "$aqui/lancador.py" encerrar "$saida" || exit 1
  exit "$codigo"
}
trap encerrar EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP
python3 "$aqui/lancador.py" executar "$saida"
