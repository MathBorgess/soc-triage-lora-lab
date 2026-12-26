import csv
import hashlib
import json
from dataclasses import replace

import pytest

from soc_triage.guardiao.ambiente import AmbienteDeTreino
from soc_triage.guardiao.dataset_v2 import (
    construir,
    incorporar_decisao,
    montar,
    selecionar,
    validar_destino,
)
from soc_triage.guardiao.derivacao import ParaRevisao, conferir_consulta, planejar
from soc_triage.guardiao.eventos import ler
from soc_triage.guardiao.portao import conferir
from soc_triage.guardiao.recorte import Recorte, Sinal, contexto, registro, sha256_texto
from soc_triage.guardiao.relato import validar_json
from soc_triage.guardiao.v12 import ExemploV12
from soc_triage.runlog import sha256

IP = "192.0.2.25"
BRUTAS = [
    f'{IP} - - [01/Jan/2020:00:00:{segundo} +0000] "GET /{rota} HTTP/1.1" {codigo} 8'
    for segundo, rota, codigo in (("00", "a", 200), ("02", "b", 403), ("02", "futuro", 404))
]
RESUMO = "De 00:00:00 a 00:00:02 (2 s; âncora 01/Jan/2020:00:00:02 +0000): 2 requisições até a âncora; status 200×1, 403×1."
ALVO = {
    "log_source": "apache",
    "normalized_event": {"src_ip": IP, "iocs": [IP]},
    "triage": {
        "verdict": "suspicious",
        "severity": "low",
        "rationale": "A origem recebeu uma recusa.",
    },
}


