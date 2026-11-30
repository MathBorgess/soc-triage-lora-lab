import json
import typing

import pytest
from pydantic import ValidationError

from soc_triage.guardiao import relato as contrato
from soc_triage.guardiao.relato import RelatoV2, validar_json
from soc_triage.schema import LogSource, NormalizedEvent, Severity, Triage, Verdict


def _validar(payload):
    return validar_json(json.dumps(payload))


def test_versao_do_contrato():
    assert contrato.VERSAO_CONTRATO == "relato-v2.0"


def test_aceita_o_relato_canonico(relato_v2):
    relato = _validar(relato_v2)
    assert relato.triage.verdict == "malicious"
    assert [passo.tipo for passo in relato.cadeia_de_evidencias] == [
        "fato",
        "fato",
        "ausencia",
        "fato",
        "inferencia",
    ]
    assert relato.hipotese_de_vulnerabilidade.cwe == "CWE-307"
    assert relato.tier_sugerido == 2


def test_reaproveita_a_triagem_e_os_enums_do_v1():
    campos = RelatoV2.model_fields
    assert campos["triage"].annotation is Triage
    assert campos["normalized_event"].annotation is NormalizedEvent
    assert Verdict in typing.get_args(contrato.Passo.model_fields["veredito"].annotation)
    assert typing.get_args(Triage.model_fields["severity"].annotation) == typing.get_args(Severity)
    assert typing.get_args(contrato.Modalidade) == (LogSource, typing.Literal["audit"])


def test_campos_na_ordem_de_geracao():
    assert list(RelatoV2.model_fields) == [
        "log_source",
        "normalized_event",
        "evidencia",
        "cadeia_de_evidencias",
        "triage",
        "risco_de_falso_positivo",
        "hipotese_de_vulnerabilidade",
        "handoff",
        "tier_sugerido",
    ]


@pytest.mark.parametrize("modalidade", [*typing.get_args(LogSource), "audit"])
def test_aceita_as_modalidades_do_v1_e_audit(relato_v2, modalidade):
    relato_v2["log_source"] = modalidade
    assert _validar(relato_v2).log_source == modalidade


def test_rejeita_modalidade_fora_do_contrato(relato_v2):
    relato_v2["log_source"] = "windows"
    with pytest.raises(ValidationError, match="literal_error"):
        _validar(relato_v2)


@pytest.mark.parametrize(
    "caminho",
    [
        (),
        ("normalized_event",),
        ("triage",),
        ("evidencia", 0),
        ("cadeia_de_evidencias", 0),
        ("hipotese_de_vulnerabilidade",),
        ("handoff",),
        ("handoff", "verificado", 0),
        ("handoff", "proximas_consultas", 0),
    ],
)
def test_rejeita_chaves_extras(relato_v2, caminho):
    alvo = relato_v2
    for passo in caminho:
        alvo = alvo[passo]
    alvo["inesperado"] = "valor"
    with pytest.raises(ValidationError, match="extra_forbidden"):
        _validar(relato_v2)


@pytest.mark.parametrize("wrapper", ["```json\n{}\n```", "{}\nTexto adicional", "Relato: {}"])
def test_rejeita_saida_que_nao_e_json_puro(relato_v2, wrapper):
    with pytest.raises(ValidationError, match="json_invalid"):
        validar_json(wrapper.replace("{}", json.dumps(relato_v2)))


def test_cadeia_tem_de_1_a_6_passos(relato_v2):
    passo = {"tipo": "fato", "afirmacao": "A origem errou a senha de root.", "ref": "e1"}
    relato_v2["cadeia_de_evidencias"] = [passo] * 6
    assert len(_validar(relato_v2).cadeia_de_evidencias) == 6
    for tamanho in (0, 7):
        relato_v2["cadeia_de_evidencias"] = [passo] * tamanho
        with pytest.raises(ValidationError, match="too_(short|long)"):
            _validar(relato_v2)


def test_evidencia_nao_pode_ser_vazia(relato_v2):
    relato_v2["evidencia"] = []
    with pytest.raises(ValidationError, match="too_short"):
        _validar(relato_v2)


def test_ate_3_proximas_consultas(relato_v2):
    consulta = relato_v2["handoff"]["proximas_consultas"][0]
    relato_v2["handoff"]["proximas_consultas"] = [consulta] * 3
    _validar(relato_v2)
    relato_v2["handoff"]["proximas_consultas"] = [consulta] * 4
    with pytest.raises(ValidationError, match="too_long"):
        _validar(relato_v2)


