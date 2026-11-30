"""Avaliação gulosa do contrato v1 no split valid, no formato do scripts/03_evaluate.py."""

import gc
import json
import time
from pathlib import Path

from soc_triage.evaluation import meets_targets, score_response, summarize

MAX_NOVOS_TOKENS = 512


class RelogioDeGeracao:
    """O streamer do HF entrega o prompt 2D e depois um vetor de tokens por passo do lote."""

    def __init__(self):
        self.inicio = time.perf_counter()
        self.passos = []

    def put(self, tokens):
        if tokens.ndim == 1:
            self.passos.append(time.perf_counter())

    def end(self):
        pass

    def tokens_por_segundo(self, quantidade):
        # O MLX separa o custo do prompt no primeiro token. Para um único token usamos
        # a latência até ele ficar disponível. Cada sequência termina em seu próprio passo.
        inicio = self.passos[0] if quantidade > 1 else self.inicio
        duracao = self.passos[quantidade - 1] - inicio
        return quantidade / duracao if duracao > 0 else 0.0


def gerar_lote(model, tokenizer, lote, dispositivo, eos):
    prompts = []
    for linha in lote:
        msgs = linha["messages"]
        if [m["role"] for m in msgs] != ["system", "user", "assistant"]:
            raise ValueError("Registro de validação fora do contrato v1.")
        prompts.append(
            tokenizer.apply_chat_template(
                msgs[:2],
                tokenize=True,
                add_generation_prompt=True,
                enable_thinking=False,
                return_dict=False,
                truncation=False,
            )
        )
    entrada = tokenizer.pad(
        {"input_ids": prompts},
        padding=True,
        padding_side="left",
        return_attention_mask=True,
        return_tensors="pt",
    ).to(dispositivo)
    largura = entrada["input_ids"].shape[1]
    relogio = RelogioDeGeracao()
    saida = model.generate(
        input_ids=entrada["input_ids"],
        attention_mask=entrada["attention_mask"],
        do_sample=False,
        num_beams=1,
        max_new_tokens=MAX_NOVOS_TOKENS,
        eos_token_id=eos,
        pad_token_id=tokenizer.pad_token_id,
        use_cache=True,
        return_dict_in_generate=False,
        streamer=relogio,
    )
    continuacoes = saida[:, largura:].tolist()
    return [len(p) for p in prompts], continuacoes, relogio


def avaliar(
    model,
    tokenizer,
    rows,
    output: Path,
    limit=None,
    *,
    batch_size=4,
    inicio_indice=0,
    conferir_primeiro_lote=None,
) -> dict:
    """Grave predições e métricas em um diretório de execução já criado pelo treino.

    Recebe as linhas originais da validação. A geração usa somente sistema e usuário.
    A máscara de atenção separa o padding do prompt. A medição de pico reinicia após o treino.
    """
    import torch

    if batch_size < 1 or (limit is not None and limit < 1):
        raise ValueError("O tamanho do lote e o limite devem ser positivos.")
    linhas = rows[:limit]
    if not linhas:
        raise ValueError("A validação está vazia.")
    eos = model.generation_config.eos_token_id
    if isinstance(eos, int):
        eos = [eos]
    if not eos or tokenizer.pad_token_id is None:
        raise ValueError("A revisão do modelo precisa declarar EOS e o tokenizer precisa de PAD.")
    finais = set(eos)
    dispositivo = model.get_input_embeddings().weight.device
    cuda = dispositivo.type == "cuda"
    arquivo_metricas = Path(output) / "metricas.json"
    if arquivo_metricas.exists():
        raise FileExistsError(arquivo_metricas)

    inicio = time.perf_counter()
    if cuda:
        torch.cuda.reset_peak_memory_stats(dispositivo)
    model.eval()
    registros = []
    with (
        (Path(output) / "predicoes-valid.jsonl").open("x", encoding="utf-8") as f,
        torch.inference_mode(),
    ):
        i = 0
        while i < len(linhas):
            lote = linhas[i : i + batch_size]
            try:
                tamanhos, continuacoes, relogio = gerar_lote(
                    model, tokenizer, lote, dispositivo, eos
                )
            except torch.OutOfMemoryError:
                if not cuda or len(lote) == 1 or conferir_primeiro_lote is not None:
                    raise
                continuacoes = None
            if continuacoes is None:
                # Só libere o cache depois que o traceback (e suas referências CUDA) sair
                # de escopo. O índice continua no início do lote que falhou.
                batch_size = max(1, len(lote) // 2)
                gc.collect()
                torch.cuda.empty_cache()
                print(
                    f"Faltou memória na validação no índice {i}. Novo lote: {batch_size}.",
                    flush=True,
                )
                continue
            for j, (linha, tokens) in enumerate(zip(lote, continuacoes, strict=True)):
                fim = next((n for n, t in enumerate(tokens) if t in finais), None)
                quantidade = fim + 1 if fim is not None else len(tokens)
                if not 1 <= quantidade <= len(relogio.passos):
                    raise RuntimeError(
                        "O streamer não registrou os passos retornados pela geração."
                    )
                # Só o token que encerrou a resposta e o padding posterior ficam fora do
                # texto. Outro token especial no meio da saída conta para o JSON estrito.
                texto = tokenizer.decode(
                    tokens[:fim], skip_special_tokens=False, clean_up_tokenization_spaces=False
                )
                mensagens = linha["messages"]
                alvo = json.loads(mensagens[2]["content"])
                registro = {
                    "split": "valid",
                    "index": inicio_indice + i + j,
                    "true_log_source": alvo["log_source"],
                    "true_verdict": alvo["triage"]["verdict"],
                    "response": texto,
                    "prompt_tokens": tamanhos[j],
                    "generation_tokens": quantidade,
                    "generation_tps": relogio.tokens_por_segundo(quantidade),
                    "finish_reason": "stop" if fim is not None else "length",
                    **score_response(texto, mensagens[1]["content"]),
                }
                registros.append(registro)
                f.write(json.dumps(registro, ensure_ascii=False) + "\n")
            if i == 0 and conferir_primeiro_lote is not None:
                conferir_primeiro_lote(registros)
            f.flush()
            i += len(lote)
    resumo = summarize(registros)
    resumo["targets"] = meets_targets(resumo)
    vazoes = [r["generation_tps"] for r in registros if r["generation_tps"]]
    resumo["mean_generation_tps"] = sum(vazoes) / len(vazoes) if vazoes else None
    resultado = {
        "valid": resumo,
        "resources": {
            "peak_memory_gb": torch.cuda.max_memory_allocated(dispositivo) / 1e9 if cuda else 0.0,
            "wall_seconds": time.perf_counter() - inicio,
            "limit": limit,
        },
    }
    with arquivo_metricas.open("x", encoding="utf-8") as f:
        f.write(json.dumps(resultado, ensure_ascii=False, indent=1, allow_nan=False) + "\n")
    return resultado
