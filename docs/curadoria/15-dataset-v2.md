# Simulação das Trajetórias derivadas do contrato v2

Em 30/11/2026, o construtor percorreu os 73 Recortes sem mudança detectada na reprojeção r01. Produziu **28 Trajetórias derivadas de ensaio** e encaminhou 45 Recortes para revisão. O conjunto de ensaio fica em `data/processed/guardiao-v2-trajetorias-simulacao-r02/`. A fila inicial de 348 e os 253 fora do contrato ficaram fora da simulação.

| Split da v12 | Examinados | Com alvo de ensaio | Com chamada | Para revisão |
| --- | ---: | ---: | ---: | ---: |
| Treino | 48 | 21 | 5 | 27 |
| Validação | 14 | 7 | 2 | 7 |
| Teste | 11 | 0 | 0 | 11 |
| Total | 73 | 28 | 7 | 45 |

Os 28 alvos conservam o Veredito, a Severidade, a normalização e a justificativa da v12. O responsável autorizou testar `low`, `medium` e `high` para o Risco de falso positivo na simulação e reservou o valor oficial à revisão humana. As **84 variantes** passaram no schema, no portão e no cálculo da recompensa. Cada linha guarda os hashes das três variantes e uma representação de ensaio para inspeção. A Hipótese de vulnerabilidade fica nula por falta de anotação dessa dimensão na v12. Os IoCs e endereços de todos os alvos emitidos foram conferidos nas linhas nativas e no material visível ao modelo. Nenhum rótulo v2 foi aprovado nesta execução.

## Execução local

Passe os caminhos absolutos para a cópia que contém as Fontes e escolha uma pasta de saída nova.

```sh
uv run python scripts/15_construir_trajetorias.py \
  --processados "$PROCESSADOS" \
  --reprojecao "$PROCESSADOS/guardiao-v2-r01" \
  --saida "$PROCESSADOS/guardiao-v2-trajetorias-nova-simulacao"
```

O construtor confere os hashes da reprojeção, a identidade da v12 e cada SHA nativo disponível, inclusive quando o lote registrou o SHA do membro inteiro. O manifesto guarda versões, hashes de entrada e saída e contagens. A lista de revisão conserva o ID, o split e o motivo. As entradas por Recorte, as consultas, as respostas e os pacotes permanecem fora do Git.

O Projetor conserva o Recorte canônico. Quando a linha da v12 descreve uma consulta, o construtor traduz a janela e os argumentos, executa a Ferramenta de leitura e confere o que ela realmente devolveu. Os contadores e listas usados na comparação têm de sustentar as afirmações da linha curada. As chamadas de cada episódio leem somente Fontes do grupo. Na Fonte da Âncora vale também o corte por número de linha. Em outra Fonte, um empate de carimbo fica de fora por falta de ordenação entre os arquivos. Os arquivos compartilhados entre grupos exigem delimitação verificável do incidente antes da consulta.

A Cadeia de evidências cita um trecho da Âncora, campos calculados nas chamadas e a justificativa da curadoria. O Handoff resume a triagem e registra cada consulta executada. O Tier vem da regra do contrato v2. Para verificar a calculabilidade da recompensa, o ensaio usou Peso de custo 0,5 e zero tokens gerados. Esse valor de teste não mede a recompensa de um modelo nem a carga de um analista.

## Cobertura das Ferramentas de leitura

| Ferramenta | Chamadas entre os 28 alvos | Afirmação comparável |
| --- | ---: | --- |
| `falhas_de_login` | 4 | Falhas de senha e marcadores SSH declarados para a origem |
| `sessoes` | 4 | Aceites por método e origem e sessões abertas e fechadas da conta |
| `requisicoes_do_cliente` | 3 | Total, janela, status e, quando declarados, caminhos e agentes distintos |
| `bloqueios_do_cliente` | 0 | Total e códigos de bloqueio derivados da distribuição de status do cliente |
| `alertas_do_ip` | 0 | Alertas por IP, ID e nome das assinaturas observadas |
| `fluxos_entre` | 0 | Transações HTTP entre dois IPs e status observados na resposta |

