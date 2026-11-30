"""Vincula uma aprovação humana de lote aos hashes das propostas e de cada Recorte."""

import csv
import json
from collections import Counter

from . import revisao

SPLITS = ("train", "valid", "test")
RISCOS = {"low", "medium", "high"}


def objeto(path):
    if path.is_symlink():
        raise ValueError("O arquivo de aprovação deve ser regular.")
    return json.loads(path.read_text(encoding="utf-8"))


def sha_compativel(path, esperado):
    if path.is_symlink() or not path.is_file() or revisao.sha256(path) != esperado:
        raise ValueError(f"SHA-256 incompatível em {path.name}.")


def decisoes_do_recibo(entrada, propostas, recibo, dados):
    autorizacao = objeto(recibo)
    sha_compativel(propostas / "manifesto.json", autorizacao["sha256_manifesto_propostas"])
    registro = objeto(propostas / "manifesto.json")
    fonte = entrada / "recortes.jsonl"
    sha_compativel(fonte, registro["sha256_reprojecao"])
    if (
        autorizacao["versao"] != "aprovacao-humana-riscos-v2-1"
        or not autorizacao["responsavel"].strip()
        or not autorizacao["data"].strip()
        or autorizacao["decisao_riscos"] != "aprovar_todas_propostas"
        or autorizacao["decisao_rotulos"] != "confirmar_veredito_e_severidade_v12"
        or autorizacao["total"] != registro["recortes"]
        or set(registro["sha256_propostas"]) != {f"propostas-{s}.csv" for s in SPLITS}
    ):
        raise ValueError("O recibo não aprova explicitamente este lote e seus rótulos.")
    base = revisao.por_id(dados)
    decisoes = {}
    for split in SPLITS:
        nome = f"propostas-{split}.csv"
        sha_compativel(propostas / nome, registro["sha256_propostas"][nome])
        for item in revisao.ler_csv(propostas / nome):
            i = item["id"]
            d = base.get(i)
            if (
                not d
                or i in decisoes
                or item["split"] != split
                or item["proposta_risco"] not in RISCOS
                or any(item[k] != d[k] for k in ("split", "grupo", "modalidade", "hash_recorte"))
            ):
                raise ValueError("Uma proposta diverge do Recorte ou repete o ID.")
            decisoes[i] = {
                **{k: d[k] for k in ("id", "grupo", "split", "incidente", "hash_recorte")},
                "decisao": "aprovar",
                "veredito": d["rotulo_v12"]["veredito"],
                "severidade": d["rotulo_v12"]["severidade"],
                "risco_de_falso_positivo": item["proposta_risco"],
                "contexto_curado": "",
                "nota": "Aprovação do lote vinculada ao recibo do responsável.",
            }
    if set(decisoes) != set(base) or len(decisoes) != autorizacao["total"]:
        raise ValueError("O recibo precisa cobrir todos os IDs da reprojeção.")
    return decisoes


def preencher_fichas(processados, entrada, propostas, recibo, pacotes, saida):
    """Materializa as fichas dos grupos da fila. Os Recortes sem mudança usam o mesmo recibo."""
    evidencia = objeto(recibo)
    sha_compativel(entrada / "recortes.jsonl", evidencia["sha256_recortes"])
    sha_compativel(
        processados / "soc-triage-v12/splits/revisao.csv", evidencia["sha256_revisao_v12"]
    )
    sha_compativel(pacotes / "manifesto.json", evidencia["sha256_manifesto_pacotes"])
    dados = [json.loads(l) for l in (entrada / "recortes.jsonl").read_bytes().splitlines()]
    decisoes = decisoes_do_recibo(entrada, propostas, recibo, dados)
    fila = {r["id"] for r in dados if r["estado"] == "fila_de_revisao"}
    manifesto = objeto(pacotes / "manifesto.json")
    vistos = set()
    with revisao.nova_saida(saida) as destino:
        (destino / "fichas").mkdir()
        for nome, metadados in manifesto["pacotes"].items():
            original = revisao.pasta(pacotes / "fichas", nome)
            sha_compativel(original, metadados["sha256_ficha"])
            with (destino / "fichas" / nome).open("x", encoding="utf-8", newline="") as arquivo:
                escritor = csv.DictWriter(arquivo, fieldnames=revisao.FICHA, lineterminator="\n")
                escritor.writeheader()
                for linha in revisao.ler_csv(original, revisao.FICHA):
                    i = linha["id"]
                    dec = decisoes[i]
                    if i in vistos or linha["hash_recorte"] != dec["hash_recorte"]:
                        raise ValueError("A ficha diverge do Recorte aprovado.")
                    vistos.add(i)
                    escritor.writerow(
                        {
                            **linha,
                            "decisao": dec["decisao"],
                            "veredito_revisado": dec["veredito"],
                            "severidade_revisada": dec["severidade"],
                            "risco_de_falso_positivo": dec["risco_de_falso_positivo"],
                            "nota": dec["nota"],
                        }
                    )
        if vistos != fila or len(vistos) != manifesto["itens"]:
            raise ValueError("As fichas preenchidas não cobrem todos os grupos da fila.")
        (destino / "recibo.json").write_bytes(recibo.read_bytes())
        with (destino / "decisoes-por-recorte.jsonl").open("x", encoding="utf-8") as f:
            for i in sorted(decisoes):
                f.write(json.dumps(decisoes[i], ensure_ascii=False, sort_keys=True) + "\n")
        revisao.gravar_manifesto(
            destino,
            {
                "sha256_recibo": revisao.sha256(destino / "recibo.json"),
                "sha256_decisoes": revisao.sha256(destino / "decisoes-por-recorte.jsonl"),
                "sha256_pacotes": revisao.sha256(pacotes / "manifesto.json"),
                "sha256_propostas": revisao.sha256(propostas / "manifesto.json"),
                "total": len(decisoes),
                "fichas": len(vistos),
                "riscos": dict(Counter(d["risco_de_falso_positivo"] for d in decisoes.values())),
            },
        )
