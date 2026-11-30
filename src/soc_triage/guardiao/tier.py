"""Regras de Tier: decidem o nível do SOC que recebe o Relato (emenda de 29/11/2026 do ADR 0001).

O Guardião só sugere o Tier (``tier_sugerido``). Estas regras decidem, a partir dos campos
estruturados do Relato, e nunca leem o rationale nem o Handoff.

- Tier 2: os malicious, as severidades high e critical e toda Hipótese de vulnerabilidade.
- Tier 1: a Fila de confirmação (Relatos não-Alerta) e os Alertas de severidade low ou medium sem
  Hipótese de vulnerabilidade.

As duas listas se sobrepõem e deixam um caso de fora. A leitura escolhida é a mais conservadora:

- quando algum critério do Tier 2 vale, o Tier é 2, mesmo para um Relato não-Alerta;
- um ``suspicious`` de severidade ``info`` não cabe em nenhuma lista e vai ao Tier 2.

As regras recebem um Relato que passou no portão. O destino de um Relato reprovado fica com as
Regras de decisão do Runtime agêntico, que ainda não existem.
"""

from __future__ import annotations

from dataclasses import dataclass

from .relato import NAO_ALERTAS, RelatoV2, Tier

VERSAO_REGRAS_DE_TIER = "tier-0.1"

SEVERIDADES_DO_TIER_2 = frozenset({"high", "critical"})
SEVERIDADES_DE_ALERTA_DO_TIER_1 = frozenset({"low", "medium"})

MALICIOUS = "malicious"
SEVERIDADE_ALTA = "severidade_alta_ou_critica"
HIPOTESE = "hipotese_de_vulnerabilidade"
FILA_DE_CONFIRMACAO = "fila_de_confirmacao"
ALERTA_BAIXO_OU_MEDIO = "alerta_de_severidade_baixa_ou_media"
FORA_DAS_REGRAS = "fora_das_regras"


@dataclass(frozen=True)
class DecisaoDeTier:
    tier: Tier
    motivos: tuple[str, ...]
    versao: str = VERSAO_REGRAS_DE_TIER


def decidir_tier(relato: RelatoV2) -> DecisaoDeTier:
    veredito = relato.triage.verdict
    severidade = relato.triage.severity
    motivos = []
    if veredito == MALICIOUS:
        motivos.append(MALICIOUS)
    if severidade in SEVERIDADES_DO_TIER_2:
        motivos.append(SEVERIDADE_ALTA)
    if relato.hipotese_de_vulnerabilidade is not None:
        motivos.append(HIPOTESE)
    if motivos:
        return DecisaoDeTier(2, tuple(motivos))
    if veredito in NAO_ALERTAS:
        return DecisaoDeTier(1, (FILA_DE_CONFIRMACAO,))
    if severidade in SEVERIDADES_DE_ALERTA_DO_TIER_1:
        return DecisaoDeTier(1, (ALERTA_BAIXO_OU_MEDIO,))
    return DecisaoDeTier(2, (FORA_DAS_REGRAS,))


def sugestao_confere(relato: RelatoV2) -> bool:
    """O Tier sugerido pelo Guardião coincide com o decidido. Serve de métrica, não de portão."""
    return relato.tier_sugerido == decidir_tier(relato).tier
