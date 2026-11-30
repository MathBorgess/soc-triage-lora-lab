import hashlib
import importlib.util
import io
import json
import os
import subprocess
import tarfile
from pathlib import Path

import pytest

from soc_triage.guardiao import treino_oficial

RAIZ = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("lancador", RAIZ / "colab/sft/lancador.py")
l = importlib.util.module_from_spec(spec)
spec.loader.exec_module(l)


def opcoes(tmp_path):
    dados = tmp_path / "dados"
    dados.mkdir()
    for nome in (
        "train.jsonl",
        "manifesto.json",
        "valid.jsonl",
        "test.jsonl",
        "treino-aprovado.jsonl",
    ):
        (dados / nome).write_bytes(nome.encode())
    cfg = tmp_path / "config"
    cfg.write_text("")
    return [
        "aquecimento-dapo",
        "--dados",
        str(dados),
        "--episodios",
        str(dados / "treino-aprovado.jsonl"),
        "--runs",
        str(tmp_path / "runs"),
        "--sessao-existente",
        "l4",
        "--config-colab",
        str(cfg),
    ]


@pytest.mark.parametrize("preservar", [False, True])
def test_pacote_privado_fechado_teto_e_ciclo_da_sessao(tmp_path, monkeypatch, preservar):
    args = opcoes(tmp_path)
    monkeypatch.setenv("TETO_UNIDADES", "1.1")
    monkeypatch.setattr(
        treino_oficial, "SHA_EPISODIOS", hashlib.sha256(b"treino-aprovado.jsonl").hexdigest()
    )
    chamadas = []
    monkeypatch.setattr(
        treino_oficial, "ler_treino", lambda treino, meta: chamadas.append((treino.name, meta.name))
    )
    if preservar:
        args.append("--preservar-sessao")
    l.preparar("sft-aquecimento-dapo-000000000001", args)
    [pasta] = (tmp_path / "runs").iterdir()
    c = json.loads((pasta / "controle.json").read_text())
    assert c["preservar"] is preservar and c["existente"] and c["teto"] == 1.1
    assert c["sha256_pacote"] == l.hash_arquivo(pasta / "entrada.tar.gz")
    assert chamadas == [("train.jsonl", "manifesto.json")]
    with tarfile.open(pasta / "entrada.tar.gz") as tar:
        assert {n for n in tar.getnames() if n.startswith("dados/")} == {
            "dados/train.jsonl",
            "dados/manifesto.json",
            "dados/treino-aprovado.jsonl",
        }
        assert {"colab/sft/aquecimento_v2.py", "colab/rl/00_smoke_dapo.py"} <= set(tar.getnames())


def test_orcamento_ou_origem_ausentes_impedem_o_envio(tmp_path, monkeypatch):
    args = opcoes(tmp_path)
    monkeypatch.delenv("TETO_UNIDADES", raising=False)
    with pytest.raises(SystemExit):
        l.preparar("teste", args)
    monkeypatch.setenv("TETO_UNIDADES", "1.5")
    with pytest.raises(ValueError, match="Episódios"):
        l.preparar("teste", args)
    assert not (tmp_path / "runs").exists()


def tar_do_adaptador(pasta, adulterar=False):
    cfg = b"{}"
    peso = b"fatores"
    params = json.dumps(
        {
            "estado": "concluido",
            "passos": [{}] * 7,
            "sha256_config_adaptador": hashlib.sha256(cfg).hexdigest(),
            "sha256_adaptador": hashlib.sha256(peso).hexdigest(),
        }
    ).encode()
    orig = json.dumps(
        {
            "manifesto_sha256": treino_oficial.SHA_MANIFESTO,
            "treino_sha256": treino_oficial.SHA_TREINO,
        }
    ).encode()
    with tarfile.open(pasta / "adaptadores.tar.gz", "w:gz") as tar:
        for nome, b in (
            ("config-efetiva.json", orig),
            ("metricas.json", params),
            ("adaptador/adapter_config.json", cfg),
            ("adaptador/adapter_model.safetensors", b"outro" if adulterar else peso),
        ):
            m = tarfile.TarInfo("aquecimento/" + nome)
            m.size = len(b)
            tar.addfile(m, io.BytesIO(b))


