import json
import typing

import pytest

from soc_triage.guardiao import ferramentas
from soc_triage.guardiao.ferramentas import Resposta
from soc_triage.guardiao.recompensa import (
    ALEM_DO_MINIMO,
    DUPLICADA,
    FORA_DA_JANELA,
    INVALIDA,
    MATRIZ_DE_CUSTO,
    PESOS_DE_CUSTO_DO_TREINO,
    R_DO_TREINO,
    RAZOES_DA_AVALIACAO,
    Trajetoria,
    chamadas_uteis,
    contar_desnecessarias,
    custo_de_erro,
    custo_de_investigacao,
    minimo_de_chamadas_uteis,
    motivos_das_chamadas,
    pontuar,
    pontuar_grupo,
    recompensa,
)
from soc_triage.schema import Verdict

VEREDITOS = typing.get_args(Verdict)

# Matriz de custo do ADR 0008 com R = 10, copiada da tabela.
ADR_0008_R10 = {
    "malicious": {"malicious": 0, "suspicious": 1, "benign": 10, "expected_admin": 10},
    "suspicious": {"malicious": 0.5, "suspicious": 0, "benign": 5, "expected_admin": 5},
    "benign": {"malicious": 1.5, "suspicious": 1, "benign": 0, "expected_admin": 0.1},
    "expected_admin": {"malicious": 1.5, "suspicious": 1, "benign": 0.1, "expected_admin": 0},
}


def _certo(**extra):
    base = {
        "aprovado": True,
        "veredito_de_referencia": "malicious",
        "veredito": "malicious",
        "peso_de_custo": 1.0,
        "chamadas_desnecessarias": 0,
        "tokens_gerados": 0,
    }
    return recompensa(**(base | extra))


# --------------------------------------------------------------------------------------
# Matriz de custo
# --------------------------------------------------------------------------------------


def test_matriz_cobre_os_16_pares():
    assert set(MATRIZ_DE_CUSTO) == {(a, b) for a in VEREDITOS for b in VEREDITOS}


@pytest.mark.parametrize("referencia", VEREDITOS)
@pytest.mark.parametrize("veredito", VEREDITOS)
def test_matriz_igual_ao_adr_0008_com_r_10(referencia, veredito):
    assert custo_de_erro(referencia, veredito) == pytest.approx(ADR_0008_R10[referencia][veredito])


@pytest.mark.parametrize("r", RAZOES_DA_AVALIACAO)
def test_celulas_que_dependem_de_r(r):
    assert custo_de_erro("malicious", "benign", r) == r
    assert custo_de_erro("malicious", "expected_admin", r) == r
    assert custo_de_erro("suspicious", "benign", r) == r / 2
    assert custo_de_erro("suspicious", "expected_admin", r) == r / 2
    assert custo_de_erro("benign", "malicious", r) == 1.5


def test_suspicious_custa_menos_que_erro_completo_mas_nunca_zero():
    assert 0 < custo_de_erro("malicious", "suspicious") < custo_de_erro("malicious", "benign")


def test_r_e_veredito_invalidos():
    with pytest.raises(ValueError):
        custo_de_erro("malicious", "benign", 0)
    with pytest.raises(ValueError):
        custo_de_erro("malicious", "unknown")


# --------------------------------------------------------------------------------------
# Recompensa
# --------------------------------------------------------------------------------------


def test_portao_vale_menos_um():
    assert _certo(aprovado=False) == -1.0
    assert _certo(aprovado=False, veredito=None) == -1.0


@pytest.mark.parametrize(
    ("referencia", "veredito", "esperado"),
    [
        ("malicious", "benign", -1.0),
        ("malicious", "expected_admin", -1.0),
        ("malicious", "suspicious", -0.1),
        ("suspicious", "malicious", -0.05),
        ("suspicious", "benign", -0.5),
        ("benign", "malicious", -0.15),
        ("benign", "suspicious", -0.1),
        ("benign", "expected_admin", -0.01),
    ],
)
def test_relato_errado_vale_menos_custo_sobre_r(referencia, veredito, esperado):
    valor = _certo(veredito_de_referencia=referencia, veredito=veredito, tokens_gerados=900)
    assert valor == pytest.approx(esperado)


