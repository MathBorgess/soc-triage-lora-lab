"""Continuação verificável do Run 2 convertido. O prefixo recuperado permanece no Mac."""

import hashlib
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory

from soc_triage.evaluation import meets_targets, score_response, summarize

MODELO = "MathBorgess/gemma-4-e4b-it-soc-triage-run2"
REVISAO = "41314379f0b87ce1238da66641776cc0a1b109df"
HASHES = {
    "adapter_config.json": "436686854e543268a657f39317477fac7c441396b30ec8640763c9b39d5d25df",
    "adapter_model.safetensors": "79ce778d815745013fdab8b4fc85e8956f4ae11baf22d864c096ccfaab6675aa",
}
SHA_VALID = "67639bb399077c05b4e667c194155ac420b284de4b2a8d8188f51eb9e09dde19"
N_PREFIXO, N_TOTAL, LOTE = 152, 177, 4
INICIO = N_PREFIXO - LOTE


def sha(arq):
    with arq.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def carregar_json(arq):
    return json.loads(arq.read_bytes())


def carregar_linhas(bruto):
    if not bruto.endswith(b"\n"):
        raise ValueError("A última linha JSONL está incompleta.")
    return [json.loads(x) for x in bruto.splitlines()]


def conferir_linhas(predicoes, rows, inicio):
    for i, p in enumerate(predicoes, inicio):
        mensagens = rows[i]["messages"]
        alvo = json.loads(mensagens[2]["content"])
        if (
            p["index"] != i
            or p["split"] != "valid"
            or p["true_log_source"] != alvo["log_source"]
            or p["true_verdict"] != alvo["triage"]["verdict"]
        ):
            raise ValueError(f"Ordem ou referência divergiu no índice {i}.")
        pontos = score_response(p["response"], mensagens[1]["content"])
        if any(p.get(k) != v for k, v in pontos.items()):
            raise ValueError(f"Reavaliação da resposta divergiu no índice {i}.")
        n = p["generation_tokens"]
        if (
            type(n) is not int
            or not 1 <= n <= 512
            or type(p["prompt_tokens"]) is not int
            or not 0 < p["prompt_tokens"] <= 1024
            or not math.isfinite(p["generation_tps"])
            or p["generation_tps"] < 0
            or p["finish_reason"] not in ("length", "stop")
            or (p["finish_reason"] == "length" and n != 512)
        ):
            raise ValueError(f"Metadados de geração inválidos no índice {i}.")


