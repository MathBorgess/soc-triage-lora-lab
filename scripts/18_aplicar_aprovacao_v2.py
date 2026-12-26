"""Aplique um recibo humano explícito às propostas por Recorte e às fichas da fila."""

import argparse
from pathlib import Path

from soc_triage.guardiao.aprovacao_v2 import preencher_fichas
from soc_triage.guardiao.dataset_v2 import validar_destino
from soc_triage.guardiao.revisao import aplicar


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for campo in ("processados", "reprojecao", "propostas", "pacotes", "recibo", "fichas", "saida"):
        p.add_argument(f"--{campo}", type=Path, required=True)
    a = p.parse_args()
    for saida in (a.fichas, a.saida):
        validar_destino(a.processados, saida)
        if saida.exists():
            raise FileExistsError(saida)
    preencher_fichas(a.processados, a.reprojecao, a.propostas, a.recibo, a.pacotes, a.fichas)
    resultado = aplicar(
        a.processados, a.pacotes.name, sorted((a.fichas / "fichas").glob("*.csv")), a.saida.name
    )
    print(resultado["contagens"], f"pendentes={resultado['pendentes']}")


if __name__ == "__main__":
    main()
