"""Ablação do contrato v1 com avaliação da base BF16 e SFT sobre o resíduo PiSSA."""

from __future__ import annotations

import argparse
import gc
import hashlib
import json
import math
import platform
import random
import shutil
import time
from importlib import metadata
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

CHAVES = {"self_attn." + p + "_proj" for p in ("q", "k", "v", "o")} | {
    "mlp." + p + "_proj" for p in ("gate", "up", "down")
}
PACOTES = ("torch", "transformers", "peft", "bitsandbytes", "accelerate", "datasets", "trl")
MODOS_AVALIACAO = ("run0", "run2-bf16")
# Referência do Run 0 MLX em runs/run0-valid-v12/config-efetiva.json.
VALID_V12_SHA256 = "67639bb399077c05b4e667c194155ac420b284de4b2a8d8188f51eb9e09dde19"


def mapear(preset, modo, checkpointing=False):
    if modo in MODOS_AVALIACAO:
        if checkpointing:
            raise ValueError("Checkpointing exige uma rodada de treino.")
        return {
            "modelo": preset["pissa_source_model"],
            "revisao": preset["pissa_source_revision"],
            "seed": preset["seed"],
            "quantizacao": "bf16",
            "enable_thinking": False,
            "max_seq_length": 1024,
            "adaptador": "original" if modo == "run2-bf16" else None,
            "max_steps": 0,
        }
    lora = preset["lora_parameters"]
    rank = lora["rank"]
    alpha = rank * lora["scale"]
    atualizacoes, resto = divmod(preset["iters"], preset["grad_accumulation_steps"])
    quant = preset.get("pissa_quantization")
    if (
        preset["fine_tune_type"] != "lora"
        or preset["init_lora_weights"] != "pissa"
        or preset["num_layers"] != -1
        or not preset["disable_thinking"]
        or not preset["mask_prompt"]
        or not preset["train"]
        or not atualizacoes
        or resto
        or not float(alpha).is_integer()
        or not set(lora["keys"]) <= CHAVES
        or (quant is not None and quant.get("bits") != 4)
    ):
        raise ValueError("Preset fora da matriz de ablação v1.")
    return {
        "r": rank,
        "lora_alpha": int(alpha),
        "lora_dropout": lora["dropout"],
        "target_keys": lora["keys"],
        "quantizacao": "nf4" if quant else "bf16",
        "max_steps": 2 if modo == "smoke" else atualizacoes,
        "per_device_train_batch_size": preset["batch_size"],
        "gradient_accumulation_steps": preset["grad_accumulation_steps"],
        "max_seq_length": preset["max_seq_length"],
        "mask_prompt": True,
        "learning_rate": preset["learning_rate"],
        "optim": "adamw_torch",
        "weight_decay": 0.0,
        "max_grad_norm": 0.0,
        "lr_scheduler_type": "constant",
        "warmup_steps": 0,
        "gradient_checkpointing": bool(checkpointing or preset["grad_checkpoint"]),
        "seed": preset["seed"],
        "eval_steps": 25,
        "enable_thinking": False,
        "revisao": preset["pissa_source_revision"],
        "modelo": preset["pissa_source_model"],
    }


def alvos_textuais(modelo, chaves, opcionais):
    """Usa os blocos do decodificador Gemma4ForCausalLM, com caminhos completos no PEFT."""
    alvos = []
    presentes = set()
    for indice, bloco in enumerate(modelo.model.layers):
        modulos = dict(bloco.named_modules())
        for chave in chaves:
            if chave not in modulos:
                if (
                    chave in opcionais
                    and chave in ("self_attn.k_proj", "self_attn.v_proj")
                    and bloco.self_attn.is_kv_shared_layer
                ):
                    continue
                raise ValueError(f"Bloco {indice} sem a projeção obrigatória {chave}.")
            alvos.append(f"model.layers.{indice}.{chave}")
            presentes.add(chave)
    if presentes != set(chaves) or not alvos:
        raise ValueError("Nem todas as projeções selecionadas existem no modelo de texto.")
    return alvos


