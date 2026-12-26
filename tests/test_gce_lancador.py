"""O lançador da GCE em DRY_RUN=1 só imprime os comandos e nunca chama o gcloud."""

import os
import subprocess
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[1]
LANCADOR = RAIZ / "gce" / "01_rodar_teste.sh"


@pytest.fixture
def gcloud_falso(tmp_path):
    """Põe no PATH um gcloud que só registra cada chamada."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    chamadas = tmp_path / "chamadas-gcloud.txt"
    gcloud = bin_dir / "gcloud"
    gcloud.write_text(f'#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "{chamadas}"\n')
    gcloud.chmod(0o755)
    return bin_dir, chamadas


def simular(tmp_path, bin_dir, **variaveis):
    env_gce = tmp_path / ".env"
    env_gce.write_text(
        "GCP_PROJETO=projeto-teste\nGCP_BUCKET=bucket-teste\n"
        "GCP_ZONA_A100=us-central1-a\nGCP_ZONA_L4=us-central1-b\n"
    )
    env = {
        **{k: v for k, v in os.environ.items() if k != "IMAGEM_FAMILIA"},
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "ENV_GCE": str(env_gce),
        "DRY_RUN": "1",
        **variaveis,
    }
    return subprocess.run(
        ["bash", str(LANCADOR), "e4b-l4", str(tmp_path / "saida")],
        env=env,
        capture_output=True,
        check=False,
        text=True,
        timeout=60,
    )


def test_simulacao_nao_chama_o_gcloud(tmp_path, gcloud_falso):
    bin_dir, chamadas = gcloud_falso

    resultado = simular(tmp_path, bin_dir)

    assert resultado.returncode == 0, resultado.stdout + resultado.stderr
    assert not chamadas.exists(), chamadas.read_text()
    assert "(simulação) gcloud compute instances create" in resultado.stdout
    assert "--image-family=\\<familia-da-imagem\\>" in resultado.stdout


def test_simulacao_usa_a_familia_informada(tmp_path, gcloud_falso):
    bin_dir, chamadas = gcloud_falso

    resultado = simular(tmp_path, bin_dir, IMAGEM_FAMILIA="common-cu128-ubuntu-2204-py310")

    assert resultado.returncode == 0, resultado.stdout + resultado.stderr
    assert not chamadas.exists(), chamadas.read_text()
    assert "--image-family=common-cu128-ubuntu-2204-py310" in resultado.stdout