@pytest.mark.parametrize(
    ("desnecessarias", "tokens", "custo"),
    [
        (0, 0, 0.0),
        (3, 512, 0.5),
        (6, 1024, 1.0),
        (6, 0, 0.5),
        (0, 1024, 0.5),
        (0, 4096, 1.0),  # a média é limitada a 1
        (1, 256, (1 / 6 + 0.25) / 2),
    ],
)
def test_custo_de_investigacao(desnecessarias, tokens, custo):
    assert custo_de_investigacao(desnecessarias, tokens) == pytest.approx(custo)


@pytest.mark.parametrize(
    ("peso", "desnecessarias", "tokens", "esperado"),
    [
        (0.0, 6, 4096, 1.0),
        (1.0, 0, 0, 1.0),
        (1.0, 3, 512, 0.75),
        (0.5, 3, 512, 0.875),
        (1.0, 6, 4096, 0.5),
    ],
)
def test_relato_certo_vale_um_menos_meio_peso_vezes_custo(peso, desnecessarias, tokens, esperado):
    valor = _certo(
        peso_de_custo=peso, chamadas_desnecessarias=desnecessarias, tokens_gerados=tokens
    )
    assert valor == pytest.approx(esperado)


@pytest.mark.parametrize("r", RAZOES_DA_AVALIACAO)
def test_qualquer_certo_vale_mais_que_qualquer_errado(r):
    pior_certo = min(
        _certo(
            veredito_de_referencia=v,
            veredito=v,
            peso_de_custo=p,
            chamadas_desnecessarias=6,
            tokens_gerados=10_000,
            r=r,
        )
        for v in VEREDITOS
        for p in PESOS_DE_CUSTO_DO_TREINO
    )
    melhor_errado = max(
        _certo(veredito_de_referencia=a, veredito=b, r=r)
        for a in VEREDITOS
        for b in VEREDITOS
        if a != b
    )
    assert pior_certo == pytest.approx(0.5)
    assert melhor_errado < 0 < pior_certo


@pytest.mark.parametrize("r", RAZOES_DA_AVALIACAO)
def test_perder_malicious_vale_tanto_quanto_relato_invalido(r):
    assert _certo(veredito="benign", r=r) == pytest.approx(_certo(aprovado=False, r=r))


@pytest.mark.parametrize("peso", [-0.1, 1.5])
def test_peso_de_custo_fora_do_intervalo(peso):
    with pytest.raises(ValueError):
        _certo(peso_de_custo=peso)


def test_entradas_invalidas():
    with pytest.raises(ValueError):
        _certo(veredito=None)
    with pytest.raises(ValueError):
        custo_de_investigacao(-1, 0)
    with pytest.raises(ValueError):
        custo_de_investigacao(0, -1)


# --------------------------------------------------------------------------------------
# Chamadas desnecessárias
# --------------------------------------------------------------------------------------


def test_chamada_duplicada(chamadas_v2, ambiente_v2):
    repetida = ferramentas.executar(
        ambiente_v2, "falhas_de_login", {"janela_s": 600, "ip": "203.0.113.9"}
    )
    motivos = motivos_das_chamadas((*chamadas_v2, repetida))
    assert motivos == [frozenset(), frozenset(), frozenset({DUPLICADA})]


def test_janela_diferente_nao_e_duplicada(chamadas_v2, ambiente_v2):
    maior = ferramentas.executar(
        ambiente_v2, "falhas_de_login", {"ip": "203.0.113.9", "janela_s": 900}
    )
    assert contar_desnecessarias((*chamadas_v2, maior)) == 0


