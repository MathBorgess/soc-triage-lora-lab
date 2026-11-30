import csv
import gzip
import json
import tarfile
import zipfile
from io import BytesIO, StringIO

import pytest

from soc_triage.guardiao.localizadores import (
    Coordenada,
    Pedido,
    SemProva,
    abrir_registros,
    array_json,
    recuperar,
    selecionar,
    sha,
)
from soc_triage.guardiao.v12 import ExemploV12


def exemplo(identificador, **campos):
    dados = {
        "id": identificador,
        "split": "test",
        "grupo": "fonte/grupo",
        "incidente": "caso",
        "modalidade": "linux_auth",
        "dataset": "fonte",
        "entrada": "entrada curada",
        "localizador": "auth.log (1, 2)",
        "veredito": "benign",
    }
    return ExemploV12(**(dados | campos))


def criar_piloto(processados, override=False):
    grupo = "fonte/grupo"
    sufixo = sha(f"{grupo}\0auth.log\0{1}".encode())[:12]
    x = exemplo("AIT-H-" + sufixo)
    origem = processados / "piloto-ait-v2/fontes"
    origem.mkdir(parents=True)
    dado = {
        "id": x.id,
        "input": x.entrada,
        "group": x.grupo,
        "member": "auth.log",
        "lines": [1, 2],
        "archive": "logs.zip",
        "review_notes": "Âncora da revisão v2: linha 2" if override else "",
    }
    (origem / "harrison.jsonl").write_text(json.dumps(dado) + "\n")
    arq = processados.parent / "raw/fonte/logs.zip"
    arq.parent.mkdir(parents=True)
    with zipfile.ZipFile(arq, "w") as z:
        z.writestr("auth.log", b"primeira\nsegunda\n")
    return x


@pytest.mark.parametrize("override,posicao", [(False, 1), (True, 2)])
def test_piloto_usa_identidade_original_e_decisao_humana_posterior(tmp_path, override, posicao):
    proc = tmp_path / "processed"
    x = criar_piloto(proc, override)
    [registro] = recuperar(proc, {x.id: x}, [x.id])
    assert registro["estado"] == "localizador_verificado"
    assert registro["ancora"]["posicao"] == posicao
    assert registro["ancora"]["sha256_bytes_lidos"] == sha(
        b"segunda\n" if override else b"primeira\n"
    )
    assert registro["prova"] == "coordenada_historica"
    assert registro["split"] == "test" and "veredito" not in registro


def test_horario_incompativel_na_coordenada_historica_gera_perda(tmp_path):
    proc = tmp_path / "processed"
    x = criar_piloto(proc)
    x.alvo = {"normalized_event": {"timestamp": "2020-05-01T00:00:00Z"}}
    [r] = recuperar(proc, {x.id: x}, [x.id])
    assert r["estado"] == "perda_de_localizador"
    assert "ancora" not in r


def test_ausencia_de_prova_ou_colisao_nao_escolhe_a_ultima_linha():
    x = exemplo("AIT-H-000000000000")
    registro = {"member": "auth.log", "lines": [1, 2], "archive": "f.zip"}
    with pytest.raises(SemProva, match="ID do piloto"):
        selecionar(x, {x.id: registro}, {}, {}, {})


def test_registro_com_hash_divergente_nao_recuperado(tmp_path):
    pasta = tmp_path / "raw/organization-x-v1"
    pasta.mkdir(parents=True)
    with zipfile.ZipFile(pasta / "organization-x.zip", "w") as f:
        f.writestr("a.log.gz", gzip.compress(b"outra linha\n"))
    x = exemplo("OX07-abcdef012345", nativo_bruto="a.log.gz:1")
    x.meta = {
        "projecao_sha256": x.sha256,
        "referencias_nativas": [{"member": "a.log.gz", "line": 1, "sha256": sha(b"linha antiga")}],
    }
    [r] = recuperar(tmp_path / "processed", {x.id: x}, [x.id])
    assert r["estado"] == "perda_de_localizador"


def test_horario_ambiguo_no_membro_zip_fica_fora(tmp_path):
    pasta = tmp_path / "raw/multisource-lan-v2.0"
    pasta.mkdir(parents=True)
    horario = "2025-01-01T10:00:00Z"
    dado = json.dumps({"_source": {"@timestamp": horario}}).encode()
    with zipfile.ZipFile(pasta / "System_and_service_logs.zip", "w") as arq:
        for nome in ("a.json", "b.json"):
            arq.writestr(nome, dado)
    x = exemplo("LAN07-coleta")
    x.meta = {
        "projecao_sha256": x.sha256,
        "ancora": horario,
        "referencias_nativas": [
            {"member": nome, "sha256": sha(dado)} for nome in ("a.json", "b.json")
        ],
    }
    [r] = recuperar(tmp_path / "processed", {x.id: x}, [x.id])
    assert r["motivo"] == "Âncora ambígua"
    assert r["coincidencias"] == 2


def test_linha_em_gzip_dentro_de_tar_e_offset_de_journal(tmp_path):
    conteudo = gzip.compress(b"ignorada\nselecionada\n")
    with tarfile.open(tmp_path / "pacote.tgz", "w:gz") as pacote:
        entrada = tarfile.TarInfo("membro.gz")
        entrada.size = len(conteudo)
        pacote.addfile(entrada, BytesIO(conteudo))
    for c, esperado in [
        (Coordenada("pacote.tgz", "membro.gz", posicao=2), b"selecionada\n"),
        (Coordenada("pacote.tgz", "membro.gz", "byte", 9, 11), b"selecionada"),
    ]:
        assert next(iter(abrir_registros(tmp_path, [Pedido(c)])))[1] == esperado


def test_csv_com_cabecalhos_repetidos_restringe_o_hash_ao_campo_do_registro(tmp_path):
    with (tmp_path / "combine.csv").open("w") as arq:
        w = csv.writer(arq)
        w.writerows(
            [["a", "a", "a", "b", "c"], ["log", "x", "y", "/var/log/auth.log", "outra célula"]]
        )
    c = Coordenada("combine.csv", "/var/log/auth.log", "csv", 2)
    assert next(iter(abrir_registros(tmp_path, [Pedido(c)])))[1] == b"log"


def test_array_json_com_objeto_maior_que_um_bloco():
    objs = [{"_raw": "z" * (80 * 1024)}, {"_raw": "ok"}]
    assert list(array_json(StringIO(json.dumps(objs)))) == objs


def test_fonte_nao_pode_sair_do_acervo(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    (tmp_path / "outro").write_text("linha\n")
    with pytest.raises(SemProva):
        list(abrir_registros(raw, [Pedido(Coordenada("../outro"))]))
