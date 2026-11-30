"""Teste pequeno de SFT do Gemma 4 E4B numa TPU do Colab, com Tunix (JAX).

Mede se a VM de TPU serve ao treino do Guardião:

- dispositivos, memória (HBM) e versões da stack;
- carga do E4B direto dos safetensors do Hugging Face;
- adaptador nas projeções de atenção e MLP, em QLoRA (base em NF4, pelo Qwix) ou em LoRA com a
  base em BF16;
- alguns passos de SFT com loss só na resposta, sobre exemplos reais da v12;
- uma geração curta, para conferir a saída depois do treino.

Os embeddings e as projeções dos embeddings por camada ficam congelados, como no AGENTS.md. O
objetivo é medir memória, tempo e estabilidade, não aprender. Ver ``colab/tpu/README.md``.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import math
import platform
import time
import traceback
from importlib import metadata
from pathlib import Path

PACOTES = (
    "jax",
    "jaxlib",
    "libtpu",
    "flax",
    "qwix",
    "google-tunix",
    "optax",
    "transformers",
)
# Projeções de atenção e MLP do Gemma 4 no Tunix. Os nomes vêm de
# tunix/models/gemma4/attention.py e model.py; per_layer_* fica de fora.
ALVOS_LORA = (
    r".*q_einsum|.*k_einsum|.*kv_einsum|.*attn_vec_einsum|.*gate_proj|.*up_proj|.*down_proj"
)


def versoes() -> dict[str, str | None]:
    resultado: dict[str, str | None] = {"python": platform.python_version()}
    for pacote in PACOTES:
        try:
            resultado[pacote] = metadata.version(pacote)
        except metadata.PackageNotFoundError:
            resultado[pacote] = None
    return resultado


def memoria_tpu() -> dict[str, float]:
    import jax

    estado = jax.devices()[0].memory_stats() or {}
    gib = 2**30
    return {
        "em_uso_gib": round(estado.get("bytes_in_use", 0) / gib, 2),
        "pico_gib": round(estado.get("peak_bytes_in_use", 0) / gib, 2),
        "limite_gib": round(estado.get("bytes_limit", 0) / gib, 2),
    }


def montar_exemplos(caminho: str, tokenizer, max_len: int, limite: int) -> tuple[list, dict]:
    """Tokeniza com o template do Gemma (enable_thinking=false) e marca só a resposta."""
    import numpy as np

    linhas = [json.loads(x) for x in Path(caminho).read_text().splitlines() if x.strip()]
    pad = tokenizer.pad_token_id if tokenizer.pad_token_id is not None else 0
    exemplos, longos, divergentes = [], 0, 0
    for linha in linhas:
        mensagens = linha["messages"]
        prompt = tokenizer.apply_chat_template(
            mensagens[:-1],
            add_generation_prompt=True,
            enable_thinking=False,
            tokenize=True,
            return_dict=True,
        )["input_ids"]
        completo = tokenizer.apply_chat_template(
            mensagens, enable_thinking=False, tokenize=True, return_dict=True
        )["input_ids"]
        if completo[: len(prompt)] != prompt:
            divergentes += 1
            continue
        if len(completo) > max_len:
            longos += 1
            continue
        tokens = np.full(max_len, pad, dtype=np.int32)
        mascara = np.zeros(max_len, dtype=np.int32)
        tokens[: len(completo)] = completo
        mascara[len(prompt) : len(completo)] = 1
        exemplos.append((tokens, mascara))
        if len(exemplos) >= limite:
            break
    resumo = {"exemplos": len(exemplos), "longos": longos, "prompt_divergente": divergentes}
    return exemplos, resumo


def executar(args: argparse.Namespace, relatorio: dict) -> None:
    import jax
    import jax.numpy as jnp
    import numpy as np
    import optax
    import qwix
    from flax import nnx
    from transformers import AutoTokenizer
    from tunix.models.gemma4 import config as gemma4_config
    from tunix.models.gemma4 import model as gemma4_model
    from tunix.models.gemma4 import params_safetensors
    from tunix.sft import peft_trainer
    from tunix.sft import utils as sft_utils

    dispositivos = jax.devices()
    relatorio["dispositivos"] = [str(d) for d in dispositivos]
    relatorio["tipo_de_dispositivo"] = dispositivos[0].device_kind
    relatorio["memoria_inicial"] = memoria_tpu()

    tokenizer = AutoTokenizer.from_pretrained(args.modelo_dir)
    exemplos, resumo = montar_exemplos(args.dados, tokenizer, args.max_len, args.lote * args.passos)
    relatorio["dados"] = resumo
    lotes = [
        peft_trainer.TrainingInput(
            input_tokens=np.stack([t for t, _ in exemplos[i : i + args.lote]]),
            input_mask=np.stack([m for _, m in exemplos[i : i + args.lote]]),
        )
        for i in range(0, len(exemplos) - args.lote + 1, args.lote)
    ]
    relatorio["lotes"] = len(lotes)

    malha = jax.make_mesh(
        (1, len(dispositivos)), ("fsdp", "tp"), axis_types=(jax.sharding.AxisType.Auto,) * 2
    )
    # Na V5E1 (16 GB), o E4B em BF16 ocupa 14 GB e não sobra espaço para quantizar na TPU.
    # Por isso, por padrão, o modelo é carregado e quantizado na RAM da VM, e só depois vai à TPU.
    # O carregador do Tunix posiciona os pesos pela malha que recebe, e jax.default_device não
    # basta: a carga na CPU exige uma malha feita do dispositivo de CPU.
    na_cpu = not args.carregar_na_tpu
    relatorio["quantizado_na_cpu"] = na_cpu
    cpu = jax.devices("cpu")[0]
    malha_cpu = jax.sharding.Mesh(np.array([cpu]).reshape(1, 1), ("fsdp", "tp"))
    # O Tunix vem com remat desligado e cálculo em float32. Sem remat, o passo de treino pediu
    # 43 GB de temporários na V5E1. O remat do Tunix roda dentro de jax.checkpoint, onde os
    # parâmetros que o Qwix cria se perdem. Por isso o LoRA é aplicado com o remat desligado, e o
    # remat só é ligado depois, para o treino.
    config_modelo = dataclasses.replace(
        gemma4_model.ModelConfig.gemma4_e4b_it(),
        remat_config=gemma4_config.RematConfig.NONE,
        dtype=jnp.bfloat16 if args.calculo == "bf16" else jnp.float32,
        use_flash_attention=args.flash,
    )
    config_treino = dataclasses.replace(
        config_modelo, remat_config=getattr(gemma4_config.RematConfig, args.remat.upper())
    )
    relatorio["config"] = {"remat": args.remat, "calculo": args.calculo, "flash": args.flash}
    inicio = time.monotonic()
    if na_cpu:
        with jax.default_device(cpu), jax.set_mesh(malha_cpu):
            base = params_safetensors.create_model_from_safe_tensors(
                args.modelo_dir, config_modelo, malha_cpu
            )
    else:
        with jax.set_mesh(malha):
            base = params_safetensors.create_model_from_safe_tensors(
                args.modelo_dir, config_modelo, malha
            )
    relatorio["segundos_para_carregar"] = round(time.monotonic() - inicio, 1)
    relatorio["memoria_apos_carregar"] = memoria_tpu()

    extra = {"weight_qtype": "nf4", "tile_size": 128} if args.modo == "qlora" else {}
    provedor = qwix.LoraProvider(
        module_path=ALVOS_LORA, rank=args.rank, alpha=float(2 * args.rank), **extra
    )
    inicio = time.monotonic()
    if na_cpu:
        with jax.default_device(cpu), jax.set_mesh(malha_cpu):
            entrada_falsa = jax.device_put(base.get_model_input(), cpu)
            modelo = qwix.apply_lora_to_model(base, provedor, **entrada_falsa)
        estado = nnx.state(modelo)
        relatorio["gib_do_estado_na_cpu"] = round(
            sum(x.nbytes for x in jax.tree_util.tree_leaves(estado)) / 2**30, 2
        )
        relatorio["memoria_antes_de_mover"] = memoria_tpu()
        alvo = jax.sharding.NamedSharding(malha, jax.sharding.PartitionSpec())
        nnx.update(modelo, jax.device_put(estado, alvo))
    else:
        modelo = qwix.apply_lora_to_model(base, provedor, **base.get_model_input())
        with jax.set_mesh(malha):
            estado = nnx.state(modelo)
            pspecs = nnx.get_partition_spec(estado)
            nnx.update(modelo, jax.lax.with_sharding_constraint(estado, pspecs))
    relatorio["segundos_para_adaptar"] = round(time.monotonic() - inicio, 1)
    lora = nnx.state(modelo, nnx.LoRAParam)
    relatorio["parametros_lora_milhoes"] = round(
        sum(x.size for x in jax.tree_util.tree_leaves(lora)) / 1e6, 2
    )
    relatorio["memoria_apos_adaptador"] = memoria_tpu()
    trocas = 0
    for _, no in nnx.iter_graph(modelo):
        if isinstance(no, nnx.Module) and isinstance(
            getattr(no, "config", None), type(config_modelo)
        ):
            no.config = config_treino
            trocas += 1
    relatorio["modulos_com_remat"] = trocas

    def entrada(x: peft_trainer.TrainingInput):
        nao_pad = x.input_tokens != (tokenizer.pad_token_id or 0)
        return {
            "input_tokens": x.input_tokens,
            "input_mask": x.input_mask,
            "positions": sft_utils.build_positions_from_mask(nao_pad),
            "attention_mask": sft_utils.make_causal_attn_mask(nao_pad),
        }

    config = peft_trainer.TrainingConfig(eval_every_n_steps=10**6, max_steps=len(lotes))
    trainer = peft_trainer.PeftTrainer(modelo, optax.adamw(args.lr), config)
    trainer = trainer.with_gen_model_input_fn(entrada)
    inicio = time.monotonic()
    with jax.set_mesh(malha):
        trainer.train(lotes, None)
    relatorio["segundos_de_treino"] = round(time.monotonic() - inicio, 1)
    relatorio["memoria_apos_treino"] = memoria_tpu()
    try:
        perdas = trainer.metrics_logger.get_metric_history(trainer.metrics_prefix, "loss", "train")
        relatorio["loss"] = [round(float(v), 4) for v in perdas]
        relatorio["nan_na_loss"] = any(math.isnan(float(v)) for v in perdas)
        normas = trainer.metrics_logger.get_metric_history(
            trainer.metrics_prefix, "grad_norm", "train"
        )
        relatorio["grad_norm"] = [round(float(v), 4) for v in normas]
    except Exception as erro:  # noqa: BLE001 - a falha vira dado do relatório
        relatorio["loss_erro"] = str(erro)[:500]

    try:
        from tunix.generate import sampler as sampler_lib

        cfg = gemma4_model.ModelConfig.gemma4_e4b_it()
        amostrador = sampler_lib.Sampler(
            transformer=modelo,
            tokenizer=tokenizer,
            cache_config=sampler_lib.CacheConfig(
                cache_size=args.max_len + 256,
                num_layers=cfg.num_layers,
                num_kv_heads=cfg.num_kv_heads,
                head_dim=cfg.head_dim,
            ),
        )
        linha = json.loads(Path(args.dados).read_text().splitlines()[-1])
        texto = tokenizer.apply_chat_template(
            linha["messages"][:-1],
            add_generation_prompt=True,
            enable_thinking=False,
            tokenize=False,
        )
        inicio = time.monotonic()
        saida = amostrador(
            input_strings=[texto],
            max_generation_steps=192,
            eos_tokens=[tokenizer.eos_token_id, tokenizer.convert_tokens_to_ids("<turn|>")],
        )
        relatorio["geracao"] = {
            "texto": saida.text[0][:600],
            "segundos": round(time.monotonic() - inicio, 1),
        }
    except Exception as erro:  # noqa: BLE001
        relatorio["geracao_erro"] = f"{type(erro).__name__}: {str(erro)[:500]}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--modo", choices=("qlora", "lora-bf16"), default="qlora")
    parser.add_argument("--modelo-dir", required=True)
    parser.add_argument("--dados", required=True, help="JSONL da v12 com o campo messages")
    parser.add_argument("--saida", required=True)
    parser.add_argument("--passos", type=int, default=20)
    parser.add_argument("--lote", type=int, default=1)
    parser.add_argument("--max-len", type=int, default=1024)
    parser.add_argument("--rank", type=int, default=16)
    parser.add_argument("--lr", type=float, default=1e-4)
    parser.add_argument(
        "--carregar-na-tpu", action="store_true", help="carrega e quantiza direto na TPU"
    )
    parser.add_argument("--remat", choices=("none", "block", "decoder"), default="block")
    parser.add_argument("--calculo", choices=("bf16", "f32"), default="bf16")
    parser.add_argument("--flash", action="store_true", help="atenção em blocos (splash)")
    args = parser.parse_args()

    relatorio: dict = {"modo": args.modo, "versoes": versoes(), "rank": args.rank}
    try:
        executar(args, relatorio)
        relatorio["status"] = "ok"
    except Exception as erro:  # noqa: BLE001 - o relatório precisa registrar qualquer falha
        texto = f"{type(erro).__name__}: {erro}"
        memoria = "resource_exhausted" in texto.lower() or "out of memory" in texto.lower()
        relatorio["status"] = "sem_memoria" if memoria else "erro"
        relatorio["erro"] = texto[:2000]
        relatorio["traceback"] = traceback.format_exc()[-4000:]
    finally:
        Path(args.saida).write_text(
            json.dumps(relatorio, ensure_ascii=False, indent=2, default=str)
        )
        print(json.dumps({k: v for k, v in relatorio.items() if k != "traceback"}, default=str))


if __name__ == "__main__":
    main()
