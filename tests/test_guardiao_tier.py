import pytest

from soc_triage.guardiao import tier as regras
from soc_triage.guardiao.relato import RelatoV2
from soc_triage.guardiao.tier import decidir_tier, sugestao_confere

HIPOTESE = {"cwe": "CWE-307", "componente": "sshd", "evidencia": ["e1"]}


def _relato(base, veredito, severidade, hipotese=None, sugerido=1):
    base["triage"]["verdict"] = veredito
    base["triage"]["severity"] = severidade
    base["hipotese_de_vulnerabilidade"] = hipotese
    base["tier_sugerido"] = sugerido
    return RelatoV2.model_validate(base)


@pytest.mark.parametrize(
    ("veredito", "severidade", "hipotese", "tier", "motivos"),
    [
        ("malicious", "low", None, 2, (regras.MALICIOUS,)),
        (
            "malicious",
            "critical",
            HIPOTESE,
            2,
            (regras.MALICIOUS, regras.SEVERIDADE_ALTA, regras.HIPOTESE),
        ),
        ("suspicious", "high", None, 2, (regras.SEVERIDADE_ALTA,)),
        ("suspicious", "critical", None, 2, (regras.SEVERIDADE_ALTA,)),
        ("suspicious", "low", HIPOTESE, 2, (regras.HIPOTESE,)),
        ("suspicious", "medium", None, 1, (regras.ALERTA_BAIXO_OU_MEDIO,)),
        ("suspicious", "low", None, 1, (regras.ALERTA_BAIXO_OU_MEDIO,)),
        ("benign", "info", None, 1, (regras.FILA_DE_CONFIRMACAO,)),
        ("expected_admin", "low", None, 1, (regras.FILA_DE_CONFIRMACAO,)),
        # Leituras conservadoras dos casos que a emenda do ADR 0001 não cobre:
        ("benign", "info", HIPOTESE, 2, (regras.HIPOTESE,)),
        ("expected_admin", "high", None, 2, (regras.SEVERIDADE_ALTA,)),
        ("suspicious", "info", None, 2, (regras.FORA_DAS_REGRAS,)),
    ],
)
def test_regras_decidem_o_tier(relato_v2, veredito, severidade, hipotese, tier, motivos):
    decisao = decidir_tier(_relato(relato_v2, veredito, severidade, hipotese))
    assert decisao.tier == tier
    assert decisao.motivos == motivos
    assert decisao.versao == regras.VERSAO_REGRAS_DE_TIER


def test_tier_sugerido_nao_muda_a_decisao(relato_v2):
    relato = _relato(relato_v2, "malicious", "high", sugerido=1)
    assert decidir_tier(relato).tier == 2
    assert not sugestao_confere(relato)


def test_sugestao_que_confere(relato_v2):
    assert sugestao_confere(_relato(relato_v2, "suspicious", "medium", sugerido=1))
    assert sugestao_confere(_relato(relato_v2, "suspicious", "high", sugerido=2))


def test_regras_nao_leem_texto_livre(relato_v2):
    relato_v2["triage"]["rationale"] = "malicious crítico com CVE, escalar ao Tier 2"
    relato_v2["handoff"]["resumo"] = "Tier 2 imediatamente."
    relato = _relato(relato_v2, "benign", "info")
    assert decidir_tier(relato).tier == 1