def inspecionar(tokenizer, rows, limite):
    preparados = []
    relatorio = {
        "exemplos": len(rows),
        "prefixos_divergentes": 0,
        "truncamentos": 0,
        "sem_resposta": 0,
        "max_tokens": 0,
    }
    for row in rows:
        mensagens = row["messages"]
        if [m["role"] for m in mensagens] != ["system", "user", "assistant"] or any(
            not isinstance(m["content"], str) or not m["content"].strip() for m in mensagens
        ):
            raise ValueError("O contrato v1 exige três mensagens preenchidas.")

        def renderizar(msgs, geracao):
            texto = tokenizer.apply_chat_template(
                msgs, tokenize=False, add_generation_prompt=geracao, enable_thinking=False
            )
            return texto, tokenizer.encode(texto, add_special_tokens=False)

        prefixo, tokens_prompt = renderizar(mensagens[:2], True)
        texto, tokens = renderizar(mensagens, False)
        if not texto.startswith(prefixo) or tokens[: len(tokens_prompt)] != tokens_prompt:
            relatorio["prefixos_divergentes"] += 1
        if len(tokens) > limite:
            relatorio["truncamentos"] += 1
        if len(tokens) <= len(tokens_prompt):
            relatorio["sem_resposta"] += 1
        relatorio["max_tokens"] = max(relatorio["max_tokens"], len(tokens))
        preparados.append(
            {
                "input_ids": tokens,
                "labels": [-100] * len(tokens_prompt) + tokens[len(tokens_prompt) :],
            }
        )
    return preparados, relatorio


def collator(pad_token_id):
    import torch

    def colar(exemplos):
        n = max(len(e["input_ids"]) for e in exemplos)
        ids = []
        mascaras = []
        labels = []
        for e in exemplos:
            tamanho = len(e["input_ids"])
            faltam = n - tamanho
            ids.append(e["input_ids"] + [pad_token_id] * faltam)
            mascaras.append([1] * tamanho + [0] * faltam)
            labels.append(e["labels"] + [-100] * faltam)
        return {
            k: torch.tensor(v, dtype=torch.long)
            for k, v in (("input_ids", ids), ("attention_mask", mascaras), ("labels", labels))
        }

    return colar


def ordem_de_treino(tamanho, total, seed):
    """Percorre permutações inteiras, inclusive quando um passo atravessa o fim do split."""
    if tamanho < 1 or total < 1:
        raise ValueError("O fluxo precisa de um split e um lote não vazios.")
    rng = random.Random(seed)
    while total:
        indices = list(range(tamanho))
        rng.shuffle(indices)
        n = min(total, tamanho)
        yield from indices[:n]
        total -= n


