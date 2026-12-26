# Revisão humana dos Recortes do contrato v2

Em 30/11/2026, a fila da reprojeção `guardiao-v2-r01` gerou 48 pacotes. Cada pacote reúne um grupo inteiro da v12 e conserva o split de cada incidente. A leitura das Fontes recuperou as 2.060 citações de linhas nativas dos 348 Recortes da fila. Uma mesma linha pode aparecer em mais de uma citação. [Critério do ADR 0012](../adr/0012-recorte-v2-no-formato-canonico.md)

Naquele dia, o responsável confirmou os rótulos dos 348 Recortes. A tabela descreve a fila original. O [relatório do dataset oficial](15-dataset-v2.md) separa as decisões humanas das verificações técnicas que determinaram quais Trajetórias entraram na versão r01.

| Split original | Grupos | Recortes na fila |
| --- | ---: | ---: |
| Treino | 33 | 246 |
| Validação | 7 | 41 |
| Teste | 8 | 61 |

## Onde revisar

Os arquivos ficam no Mac em `data/processed/guardiao-v2-r01-pacotes-r02/`. O manifesto associa os grupos, splits, contagens e hashes aos arquivos numerados. Para preparar uma versão nova, passe o caminho absoluto do diretório que contém a v12 e a reprojeção. O comando procura as Fontes em `data/raw` ao lado de `data/processed`.

```sh
uv run python scripts/12_revisar_dataset_v2.py --processados "$PROCESSADOS" \
  preparar --reprojecao guardiao-v2-r01 --saida pacotes-nova-versao
```

1. Abra o `pacote-NNN.csv` do grupo para consulta em um leitor local de CSV que suporte campos extensos e várias linhas por célula. Alguns campos de Evidência ultrapassam 32 mil caracteres. O arquivo contém o Recorte reprojetado, a entrada e a justificativa da v12, as linhas nativas citadas com arquivo, membro e número, o motivo da fila e seus detalhes.
2. Copie o arquivo de mesmo nome de `fichas/` para outra pasta local e preencha a cópia. A ficha tem uma linha por ID, o hash do Recorte e os campos da decisão. Preserve os IDs e hashes. O aplicador também aceita uma cópia integral do pacote, se o editor conservar todas as células.
3. Compare a Âncora, as linhas que sustentaram a triagem na v12 e o que o Guardião pode de fato observar. Para `linha_citada_fora_do_registro`, confira a Evidência pela Ferramenta de leitura. Para `linha_citada_fora_do_alcance`, avalie se ainda há suporte ao rótulo. Para `contexto_da_curadoria`, transcreva apenas o Contexto confiável, como mudança aprovada ou agenda, que puder sustentar. Os campos `alvo_nao_literal` e `numero_da_justificativa_ausente` informam divergências que também exigem essa conferência.

| Campo | Como preencher |
| --- | --- |
| `decisao` | `aprovar` mantém Veredito e Severidade da v12. `corrigir` exige preencher ambos. `descartar` retira o Recorte do conjunto aprovado. |
| `veredito_revisado` | `malicious`, `suspicious`, `benign` ou `expected_admin`. |
| `severidade_revisada` | `critical`, `high`, `medium`, `low` ou `info`. |
| `contexto_curado` | Transcreva o Contexto adicional do responsável quando necessário. |
| `risco_de_falso_positivo` | Avalie o dano de tratar o Recorte como hostil caso ele seja legítimo. Use `low`, `medium` ou `high`. Vazio registra risco pendente como `null` e impede usar o item como alvo oficial do Relato v2. |
| `nota` | Registre o motivo da decisão, especialmente em uma correção ou descarte. |

Para descartar, preencha a decisão e a nota e deixe vazios os campos revisados, o Contexto e o Risco. Os valores de decisão da tabela substituem os termos do roteiro histórico da reprojeção. [Relatório da reprojeção](13-reprojecao-v2.md)

## Aplicar as decisões

Informe uma ou mais fichas preenchidas pelo responsável. A aplicação exige que todos os itens de cada grupo enviado tenham decisão. Você pode revisar os outros grupos depois. Cada aplicação produz uma versão própria. Para consolidar grupos já decididos com grupos novos, selecione todas as fichas correspondentes e escolha outra pasta de saída.

```sh
uv run python scripts/12_revisar_dataset_v2.py --processados "$PROCESSADOS" \
  aplicar --pacotes guardiao-v2-r01-pacotes-r02 \
  --decisoes "$REVISOES/pacote-001.csv" --saida guardiao-v2-decisoes-01
```

O comando confere hashes das fontes e dos pacotes originais, valida os campos de decisão e recusa ID duplicado, grupo incompleto, hash divergente ou decisão inválida antes de publicar a saída. `aprovados.jsonl` reúne aprovações e correções humanas com o split, hash e rótulo decididos. `decisoes.jsonl` inclui também descartes. O manifesto registra os hashes dos dois arquivos e das fichas lidas e quantos Recortes seguem fora da seleção. O construtor de Trajetórias derivadas ainda precisa validar cada alvo do SFT.

Para os 253 Recortes originalmente fora do contrato, consulte os critérios e contagens de cada tipo de prova. [Recuperação dos localizadores](14-recuperacao-de-localizadores.md)
