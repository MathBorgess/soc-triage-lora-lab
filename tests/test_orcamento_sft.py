"""Testes sem VM para o teto temporal e as quedas discretas do saldo da conta."""

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

CAMINHO = Path(__file__).resolve().parents[1] / "colab" / "sft" / "lancador.py"
SPEC = importlib.util.spec_from_file_location("controle_saldo_sft", CAMINHO)
lancador = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(lancador)


def controle(teto):
    return {
        "antes": {"saldo": 100.0},
        "taxa": 2.33,
        "teto": teto,
        "inicio": 0,
        "fim": teto * 3600 / 2.34,
    }


def leitura(saldo, taxa=2.33):
    return {"saldo": saldo, "taxa": taxa, "ativas": 1}


def test_smoke_inicia_sem_cobrar_a_margem_como_consumo():
    c = controle(0.49)
    limite = c["fim"]
    assert not lancador.atualizar_orcamento(c, leitura(100), 5)
    assert c["fim"] == limite
    assert not lancador.atualizar_orcamento(c, leitura(99.81), 310)
    assert c["monitor_saldo"]["quedas_observadas"] == 0.19
    assert c["monitor_saldo"]["margem_debito"] == 0.20
    assert lancador.atualizar_orcamento(c, leitura(99.61), 610)
    assert c["monitor_saldo"]["quedas_observadas"] == 0.39
    # A coleta começa antes do prazo final; sobra uma janela limitada para o trap.
    assert 610 < c["fim"] <= limite


def test_rodada_curta_com_teto_menor_que_degrau_nao_tem_piso_artificial():
    c = controle(0.17)
    assert not lancador.atualizar_orcamento(c, leitura(100), 10)
    assert c["fim"] == pytest.approx(0.17 * 3600 / 2.34)


def test_run2_protege_transferencia_sem_somar_tempo_e_queda():
    c = controle(6)
    # Medições em degraus de 0,19 por intervalo; são outra medida do mesmo intervalo.
    for passo in range(1, 30):
        assert not lancador.atualizar_orcamento(
            c, leitura(round(100 - 0.19 * passo, 2)), passo * 285
        )
    assert c["monitor_saldo"]["quedas_observadas"] == 5.51
    assert not lancador.atualizar_orcamento(c, leitura(94.30), 8550)
    assert lancador.atualizar_orcamento(c, leitura(94.11), 8835)
    assert c["monitor_saldo"]["quedas_observadas"] == 5.89
    assert c["fim"] >= 8835


def test_recarga_na_conta_nao_apaga_quedas_anteriores_nem_estende_prazo():
    c = controle(6)
    assert not lancador.atualizar_orcamento(c, leitura(99.8, 4.66), 5)
    fim = c["fim"]
    assert not lancador.atualizar_orcamento(c, leitura(105, 2.33), 30)
    assert not lancador.atualizar_orcamento(c, leitura(104.6, 2.33), 55)
    assert c["fim"] == fim
    assert c["monitor_saldo"]["quedas_observadas"] == 0.6
    assert c["monitor_saldo"]["variacao_liquida"] == -4.6
    assert c["monitor_saldo"]["maior_queda"] == 0.4


def test_prazo_termina_imediatamente_se_queda_ja_esgotou_teto():
    c = controle(6)
    assert lancador.atualizar_orcamento(c, leitura(93.99), 100)
    assert c["fim"] == 100
    assert c["monitor_saldo"]["quedas_observadas"] == 6.01


def test_consulta_tem_intervalo_e_preserva_medicao_privada(tmp_path, monkeypatch, capsys):
    c = controle(0.49)
    agora = [50]
    monkeypatch.setattr(lancador.time, "monotonic", lambda: agora[0])
    limites = []
    saldos = iter((100, 99.61))

    def usage(controle, limite):
        limites.append(limite)
        return leitura(next(saldos))

    monkeypatch.setattr(lancador, "usage", usage)
    lancador.monitorar_orcamento(tmp_path, c)
    agora[0] += 1
    lancador.monitorar_orcamento(tmp_path, c)
    agora[0] += lancador.INTERVALO_SALDO
    with pytest.raises(TimeoutError, match="reserva"):
        lancador.monitorar_orcamento(tmp_path, c)
    assert limites == [lancador.CONSULTA_SALDO] * 2
    assert json.loads((tmp_path / "controle.json").read_text())["monitor_saldo"]["leituras"] == 2
    assert capsys.readouterr().out == ""


def test_falha_transitoria_recupera_e_perda_repetida_encerra(tmp_path, monkeypatch):
    c = controle(6)
    agora = [0]
    monkeypatch.setattr(lancador.time, "monotonic", lambda: agora[0])
    falhar = [True]

    def usage(controle, limite):
        if falhar[0]:
            raise subprocess.TimeoutExpired("usage", limite)
        return leitura(100)

    monkeypatch.setattr(lancador, "usage", usage)
    lancador.monitorar_orcamento(tmp_path, c)
    assert c["falhas_consulta_saldo"] == 1
    agora[0] += lancador.INTERVALO_SALDO
    falhar[0] = False
    lancador.monitorar_orcamento(tmp_path, c)
    assert c["falhas_consulta_saldo"] == 0
    falhar[0] = True
    agora[0] += lancador.INTERVALO_SALDO
    lancador.monitorar_orcamento(tmp_path, c)
    agora[0] += lancador.INTERVALO_SALDO
    with pytest.raises(TimeoutError, match="duas consultas"):
        lancador.monitorar_orcamento(tmp_path, c)
    assert c["falhas_consulta_saldo"] == 2