def test_verificado_cabe_nas_6_chamadas_do_episodio(relato_v2):
    item = relato_v2["handoff"]["verificado"][0]
    relato_v2["handoff"]["verificado"] = [item] * 7
    with pytest.raises(ValidationError, match="too_long"):
        _validar(relato_v2)


@pytest.mark.parametrize("tipo", ["observacao", "ausência", "inferência", "FATO"])
def test_rejeita_tipo_de_passo_desconhecido(relato_v2, tipo):
    relato_v2["cadeia_de_evidencias"][0]["tipo"] = tipo
    with pytest.raises(ValidationError, match="literal_error"):
        _validar(relato_v2)


def test_afirmacao_curta(relato_v2):
    limite = contrato.MAX_CARACTERES_DA_AFIRMACAO
    relato_v2["cadeia_de_evidencias"][0]["afirmacao"] = "a" * limite
    _validar(relato_v2)
    relato_v2["cadeia_de_evidencias"][0]["afirmacao"] = "a" * (limite + 1)
    with pytest.raises(ValidationError, match="too_long"):
        _validar(relato_v2)


@pytest.mark.parametrize(
    ("caminho", "valor"),
    [
        (("evidencia", 0, "id"), "e0"),
        (("evidencia", 0, "id"), "E1"),
        (("evidencia", 0, "id"), "c1"),
        (("evidencia", 0, "origem"), "registro"),
        (("evidencia", 0, "origem"), "c0"),
        (("evidencia", 0, "trecho"), "duas\nlinhas"),
        (("evidencia", 0, "trecho"), "   "),
        (("cadeia_de_evidencias", 0, "ref"), "e1a"),
        (("cadeia_de_evidencias", 0, "ref"), "recorte"),
        (("cadeia_de_evidencias", 0, "afirmacao"), " "),
        (("hipotese_de_vulnerabilidade", "cwe"), "307"),
        (("hipotese_de_vulnerabilidade", "cwe"), "CWE-0"),
        (("hipotese_de_vulnerabilidade", "cve"), "CVE-21-1"),
        (("handoff", "verificado", 0, "chamada"), "e1"),
        (("handoff", "resumo"), ""),
    ],
)
def test_rejeita_formato_invalido(relato_v2, caminho, valor):
    alvo = relato_v2
    for passo in caminho[:-1]:
        alvo = alvo[passo]
    alvo[caminho[-1]] = valor
    with pytest.raises(ValidationError, match="string_(pattern_mismatch|too_short)"):
        _validar(relato_v2)


@pytest.mark.parametrize(
    ("campo", "valor", "erro"),
    [
        ("risco_de_falso_positivo", "unknown", "literal_error"),
        ("risco_de_falso_positivo", 0.3, "literal_error"),
        ("tier_sugerido", 3, "literal_error"),
        ("tier_sugerido", "2", "literal_error"),
    ],
)
def test_rejeita_risco_e_tier_fora_do_enum(relato_v2, campo, valor, erro):
    relato_v2[campo] = valor
    with pytest.raises(ValidationError, match=erro):
        _validar(relato_v2)


def test_hipotese_exige_evidencia(relato_v2):
    relato_v2["hipotese_de_vulnerabilidade"]["evidencia"] = []
    with pytest.raises(ValidationError, match="too_short"):
        _validar(relato_v2)


def test_hipotese_e_campos_opcionais_podem_faltar(relato_benigno):
    del relato_benigno["hipotese_de_vulnerabilidade"]
    del relato_benigno["handoff"]["criterio"]
    del relato_benigno["handoff"]["validacao_em_laboratorio"]
    relato = _validar(relato_benigno)
    assert relato.hipotese_de_vulnerabilidade is None
    assert relato.handoff.criterio is None
    assert relato.cadeia_de_evidencias[0].veredito is None


def test_nao_converte_tipos(relato_v2):
    relato_v2["handoff"]["proximas_consultas"][0]["argumentos"]["janela_s"] = True
    with pytest.raises(ValidationError, match="int_type"):
        _validar(relato_v2)
    relato_v2["handoff"]["proximas_consultas"][0]["argumentos"]["janela_s"] = 3600
    relato_v2["cadeia_de_evidencias"][-1]["veredito"] = "unknown"
    with pytest.raises(ValidationError, match="literal_error"):
        _validar(relato_v2)
