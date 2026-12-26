"""Exporte episódios do treino oficial e suas janelas nativas, antes ou no instante da Âncora."""

import argparse
import base64
import hashlib
import json
from collections import defaultdict
from datetime import timedelta
from pathlib import Path

from soc_triage.guardiao.ambiente import ANO_PADRAO_SYSLOG, JANELA_MAXIMA_S, AmbienteDeTreino
from soc_triage.guardiao.aprovacao_v2 import objeto, sha_compativel
from soc_triage.guardiao.dataset_v2 import (
    incorporar_decisao,
    linha_json,
    reconstituir,
    validar_destino,
)
from soc_triage.guardiao.eventos import RelogioSyslog, ler
from soc_triage.guardiao.ferramentas import executar
from soc_triage.guardiao.fontes import Acervo
from soc_triage.guardiao.reprojecao import _iterar_eventos
from soc_triage.guardiao.revisao import nova_saida, por_id, sha256
from soc_triage.guardiao.v12 import (
    IndiceDeArquivos,
    carregar_exemplos,
    fontes_por_grupo,
    normalizar_localizador,
)


def eventos_do_episodio(acervo, chaves, exemplo, ancora):
    inicio = ancora.instante - timedelta(seconds=JANELA_MAXIMA_S)
    eventos, linhas = [], []
    for modalidade, arquivo, membro in chaves:
        fonte = f"{arquivo}::{membro}"
        relogio = RelogioSyslog(ANO_PADRAO_SYSLOG) if modalidade == "linux_auth" else None
        for numero, bruto in acervo.iterar(arquivo, membro or None):
            if fonte == ancora.fonte and numero > ancora.linha:
                break
            e = ler(modalidade, bruto.decode(errors="replace"), fonte, numero, relogio)
            if e.instante is None or not inicio <= e.instante <= ancora.instante:
                continue
            if e.instante == ancora.instante and e.fonte != ancora.fonte:
                continue
            eventos.append(e)
            linhas.append(
                {
                    "grupo": exemplo.grupo,
                    "split": "train",
                    "fonte": fonte,
                    "linha": numero,
                    "modalidade": modalidade,
                    "instante": e.instante.isoformat(),
                    "bruto_b64": base64.b64encode(bruto).decode("ascii"),
                    "sha256": hashlib.sha256(bruto).hexdigest(),
                }
            )
    return AmbienteDeTreino(exemplo.grupo, ancora.instante, eventos), linhas


def exportar(processados, entrada, oficial, fichas, ids, saida):
    validar_destino(processados, saida)
    if not ids or len(set(ids)) != len(ids):
        raise ValueError("Informe IDs de treino distintos.")
    manifesto = objeto(oficial / "manifesto.json")
    if manifesto["tipo"] != "oficial" or manifesto["split_autorizado_para_ajuste"] != "train":
        raise ValueError("A seleção precisa vir do treino oficial.")
    sha_compativel(oficial / "train.jsonl", manifesto["sha256"]["train.jsonl"])
    sha_compativel(entrada / "recortes.jsonl", manifesto["sha256_entradas"]["recortes.jsonl"])
    sha_compativel(
        fichas / "decisoes-por-recorte.jsonl", manifesto["sha256_entradas"]["decisoes_por_recorte"]
    )

    def indexar(path):
        return por_id(json.loads(l) for l in path.read_bytes().splitlines())

    treino, base, decisoes = (
        indexar(f)
        for f in (
            oficial / "train.jsonl",
            entrada / "recortes.jsonl",
            fichas / "decisoes-por-recorte.jsonl",
        )
    )
    if set(ids) - treino.keys():
        raise ValueError("Um ID solicitado não passou na construção oficial do treino.")
    exemplos = {e.id: e for e in carregar_exemplos(processados)}
    acervo = Acervo(processados.parent.parent)
    indice = IndiceDeArquivos(acervo.raiz)
    for e in exemplos.values():
        e.nativo, _ = normalizar_localizador(e.nativo_bruto, indice)
    fontes = fontes_por_grupo(exemplos.values())
    donos = defaultdict(set)
    for grupo, chaves in fontes.items():
        for chave in chaves:
            donos[chave].add(grupo)
    episodios = []
    for id_ in ids:
        e, d, r, dec = exemplos[id_], base[id_], treino[id_], decisoes[id_]
        if (
            any(v != "train" for v in (e.split, d["split"], r["split"], dec["split"]))
            or r["simulacao"] is not False
        ):
            raise ValueError("O episódio exige treino aprovado.")
        if not (
            e.grupo == d["grupo"] == r["grupo"] == dec["grupo"]
            and d["hash_recorte"] == dec["hash_recorte"] == r["hash_recorte"]
        ):
            raise ValueError("Origem, grupo ou hash do Recorte incompatível.")
        recorte = incorporar_decisao(reconstituir(d), dec, e)
        if recorte.hash() != r["hash_recorte_com_contexto_humano"]:
            raise ValueError("O recorte estruturado precisa reproduzir a entrada oficial.")
        a = d["ancora"]
        chave = (e.modalidade, a["arquivo"], a["membro"])
        chaves = [c for c in fontes[e.grupo] if c[0] == e.modalidade]
        if chave not in chaves or any(donos[c] != {e.grupo} for c in chaves):
            raise ValueError("A fonte não delimita um único grupo de treino.")
        ancora = next(iter(_iterar_eventos(acervo, chave, linhas={a["linha"]})))
        ambiente, linhas = eventos_do_episodio(acervo, chaves, e, ancora)
        hashes = []
        for msg in r["messages"]:
            for chamada in msg.get("tool_calls", []):
                f = chamada["function"]
                hashes.append(executar(ambiente, f["name"], f["arguments"]).hash())
        if hashes != r["sha256_respostas"]:
            raise ValueError("A execução no episódio não reproduz as respostas da trajetória.")
        episodios.append(
            {
                "versao": "episodio-rl-treino-1",
                "id": id_,
                "grupo": e.grupo,
                "split": "train",
                "simulacao": False,
                "recorte": {**d["recorte"], "linhas": [[l.parte, l.texto] for l in recorte.linhas]},
                "hash_recorte": recorte.hash(),
                "revisao": {
                    **{k: dec[k] for k in ("decisao", "veredito", "risco_de_falso_positivo")},
                    "sha256_manifesto": sha256(oficial / "manifesto.json"),
                },
                "ancora": {
                    "fonte": ancora.fonte,
                    "linha": ancora.linha,
                    "instante": ancora.instante.isoformat(),
                },
                "eventos": linhas,
            }
        )
    with nova_saida(saida) as destino:
        arquivo = destino / "treino-aprovado.jsonl"
        arquivo.write_text("".join(linha_json(e) for e in episodios), encoding="utf-8")
        return {
            "sha256": sha256(arquivo),
            "eventos_por_id": {e["id"]: len(e["eventos"]) for e in episodios},
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for k in ("processados", "reprojecao", "oficial", "fichas", "saida"):
        parser.add_argument(f"--{k}", required=True, type=Path)
    parser.add_argument("--ids", required=True, nargs="+")
    a = parser.parse_args()
    print(exportar(a.processados, a.reprojecao, a.oficial, a.fichas, a.ids, a.saida))


if __name__ == "__main__":
    main()
