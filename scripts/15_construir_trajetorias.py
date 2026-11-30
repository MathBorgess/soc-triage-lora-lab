"""Construa Trajetórias derivadas em simulação ou a partir de revisões humanas."""

import argparse
from pathlib import Path

from soc_triage.guardiao.dataset_v2 import construir


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--processados", required=True, type=Path)
    parser.add_argument("--reprojecao", required=True, type=Path)
    parser.add_argument("--saida", required=True, type=Path)
    parser.add_argument(
        "--aprovados",
        type=Path,
        help="Pasta de decisões já aplicadas por 12_revisar_dataset_v2.py.",
    )
    parser.add_argument(
        "--pacotes", type=Path, help="Pacotes originais vinculados ao manifesto dos aprovados."
    )
    parser.add_argument("--propostas", type=Path, help="Propostas do lote aprovado.")
    parser.add_argument(
        "--fichas", type=Path, help="Fichas preenchidas e recibo de aprovação integral."
    )
    args = parser.parse_args()
    manifesto = construir(
        args.processados,
        args.reprojecao,
        args.saida,
        aprovados=args.aprovados,
        pacotes=args.pacotes,
        propostas=args.propostas,
        fichas=args.fichas,
    )
    print(manifesto["por_split"], manifesto["revisao"])


if __name__ == "__main__":
    main()