def test_chamada_invalida(chamadas_v2, chamada_invalida):
    assert motivos_das_chamadas((chamada_invalida, *chamadas_v2))[0] == frozenset({INVALIDA})


def test_chamada_fora_da_janela_permitida(chamadas_v2, ambiente_v2):
    larga = ferramentas.executar(ambiente_v2, "sessoes", {"usuario": "root", "janela_s": 10**6})
    assert motivos_das_chamadas((larga,)) == [frozenset({INVALIDA, FORA_DA_JANELA})]
    # Com uma janela permitida menor que a do catálogo, a chamada válida também conta.
    assert motivos_das_chamadas(chamadas_v2, janela_maxima_s=300) == [
        frozenset({FORA_DA_JANELA}),
        frozenset({FORA_DA_JANELA}),
    ]


def test_chamadas_alem_do_minimo(chamadas_v2, chamada_invalida):
    chamadas = (chamadas_v2[0], chamada_invalida, chamadas_v2[1])
    assert motivos_das_chamadas(chamadas, minimo_de_chamadas=1) == [
        frozenset(),
        frozenset({INVALIDA}),
        frozenset({ALEM_DO_MINIMO}),
    ]
    assert contar_desnecessarias(chamadas, minimo_de_chamadas=1) == 2
    assert contar_desnecessarias(chamadas, minimo_de_chamadas=2) == 1
    assert contar_desnecessarias(chamadas, minimo_de_chamadas=0) == 3
    assert contar_desnecessarias(chamadas) == 1  # sem mínimo, nada fica além dele


def test_motivos_contam_uma_vez_por_chamada(chamada_invalida):
    chamadas = (chamada_invalida, chamada_invalida)
    assert motivos_das_chamadas(chamadas)[1] == frozenset({DUPLICADA, INVALIDA})
    assert contar_desnecessarias(chamadas) == 2


def test_minimo_entre_os_corretos(chamadas_v2, chamada_invalida):
    assert minimo_de_chamadas_uteis([]) is None
    assert chamadas_uteis((*chamadas_v2, chamada_invalida)) == 2
    assert minimo_de_chamadas_uteis([chamadas_v2, chamadas_v2[:1], ()]) == 0
    assert minimo_de_chamadas_uteis([chamadas_v2, (chamada_invalida, chamadas_v2[0])]) == 1
    with pytest.raises(ValueError):
        motivos_das_chamadas(chamadas_v2, minimo_de_chamadas=-1)


def test_argumento_none_nao_diferencia_duplicada():
    a = Resposta("falhas_de_login", {"ip": "192.0.2.1", "janela_s": 60}, {}, (), 0)
    b = Resposta("falhas_de_login", {"ip": "192.0.2.1", "usuario": None, "janela_s": 60}, {}, (), 0)
    assert motivos_das_chamadas((a, b))[1] == frozenset({DUPLICADA})


# --------------------------------------------------------------------------------------
# Episódio e grupo
# --------------------------------------------------------------------------------------


def test_pontuar_relato_certo(relato_v2, recorte_v2, chamadas_v2):
    pontuacao = pontuar(
        json.dumps(relato_v2),
        recorte_v2,
        chamadas_v2,
        veredito_de_referencia="malicious",
        peso_de_custo=1.0,
        tokens_gerados=1024,
    )
    assert pontuacao.portao.aprovado
    assert pontuacao.correto
    assert pontuacao.chamadas_desnecessarias == 0
    assert pontuacao.custo_de_investigacao == pytest.approx(0.5)
    assert pontuacao.recompensa == pytest.approx(0.75)
    assert pontuacao.custo_de_erro == 0


def test_pontuar_relato_errado(relato_v2, recorte_v2, chamadas_v2):
    pontuacao = pontuar(
        json.dumps(relato_v2),
        recorte_v2,
        chamadas_v2,
        veredito_de_referencia="benign",
        peso_de_custo=0.5,
        tokens_gerados=10,
    )
    assert not pontuacao.correto
    assert pontuacao.custo_de_erro == pytest.approx(1.5)
    assert pontuacao.recompensa == pytest.approx(-0.15)


