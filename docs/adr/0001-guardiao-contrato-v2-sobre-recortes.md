---
status: accepted
---

# O Guardião é o contrato v2 sobre os Recortes curados

Em 24/11/2026, o responsável pelo estudo decidiu transformar o soc-triage num Guardião que relata ataques e
hipóteses de vulnerabilidade. Um handoff de arquitetura propôs telemetria eBPF como entrada,
com o Shirudo como referência. A decisão manteve como entrada os Recortes de log já curados e
criou um contrato v2 em trilha própria. Assim, os 1.490 alvos verificados pelo responsável
continuam úteis, e a matriz de ablação termina no contrato v1, que fica congelado.

O Shirudo inspira só o Runtime agêntico: um Projetor determinístico antes do modelo, um
modelo que relata e nunca age, contenção por regras e aprovação humana. A documentação dele
não descreve nenhuma interface de IA, então não há formato de entrada ou saída a copiar.

## Considered Options

- **Telemetria eBPF/OTLP como entrada.** Rejeitada. Exigiria um dataset novo e descartaria a
  curadoria. O melhor candidato, o LID-DS, não declara licença para os dados.
- **Pivotar o contrato v1.** Rejeitado. Invalidaria o Run 0 e a v12 como baseline da ablação.
- **Saída com bloco `<reasoning>` em texto livre.** Rejeitada. O alvo v2 continua JSON puro, e
  o raciocínio vai em campos checáveis antes do veredito.

## Consequences

- O alvo v2 é o alvo v1 mais Evidência, Risco de falso positivo e Hipótese de vulnerabilidade.
  A normalização continua no modelo, e a métrica de IoC alucinado segue válida.
- O dataset v2 deriva da v12 e mantém cada exemplo no mesmo split.
- O Runtime agêntico precisa de um Projetor por Modalidade que reproduza os Recortes. Hoje, as
  projeções saem de scripts diferentes em cada lote de curadoria.

## Emenda de 29/11/2026: Cadeia de evidências, Handoff e Tier

O responsável aceitou, na rodada 10, três acréscimos ao Relato do contrato v2. Eles entram no
contrato antes do primeiro SFT.

- **Cadeia de evidências.** São até 6 passos que terminam no Veredito.
  - Cada passo traz uma afirmação curta e um tipo: fato, ausência ou inferência.
  - Cada passo também aponta a Evidência literal, no trecho do Recorte ou na chamada de
    Ferramenta de leitura de onde ela veio.
  - Código confere quatro regras:
    - todo fato cita uma Evidência que existe;
    - uma ausência cita uma chamada que voltou vazia e nunca sustenta sozinha um veredito benigno;
    - toda chamada feita aparece na cadeia;
    - nenhum passo contradiz o Contexto.
  - As regras entram no portão da recompensa, como tudo ou nada, e não como bônus. Assim, uma
    cadeia longa não ganha pontos por ser longa.
  - O modo de pensamento livre do Gemma continua desligado (`enable_thinking=false`).
- **Handoff.** É o texto curto para o analista que assume o caso:
  - um resumo de até 3 frases;
  - o que já foi verificado, citando as chamadas feitas;
  - até 3 próximas consultas do catálogo, validadas pelo Validador;
  - havendo Hipótese de vulnerabilidade, o critério que a confirma ou refuta e a validação em
    laboratório, descrita em texto.

  O Handoff nunca traz exploit nem código de prova de conceito. A recompensa só confere se ele é
  válido. A qualidade do texto se mede no Estudo com analistas.
- **Tier.** O Guardião sugere o tier, mas regras decidem.
  - O Tier 1 recebe a Fila de confirmação e os Alertas de severidade baixa ou média sem Hipótese
    de vulnerabilidade.
  - O Tier 2 recebe os malicious, as severidades alta e crítica e toda Hipótese de
    vulnerabilidade, com o Handoff.
  - A Carga no analista passa a ser medida por tier.

## Emenda de 30/11/2026: leituras do código do contrato v2

O responsável aceitou as leituras que o PR #12 fez dos pontos ambíguos:
- cada passo da Cadeia de evidências tem até 200 caracteres;
- a lista de CWE fica como parâmetro aberto;
- um Relato que bate em qualquer critério do Tier 2 vai ao Tier 2, inclusive um `suspicious` de
  severidade `info`;
- o "mínimo de chamadas" da Chamada desnecessária é contado dentro de cada grupo de 8 respostas;
- o commit que aplica o `ruff format` nos arquivos que estavam fora do padrão fica.
