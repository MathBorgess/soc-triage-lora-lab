"""Verifique coordenadas dos Recortes fora do contrato contra as Fontes locais."""

import argparse
import csv
import json
import os
import tempfile
from collections import Counter
from pathlib import Path

from soc_triage.guardiao.localizadores import VERSAO, recuperar, sha_arquivo
from soc_triage.guardiao.v12 import carregar_exemplos


def executar(processados: Path, reprojecao: Path, saida: Path):
    if saida.exists() or not saida.resolve().is_relative_to(processados.resolve()):
        raise ValueError("A saída exige um diretório novo dentro de data/processed.")
    fila = reprojecao / "fora-do-contrato.csv"
    base = json.loads((reprojecao / "manifesto.json").read_text())
    if sha_arquivo(fila) != base["sha256"][fila.name]:
        raise ValueError("A fila diverge do SHA-256 da reprojeção.")
    with fila.open(encoding="utf-8", newline="") as f:
        linhas = list(csv.DictReader(f))
    ids = [r["id"] for r in linhas]
    if len(ids) != len(set(ids)) or len(ids) != base["contagens"]["fora_do_contrato"]:
        raise ValueError("IDs repetidos ou contagem divergente na fila.")
    exemplos = {e.id: e for e in carregar_exemplos(processados)}
    for r in linhas:
        e = exemplos.get(r["id"])
        if e is None or (e.split, e.modalidade, e.veredito, e.familia) != (
            r["split"],
            r["modalidade"],
            r["veredito_v12"],
            r["familia"],
        ):
            raise ValueError(f"{r['id']}: fila incompatível com a v12.")
    resultados = recuperar(processados, exemplos, ids)
    with tempfile.TemporaryDirectory(dir=saida.parent, prefix=".localizadores-") as tmp:
        pasta = Path(tmp) / "resultado"
        pasta.mkdir()
        registros = pasta / "localizadores.jsonl"
        with registros.open("x") as f:
            for linha in resultados:
                f.write(json.dumps(linha, ensure_ascii=False, sort_keys=True) + "\n")
        estados = Counter(r["estado"] for r in resultados)
        manifesto = {
            "versao": VERSAO,
            "sha256_fora_do_contrato": base["sha256"][fila.name],
            "sha256_revisao_v12": sha_arquivo(processados / "soc-triage-v12/splits/revisao.csv"),
            "sha256_localizadores": sha_arquivo(registros),
            "contagens": dict(estados),
            "fracao_perda_entre_os_fora": estados["perda_de_localizador"] / len(ids) if ids else 0,
            "por_split": {
                s: dict(Counter(r["estado"] for r in resultados if r["split"] == s))
                for s in ("train", "valid", "test")
            },
        }
        (pasta / "manifesto.json").write_text(
            json.dumps(manifesto, ensure_ascii=False, indent=2) + "\n"
        )
        # Os resultados completos são publicados juntos. Outra execução nunca substitui a anterior.
        os.rename(pasta, saida)
    return manifesto


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--processados", type=Path, required=True)
    ap.add_argument("--reprojecao", type=Path, required=True)
    ap.add_argument("--saida", type=Path, required=True)
    args = ap.parse_args()
    print(
        json.dumps(
            executar(args.processados, args.reprojecao, args.saida.resolve()), ensure_ascii=False
        )
    )