def assinatura(p):
    campos = ["index", "response", "prompt_tokens", "generation_tokens", "finish_reason"]
    return hashlib.sha256(
        json.dumps([p[k] for k in campos], ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def preparar(origem, valid, preset, destino):
    meta = carregar_json(origem / "proveniencia.json")
    controle = carregar_json(origem.parent / "controle.json")
    if (
        meta["indices"] != [0, N_PREFIXO - 1]
        or meta["retorno_vm"] != 0
        or meta["resultado_completo_remoto_recuperado"] is not False
        or controle["modo"] != "run2-bf16"
        or controle["retorno"] != 0
    ):
        raise ValueError("A proveniência não identifica o prefixo da rodada concluída.")
    for nome in ("config-efetiva.json", "predicoes-valid.jsonl"):
        if sha(origem / nome) != meta["sha256"][nome]:
            raise ValueError(f"SHA-256 divergente na coleta anterior: {nome}.")
    cfg = carregar_json(origem / "config-efetiva.json")
    if (
        cfg["modo"] != "run2-bf16"
        or cfg["etapa"] != "geracao_gulosa_validacao"
        or cfg["origem_adaptador"]["sha256_arquivos"] != HASHES
        or cfg["sha256"]["valid.jsonl"] != SHA_VALID
        or sha(valid) != SHA_VALID
        or cfg["sha256"][preset.name] != sha(preset)
        or cfg["generation"]
        != {
            "temperature": 0.0,
            "max_tokens": 512,
            "seed": 42,
            "do_sample": False,
            "num_beams": 1,
            "batch_size_inicial": LOTE,
        }
    ):
        raise ValueError("O primeiro segmento diverge do contrato da avaliação convertida.")
    bruto = (origem / "predicoes-valid.jsonl").read_bytes()
    predicoes = carregar_linhas(bruto)
    rows = carregar_linhas(valid.read_bytes())
    if len(predicoes) != N_PREFIXO or len(rows) != N_TOTAL:
        raise ValueError("Contagem fora da continuação de 152 para 177 exemplos.")
    conferir_linhas(predicoes, rows, 0)
    plano = {
        k: cfg[k]
        for k in (
            "gpu",
            "dtype",
            "model",
            "source_revision",
            "sha256",
            "generation",
            "generation_eos",
            "disable_thinking",
            "prompt_version",
            "versoes",
            "cuda_torch",
        )
    }
    plano.update(
        sha256_prefixo=meta["sha256"]["predicoes-valid.jsonl"],
        sha256_config_anterior=meta["sha256"]["config-efetiva.json"],
        assinaturas_sobreposicao=[assinatura(p) for p in predicoes[INICIO:]],
        repositorio_publico=MODELO,
        revisao_publica=REVISAO,
    )
    (destino / "prefixo-local.jsonl").write_bytes(bruto)
    arquivo = destino / "plano-recuperacao.json"
    arquivo.write_text(json.dumps(plano, ensure_ascii=False, indent=2) + "\n")
    return arquivo


def baixar_publicado(pasta):
    from huggingface_hub import hf_hub_download

    pasta.mkdir(exist_ok=False)
    for nome, esperado in HASHES.items():
        arquivo = Path(
            hf_hub_download(MODELO, nome, revision=REVISAO, token=False, local_dir=pasta)
        )
        if (
            arquivo.resolve() != (pasta / nome).resolve()
            or arquivo.is_symlink()
            or sha(arquivo) != esperado
        ):
            raise ValueError(f"SHA-256 da revisão pública divergiu: {nome}.")
    return pasta


def conferir_configuracao(plano, cfg):
    for chave in (
        "gpu",
        "dtype",
        "model",
        "source_revision",
        "sha256",
        "generation",
        "generation_eos",
        "disable_thinking",
        "prompt_version",
        "cuda_torch",
    ):
        if plano[chave] != cfg[chave]:
            raise ValueError(f"Configuração divergente entre as VMs: {chave}.")
    for pacote in ("torch", "transformers", "peft", "accelerate"):
        if plano["versoes"][pacote] != cfg["versoes"][pacote]:
            raise ValueError(f"Versão de {pacote} divergiu entre as VMs.")


def conferir_sobreposicao(plano, lote):
    if len(lote) != LOTE or [assinatura(p) for p in lote] != plano["assinaturas_sobreposicao"]:
        raise ValueError(
            "O replay do último lote da primeira L4 divergiu. Avaliação não combinada."
        )


def compor(pasta, segmento, valid):
    plano = carregar_json(pasta / "plano-recuperacao.json")
    prefixo = pasta / "prefixo-local.jsonl"
    if sha(prefixo) != plano["sha256_prefixo"] or sha(valid) != SHA_VALID:
        raise ValueError("O prefixo local ou a validação mudou antes da composição.")
    # Confere novamente os SHA remotos, mesmo no replay local posterior.
    arquivos = ("metricas.json", "config-efetiva.json", "predicoes-valid.jsonl")
    esperado = [f"{sha(segmento / n)}  {n}" for n in arquivos]
    if (segmento / "resultados.sha256").read_text().splitlines() != esperado:
        raise ValueError("SHA-256 do segmento de continuação divergiu.")
    cfg = carregar_json(segmento / "config-efetiva.json")
    if cfg["etapa"] != "concluido" or cfg["origem_adaptador"].get("revisao_publica") != REVISAO:
        raise ValueError("Segmento de continuação incompleto.")
    conferir_configuracao(plano, cfg)
    novo = (segmento / "predicoes-valid.jsonl").read_bytes()
    registros = carregar_linhas(novo)
    if len(registros) != N_TOTAL - INICIO:
        raise ValueError("Segmento de continuação incompleto.")
    conferir_sobreposicao(plano, registros[:LOTE])
    rows = carregar_linhas(valid.read_bytes())
    conferir_linhas(registros, rows, INICIO)
    conjunto = prefixo.read_bytes() + b"".join(novo.splitlines(keepends=True)[LOTE:])
    todos = carregar_linhas(conjunto)
    conferir_linhas(todos, rows, 0)
    if len(todos) != N_TOTAL:
        raise ValueError("A composição não tem 177 predições.")
    resumo = summarize(todos)
    resumo["targets"] = meets_targets(resumo)
    taxas = [p["generation_tps"] for p in todos if p["generation_tps"]]
    resumo["mean_generation_tps"] = sum(taxas) / len(taxas) if taxas else None
    nota = {
        "metodo": "duas execuções em L4 distintas",
        "indices_primeira_vm": [0, N_PREFIXO - 1],
        "indices_segunda_vm": [N_PREFIXO, N_TOTAL - 1],
        "indices_repetidos_conferidos": [INICIO, N_PREFIXO - 1],
        "sha256_prefixo": plano["sha256_prefixo"],
        "sha256_config_anterior": plano["sha256_config_anterior"],
        "sha256_predicoes_segunda_vm": sha(segmento / "predicoes-valid.jsonl"),
    }
    recursos = {
        "wall_seconds": None,
        "peak_memory_gb": None,
        "limit": None,
        "nota": "Tempo e pico do primeiro segmento não foram recuperados.",
        "segunda_vm_inclui_replay_de_quatro": carregar_json(segmento / "metricas.json")[
            "resources"
        ],
    }
    saida = pasta / "composicao"
    if saida.exists():
        raise FileExistsError(saida)
    with TemporaryDirectory(dir=pasta, prefix=".composicao-") as diretorio:
        temporario = Path(diretorio) / "pronto"
        temporario.mkdir()
        (temporario / "predicoes-valid.jsonl").write_bytes(conjunto)
        for n, obj in (
            ("metricas.json", {"valid": resumo, "resources": recursos, "composicao": nota}),
            (
                "config-efetiva.json",
                {
                    "modo": "run2-bf16",
                    "etapa": "concluido_em_duas_vms",
                    "composicao": nota,
                    "segunda_vm": "../segmento/config-efetiva.json",
                    "revisao_base": plano["source_revision"],
                    "revisao_adaptador": REVISAO,
                },
            ),
        ):
            (temporario / n).write_text(
                json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
            )
        (temporario / "resultados.sha256").write_text(
            "".join(f"{sha(temporario / n)}  {n}\n" for n in arquivos)
        )
        temporario.rename(saida)


if __name__ == "__main__":
    import sys

    acao = sys.argv[1]
    caminhos = [Path(v) for v in sys.argv[2:]]
    if acao == "preparar":
        preparar(*caminhos)
    elif acao == "compor":
        compor(*caminhos)
    elif acao == "baixar":
        print(baixar_publicado(*caminhos))
    else:
        raise SystemExit("Ação de recuperação inválida.")