def preparar(raiz, *, mudanca=False, resumo=RESUMO, forgery=False, grupo_compartilhado=False):
    arquivo = "data/raw/acesso.log"
    raw = raiz / arquivo
    raw.parent.mkdir(parents=True)
    raw.write_text("\n".join(BRUTAS) + "\n")
    processados = raiz / "data/processed"
    entrada = processados / "r01"
    entrada.mkdir(parents=True)
    csv_dir = processados / "soc-triage-v12/splits"
    csv_dir.mkdir(parents=True)
    linha = {
        "id": "A",
        "split": "train",
        "origem": "apache",
        "grupo": "g",
        "incidente": "i",
        "dataset": "fixture",
        "localizador": "a",
        "entrada": resumo + "\n" + BRUTAS[1],
        "veredito": "suspicious",
        "severidade": "low",
        "alvo_json": json.dumps(ALVO),
    }
    rows = [linha]
    if grupo_compartilhado:
        rows.append(dict(linha, id="B", split="test", grupo="outro", incidente="outro"))
    with (csv_dir / "revisao.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=linha)
        w.writeheader()
        w.writerows(rows)
    proof = processados / "soc-triage-v9/fontes/proveniencia-lote-14.json"
    proof.parent.mkdir(parents=True)
    proof.write_text(
        json.dumps(
            {
                "provas": {
                    x["id"]: {
                        "localizador_nativo": [
                            {
                                "archive": arquivo,
                                "line": 2,
                                "sha256_line": "0" * 64 if forgery else sha256_texto(BRUTAS[1]),
                            }
                        ]
                    }
                    for x in rows
                }
            }
        )
    )
    recorte = Recorte(
        "apache",
        (contexto("Âncora: última linha do Registro."), registro(BRUTAS[0]), registro(BRUTAS[1])),
    )
    d = {
        "id": "A",
        "split": "train",
        "grupo": "g",
        "incidente": "i",
        "modalidade": "apache",
        "estado": "fila_de_revisao" if mudanca else "sem_mudanca_detectada",
        "motivos": {"exemplo": "teste"} if mudanca else {},
        "rotulo_v12": {"veredito": "suspicious", "severidade": "low", "alvo": ALVO},
        "ancora": {"arquivo": arquivo, "membro": "", "linha": 2},
        "recorte": recorte.canonico(),
        "texto_v2": recorte.texto_v2(),
        "hash_recorte": recorte.hash(),
        "sha256_entrada_v12": sha256_texto(linha["entrada"]),
    }
    (entrada / "recortes.jsonl").write_text(json.dumps(d) + "\n")
    for nome in ("fora-do-contrato.csv", "fila-de-revisao.csv"):
        (entrada / nome).write_text("")
    (entrada / "manifesto.json").write_text(
        json.dumps(
            {
                "versoes": {},
                "contagens": {"sem_mudanca_detectada": int(not mudanca)},
                "sha256": {p.name: sha256(p) for p in entrada.iterdir()},
            }
        )
    )
    return processados, entrada


def montar_revisado(veredito, curadoria="", *, sinal=True, consultar=False):
    eventos = [ler("apache", texto, "src", i) for i, texto in enumerate(BRUTAS[:2], 1)]
    ancora = eventos[-1]
    exemplo = ExemploV12(
        "A",
        "train",
        "g",
        "i",
        "apache",
        "fixture",
        RESUMO,
        "a",
        veredito=veredito,
        severidade="low",
        alvo=dict(ALVO, triage=dict(ALVO["triage"], verdict=veredito)),
    )
    decisao = {
        "veredito": veredito,
        "severidade": "low",
        "risco_de_falso_positivo": "medium",
        "contexto_curado": curadoria,
    }
    original = Recorte(
        "apache",
        (contexto("Âncora: última linha do Registro.", "ancora"), registro(ancora.texto)),
        sinais=(Sinal("teste", "v1", "Sinal do exercício"),) if sinal else (),
    )
    recorte = incorporar_decisao(original, decisao, exemplo)
    linha = montar(
        {"hash_recorte": original.hash()},
        exemplo,
        recorte,
        [ancora],
        ancora,
        AmbienteDeTreino("g", ancora.instante, eventos),
        planejar(RESUMO, ancora, eventos) if consultar else [],
        decisao,
    )
    return recorte, linha["messages"][-1]["content"]


@pytest.mark.parametrize("veredito", ["benign", "expected_admin"])
def test_rebaixamento_cita_o_contexto_humano_na_cadeia(veredito):
    autorizacao = "Manutenção autorizada para este serviço."
    recorte, texto = montar_revisado(veredito, autorizacao)
    alvo = validar_json(texto)
    assert alvo.triage.verdict == veredito
    assert alvo.evidencia[0].trecho in BRUTAS[1]
    assert alvo.evidencia[1].trecho == autorizacao
    assert conferir(texto, recorte, []).localizacao["e2"] == ("recorte.contexto",)
    assert [(p.tipo, p.ref) for p in alvo.cadeia_de_evidencias] == [
        ("fato", "e1"),
        ("fato", "e2"),
        ("inferencia", "e2"),
    ]


@pytest.mark.parametrize("veredito", ["benign", "expected_admin"])
def test_sinal_e_cabecalho_sem_fato_de_contexto_devolvem_para_revisao(veredito):
    with pytest.raises(ParaRevisao, match="rebaixamento_sem_evidencia_de_contexto"):
        montar_revisado(veredito, "  ")


def test_rebaixamento_com_campo_calculado_dispensa_contexto_humano():
    _, texto = montar_revisado("benign", consultar=True)
    alvo = validar_json(texto)
    assert alvo.evidencia[1].origem == "c1"
    assert alvo.evidencia[1].trecho == "requisicoes:2"


def test_sem_rebaixamento_a_ancora_continua_suficiente():
    for veredito, sinal in [("benign", False), ("suspicious", True)]:
        _, texto = montar_revisado(veredito, sinal=sinal)
        assert len(validar_json(texto).evidencia) == 1


def test_rebaixamento_nao_corta_contexto_para_caber_na_cadeia():
    with pytest.raises(ParaRevisao, match="cadeia_excede_seis_passos"):
        montar_revisado("expected_admin", "\n".join(f"Condição {i}" for i in range(5)))


def test_simulacao_integra_fontes_consultas_portao_e_tres_variantes(tmp_path):
    p, e = preparar(tmp_path)
    resultado = construir(p, e, p / "simulacao")
    assert resultado["por_split"] == {"train": 1, "valid": 0, "test": 0}
    row = json.loads((p / "simulacao/train.jsonl").read_text())
    assert row["simulacao"] and len(row["sha256_respostas"]) == 2
    mensagens = row["messages"]
    assert mensagens[2]["tool_calls"][0]["function"]["name"] == "requisicoes_do_cliente"
    assert mensagens[3]["tool_calls"][0]["function"]["name"] == "bloqueios_do_cliente"
    assert "futuro" not in str(mensagens)
    alvo = validar_json(mensagens[-1]["content"])
    for risco in ("low", "medium", "high"):
        texto = alvo.model_copy(update={"risco_de_falso_positivo": risco}).model_dump_json()
        assert (
            row["alternativas_de_ensaio"][risco]["sha256_relato"]
            == hashlib.sha256(texto.encode()).hexdigest()
        )
        assert 0.5 <= row["alternativas_de_ensaio"][risco]["recompensa_de_ensaio"] <= 1
    assert resultado["sha256"]["train.jsonl"] == sha256(p / "simulacao/train.jsonl")
    assert json.loads((e / "recortes.jsonl").read_text())["rotulo_v12"]["alvo"] == ALVO
    with pytest.raises(FileExistsError):
        construir(p, e, p / "simulacao")


@pytest.mark.parametrize(
    ("opcoes", "motivo"),
    [
        ({"forgery": True}, "linha_ou_sha_nativo_diverge"),
        (
            {"resumo": RESUMO.replace("2 requisições", "1 requisição")},
            "resposta_diverge:requisicoes_do_cliente.requisicoes",
        ),
        ({"grupo_compartilhado": True}, "fonte_compartilhada_sem_fronteira_de_incidente"),
    ],
)
def test_divergencia_de_resposta_sha_ou_propriedade_retorna_para_revisao(tmp_path, opcoes, motivo):
    p, e = preparar(tmp_path, **opcoes)
    m = construir(p, e, p / "simulacao")
    assert m["revisao"] == {motivo: 1}
    assert sum(m["por_split"].values()) == 0


def test_fila_nunca_entra_e_arquivo_adulterado_aborta(tmp_path):
    p, e = preparar(tmp_path, mudanca=True)
    assert construir(p, e, p / "s")["processados"] == 0
    (e / "recortes.jsonl").write_text("{}\n")
    with pytest.raises(ValueError, match="Hash"):
        construir(p, e, p / "s2")
    assert not (p / "s2").exists()


def test_grupo_nao_cruza_splits():
    e = ExemploV12("a", "train", "g", "i", "apache", "fixture", "", "")
    with pytest.raises(ValueError, match="splits"):
        selecionar([], {"a": e, "b": replace(e, id="b", split="test")})


def test_janela_zero_e_contexto_sem_atribuicao_nao_viram_alvo():
    ancora = ler("apache", BRUTAS[1], "src", 2)
    with pytest.raises(ParaRevisao, match="janela_zero"):
        planejar(RESUMO.replace("2 s;", "0 s;"), ancora, [ancora])
    with pytest.raises(ParaRevisao, match="comparador"):
        planejar("Uma quantidade desconhecida de falhas de login.", ancora, [ancora])


def test_saida_precisa_ficar_nos_processados(tmp_path):
    p, e = preparar(tmp_path)
    with pytest.raises(ValueError, match="data/processed"):
        construir(p, e, tmp_path / "docs/privado")
    (p / "link").symlink_to(tmp_path / "docs")
    with pytest.raises(ValueError, match="data/processed"):
        construir(p, e, p / "link")
    alias = tmp_path / "copia"
    alias.symlink_to(p, target_is_directory=True)
    with pytest.raises(ValueError, match="data/processed"):
        validar_destino(alias, alias / "s")


def test_fluxo_e_alerta_do_suricata_conferem_total_status_e_assinatura():
    base = {
        "timestamp": "2020-01-01T00:01:02Z",
        "src_ip": IP,
        "dest_ip": "198.51.100.9",
        "proto": "TCP",
    }
    eventos = [
        ler("suricata", json.dumps(dict(base, event_type="http", http={"status": 201})), "eve", 1),
        ler(
            "suricata",
            json.dumps(
                dict(
                    base,
                    event_type="alert",
                    alert={"signature_id": 100, "signature": "Exemplo de assinatura"},
                )
            ),
            "eve",
            2,
        ),
    ]
    linha = 'Na janela de 20 s: 1 alerta; 1 transação HTTP (201×1); assinaturas: S1="Exemplo de assinatura" ×1.'
    consultas = planejar(linha, eventos[1], eventos)
    amb = AmbienteDeTreino("g", eventos[1].instante, eventos)
    assert [conferir_consulta(amb, c).nome for c in consultas] == ["alertas_do_ip", "fluxos_entre"]
    with pytest.raises(ParaRevisao, match="status_http"):
        conferir_consulta(amb, planejar(linha.replace("201×1", "403×1"), eventos[1], eventos)[1])


def test_falhas_e_sessoes_nunca_deduzidas_da_resposta_esperada():
    ssh = f"Jan  1 00:00:01 host sshd[19]: Accepted publickey for ana from {IP} port 2 ssh2"
    evento = ler("linux_auth", ssh, "src", 1)
    linha = f"Resumo da origem {IP}, de 1 min antes do primeiro aceite até a última linha: nenhuma falha de senha, usuário inválido ou excesso de tentativas; 1 aceite por publickey para ana; 0 sessões abertas e 0 encerradas."
    ambiente = AmbienteDeTreino("g", evento.instante, [evento])
    consultas = planejar(linha, evento, [evento])
    assert [
        (r.nome, r.linhas_encontradas) for r in (conferir_consulta(ambiente, c) for c in consultas)
    ] == [("falhas_de_login", 0), ("sessoes", 1)]


@pytest.mark.parametrize(
    ("risco", "corrigir", "motivo"),
    [
        ("high", False, None),
        ("", False, "risco_de_falso_positivo_aguarda_responsavel"),
        ("high", True, "correcao_requer_alvo_e_justificativa_coerentes"),
    ],
)
def test_pacote_revisto_ate_trajetoria_com_contexto_e_risco_humanos(
    tmp_path, risco, corrigir, motivo
):
    from soc_triage.guardiao import revisao

    p, e = preparar(tmp_path, mudanca=True)
    d = json.loads((e / "recortes.jsonl").read_text())
    fila = {
        "id": "A",
        "split": "train",
        "modalidade": "apache",
        "veredito_v12": "suspicious",
        "severidade_v12": "low",
        "motivos": "contexto_da_curadoria",
        "detalhes": "",
        "hash_recorte": d["hash_recorte"],
    }
    with (e / "fila-de-revisao.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fila)
        w.writeheader()
        w.writerow(fila)
    manifesto = json.loads((e / "manifesto.json").read_text())
    manifesto["sha256"]["fila-de-revisao.csv"] = sha256(e / "fila-de-revisao.csv")
    (e / "manifesto.json").write_text(json.dumps(manifesto))
    pacotes = revisao.preparar(p, "r01", "pacotes")
    nome = next(iter(pacotes["pacotes"]))
    ficha = list(csv.DictReader((p / "pacotes/fichas" / nome).read_text().splitlines()))
    ficha[0].update(
        decisao="corrigir" if corrigir else "aprovar",
        nota="Conferido no exercício.",
        contexto_curado="Manutenção aprovada pela equipe.",
        risco_de_falso_positivo=risco,
        veredito_revisado="benign" if corrigir else "",
        severidade_revisada="low" if corrigir else "",
    )
    caminho = tmp_path / "decisao.csv"
    with caminho.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=ficha[0])
        w.writeheader()
        w.writerows(ficha)
    revisao.aplicar(p, "pacotes", [caminho], "aprovacao")
    kwargs = {"pacotes": p / "pacotes", "aprovados": p / "aprovacao"}
    resultado = construir(p, e, p / "revisados", **kwargs)
    if motivo:
        assert resultado["revisao"] == {motivo: 1}
        assert not (p / "revisados/train.jsonl").read_bytes()
    else:
        row = json.loads((p / "revisados/train.jsonl").read_text())
        assert resultado["tipo"] == "revisados" and not row["simulacao"]
        assert "alternativas_de_ensaio" not in row
        assert validar_json(row["messages"][-1]["content"]).risco_de_falso_positivo == "high"
        assert (
            "Manutenção aprovada pela equipe."
            in row["messages"][1]["content"].split("</contexto>")[0]
        )
        assert row["hash_recorte"] != row["hash_recorte_com_contexto_humano"]
    (p / "aprovacao/aprovados.jsonl").write_text("")
    with pytest.raises(ValueError, match="Hash inválido em aprovados"):
        construir(p, e, p / "repeticao", **kwargs)
