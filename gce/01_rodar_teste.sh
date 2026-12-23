#!/usr/bin/env bash
# Sobe uma VM spot no Compute Engine, roda o teste de encaixe e sempre apaga a VM no fim.
# Uso: gce/01_rodar_teste.sh <moe-a100|e4b-l4> [pasta-de-saida]
# Variáveis opcionais:
# - MINUTOS: duração máxima da VM; o Compute Engine apaga a VM ao fim desse prazo.
# - PROMPTS: JSONL de prompts.
# - IMAGEM_FAMILIA: família da imagem de deep learning.
# - DRY_RUN=1: só imprime os comandos.
# Requer gce/.env, criado por gce/00_configurar_gcp.sh.
set -uo pipefail

AQUI="$(cd "$(dirname "$0")" && pwd)"
RAIZ="$(cd "$AQUI/.." && pwd)"
ENV_GCE="${ENV_GCE:-$AQUI/.env}"
if [ ! -f "$ENV_GCE" ]; then
  echo "Falta $ENV_GCE. Rode gce/00_configurar_gcp.sh antes."
  exit 1
fi
# shellcheck disable=SC1090
source "$ENV_GCE"
: "${GCP_PROJETO:?falta GCP_PROJETO em gce/.env}"
: "${GCP_BUCKET:?falta GCP_BUCKET em gce/.env}"

PERFIL="${1:?informe o perfil: moe-a100 ou e4b-l4}"
DRY_RUN="${DRY_RUN:-0}"
PROMPTS="${PROMPTS:-$RAIZ/runs/2026-11-26-encaixe-colab/prompts.jsonl}"

# Preços spot conferidos em 30/11/2026 em https://cloud.google.com/spot-vms/pricing.
# Eles variam por região e podem mudar a cada 30 dias.
case "$PERFIL" in
  moe-a100)
    ZONA="${GCP_ZONA_A100:?falta GCP_ZONA_A100 em gce/.env}"
    TIPO="a2-ultragpu-1g" # 1 A100 de 80 GB, 12 vCPUs, 170 GiB
    DISCO_GB=200
    MINUTOS="${MINUTOS:-90}"
    PRECO_SPOT_HORA=3.04
    MODELO="26b-a4b"
    MODOS="4bit-hf"
    EXTRA="--passos 4 --mini-lotes 4 --loss sapo --prompts-por-passo 1"
    MIN_GPU_MIB=75000
    ;;
  e4b-l4)
    ZONA="${GCP_ZONA_L4:?falta GCP_ZONA_L4 em gce/.env}"
    TIPO="g2-standard-8" # 1 L4 de 24 GB, 8 vCPUs, 32 GiB
    DISCO_GB=100
    MINUTOS="${MINUTOS:-60}"
    PRECO_SPOT_HORA=0.51
    MODELO="e4b"
    MODOS="4bit-hf"
    EXTRA="--passos 3 --loss dapo --prompts-por-passo 1"
    MIN_GPU_MIB=20000
    ;;
  *)
    echo "Perfil desconhecido: $PERFIL"
    exit 1
    ;;
esac

EXECUCAO="$(date -u +%Y-%m-%d-%H%M%S)-gce-$PERFIL"
SAIDA="${2:-$RAIZ/runs/$EXECUCAO}"
NOME="soc-triage-$PERFIL-$(date -u +%H%M%S)"
DESTINO="gs://$GCP_BUCKET/$EXECUCAO"
TETO_USD=$(python3 -c "print(f'{$PRECO_SPOT_HORA * $MINUTOS / 60:.2f}')")

log() { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*" | tee -a "$SAIDA/progresso.txt"; }
rodar() {
  if [ "$DRY_RUN" = "1" ]; then
    printf '  (simulação) %q' "$1"
    shift
    printf ' %q' "$@"
    printf '\n'
  else
    "$@"
  fi
}

mkdir -p "$SAIDA"
log "perfil $PERFIL: $TIPO em $ZONA, spot, até $MINUTOS min; teto estimado de US\$ $TETO_USD"

if [ -z "${IMAGEM_FAMILIA:-}" ]; then
  if [ "$DRY_RUN" = "1" ]; then
    IMAGEM_FAMILIA="<familia-da-imagem>"
  else
    IMAGEM_FAMILIA=$(gcloud compute images list --project deeplearning-platform-release \
      --no-standard-images --filter="family~^common-cu12" --format="value(family)" 2> /dev/null \
      | grep -E "ubuntu-2204" | sort -uV | tail -1)
  fi
fi
if [ -z "$IMAGEM_FAMILIA" ]; then
  log "não achei a família da imagem; defina IMAGEM_FAMILIA (veja gce/README.md)"
  exit 1
fi
log "imagem: deeplearning-platform-release/$IMAGEM_FAMILIA"

apagar() {
  log "baixando os resultados"
  rodar gcloud storage cp -r "$DESTINO/saida/*" "$SAIDA/" > /dev/null 2>&1 || log "sem resultados no bucket"
  if [ "$DRY_RUN" = "1" ] || gcloud compute instances describe "$NOME" --project "$GCP_PROJETO" \
    --zone "$ZONA" > /dev/null 2>&1; then
    log "apagando a VM $NOME"
    rodar gcloud compute instances delete "$NOME" --project "$GCP_PROJETO" --zone "$ZONA" --quiet
  fi
  FIM_VM=$(date +%s)
  python3 -c "m=($FIM_VM-${INICIO_VM:-$FIM_VM})/60; print(f'VM ligada por cerca de {m:.0f} min; custo spot estimado de US\$ {m/60*$PRECO_SPOT_HORA:.2f}')" \
    | tee -a "$SAIDA/progresso.txt"
}

log "enviando a entrada para $DESTINO/entrada/"
if ! rodar gcloud storage cp -q "$RAIZ/colab/00_teste_de_encaixe.py" \
  "$RAIZ/colab/requirements-hf.txt" "$DESTINO/entrada/"; then
  log "falha ao enviar os arquivos do teste; a VM não será criada" >&2
  exit 1
fi
if ! rodar gcloud storage cp -q "$PROMPTS" "$DESTINO/entrada/prompts.jsonl"; then
  log "falha ao enviar os prompts; a VM não será criada" >&2
  exit 1
fi

log "criando a VM spot $NOME"
INICIO_VM=$(date +%s)
trap apagar EXIT
trap 'exit 143' TERM INT
if ! rodar gcloud compute instances create "$NOME" \
  --project "$GCP_PROJETO" --zone "$ZONA" --machine-type "$TIPO" \
  --provisioning-model=SPOT --instance-termination-action=DELETE \
  --max-run-duration="${MINUTOS}m" --maintenance-policy=TERMINATE \
  --image-project=deeplearning-platform-release --image-family="$IMAGEM_FAMILIA" \
  --boot-disk-size="${DISCO_GB}GB" --boot-disk-type=pd-ssd \
  --scopes=cloud-platform \
  --metadata="install-nvidia-driver=True,bucket=$GCP_BUCKET,execucao=$EXECUCAO,modelo=$MODELO,modos=$MODOS,extra=$EXTRA,min-gpu-mib=$MIN_GPU_MIB" \
  --metadata-from-file=startup-script="$AQUI/02_na_vm.sh"; then
  log "a VM não foi criada (sem cota, sem GPU spot na zona ou sem faturamento)"
  exit 2
fi
[ "$DRY_RUN" = "1" ] && exit 0

visto=0
limite=$((MINUTOS + 15))
for _ in $(seq 1 "$limite"); do
  sleep 60
  if estado=$(gcloud storage cat "$DESTINO/saida/estado.txt" 2> /dev/null); then
    novas=$(printf '%s\n' "$estado" | tail -n +$((visto + 1)))
    [ -n "$novas" ] && printf '%s\n' "$novas" | while read -r linha; do log "VM: $linha"; done
    visto=$(printf '%s\n' "$estado" | wc -l | tr -d ' ')
    case "$estado" in *FIM*) break ;; esac
  fi
  if ! gcloud compute instances describe "$NOME" --project "$GCP_PROJETO" --zone "$ZONA" \
    --format="value(status)" > /dev/null 2>&1; then
    log "a VM sumiu (preempção spot ou fim do prazo)"
    break
  fi
done
log "fim das consultas"
