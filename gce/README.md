# VMs spot no Google Cloud

Quando o Colab não aloca a GPU, os mesmos testes rodam numa VM spot do Compute Engine, paga com
os créditos do Google Cloud que o Google AI Pro dá (US$ 10 por mês, acumulando, válidos por 12
meses). Veja o [ADR 0016](../docs/adr/0016-vms-spot-do-gcp-com-os-creditos-do-ai-pro.md).

| Perfil | VM | GPU | Spot por hora | Prazo padrão | Teste |
| --- | --- | --- | ---: | ---: | --- |
| `moe-a100` | `a2-ultragpu-1g` | A100 80 GB | US$ 3,04 | 90 min | encaixe do 26B-A4B, SAPO, 4 atualizações por geração |
| `e4b-l4` | `g2-standard-8` | L4 24 GB | US$ 0,51 | 60 min | encaixe do E4B em 4 bits, DAPO |

Os preços foram conferidos em 30/11/2026 na
[página de preços spot](https://cloud.google.com/spot-vms/pricing). Eles variam por região e podem
mudar a cada 30 dias.

## 1. Configurar o Google Cloud (só o responsável)

```bash
gce/00_configurar_gcp.sh
```

O assistente tem 9 etapas:
1. login no `gcloud`;
2. resgate dos créditos no Google Developer Program;
3. projeto;
4. faturamento;
5. APIs;
6. zonas;
7. pedido de cota de GPU spot;
8. bucket;
9. orçamento com alerta.

Os valores ficam em `gce/.env`, que o git ignora. Esse arquivo nunca vai para o repositório
público.

- **Conta de faturamento:** não pode ser de teste (Free Trial), porque ela não permite GPU nem
  aumento de cota.
- **Cota de GPU spot:** projetos novos costumam ter cota zero, e a aprovação pode demorar. Mesmo
  com cota, pode não haver GPU livre na zona.

## 2. Rodar um teste

```bash
DRY_RUN=1 gce/01_rodar_teste.sh moe-a100
```

```bash
gce/01_rodar_teste.sh moe-a100
```

O primeiro comando só imprime os comandos, sem criar nada.

O lançador faz seis coisas:
1. envia o teste (`colab/00_teste_de_encaixe.py`), os requisitos e os prompts ao bucket;
2. cria a VM spot com a imagem de deep learning mais recente do Google;
3. acompanha o `estado.txt` que a VM grava no bucket;
4. baixa os resultados para `runs/<execucao>/`;
5. apaga a VM no fim;
6. imprime o custo estimado.

Dentro da VM, o `02_na_vm.sh` instala o Python 3.12 com o `uv`, o torch 2.14.0 e os requisitos do
Colab. Depois baixa o modelo, roda o teste e desliga a VM.

## Travas de custo

- **`--max-run-duration`:** o Compute Engine apaga a VM ao fim do prazo, mesmo que o Mac desligue.
- **VM spot com `--instance-termination-action=DELETE`:** a preempção apaga a VM, em vez de
  parar e manter o disco cobrado.
- **Saída do lançador:** ao sair, mesmo com erro ou Ctrl-C, ele apaga a VM.
- **Orçamento:** o alerta do orçamento avisa quando o gasto passa dos créditos. Gasto acima dos
  créditos exige aprovação do responsável.

## Limites

- **Ainda não rodou de verdade.** Até 30/11/2026, só a simulação (`DRY_RUN=1`) foi feita. A
  primeira execução real deve ser o perfil `e4b-l4`, que é o mais barato, para validar a imagem,
  o driver e a instalação.
- **Spot pode ser interrompida.** Para treinos longos, o treino precisa salvar checkpoints no
  bucket. Isso ainda não existe.
- **Família da imagem.** O lançador escolhe a família mais recente `common-cu12*-ubuntu-2204*`.
  Para fixar uma, use a variável `IMAGEM_FAMILIA`.
