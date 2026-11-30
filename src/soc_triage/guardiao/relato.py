"""Relato do Guardião: o schema Pydantic do contrato v2.

O alvo v2 é o alvo v1 mais Evidência, Cadeia de evidências, Risco de falso positivo, Hipótese de
vulnerabilidade, Handoff e Tier sugerido (ADR 0001 e emenda de 29/11/2026). A triagem reaproveita
os modelos e os enums do contrato v1 sem mudança (``soc_triage.schema``). A única extensão é a
Modalidade ``audit``, que o ADR 0002 criou para os Exemplos sintéticos do opensec-triage e que o
``LogSource`` do v1 não tem.

O schema confere só a estrutura: tipos, enums, formatos e tamanhos. As regras que dependem do
Recorte e das chamadas de Ferramenta de leitura do episódio ficam no portão (``portao.py``). Um
Relato que passa no schema ainda pode ser reprovado no portão.

Identificadores usados no Relato:

- cada Evidência tem um ``id`` ``e1``, ``e2``...;
- cada chamada de Ferramenta de leitura recebe ``c1``, ``c2``... na ordem em que o Guardião a fez;
- a ``origem`` de uma Evidência é ``recorte`` ou o identificador da chamada de onde ela veio;
- a ``ref`` de um passo da Cadeia de evidências é o identificador de uma Evidência ou de uma chamada.

Os campos aparecem na ordem em que o modelo os gera. A Evidência e a Cadeia vêm antes da triagem,
porque o ADR 0001 põe o raciocínio em campos checáveis antes do Veredito.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from soc_triage.schema import LogSource, NormalizedEvent, Triage, Verdict

VERSAO_CONTRATO = "relato-v2.0"

MAX_PASSOS = 6
MAX_CHAMADAS = 6  # ADR 0008: cada episódio aceita até 6 chamadas.
MAX_PROXIMAS_CONSULTAS = 3
MAX_FRASES_DO_RESUMO = 3
# "Afirmação curta" (emenda do ADR 0001) não tem tamanho no ADR. O limite é provisório.
MAX_CARACTERES_DA_AFIRMACAO = 200

ALERTAS: frozenset[str] = frozenset({"malicious", "suspicious"})
NAO_ALERTAS: frozenset[str] = frozenset({"benign", "expected_admin"})

Modalidade = LogSource | Literal["audit"]
TipoDePasso = Literal["fato", "ausencia", "inferencia"]
RiscoDeFalsoPositivo = Literal["low", "medium", "high"]
Tier = Literal[1, 2]

IdEvidencia = Annotated[str, Field(pattern=r"^e[1-9]\d*$")]
IdChamada = Annotated[str, Field(pattern=r"^c[1-9]\d*$")]
Origem = Annotated[str, Field(pattern=r"^(?:recorte|c[1-9]\d*)$")]
Referencia = Annotated[str, Field(pattern=r"^[ec][1-9]\d*$")]
Cwe = Annotated[str, Field(pattern=r"^CWE-[1-9]\d*$")]
Cve = Annotated[str, Field(pattern=r"^CVE-\d{4}-\d{4,}$")]
Texto = Annotated[str, Field(min_length=1, pattern=r"\S")]
# Um trecho literal cabe numa linha do Recorte ou da resposta da ferramenta.
TrechoLiteral = Annotated[str, Field(min_length=1, pattern=r"^[^\n]*\S[^\n]*$")]
Afirmacao = Annotated[
    str, Field(min_length=1, max_length=MAX_CARACTERES_DA_AFIRMACAO, pattern=r"\S")
]


class _Estrito(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class Evidencia(_Estrito):
    """Trecho literal do Recorte ou da resposta de uma chamada, com a origem declarada."""

    id: IdEvidencia
    origem: Origem
    trecho: TrechoLiteral


class Passo(_Estrito):
    """Passo da Cadeia de evidências. Só o último traz ``veredito``, que conclui o Relato."""

    tipo: TipoDePasso
    afirmacao: Afirmacao
    ref: Referencia
    veredito: Verdict | None = None


class HipoteseDeVulnerabilidade(_Estrito):
    """Fraqueza (CWE), componente afetado e Evidência. É hipótese, não confirmação."""

    cwe: Cwe
    componente: TrechoLiteral
    cve: Cve | None = None
    evidencia: list[IdEvidencia] = Field(min_length=1)


class Verificacao(_Estrito):
    """O que uma chamada já feita verificou, para o analista que assume o caso."""

    chamada: IdChamada
    achado: Texto


class Consulta(_Estrito):
    """Próxima consulta sugerida, no formato de chamada do catálogo de Ferramentas de leitura."""

    nome: Texto
    argumentos: dict[str, str | int]


class Handoff(_Estrito):
    """Texto curto para o analista. Nunca traz exploit nem código de prova de conceito."""

    resumo: Texto
    verificado: list[Verificacao] = Field(max_length=MAX_CHAMADAS)
    proximas_consultas: list[Consulta] = Field(max_length=MAX_PROXIMAS_CONSULTAS)
    criterio: Texto | None = None
    validacao_em_laboratorio: Texto | None = None


class RelatoV2(_Estrito):
    log_source: Modalidade
    normalized_event: NormalizedEvent
    evidencia: list[Evidencia] = Field(min_length=1)
    cadeia_de_evidencias: list[Passo] = Field(min_length=1, max_length=MAX_PASSOS)
    triage: Triage
    risco_de_falso_positivo: RiscoDeFalsoPositivo
    hipotese_de_vulnerabilidade: HipoteseDeVulnerabilidade | None = None
    handoff: Handoff
    tier_sugerido: Tier


def validar_json(texto: str) -> RelatoV2:
    """Valide a saída inteira. JSON inválido ou fora do schema gera ``ValidationError``."""
    return RelatoV2.model_validate_json(texto)
