import csv
import json
from pathlib import Path

import pytest

from soc_triage.guardiao.recorte import sha256_texto
from soc_triage.guardiao.revisao import (
    COLUNAS,
    DECISAO,
    aplicar,
    interpretar,
    ler_csv,
    preparar,
)
from soc_triage.runlog import sha256


def escrever_csv(arquivo: Path, linhas, campos=None):
    with arquivo.open("w", newline="", encoding="utf-8") as fluxo:
        escritor = csv.DictWriter(fluxo, fieldnames=campos or linhas[0].keys())
        escritor.writeheader()
        escritor.writerows(linhas)


@pytest.fixture
def fontes(tmp_path):
    proc = tmp_path / "data/processed"
    v12 = proc / "soc-triage-v12/splits"
    r01 = proc / "guardiao-v2-r01"
    bruto = tmp_path / "data/raw/grupo/exemplo.log"
    provas = proc / "soc-triage-v7/fontes/proveniencia-lote-08.json"
    for pasta in (v12, r01, bruto.parent, provas.parent):
        pasta.mkdir(parents=True)
    bruto.write_text("linha de teste\n")
    v12_linhas, fila, recortes, nativos = [], [], [], {}
    for i, grupo, split in [
        (1, "treino", "train"),
        (2, "treino", "train"),
        (3, "validacao", "valid"),
    ]:
        id_ = f"id-{i}"
        entrada = "=texto do Registro\nlinha de teste"
        alvo = {"triage": {"rationale": "O serviço leu a configuração."}}
        base = {"id": id_, "split": split, "grupo": grupo, "incidente": f"caso-{i}"}
        v12_linhas.append(
            {
                **base,
                "origem": "linux_auth",
                "entrada": entrada,
                "alvo_json": json.dumps(alvo),
                "veredito": "benign",
                "severidade": "info",
                "dataset": "sintetico",
                "localizador": "linha 1",
            }
        )
        nativos[id_] = {
            "localizador_nativo": {
                "archive": "data/raw/grupo/exemplo.log",
                "sha256_por_linha": {"1": sha256_texto("linha de teste")},
            }
        }
        recortes.append(
            {
                **base,
                "estado": "fila_de_revisao",
                "hash_recorte": f"hash-{i}",
                "rotulo_v12": {"veredito": "benign", "severidade": "info", "alvo": alvo},
                "texto_v2": "<registro>\nlinha de teste\n</registro>",
                "sha256_entrada_v12": sha256_texto(entrada),
            }
        )
        fila.append(
            {
                "id": id_,
                "split": split,
                "modalidade": "linux_auth",
                "hash_recorte": f"hash-{i}",
                "veredito_v12": "benign",
                "severidade_v12": "info",
                "motivos": "contexto_da_curadoria",
                "detalhes": "Dados da agenda",
                **dict.fromkeys(DECISAO, ""),
            }
        )
    provas.write_text(json.dumps({"provas": nativos}))
    escrever_csv(v12 / "revisao.csv", v12_linhas)
    escrever_csv(r01 / "fila-de-revisao.csv", fila)
    (r01 / "recortes.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recortes))
    (r01 / "manifesto.json").write_text(
        json.dumps(
            {"sha256": {n: sha256(r01 / n) for n in ("recortes.jsonl", "fila-de-revisao.csv")}}
        )
    )
    return proc


def test_preparar_e_aplicar_dois_grupos(fontes):
    manifesto = preparar(fontes, "guardiao-v2-r01", "pacotes")
    assert manifesto["itens"] == 3
    assert len(manifesto["pacotes"]) == 2
    decisoes = []
    for nome, meta in manifesto["pacotes"].items():
        original = fontes / "pacotes" / nome
        assert sha256(original) == meta["sha256"]
        linhas = ler_csv(original, COLUNAS)
        for linha in linhas:
            assert not any(linha[c] for c in DECISAO)
            assert linha["entrada_v12"].startswith("'=")
            assert json.loads(linha["linhas_nativas_v12"])[0]["texto"] == "linha de teste"
            assert linha["texto_v2"].startswith("<registro>")
            if linha["id"] == "id-1":
                linha.update(
                    decisao="aprovar",
                    contexto_curado="Janela de manutenção.",
                    risco_de_falso_positivo="high",
                )
            elif linha["id"] == "id-2":
                linha.update(
                    decisao="corrigir",
                    veredito_revisado="expected_admin",
                    severidade_revisada="low",
                )
            else:
                linha.update(decisao="descartar", nota="Contexto insuficiente.")
        copia = fontes / nome
        if meta["split"] == "valid":
            ficha = ler_csv(fontes / "pacotes" / "fichas" / nome)
            assert sha256(fontes / "pacotes" / "fichas" / nome) == meta["sha256_ficha"]
            assert {l["id"] for l in ficha} == {l["id"] for l in linhas}
            for linha in ficha:
                linha["decisao"] = "descartar"
            escrever_csv(copia, ficha)
        else:
            escrever_csv(copia, linhas)
        decisoes.append(copia)
    resultado = aplicar(fontes, "pacotes", decisoes, "revisadas")
    assert resultado["contagens"] == {"aprovar": 1, "corrigir": 1, "descartar": 1}
    assert resultado["pendentes"] == 0
    assert resultado["sha256"]["aprovados.jsonl"] == sha256(fontes / "revisadas/aprovados.jsonl")
    aprovados = [
        json.loads(linha)
        for linha in (fontes / "revisadas/aprovados.jsonl").read_text().splitlines()
    ]
    assert [(l["id"], l["veredito"], l["split"]) for l in aprovados] == [
        ("id-1", "benign", "train"),
        ("id-2", "expected_admin", "train"),
    ]
    assert [l["risco_de_falso_positivo"] for l in aprovados] == ["high", None]
    assert aprovados[0]["contexto_curado"] == "Janela de manutenção."
    assert len((fontes / "revisadas/decisoes.jsonl").read_text().splitlines()) == 3
    with pytest.raises(FileExistsError):
        aplicar(fontes, "pacotes", decisoes, "revisadas")


@pytest.mark.parametrize(
    "campos",
    [
        {"decisao": ""},
        {"decisao": "manter"},
        {"decisao": "corrigir", "veredito_revisado": "invalid"},
        {"decisao": "corrigir", "veredito_revisado": "benign"},
        {"decisao": "aprovar", "severidade_revisada": "bad"},
        {"decisao": "aprovar", "veredito_revisado": "suspicious"},
        {"decisao": "descartar", "contexto_curado": "x"},
        {"decisao": "aprovar", "risco_de_falso_positivo": "critical"},
        {"decisao": "aprovar", "contexto_curado": "<registro>"},
    ],
)
def test_recusar_decisoes_invalidas(campos):
    with pytest.raises(ValueError):
        interpretar(
            {
                **dict.fromkeys(COLUNAS, ""),
                "veredito_v12": "benign",
                "severidade_v12": "info",
                **campos,
            }
        )


@pytest.mark.parametrize(
    "mudanca",
    [
        "faltante",
        "duplicado",
        "desconhecido",
        "evidencia",
        "incompleto",
        "divergencia",
        "sem_decisao",
    ],
)
def test_recusar_pacote_sem_publicar_saida_parcial(fontes, mudanca):
    preparar(fontes, "guardiao-v2-r01", "pacotes")
    original = fontes / "pacotes/pacote-001.csv"
    linhas = ler_csv(original)
    for l in linhas:
        l["decisao"] = "aprovar"
    if mudanca == "faltante":
        linhas.pop()
    elif mudanca == "duplicado":
        linhas.append(linhas[0])
    elif mudanca == "desconhecido":
        linhas[0]["id"] = "novo"
    elif mudanca == "evidencia":
        linhas[0]["texto_v2"] = "outro"
    elif mudanca == "incompleto":
        for l in linhas:
            del l["nota"]
    elif mudanca == "divergencia":
        with (fontes / "guardiao-v2-r01/fila-de-revisao.csv").open("a") as f:
            f.write("\n")
    else:
        linhas[-1]["decisao"] = ""
    copia = fontes / "decisoes.csv"
    escrever_csv(copia, linhas)
    with pytest.raises(ValueError):
        aplicar(fontes, "pacotes", [copia], "revisadas")
    assert not (fontes / "revisadas").exists()


def test_linha_nativa_alterada_invalida_a_preparacao(fontes):
    (fontes.parent / "raw/grupo/exemplo.log").write_text("outro registro\n")
    with pytest.raises(ValueError, match="não confere"):
        preparar(fontes, "guardiao-v2-r01", "pacotes")
    assert not (fontes / "pacotes").exists()
