#!/usr/bin/env bash
# Roda o teste de SFT numa VM de TPU do Colab e sempre encerra a VM no fim.
# Uso: colab/tpu/01_rodar_teste_tpu.sh <V6E1|V5E1> <amostra.jsonl> <pasta-de-saida>
# Variáveis opcionais: MODOS (padrão "qlora lora-bf16"), EXTRA (argumentos do teste),
# TETO_UNIDADES (encerra a VM antes de passar desse total) e MAX_CONSULTAS (consultas de 60 s).
set -uo pipefail

TPU="$1"
AMOSTRA="$2"
SAIDA="$3"
MODOS="${MODOS:-qlora lora-bf16}"
EXTRA="${EXTRA:-}"
TETO_UNIDADES="${TETO_UNIDADES:-5}"
MAX_CONSULTAS="${MAX_CONSULTAS:-75}"
SESSAO="teste-tpu"
AQUI="$(cd "$(dirname "$0")" && pwd)"

mkdir -p "$SAIDA"
log() { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }
executar() { echo "$1" | timeout 150 colab exec -s "$SESSAO" --timeout 120; }

encerrar() {
  log "baixando resultados"
  for arquivo in estado.txt vm-antes.txt instalacao.log download.log vm.log; do
    colab download -s "$SESSAO" "/content/$arquivo" "$SAIDA/$arquivo" > /dev/null 2>&1 \
      || log "sem $arquivo"
  done
  for modo in $MODOS; do
    for extensao in json log; do
      colab download -s "$SESSAO" "/content/$modo.$extensao" "$SAIDA/$modo.$extensao" \
        > /dev/null 2>&1 || log "sem $modo.$extensao"
    done
  done
  log "encerrando a sessão $SESSAO"
  colab stop -s "$SESSAO" || true
  colab usage | tee "$SAIDA/usage-depois.txt"
  colab sessions | tee "$SAIDA/sessoes-depois.txt"
}

colab usage | tee "$SAIDA/usage-antes.txt"
log "alocando a TPU $TPU"
if ! timeout 600 colab new -s "$SESSAO" --tpu "$TPU"; then
  log "falha ao alocar $TPU"
  colab sessions | tee "$SAIDA/sessoes-depois.txt"
  exit 2
fi
trap encerrar EXIT
trap 'exit 143' TERM INT

colab usage | tee "$SAIDA/usage-com-vm.txt"
INICIO_VM=$(date +%s)
taxa=$(sed -n 's/^Usage rate: \([0-9.]*\)\/hr.*/\1/p' "$SAIDA/usage-com-vm.txt" | head -1)
LIMITE_S=$(python3 -c "t=float('${taxa:-0}' or 0); print(int(${TETO_UNIDADES}/t*3600-300) if t > 0 else 2400)")
log "taxa ${taxa:-?}/h; teto de $TETO_UNIDADES unidades; limite de $LIMITE_S s" | tee -a "$SAIDA/progresso.txt"

colab upload -s "$SESSAO" "$AQUI/00_teste_tpu.py" /content/00_teste_tpu.py
colab upload -s "$SESSAO" "$AQUI/02_teste_na_vm.sh" /content/02_teste_na_vm.sh
colab upload -s "$SESSAO" "$AQUI/requirements-tpu.txt" /content/requirements.txt
colab upload -s "$SESSAO" "$AMOSTRA" /content/amostra.jsonl

iniciado=0
for tentativa in 1 2 3; do
  log "iniciando o trabalho desacoplado na VM (tentativa $tentativa)"
  executar "!setsid nohup bash /content/02_teste_na_vm.sh '$MODOS' '$EXTRA' > /content/vm.log 2>&1 < /dev/null &" \
    || log "o disparo perdeu a conexão"
  sleep 20
  if executar "!test -d /content/.iniciado && echo INICIADO" 2>&1 | grep -q INICIADO; then
    iniciado=1
    break
  fi
done
if [ "$iniciado" != "1" ]; then
  log "o trabalho não iniciou na VM"
  exit 3
fi

falhas=0
sem_estado=0
for _ in $(seq 1 "$MAX_CONSULTAS"); do
  sleep 60
  if [ $(($(date +%s) - INICIO_VM)) -ge "$LIMITE_S" ]; then
    log "teto de $TETO_UNIDADES unidades atingido; encerrando" | tee -a "$SAIDA/progresso.txt"
    break
  fi
  if ! estado=$(executar "!tail -n 2 /content/estado.txt; free -m | sed -n 2p" 2>&1); then
    falhas=$((falhas + 1))
    log "consulta falhou ($falhas)"
    [ "$falhas" -ge 5 ] && break
    continue
  fi
  falhas=0
  log "$(echo "$estado" | tr '\n' ' ' | cut -c1-300)" | tee -a "$SAIDA/progresso.txt"
  case "$estado" in
    *"No such file"*)
      sem_estado=$((sem_estado + 1))
      if [ "$sem_estado" -ge 3 ]; then
        log "sem andamento na VM; abortando"
        break
      fi
      ;;
    *) sem_estado=0 ;;
  esac
  case "$estado" in *FIM*) break ;; esac
done
log "fim das consultas"
