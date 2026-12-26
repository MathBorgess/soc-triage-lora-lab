import importlib.util
from pathlib import Path

ARQUIVO = Path(__file__).resolve().parents[1] / "scripts/17_propor_risco_v2.py"
SPEC = importlib.util.spec_from_file_location("proposta_risco", ARQUIVO)
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)


def test_conta_privilegiada_exige_uso_observado():
    assert mod.proposta("linux_auth", ["sshd: Failed password for invalid user root"])[0] == "low"
    assert mod.proposta("linux_auth", ["sshd: Accepted publickey for root from lab"])[0] == "high"
    assert (
        mod.proposta("linux_auth", ["sshd: session opened for user ana by (uid=0)"])[0] == "medium"
    )


def test_consequencia_operacional_da_requisicao_http():
    assert mod.proposta("apache", ['"GET /logo.png HTTP/1.1" 200'])[0] == "low"
    assert mod.proposta("apache", ['"POST /wp-admin/ HTTP/1.1" 403'])[0] == "medium"
    assert mod.proposta("apache", ['"POST /wp-admin/ HTTP/1.1" 200'])[0] == "high"


def test_assinatura_nao_determina_dano_de_um_alarme_falso():
    assert mod.proposta("suricata", ['{"alert":{"severity":1}}'])[0] == "medium"
    assert mod.proposta("suricata", ['{"app_proto":"ldap"}'])[0] == "high"