def test_pontuar_relato_reprovado(relato_v2, recorte_v2, chamadas_v2):
    relato_v2["evidencia"][0]["trecho"] = "inventado"
    pontuacao = pontuar(
        json.dumps(relato_v2),
        recorte_v2,
        chamadas_v2,
        veredito_de_referencia="malicious",
        peso_de_custo=0.0,
        tokens_gerados=10,
    )
    assert not pontuacao.portao.aprovado
    assert pontuacao.custo_de_erro is None
    assert pontuacao.recompensa == -1.0


def test_pontuar_usa_o_minimo_informado(relato_v2, recorte_v2, chamadas_v2):
    pontuacao = pontuar(
        json.dumps(relato_v2),
        recorte_v2,
        chamadas_v2,
        veredito_de_referencia="malicious",
        peso_de_custo=1.0,
        tokens_gerados=0,
        minimo_de_chamadas=1,
    )
    assert pontuacao.chamadas_desnecessarias == 1
    assert pontuacao.recompensa == pytest.approx(1 - 0.5 * (1 / 6) / 2)


def test_pontuar_grupo_tira_o_minimo_dos_corretos(
    relato_v2, relato_benigno, recorte_v2, chamadas_v2, ambiente_v2
):
    # A: correta com 2 chamadas úteis.
    a = Trajetoria(json.dumps(relato_v2), chamadas_v2, 0)
    # B: reprovada no portão e sem chamadas; não entra no mínimo.
    b = Trajetoria("não é json", (), 0)
    # C: correta com 3 chamadas úteis; a terceira fica além do mínimo de 2.
    root = ferramentas.executar(
        ambiente_v2, "falhas_de_login", {"usuario": "root", "janela_s": 600}
    )
    relato_c = json.loads(json.dumps(relato_v2))
    relato_c["evidencia"].append({"id": "e4", "origem": "c3", "trecho": "falhas_de_senha:4"})
    relato_c["cadeia_de_evidencias"].insert(
        3, {"tipo": "fato", "afirmacao": "Root somou 4 falhas de senha.", "ref": "e4"}
    )
    c = Trajetoria(json.dumps(relato_c), (*chamadas_v2, root), 0)
    # D: válida no portão, sem chamadas, mas errada; não entra no mínimo.
    relato_d = json.loads(json.dumps(relato_benigno))
    relato_d["evidencia"] = [{"id": "e1", "origem": "recorte", "trecho": "Mudança aprovada CHG-42"}]
    relato_d["cadeia_de_evidencias"] = [
        {
            "tipo": "fato",
            "afirmacao": "Mudança aprovada.",
            "ref": "e1",
            "veredito": "expected_admin",
        }
    ]
    relato_d["handoff"]["verificado"] = []
    d = Trajetoria(json.dumps(relato_d), (), 0)

    pontuacoes = pontuar_grupo(
        recorte_v2, [a, b, c, d], veredito_de_referencia="malicious", peso_de_custo=1.0
    )
    assert [p.portao.aprovado for p in pontuacoes] == [True, False, True, True]
    assert [p.correto for p in pontuacoes] == [True, False, True, False]
    assert [p.chamadas_desnecessarias for p in pontuacoes] == [0, 0, 1, 0]
    assert pontuacoes[0].recompensa == pytest.approx(1.0)
    assert pontuacoes[1].recompensa == -1.0
    assert pontuacoes[2].recompensa == pytest.approx(1 - 0.5 * (1 / 6) / 2)
    assert pontuacoes[3].recompensa == pytest.approx(-1.0)


def test_r_do_treino():
    assert R_DO_TREINO == 10
    assert PESOS_DE_CUSTO_DO_TREINO == (0.0, 0.25, 0.5, 0.75, 1.0)
