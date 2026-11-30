---
status: accepted
---

# O Gemma 4 26B-A4B entra como segundo trilho e roda num Coletor

Em 29/11/2026, nas rodadas 11 e 12, o responsável pelo estudo decidiu usar o Gemma 4 26B-A4B, que
é um MoE, ao lado do E4B denso.

## Decisão

- **Dois trilhos com a mesma receita.**
  - O E4B denso continua na máquina monitorada, na comparação com o Rival e na ablação.
  - O 26B-A4B segue a mesma receita: SFT em QLoRA e depois SAPO.
  - Os dois ativam cerca de 4B parâmetros por token. Assim, o artigo compara denso com MoE pelo
    mesmo custo de cálculo por token.
- **Coletor.** O 26B-A4B roda num Coletor: um servidor dentro da organização, com 24 GB de RAM ou
  mais. Ele usa o GGUF oficial com QAT em 4 bits, de 14,4 GB. O artigo mede quanto o adaptador
  perde ao passar para esse GGUF.
- **Base em 4 bits parcial.** A atenção e o MLP denso ficam em NF4. Os especialistas ficam em
  BF16, porque o `bitsandbytes` só quantiza camadas lineares, e o artigo declara isso. O
  roteador fica em BF16, fora da quantização.
- **LoRA.**
  - Os alvos são a atenção, o MLP denso e os especialistas.
  - Nos especialistas, o LoRA entra em `experts.gate_up_proj` e `experts.down_proj`, pelo
    `target_parameters` do PEFT 0.22.
  - O roteador fica congelado, para não desestabilizar a escolha dos especialistas.
- **Teste de encaixe antes de tudo.**
  - O teste roda na G4 ou na A100 de 80 GB, com teto de 10 unidades.
  - O responsável autorizou baixar os 51,6 GB do `google/gemma-4-26B-A4B-it`, na revisão
    `4d7ae4984b7db7de8f8457170b3f1a419ee76d52`, para a VM do Colab.
- **Escopo menor no MoE.** O MoE faz o SFT e um único treino com SAPO. Os três braços do ADR 0005
  e a ablação ficam só no E4B. Assim, os dois trilhos cabem nas recargas mensais, sem comprar
  unidades.

## Fatos conferidos em 29/11/2026

- **Configuração:**
  - 30 camadas e dimensão oculta de 2.816;
  - 128 especialistas, com 8 ativos por token;
  - especialistas com dimensão intermediária de 704, mais um MLP denso de 2.112 em toda camada;
  - 51,6 GB em BF16, licença Apache-2.0 e sem aceite de termos para baixar.
- **No transformers.** O `Gemma4TextExperts` guarda os especialistas em dois `nn.Parameter` 3D.
  O `Gemma4TextRouter` usa um `nn.Linear` chamado `proj`.

## Considered Options

- **Trocar o E4B pelo MoE.** Rejeitada. O Rival é um E4B, e o MoE não cabe numa máquina
  monitorada comum.
- **Separar os especialistas em camadas lineares para quantizar tudo.** Rejeitada. Exige código
  próprio, sem garantia de que funcione.
- **Ficar só no E4B.** Rejeitada pelo responsável.

## Consequences

- **GPU.** O treino do MoE só cabe na A100 de 80 GB ou na G4. O vLLM em modo colocate não cabe
  junto do treino.
- **Custo.** O RL do MoE deve custar cerca de 9 unidades por hora. É uma estimativa que o teste
  de encaixe vai medir.
- **Governança.** No trilho do Coletor, o log sai da máquina monitorada, mas não da organização.
  A métrica de governança desse trilho conta o que sai da organização.

## Emenda de 30/11/2026: MoE só na A100

O 26B-A4B só é testado se uma A100 for alocada. A G4 sai do plano. Nenhuma TPU de um chip do Colab
comporta o modelo, que tem 51,6 GB em BF16 ([ADR 0015](0015-tpu-v5e-com-tunix-para-o-e4b.md)).
As tentativas continuam só quando o responsável pedir, e o RL do MoE continua com SAPO.