As seis consultas têm testes com Fontes sintéticas. Nas Trajetórias emitidas, sete Recortes deram origem a 11 chamadas. Os demais 21 passaram com o Contexto do Projetor. Certos contadores já estão no Recorte canônico e podem tornar uma chamada redundante. A comparação de custo deve levar isso em conta.

| Motivo da revisão | Recortes |
| --- | ---: |
| Linha curada menciona consulta, mas a regra disponível não confere a afirmação inteira | 27 |
| Fonte compartilhada sem limite verificável entre os grupos de incidente | 10 |
| Linha de Contexto sem tipo para orientar a derivação | 5 |
| Janela curada de zero segundos, fora dos argumentos do catálogo | 1 |
| Total de requisições retornado divergiu da contagem curada | 1 |
| Total de sessões fechadas retornado divergiu da contagem curada | 1 |

A simulação produziu zero Trajetórias no Teste real. Os 11 Recortes permaneceram no split original. A medição de desempenho no Teste real continua pendente.

## Inspeção de tokens

A inspeção usou o tokenizer do Gemma 4 E4B-it da revisão `4ecc2ba63bcac23ba4a767fc87025b1450f84c9c`, com declarações de ferramentas e `enable_thinking=False`. Cada Recorte conta uma vez, pelo maior comprimento entre os três Riscos de falso positivo. O teste ficou fora da escolha da janela.

| Tokens por Trajetória | Treino | Validação |
| --- | ---: | ---: |
| 1.537–1.792 | 0 | 2 |
| 1.793–2.048 | 2 | 1 |
| 2.049–2.304 | 6 | 2 |
| 2.305–2.560 | 2 | 1 |
| 2.561–2.816 | 0 | 0 |
| 2.817–3.072 | 1 | 0 |
| 3.073–3.328 | 5 | 0 |
| 3.329–3.584 | 3 | 1 |
| 3.585–3.840 | 1 | 0 |
| 3.841–4.096 | 1 | 0 |

O maior exemplo de treino tem 3.847 tokens. O de validação tem 3.486. Todos os 28 ultrapassam 1.024. Em 30/11/2026, o responsável aprovou **`max_seq_length=4096` para esta versão v2**, o menor múltiplo de 256 que cobre os dois splits. Pediu nova inspeção depois da revisão da fila e antes do SFT.

## Construção depois da revisão humana

O script também lê um conjunto emitido por `12_revisar_dataset_v2.py`. Passe `--aprovados "$PROCESSADOS/<pasta-das-decisoes>"` e `--pacotes "$PROCESSADOS/<pasta-dos-pacotes-originais>"` na mesma chamada, com uma saída nova. Esse modo verifica as versões, os hashes dos manifestos e das decisões, o vínculo ao Recorte e a compatibilidade com a v12. Processa somente IDs aprovados da fila. Acrescenta o Contexto humano à seção confiável e usa exclusivamente o Risco de falso positivo registrado pelo responsável.

Um risco vazio, uma correção de Veredito ou Severidade que ainda exija reconstruir a justificativa, ou Evidência que o modelo não consiga consultar devolvem o item à revisão. O resultado guarda o hash do Recorte original e o hash do que foi mostrado ao modelo. Um teste sintético percorre a criação do pacote, a ficha humana, a aplicação e a construção. Esse caminho ainda aguarda as decisões reais e a inspeção do conjunto final.

[Contrato do Relato](../adr/0001-guardiao-contrato-v2-sobre-recortes.md) · [Ambiente e splits](../adr/0007-ambiente-ait-segue-os-splits-da-v12.md) · [Trajetórias derivadas](../adr/0009-sft-com-trajetorias-derivadas.md) · [Revisão humana](14-revisao-do-dataset-v2.md)
