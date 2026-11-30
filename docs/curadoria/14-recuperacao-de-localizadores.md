# Localizadores dos Recortes fora do contrato

Em 30/11/2026, o script de recuperação releu a Âncora dos 253 Recortes que a primeira reprojeção deixou fora do contrato. Encontrou 203 no treino, 35 na validação e 15 no teste. A perda de localizadores foi de 0/253. A revisão das Evidências e a reprojeção ainda precedem qualquer uso desses Recortes no dataset v2. Os resultados são locais e preservam os splits da v12.

| Prova da Âncora | Recortes | O que foi conferido |
| --- | ---: | --- |
| Hash histórico do registro | 161 | O conteúdo localizado coincide com o digest da curadoria original. O resultado guarda também o SHA-256 dos bytes lidos. |
| Coordenada e horário | 66 | O registro na posição citada tem o horário documentado. Nos dados de Filebeat, o arquivo e o offset também conferem. |
| Coordenada histórica | 26 | O arquivo contém um registro na posição que a curadoria vinculou à entrada v12. Faltam um digest anterior por registro e um horário completo para confirmar o conteúdo de forma independente. |

Os 26 casos da última linha são 19 do piloto AIT e 7 do Loghub. No AIT, o ID deriva do grupo, do membro do ZIP e da posição da Âncora. A revisão v2 de Santos identificou as posições que substituem a Âncora original. Alguns números maiores no mesmo localizador pertencem ao Contexto. No Loghub, a curadoria guardou a posição em `anchor_line`.

A coordenada usa a unidade da Fonte. Há 177 linhas, 22 chaves da tabela SQLite `events`, 21 elementos de arrays, 19 intervalos de bytes em journals descompactados, 4 membros inteiros, 4 registros Filebeat, 4 identificadores de artefato e 2 registros CSV. Um intervalo de bytes carrega comprimento e offset a partir de zero. Posições de linha e array começam em um. Em registros CSV, o cabeçalho ocupa a posição um. O campo `membro` também identifica o grupo organizacional no parquet ou o caminho do log na linha CSV, conforme a unidade.

A busca compara a entrada com a proveniência usada no lote antes de reler a Fonte. Reconhece a correção de entrada do MuSAR na v10, o desempate por horário e ID que a curadoria do Security Gym registrou, os compactadores aninhados e a diferença entre horário do log e de coleta. Uma Âncora ambígua ou com hash divergente gera perda com o motivo. O SHA-256 calculado hoje, sozinho, permite conferir uma leitura futura. Para as fontes estruturadas, o Projetor ainda precisa saber ler a respectiva unidade e reconstruir a janela causal antes da revisão.

Para repetir, defina `PROCESSADOS` como o caminho absoluto de `data/processed` no checkout que contém os dados. O comando exige um diretório de saída novo. O binário `zstd` descompacta temporariamente a base SQLite da linha de base do Security Gym. Essa cópia usa cerca de 5,74 GiB e sai ao término da leitura.

```sh
uv run python scripts/13_recuperar_localizadores.py \
  --processados "$PROCESSADOS" \
  --reprojecao "$PROCESSADOS/guardiao-v2-r01" \
  --saida "$PROCESSADOS/guardiao-v2-localizadores-repeticao"
```

O arquivo local `localizadores.jsonl` associa cada ID à posição e à prova disponível. O manifesto registra os hashes da fila de entrada, da revisão v12 e do resultado, além das contagens por split. Ambos ficam em `data/processed/`. O conjunto de rótulos continua sob decisão do responsável.