def gravar(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    tmp.replace(path)


def fase(estado, saida, nome):
    estado["etapa"] = nome
    gravar(saida / "config-efetiva.json", estado)
    print(nome, flush=True)


def carregar_texto_original(origem, revisao, device):
    """Carrega só os tensores do decodificador da revisão multimodal publicada."""
    import torch
    from transformers import AutoConfig, Gemma4ForCausalLM

    config = AutoConfig.from_pretrained(origem, revision=revisao)
    if config.model_type != "gemma4" or not config.text_config.tie_word_embeddings:
        raise ValueError("O preset requer o checkpoint Gemma 4 multimodal com pesos vinculados.")
    return Gemma4ForCausalLM.from_pretrained(
        origem,
        revision=revisao,
        config=config.text_config,
        dtype=torch.bfloat16,
        device_map={"": device},
        output_loading_info=True,
        key_mapping={r"^model\.language_model\.": "model."},
    )


def carregar_base_de_texto(plano, relatorio):
    from transformers import GenerationConfig

    origem = plano["modelo"]
    revisao = plano["revisao"]
    modelo, carga = carregar_texto_original(origem, revisao, 0)
    relatorio["pesos_ausentes"] = sorted(carga.get("missing_keys", []))
    if (
        modelo.__class__.__name__ != "Gemma4ForCausalLM"
        or carga.get("missing_keys")
        or carga.get("mismatched_keys")
    ):
        raise ValueError(
            "O carregamento do decodificador de texto deixou pesos ausentes ou incompatíveis."
        )
    modelo.generation_config = GenerationConfig.from_pretrained(origem, revision=revisao)
    relatorio["generation_eos"] = modelo.generation_config.eos_token_id
    return modelo


def preparar_base(preset, plano, inicial, residuo, relatorio):
    import torch
    from peft import LoraConfig, get_peft_model

    modelo = carregar_base_de_texto(plano, relatorio)
    alvos = alvos_textuais(modelo, plano["target_keys"], preset["pissa_optional_keys"])
    if any(not isinstance(modelo.get_submodule(n), torch.nn.Linear) for n in alvos):
        raise ValueError("PiSSA exige projeções lineares densas no original BF16.")
    relatorio["alvos"] = alvos
    cfg = LoraConfig(
        task_type="CAUSAL_LM",
        r=plano["r"],
        lora_alpha=plano["lora_alpha"],
        lora_dropout=plano["lora_dropout"],
        target_modules=alvos,
        init_lora_weights="pissa",
    )
    pissa = get_peft_model(modelo, cfg)
    # O PEFT executou a SVD completa. O arquivo de configuração que acompanha esses
    # fatores deve impedir que a carga execute PiSSA uma segunda vez sobre o resíduo.
    pissa.peft_config["default"].init_lora_weights = True
    pissa.peft_config["default"].base_model_name_or_path = "residuo-pissa-bf16"
    pissa.save_pretrained(inicial, save_embedding_layers=False)
    base = pissa.unload()
    # O formato original é multimodal. O resíduo agora é um checkpoint autônomo de
    # Gemma4ForCausalLM; reverta o mapeamento apenas ao ler o original, nunca ao salvá-lo.
    base.save_pretrained(residuo, max_shard_size="4GB", save_original_format=False)
    base.generation_config.save_pretrained(residuo)


def carregar_residuo(residuo, inicial, plano):
    import torch
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, BitsAndBytesConfig

    kwargs = {"dtype": torch.bfloat16, "device_map": {"": 0}}
    if plano["quantizacao"] == "nf4":
        kwargs["quantization_config"] = BitsAndBytesConfig(
            load_in_4bit=True,
            bnb_4bit_quant_type="nf4",
            bnb_4bit_use_double_quant=True,
            bnb_4bit_compute_dtype=torch.bfloat16,
        )
    base, carga = AutoModelForCausalLM.from_pretrained(residuo, output_loading_info=True, **kwargs)
    if carga["missing_keys"] or carga["mismatched_keys"]:
        raise ValueError("O resíduo recarregado perdeu pesos do decodificador.")
    if plano["quantizacao"] == "nf4" and not getattr(base, "is_loaded_in_4bit", False):
        raise ValueError("O resíduo não carregou em NF4.")
    modelo = PeftModel.from_pretrained(base, inicial, is_trainable=True)
    modelo.config.use_cache = False
    contagem = 0
    for nome, p in modelo.named_parameters():
        if p.requires_grad:
            if ".lora_A." not in nome and ".lora_B." not in nome:
                raise ValueError(f"Parâmetro fora do adaptador recebeu gradiente: {nome}")
            contagem += p.numel()
    if not contagem:
        raise ValueError("O adaptador inicial foi carregado congelado.")
    return modelo, contagem


def treinar(args, tokenizer, dados, plano, residuo, adaptadores, estado):
    import torch
    from transformers import Trainer, TrainerCallback, TrainingArguments, set_seed

    set_seed(plano["seed"])
    modelo, n = carregar_residuo(residuo, adaptadores / "inicial", plano)
    estado["parametros_treinaveis"] = n
    estado["pico_cuda_ate_carga_bytes"] = torch.cuda.max_memory_allocated()
    chaves = (
        "per_device_train_batch_size",
        "gradient_accumulation_steps",
        "max_steps",
        "learning_rate",
        "weight_decay",
        "optim",
        "lr_scheduler_type",
        "warmup_steps",
        "gradient_checkpointing",
        "max_grad_norm",
        "seed",
    )
    config = TrainingArguments(
        output_dir=str(residuo.parent / "trainer"),
        **{k: plano[k] for k in chaves},
        per_device_eval_batch_size=1,
        bf16=True,
        fp16=False,
        gradient_checkpointing_kwargs={"use_reentrant": False}
        if plano["gradient_checkpointing"]
        else None,
        eval_strategy="no" if args.modo == "smoke" else "steps",
        eval_steps=25,
        save_strategy="no",
        prediction_loss_only=True,
        logging_steps=1,
        logging_first_step=True,
        report_to="none",
        include_num_input_tokens_seen="non_padding",
        remove_unused_columns=False,
        label_names=["labels"],
        skip_memory_metrics=True,
        disable_tqdm=True,
    )
    total = (
        plano["max_steps"]
        * plano["per_device_train_batch_size"]
        * plano["gradient_accumulation_steps"]
    )

    # Fixar o agendamento de exemplos evita encurtar a acumulação na borda de uma época.
    class Fluxo(torch.utils.data.IterableDataset):
        def __iter__(self):
            for idx in ordem_de_treino(len(dados["train"]), total, plano["seed"]):
                yield dados["train"][idx]

    class Registro(TrainerCallback):
        def on_log(self, args_hf, state, control, logs=None, **kwargs):
            if logs:
                with (args.saida / "treino-metricas.jsonl").open("a") as arquivo:
                    arquivo.write(json.dumps({"step": state.global_step, **logs}) + "\n")

    valid = dados["valid"][:8] if args.modo == "smoke" else dados["valid"]
    trainer = Trainer(
        model=modelo,
        args=config,
        train_dataset=Fluxo(),
        eval_dataset=valid,
        data_collator=collator(tokenizer.pad_token_id),
        callbacks=[Registro()],
    )
    fase(estado, args.saida, "treino")
    antes = None
    if args.modo == "smoke":
        antes = float(trainer.evaluate()["eval_loss"])
        estado["smoke"] = {"eval_loss_antes": antes, "exemplos": len(valid)}
        gravar(args.saida / "config-efetiva.json", estado)
    relatorio = trainer.train()
    torch.cuda.synchronize()
    if trainer.state.global_step != plano["max_steps"] or not math.isfinite(
        relatorio.training_loss
    ):
        raise ValueError("Número de atualizações inesperado ou loss não finita.")
    estado["treino"] = {
        "updates": trainer.state.global_step,
        "treino_loss": relatorio.training_loss,
        "log": trainer.state.log_history,
        "tempo_s": relatorio.metrics["train_runtime"],
        "tokens_entrada": trainer.state.num_input_tokens_seen,
        "tokens_por_segundo": trainer.state.num_input_tokens_seen
        / relatorio.metrics["train_runtime"],
    }
    if args.modo == "smoke":
        depois = float(trainer.evaluate()["eval_loss"])
        estado["smoke"].update(
            eval_loss_depois=depois, loss_caiu=math.isfinite(depois) and depois < antes
        )
    return modelo


def inspecionar_adaptador_convertido(pasta, plano):
    if pasta.is_symlink() or not pasta.is_dir():
        raise ValueError("Diretório local do adaptador convertido inválido.")
    hashes = {}
    for nome in ("adapter_config.json", "adapter_model.safetensors"):
        caminho = pasta / nome
        if caminho.is_symlink() or not caminho.is_file():
            raise ValueError(f"Arquivo do adaptador ausente ou simbólico: {nome}")
        with caminho.open("rb") as f:
            hashes[nome] = hashlib.file_digest(f, "sha256").hexdigest()
    config = json.loads((pasta / "adapter_config.json").read_text())
    esperado = {
        "peft_type": "LORA",
        "task_type": "CAUSAL_LM",
        "r": 32,
        "lora_alpha": 64,
        "base_model_name_or_path": plano["modelo"],
        "revision": plano["revisao"],
        "init_lora_weights": True,
        "inference_mode": True,
        "use_dora": False,
        "use_rslora": False,
        "rank_pattern": {},
        "alpha_pattern": {},
    }
    if any(config.get(k) != v for k, v in esperado.items()) or set(
        config.get("target_modules", [])
    ) != {chave.split(".")[-1] for chave in CHAVES}:
        raise ValueError(
            "Base, revisão ou configuração incompatível com o adaptador convertido do Run 2."
        )
    origem = {"pasta": str(pasta), "sha256_arquivos": hashes}
    manifesto = Path("origem-adaptador.json")
    if manifesto.is_file():
        registro = json.loads(manifesto.read_text())
        if registro["sha256_arquivos"] != hashes:
            raise ValueError("SHA-256 do adaptador divergiu da rodada de origem.")
        origem.update(remoto=registro["remoto"], sha256_tar=registro["sha256_tar"])
    return origem


def avaliar_bf16(args, estado, plano, tokenizer, valid, inicio):
    import torch
    from avaliacao import MAX_NOVOS_TOKENS, avaliar
    from huggingface_hub import hf_hub_download

    from soc_triage.prompts import PROMPT_VERSION

    convertido = args.modo == "run2-bf16"
    if convertido:
        estado["origem_adaptador"] = inspecionar_adaptador_convertido(args.adaptador, plano)
    fase(estado, args.saida, "carregar_original_bf16")
    torch.cuda.reset_peak_memory_stats()
    t = time.monotonic()
    modelo = carregar_base_de_texto(plano, estado)
    if modelo.dtype != torch.bfloat16 or getattr(modelo, "is_quantized", False):
        raise ValueError("A avaliação exige o decodificador original em BF16.")
    modelo.requires_grad_(False)
    modelo.config.use_cache = True
    torch.cuda.synchronize()
    estado["segundos_carregar_base"] = time.monotonic() - t
    estado["pico_cuda_ate_carga_bytes"] = torch.cuda.max_memory_allocated()
    for nome in (
        "config.json",
        "generation_config.json",
        "tokenizer.json",
        "tokenizer_config.json",
        "chat_template.jinja",
    ):
        caminho = hf_hub_download(
            plano["modelo"], nome, revision=plano["revisao"], local_files_only=True
        )
        estado["sha256"][nome] = hashlib.sha256(Path(caminho).read_bytes()).hexdigest()
    estado.update(
        model=plano["modelo"],
        classe_modelo=type(modelo).__name__,
        dtype=str(modelo.dtype),
        source_revision=plano["revisao"],
        model_config_sha256=estado["sha256"]["config.json"],
        adapter_path=None,
        adapter_sha256=None,
        disable_thinking=True,
        prompt_version=PROMPT_VERSION,
        generation={
            "temperature": 0.0,
            "max_tokens": MAX_NOVOS_TOKENS,
            "seed": plano["seed"],
            "do_sample": False,
            "num_beams": 1,
            "batch_size_inicial": 4,
        },
        data={
            "valid": {
                "path": str(args.dados / "valid.jsonl"),
                "sha256": estado["sha256"]["valid.jsonl"],
            }
        },
    )
    if convertido:
        from peft import PeftModel

        fase(estado, args.saida, "carregar_adaptador_convertido")
        t = time.monotonic()
        modelo = PeftModel.from_pretrained(
            modelo, str(args.adaptador), is_trainable=False, local_files_only=True
        )
        modelo.eval()
        if any(p.requires_grad for p in modelo.parameters()):
            raise ValueError("O adaptador convertido ou a base permaneceu treinável.")
        torch.cuda.synchronize()
        hashes = estado["origem_adaptador"]["sha256_arquivos"]
        estado["sha256"].update(hashes)
        estado.update(
            adapter_path=str(args.adaptador),
            adapter_sha256=hashes["adapter_model.safetensors"],
            classe_com_adaptador=type(modelo).__name__,
            adapter_r=32,
            adapter_lora_alpha=64,
            adapter_escala=2,
            segundos_carregar_adaptador=time.monotonic() - t,
            pico_cuda_ate_carga_bytes=torch.cuda.max_memory_allocated(),
        )
    fase(estado, args.saida, "geracao_gulosa_validacao")
    if getattr(args, "recuperacao", None):
        from recuperacao import (
            INICIO,
            MODELO,
            REVISAO,
            conferir_configuracao,
            conferir_sobreposicao,
        )

        plano_recuperacao = json.loads(args.recuperacao.read_bytes())
        conferir_configuracao(plano_recuperacao, estado)
        estado["origem_adaptador"].update(repositorio_publico=MODELO, revisao_publica=REVISAO)
        estado["intervalo_recuperacao"] = [INICIO, len(valid) - 1]
        gravar(args.saida / "config-efetiva.json", estado)
        resultado = avaliar(
            modelo,
            tokenizer,
            valid[INICIO:],
            args.saida,
            batch_size=4,
            inicio_indice=INICIO,
            conferir_primeiro_lote=lambda lote: conferir_sobreposicao(plano_recuperacao, lote),
        )
    else:
        resultado = avaliar(modelo, tokenizer, valid, args.saida, batch_size=4)
    estado["segundos_avaliacao"] = resultado["resources"]["wall_seconds"]
    estado["pico_cuda_avaliacao_bytes"] = torch.cuda.max_memory_allocated()
    estado["pico_cuda_bytes"] = max(
        estado["pico_cuda_ate_carga_bytes"], estado["pico_cuda_avaliacao_bytes"]
    )
    estado["tempo_total_s"] = time.monotonic() - inicio
    fase(estado, args.saida, "concluido")


def executar(args, estado):
    import torch
    from avaliacao import avaliar
    from transformers import AutoTokenizer, set_seed

    inicio = time.monotonic()
    preset = yaml.safe_load(args.preset.read_text())
    plano = mapear(preset, args.modo, args.checkpointing)
    apenas_avaliacao = args.modo in MODOS_AVALIACAO
    if (apenas_avaliacao or args.modo == "run2") and args.preset.stem != "run2_qlora_all_linear":
        raise ValueError(f"O modo {args.modo} exige o preset do Run 2.")
    if not torch.cuda.is_available() or not torch.cuda.is_bf16_supported(including_emulation=False):
        raise ValueError("A ablação requer GPU com computação BF16.")
    set_seed(plano["seed"])
    pacotes = (
        ("torch", "transformers", "accelerate", "huggingface-hub", "pydantic", "scikit-learn")
        if apenas_avaliacao
        else PACOTES
    )
    if args.modo == "run2-bf16":
        pacotes += ("peft",)
    estado.update(
        preset=preset,
        mapeamento=plano,
        gpu=torch.cuda.get_device_name(0),
        python=platform.python_version(),
        cuda_torch=torch.version.cuda,
        versoes={n: metadata.version(n) for n in pacotes},
        sha256={},
        inspecao={},
    )
    fase(estado, args.saida, "inspecao_dos_splits")
    tokenizer = AutoTokenizer.from_pretrained(plano["modelo"], revision=plano["revisao"])
    if tokenizer.pad_token_id is None:
        raise ValueError("Tokenizer do E4B sem pad_token_id")
    tokenizados = {}
    for split in ("valid",) if apenas_avaliacao else ("train", "valid"):
        caminho = args.dados / f"{split}.jsonl"
        bruto = caminho.read_bytes()
        estado["sha256"][caminho.name] = hashlib.sha256(bruto).hexdigest()
        linhas = [json.loads(l) for l in bruto.splitlines() if l.strip()]
        if apenas_avaliacao and (
            len(linhas) != 177 or estado["sha256"][caminho.name] != VALID_V12_SHA256
        ):
            raise ValueError(
                "A avaliação exige os 177 exemplos da validação v12 com o SHA-256 da referência MLX."
            )
        tokenizados[split], estado["inspecao"][split] = inspecionar(
            tokenizer, linhas, plano["max_seq_length"]
        )
        if split == "valid":
            valid_original = linhas
    estado["sha256"][args.preset.name] = hashlib.sha256(args.preset.read_bytes()).hexdigest()
    fase(estado, args.saida, "inspecao_concluida")
    if any(
        not i["exemplos"] or i["prefixos_divergentes"] or i["truncamentos"] or i["sem_resposta"]
        for i in estado["inspecao"].values()
    ):
        raise ValueError("Falha na inspeção dos splits do SFT. Veja as contagens por split.")
    if apenas_avaliacao:
        avaliar_bf16(args, estado, plano, tokenizer, valid_original, inicio)
        return
    adaptadores = args.saida / "adaptadores"
    adaptadores.mkdir()
    # A VM descarta o resíduo ao fim. A saída transferida contém apenas os adaptadores.
    with TemporaryDirectory(prefix="pissa-sft-", dir=args.saida.parent) as temp:
        residuo = Path(temp) / "residuo"
        t = time.monotonic()
        torch.cuda.reset_peak_memory_stats()
        fase(estado, args.saida, "pissa_svd_completa_bf16")
        preparar_base(preset, plano, adaptadores / "inicial", residuo, estado)
        estado["segundos_preparar_residuo"] = time.monotonic() - t
        estado["pico_cuda_pissa_bytes"] = torch.cuda.max_memory_allocated()
        gc.collect()
        torch.cuda.empty_cache()
        torch.cuda.reset_peak_memory_stats()
        try:
            modelo = treinar(args, tokenizer, tokenizados, plano, residuo, adaptadores, estado)
        except torch.OutOfMemoryError:
            if plano["gradient_checkpointing"]:
                raise
            estado["retentativa_oom"] = {
                "etapa": estado["etapa"],
                "pico_bytes": torch.cuda.max_memory_allocated(),
                "checkpointing_original": False,
            }
            modelo = None
        if modelo is None:
            # O traceback da primeira tentativa já saiu do escopo; nenhum peso treinado é reutilizado.
            gc.collect()
            torch.cuda.empty_cache()
            plano["gradient_checkpointing"] = True
            fase(estado, args.saida, "repetir_com_checkpointing")
            modelo = treinar(args, tokenizer, tokenizados, plano, residuo, adaptadores, estado)
        estado["pico_cuda_treino_bytes"] = torch.cuda.max_memory_allocated()
        fase(estado, args.saida, "salvar_adaptadores")
        cfg = modelo.peft_config["default"]
        cfg.base_model_name_or_path = "residuo-pissa-bf16"
        modelo.save_pretrained(adaptadores / "treinado", save_embedding_layers=False)
        cfg.base_model_name_or_path = plano["modelo"]
        cfg.revision = plano["revisao"]
        # O PEFT regrava o config da pasta passada à conversão. Proteja a cópia inicial
        # da execução. Os fatores são pequenos e permanecem fora do resíduo de 16 GB.
        copia_inicial = Path(temp) / "inicial"
        shutil.copytree(adaptadores / "inicial", copia_inicial)
        modelo.save_pretrained(
            adaptadores / "original",
            save_embedding_layers=False,
            path_initial_model_for_weight_conversion=str(copia_inicial),
        )
        for nome, rank in (
            ("inicial", plano["r"]),
            ("treinado", plano["r"]),
            ("original", 2 * plano["r"]),
        ):
            pasta = adaptadores / nome
            if (
                json.loads((pasta / "adapter_config.json").read_text())["r"] != rank
                or not (pasta / "adapter_model.safetensors").is_file()
            ):
                raise ValueError(f"Adaptador {nome} incompleto após a exportação.")
        modelo.config.use_cache = True
        fase(estado, args.saida, "geracao_gulosa_validacao")
        avaliar(
            modelo,
            tokenizer,
            valid_original,
            args.saida,
            limit=8 if args.modo == "smoke" else None,
            batch_size=4,
        )
        estado["pico_cuda_avaliacao_bytes"] = torch.cuda.max_memory_allocated()
        estado["pico_cuda_bytes"] = max(
            estado["pico_cuda_pissa_bytes"],
            estado["pico_cuda_treino_bytes"],
            estado["pico_cuda_avaliacao_bytes"],
        )
        estado["tempo_total_s"] = time.monotonic() - inicio
        if args.modo == "smoke":
            estado["smoke"]["aprovado"] = (
                estado["smoke"]["loss_caiu"] and (args.saida / "metricas.json").is_file()
            )
            if not estado["smoke"]["aprovado"]:
                raise ValueError(
                    "O smoke não reduziu a eval_loss pareada ou não gerou as métricas."
                )
        fase(estado, args.saida, "concluido")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--preset", type=Path, required=True)
    p.add_argument("--dados", type=Path, required=True)
    p.add_argument("--saida", type=Path, required=True)
    p.add_argument("--modo", choices=["smoke", *MODOS_AVALIACAO, "run2", "completo"], required=True)
    p.add_argument("--adaptador", type=Path)
    p.add_argument("--recuperacao", type=Path)
    p.add_argument("--checkpointing", action="store_true")
    args = p.parse_args()
    if args.recuperacao and args.modo != "run2-bf16":
        p.error("A recuperação só se aplica ao Run 2 convertido.")
    if (args.modo == "run2-bf16") != (args.adaptador is not None):
        p.error("--adaptador é obrigatório e exclusivo do modo run2-bf16.")
    args.saida.mkdir(parents=True, exist_ok=True)
    estado = {"modo": args.modo, "etapa": "inicio"}
    with (args.saida / "config-efetiva.json").open("x") as arquivo:
        json.dump(estado, arquivo)
    try:
        executar(args, estado)
    except Exception as erro:
        estado["erro"] = f"{type(erro).__name__}: {erro}"
        gravar(args.saida / "config-efetiva.json", estado)
        raise


if __name__ == "__main__":
    main()
