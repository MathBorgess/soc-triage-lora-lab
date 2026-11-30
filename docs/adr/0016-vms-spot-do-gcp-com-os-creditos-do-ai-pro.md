---
status: accepted
---

# Quando o Colab não aloca, os testes rodam em VMs spot do Google Cloud pagas com os créditos do AI Pro

Em 30/11/2026, o responsável pelo estudo pediu para usar os créditos do Google Cloud que o
Google AI Pro garante para alugar VMs e fazer os experimentos. Antes, o Colab tinha recusado a
A100 com RAM alta e a A100 padrão com `503`. A TPU V5E1 não comporta o treino do E4B
([ADR 0015](0015-tpu-v5e-com-tunix-para-o-e4b.md)).

## Decisão

- **Quando usar.** Quando o Colab não aloca a GPU, os testes rodam numa VM spot do Compute
  Engine. Os scripts de teste são os mesmos do `colab/`, e o lançador fica em `gce/`.
- **Quem paga.** Os créditos do Google Developer Program que o AI Pro dá: US$ 10 por mês,
  acumulando, com validade de 12 meses. Gasto acima dos créditos exige aprovação do responsável.
- **Travas de custo:**
  - VMs spot com prazo máximo (`--max-run-duration`) e apagadas na preempção;
  - o lançador apaga a VM ao sair;
  - um orçamento com alerta no valor dos créditos.
- **Primeiros usos:**
  - o encaixe do 26B-A4B numa A100 de 80 GB, que é a condição do ADR 0014 para testar o MoE;
  - o encaixe do E4B na L4.
- **Números oficiais.** A L4 do Compute Engine é a mesma GPU da L4 do Colab. Por isso, um número
  oficial do E4B pode sair dela, desde que todas as rodadas comparadas usem a mesma GPU e a mesma
  precisão (emenda 6 do ADR 0005).

## Fatos conferidos em 30/11/2026

- **Preços spot.** A100 80 GB (`a2-ultragpu-1g`) a US$ 3,04 por hora, A100 40 GB a US$ 2,20 e L4
  (`g2-standard-8`) a US$ 0,51. Fonte: <https://cloud.google.com/spot-vms/pricing>. A página não
  mostra a região, e os preços variam por região.
- **Conta de teste.** Uma conta de faturamento de teste não pode pedir mudança de cota
  (<https://docs.cloud.google.com/compute/resource-usage>). Durante o teste também não se pode
  adicionar GPU (nota H-31).
- **Cota.** A cota não garante que o recurso esteja disponível.
- **Escopo dos créditos.** Eles servem a produtos do Google Cloud, com as exclusões padrão de
  créditos promocionais (nota H-18). Ainda falta conferir, no faturamento, se eles cobrem o
  Compute Engine com GPU.

## Considered Options

- **Esperar o Colab.** Rejeitada. Desde 22/11, as GPUs grandes respondem `503` com frequência,
  sem resposta do Google.
- **Modal, cobrando por segundo.** Fica como alternativa, mas é gasto fora do plano e exige
  aprovação.

## Consequences

- O responsável faz a configuração com o `gce/00_configurar_gcp.sh`: login, créditos, faturamento,
  cota e orçamento. Nada disso pode ser feito por um agente.
- O projeto, o bucket e a conta de faturamento ficam só em `gce/.env`, fora do Git.
- Treinos longos em spot precisam salvar checkpoints no bucket antes de rodar.
