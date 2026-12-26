"""Gere pacotes da fila do contrato v2 ou aplique decisões do responsável."""

import argparse
import csv
import json
from pathlib import Path

from soc_triage.guardiao.revisao import aplicar, preparar


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--processados", type=Path, required=True, help="caminho para data/processed"
    )
    modos = parser.add_subparsers(dest="acao", required=True)
    gerar = modos.add_parser("preparar")
    gerar.add_argument("--reprojecao", default="guardiao-v2-r01")
    gerar.add_argument("--saida", required=True)
    aplicar_decisoes = modos.add_parser("aplicar")
    aplicar_decisoes.add_argument(
        "--pacotes", required=True, help="nome da pasta dos pacotes originais"
    )
    aplicar_decisoes.add_argument("--decisoes", type=Path, nargs="+", required=True)
    aplicar_decisoes.add_argument("--saida", required=True)
    args = parser.parse_args()
    try:
        if args.acao == "preparar":
            resultado = preparar(args.processados.resolve(), args.reprojecao, args.saida)
            print(f"{resultado['itens']} Recortes em {len(resultado['pacotes'])} pacotes.")
        else:
            resultado = aplicar(args.processados.resolve(), args.pacotes, args.decisoes, args.saida)
            print(json.dumps(resultado["contagens"], ensure_ascii=False))
    except (ValueError, OSError, KeyError, csv.Error) as erro:
        parser.exit(2, f"{erro}\n")


if __name__ == "__main__":
    main()
