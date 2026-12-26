import csv
import json
import runpy
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from soc_triage.guardiao.aprovacao_v2 import decisoes_do_recibo
from soc_triage.guardiao.eventos import ler
from soc_triage.guardiao.revisao import sha256


def test_recibo_vincula_propostas_recortes_e_rotulos(tmp_path):
    entrada, propostas = tmp_path / "r01", tmp_path / "propostas"
    entrada.mkdir()
    propostas.mkdir()
    dados = [
        {
            "id": k,
            "hash_recorte": k * 64,
            "grupo": k,
            "incidente": k,
            "split": s,
            "modalidade": "apache",
            "rotulo_v12": {"veredito": "benign", "severidade": "info"},
        }
        for k, s in zip(("a", "b", "c"), ("train", "valid", "test"), strict=True)
    ]
    recortes = entrada / "recortes.jsonl"
    recortes.write_text("".join(json.dumps(d) + "\n" for d in dados))
    hashes = {}
    for d in dados:
        arquivo = propostas / f"propostas-{d['split']}.csv"
        linha = {k: d[k] for k in ("id", "hash_recorte", "grupo", "split", "modalidade")}
        linha["proposta_risco"] = "low"
        with arquivo.open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=linha)
            w.writeheader()
            w.writerow(linha)
        hashes[arquivo.name] = sha256(arquivo)
    manifesto = propostas / "manifesto.json"
    manifesto.write_text(
        json.dumps(
            {"sha256_reprojecao": sha256(recortes), "recortes": 3, "sha256_propostas": hashes}
        )
    )
    recibo = tmp_path / "recibo.json"
    recibo.write_text(
        json.dumps(
            {
                "versao": "aprovacao-humana-riscos-v2-1",
                "responsavel": "responsável",
                "data": "2026-11-30",
                "decisao_rotulos": "confirmar_veredito_e_severidade_v12",
                "decisao_riscos": "aprovar_todas_propostas",
                "total": 3,
                "sha256_manifesto_propostas": sha256(manifesto),
            }
        )
    )
    assert set(decisoes_do_recibo(entrada, propostas, recibo, dados)) == {"a", "b", "c"}
    with pytest.raises(ValueError, match="diverge"):
        decisoes_do_recibo(entrada, propostas, recibo, [{**d, "grupo": "outro"} for d in dados])
    (propostas / "propostas-test.csv").write_text("mudou")
    with pytest.raises(ValueError, match="SHA-256"):
        decisoes_do_recibo(entrada, propostas, recibo, dados)


def test_episodio_exclui_linha_posterior_empate_entre_fontes_e_anterior_a_24h():
    modulo = runpy.run_path(
        str(Path(__file__).resolve().parents[1] / "scripts/19_exportar_episodios_treino.py")
    )

    def raw(hora):
        return (
            f"{hora} test sshd[3]: Accepted publickey for root from 192.0.2.1 port 20 ssh2".encode()
        )

    cedo = raw("2026-11-28T02:30:00+00:00")
    antes = raw("2026-11-30T02:29:00+00:00")
    igual = raw("2026-11-30T02:30:00+00:00")
    acervo = SimpleNamespace(
        iterar=lambda arquivo, membro: enumerate([cedo, antes, igual, igual], 1)
    )
    ancora = ler("linux_auth", igual.decode(), "a::", 3)
    assert ancora.instante == datetime(2026, 11, 30, 2, 30, tzinfo=UTC)
    exemplo = SimpleNamespace(grupo="grupo-de-treino")
    ambiente, linhas = modulo["eventos_do_episodio"](
        acervo, [("linux_auth", "a", ""), ("linux_auth", "b", "")], exemplo, ancora
    )
    assert len(ambiente) == 3
    assert {(e["fonte"], e["linha"]) for e in linhas} == {("a::", 2), ("a::", 3), ("b::", 2)}
    assert {e["split"] for e in linhas} == {"train"}
