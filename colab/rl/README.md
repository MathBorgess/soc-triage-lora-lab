# Smoke DAPO do Guardião na L4

O worker executa de uma a três atualizações do E4B com LoRA nova no braço de RL sem SFT.
Usa o decodificador de texto da revisão do laboratório, NF4 com quantização dupla, cálculo
em BF16 e geração pelo Transformers. Cada passo recebe oito trajetórias do mesmo Recorte e
Peso de custo. O TRL aplica DAPO por token, com `epsilon_high=0.28`, KL zero e máscara de
truncamento. A janela admite 4.096 tokens. Até 768 deles podem compor a continuação, incluindo
as respostas das ferramentas. Ao atingir o limite, o worker registra o motivo da interrupção.

```bash
PYTHONPATH=src python colab/rl/00_smoke_dapo.py --saida saida --passos 3
```

O cenário padrão contém uma sessão SSH artificial de leitura. O evento de fechamento ocorre
após a Âncora e fica fora das consultas. Antes do treino, uma fixture chama `sessoes`, confere
o resultado no portão e mede a máscara com o tokenizer da revisão. Ela fica fora da loss e
aparece em `episodios.jsonl` com sua origem. Nas oito trajetórias de cada passo, apenas a geração
do modelo inicia consultas. Os resultados vêm das seis Ferramentas de leitura do catálogo,
com limite de seis chamadas por trajetória.

O worker calcula o retorno das oito trajetórias em conjunto pela implementação de
`pontuar_grupo`. A loss recebe os IDs originais com máscara zero para as observações do
Ambiente. Grupos de recompensa uniforme têm vantagem zero. O smoke registra os grupos,
os motivos de reprovação, as chamadas espontâneas, os tokens, as normas de gradiente
observadas, o tempo e o pico de memória. A conclusão técnica indica que a execução chegou
ao último passo solicitado. A avaliação de qualidade da política v2 exige dados e desenho próprios.

## Entrada opcional de treino revisado

`--treino-aprovado dados/treino-aprovado.jsonl` recebe um pacote privado que o exportador
local monta após conferir os manifestos da revisão e os localizadores das fontes. Cada linha
representa um Recorte com a estrutura abaixo.

| Campo | Conteúdo |
| --- | --- |
| `versao`, `id`, `grupo`, `split`, `simulacao` | Versão `episodio-rl-treino-1`, ID curado, grupo do incidente, `train`, `false`. |
| `recorte`, `hash_recorte` | Objeto de `Recorte.canonico()` após incorporar o Contexto humano e SHA-256 de `Recorte.hash()` desse mesmo objeto. |
| `revisao` | `decisao` igual a `aprovar` ou `corrigir`, `veredito`, `risco_de_falso_positivo` atribuído por humano e `sha256_manifesto` do manifesto de aprovação verificado pelo exportador. |
| `ancora` | `fonte`, número de `linha` a partir de 1 e `instante` em ISO 8601 com fuso. |
| `eventos` | Objetos com `grupo`, `split`, `fonte`, `linha`, `modalidade`, `instante`, `bruto_b64` dos bytes originais e seu `sha256`, inclusive o terminador original de linha quando presente. |

O exportador deve resolver a decisão humana no manifesto, validar qual grupo e split possui
cada localizador e ler as linhas nativas desse grupo nas 24 horas anteriores à Âncora.
Inclua a Âncora. No mesmo instante, inclua apenas eventos de sua própria fonte com linha
menor ou igual à dela. O worker reconstrói eventos dos bytes com os leitores do Guardião,
confere hashes, carimbos, grupo e split e consulta o Ambiente a cada chamada. Os hashes
transportados identificam o conteúdo. A vinculação à aprovação humana depende da verificação
do manifesto pelo exportador no Mac. Cada passo usa um dos Recortes fornecidos, na ordem da
seleção antes do embaralhamento pelo TRL, com reutilização quando a seleção é menor.
