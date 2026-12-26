"""Mede as Trajetórias com o template nativo do E4B e propõe uma janela para decisão humana."""

import argparse
import json
from collections import Counter
from pathlib import Path

from transformers import AutoTokenizer

from soc_triage.runlog import sha256

INTERVALO = 256


def alvos_para_medicao(registro: dict, texto: str) -> list[str]:
    relato = json.loads(texto)
    risco = relato["risco_de_falso_positivo"]
    alternativas = ("low", "medium", "high")
    if risco not in alternativas:
        raise ValueError("Risco de falso positivo inválido.")
    if registro.get("simulacao") is False:
        return [texto]
    if registro.get("simulacao") is not True or risco != registro.get("risco_apenas_para_ensaio"):
        raise ValueError("Falta a identificação da simulação ou do alvo oficial.")
    return [
        json.dumps(
            {**relato, "risco_de_falso_positivo": valor}, ensure_ascii=False, separators=(",", ":")
        )
        for valor in alternativas
    ]


def medir(split: Path, tokenizer) -> dict:
    histograma = Counter()
    com_chamadas = acima_de_1024 = maior = 0
    with split.open(encoding="utf-8") as linhas:
        for numero, linha in enumerate(linhas, 1):
            registro = json.loads(linha)
            mensagens = registro["messages"]
            if (
                not mensagens
                or mensagens[-1]["role"] != "assistant"
                or not mensagens[-1]["content"]
            ):
                raise ValueError(f"{split.name}, linha {numero}: falta o Relato final.")
            tamanhos = []
            for alvo in alvos_para_medicao(registro, mensagens[-1]["content"]):
                tokens = tokenizer.apply_chat_template(
                    [*mensagens[:-1], {**mensagens[-1], "content": alvo}],
                    tools=registro.get("tools"),
                    tokenize=True,
                    add_generation_prompt=False,
                    enable_thinking=False,
                    truncation=False,
                    return_dict=False,
                )
                tamanhos.append(len(tokens))
            tamanho = max(tamanhos)
            if not tamanho:
                raise ValueError(f"{split.name}, linha {numero}: template vazio.")
            histograma[(tamanho - 1) // INTERVALO] += 1
            com_chamadas += any(m.get("tool_calls") for m in mensagens)
            maior = max(maior, tamanho)
            acima_de_1024 += tamanho > 1024
    return {
        "sha256": sha256(split),
        "total": sum(histograma.values()),
        "com_chamadas": com_chamadas,
        "acima_de_1024": acima_de_1024,
        "maximo": maior,
        "histograma": {
            f"{i * INTERVALO + 1}-{(i + 1) * INTERVALO}": histograma[i] for i in sorted(histograma)
        },
    }


def inspecionar(dataset: Path, tokenizer) -> dict:
    splits = {nome: medir(dataset / f"{nome}.jsonl", tokenizer) for nome in ("train", "valid")}
    maior = max(item["maximo"] for item in splits.values())
    return {
        "enable_thinking": False,
        "splits": splits,
        "janela_proposta": ((maior + INTERVALO - 1) // INTERVALO) * INTERVALO if maior else None,
        "criterio": "Menor múltiplo de 256 que cobre treino e validação. Na simulação, conta a variante mais longa de cada Recorte.",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", required=True, type=Path)
    parser.add_argument("--tokenizer", required=True, type=Path, help="Snapshot local do E4B.")
    parser.add_argument("--saida", required=True, type=Path)
    args = parser.parse_args()
    tokenizer = AutoTokenizer.from_pretrained(args.tokenizer, local_files_only=True)
    resultado = inspecionar(args.dataset, tokenizer)
    resultado["tokenizer_sha256"] = {
        arq: sha256(args.tokenizer / arq)
        for arq in ("tokenizer.json", "tokenizer_config.json", "chat_template.jinja")
    }
    with args.saida.open("x", encoding="utf-8") as arquivo:
        arquivo.write(json.dumps(resultado, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