def test_tar_integro_recolhido_e_corrupcao_rejeitada(tmp_path):
    tar_do_adaptador(tmp_path, adulterar=True)
    with pytest.raises(ValueError, match="SHA-256 interno"):
        l.conferir_aquecimento(tmp_path)
    assert not (tmp_path / "aquecimento").exists()
    tar_do_adaptador(tmp_path)
    l.conferir_aquecimento(tmp_path)
    assert (tmp_path / "aquecimento/adaptador/adapter_model.safetensors").read_bytes() == b"fatores"


def test_retomada_envia_apenas_episodios_e_adaptador_verificado(tmp_path, monkeypatch):
    args = opcoes(tmp_path)
    args[0] = "dapo-smoke"
    args[3:5] = ["--origem-aquecimento", str(tmp_path / "aquecimento")]
    monkeypatch.setattr(
        treino_oficial, "SHA_EPISODIOS", hashlib.sha256(b"treino-aprovado.jsonl").hexdigest()
    )
    tar_do_adaptador(tmp_path)
    l.conferir_aquecimento(tmp_path)
    l.preparar("sft-dapo-smoke-000000000001", args)
    [pasta] = (tmp_path / "runs").iterdir()
    c = json.loads((pasta / "controle.json").read_text())
    assert c["retomada_aquecimento"]
    assert c["sha256_pacote"] == l.hash_arquivo(pasta / "entrada.tar.gz")
    with tarfile.open(pasta / "entrada.tar.gz") as tar:
        arquivos = set(tar.getnames())
        assert {n for n in arquivos if n.startswith("dados/")} == {"dados/treino-aprovado.jsonl"}
        assert "colab/sft/aquecimento_v2.py" in arquivos
        assert {n for n in arquivos if n.startswith("aquecimento-recolhido/")} == {
            "aquecimento-recolhido/" + n for n in l.ARQUIVOS_AQUECIMENTO
        }


def test_timeout_do_diagnostico_nao_impede_a_coleta_principal(tmp_path, monkeypatch):
    chamadas = []
    monkeypatch.setattr(l, "recolher_avaliacao", lambda *_: chamadas.append("resultados"))

    def atrasar(_pasta, _controle, _remoto, nome, limite):
        chamadas.append(nome)
        raise subprocess.TimeoutExpired("download", limite)

    monkeypatch.setattr(l, "baixar", atrasar)
    l.recolher(tmp_path, {"modo": "dapo-smoke", "retorno": 0})
    assert chamadas == ["resultados", "etapa", "vm.log"]


def test_preparo_integral_real_quando_dados_disponiveis(tmp_path, monkeypatch):
    if not (os.getenv("SOC_V2_DATASET") and os.getenv("SOC_V2_EPISODIOS")):
        pytest.skip("Requer o lote oficial e episódios privados locais.")
    args = opcoes(tmp_path)
    args[2] = os.environ["SOC_V2_DATASET"]
    args[4] = os.environ["SOC_V2_EPISODIOS"]
    monkeypatch.setenv("TETO_UNIDADES", "1.25")
    l.preparar("sft-aquecimento-dapo-000000000002", args)
    [pasta] = (tmp_path / "runs").iterdir()
    with tarfile.open(pasta / "entrada.tar.gz") as tar:
        for nome, hash_ in [
            ("dados/train.jsonl", treino_oficial.SHA_TREINO),
            ("dados/manifesto.json", treino_oficial.SHA_MANIFESTO),
            ("dados/treino-aprovado.jsonl", treino_oficial.SHA_EPISODIOS),
        ]:
            assert hashlib.file_digest(tar.extractfile(nome), "sha256").hexdigest() == hash_
