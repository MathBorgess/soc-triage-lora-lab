"""Uma época de aquecimento supervisionado nas 21 Trajetórias oficiais do treino v2."""

import argparse
import hashlib
import importlib
import json
import math
import random
import sys
import time
from collections import Counter
from pathlib import Path

from soc_triage.guardiao.ferramentas import declaracoes
from soc_triage.guardiao.relato import RelatoV2
from soc_triage.guardiao.treino_oficial import SHA_MANIFESTO, SHA_TREINO, ler_treino

MODELO = "google/gemma-4-E4B-it"
REVISAO = "4ecc2ba63bcac23ba4a767fc87025b1450f84c9c"
PARAMETROS_LORA = 34_881_536
JANELA = 4096
ACUMULAR = 3
SEED = 42
LR = 1e-4


def gravar(path, dados):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(dados, indent=2, ensure_ascii=False, allow_nan=False) + "\n")
    temp.replace(path)


def tokenizar(tokenizer, row):
    """Recupere intervalos pelos prefixos renderizados pelo próprio template.

    A chamada termina no token que pede a resposta da ferramenta. A observação
    pertence ao Ambiente. O Relato e o fim do turno pertencem ao assistente.
    """
    mensagens, tools = row["messages"], row["tools"]
    if [m["role"] for m in mensagens[:2]] != ["system", "user"] or any(
        m["role"] != "assistant" for m in mensagens[2:]
    ):
        raise ValueError("A conversa precisa de um Recorte seguido apenas dos turnos nativos.")
    alvo = RelatoV2.model_validate_json(mensagens[-1]["content"])
    if tools != declaracoes((alvo.log_source,)) or len(tools) != 2:
        raise ValueError("O catálogo deve conter as duas ferramentas oficiais da Modalidade.")
    nomes = {t["function"]["name"] for t in tools}

    def render(ms, gerar=False):
        return list(
            tokenizer.apply_chat_template(
                ms,
                tools=tools,
                tokenize=True,
                enable_thinking=False,
                add_generation_prompt=gerar,
                return_dict=False,
                truncation=False,
            )
        )

    completo = render(mensagens)
    if len(completo) > JANELA:
        raise ValueError("Trajetória maior que 4096 tokens. O truncamento destruiria o alvo.")
    classes = []

    def incluir(prefixo, tipo):
        n = len(classes)
        if len(prefixo) < n or prefixo != completo[: len(prefixo)]:
            raise ValueError("O template divergiu de seu prefixo em um limite de autoria.")
        classes.extend([tipo] * (len(prefixo) - n))

    incluir(render(mensagens[:2], True), "prompt")
    for i in range(2, len(mensagens)):
        m = mensagens[i]
        if i == len(mensagens) - 1:
            if not m["content"] or m.get("tool_calls") or m.get("tool_responses"):
                raise ValueError("A Trajetória deve terminar com o Relato.")
            fim = tokenizer.convert_tokens_to_ids("<turn|>")
            quebra = tokenizer.encode("\n", add_special_tokens=False)
            if not quebra or completo[-len(quebra) - 1 :] != [fim, *quebra]:
                raise ValueError("Fim do turno diferente do template E4B fixado.")
            incluir(completo[: -len(quebra)], "relato")
            incluir(completo, "formatacao")
        else:
            chamadas, respostas = m["tool_calls"], m["tool_responses"]
            if (
                m["content"]
                or len(chamadas) != 1
                or len(respostas) != 1
                or chamadas[0]["function"]["name"] not in nomes
                or chamadas[0]["function"]["name"] != respostas[0]["name"]
            ):
                raise ValueError("Chamada ou resposta incompatível com o catálogo.")
            sem_resposta = {k: v for k, v in m.items() if k != "tool_responses"}
            incluir(render([*mensagens[:i], sem_resposta]), "chamada")
            incluir(render(mensagens[: i + 1], True), "ferramenta")
    labels = [
        token if tipo in {"chamada", "relato"} else -100
        for token, tipo in zip(completo, classes, strict=True)
    ]
    return {"input_ids": completo, "labels": labels, "contagens": dict(Counter(classes))}


def perda_assistente(modelo, row, device):
    """Soma da entropia cruzada causal nas posições que predizem um token do assistente."""
    import torch
    from torch.nn.functional import cross_entropy

    ids = torch.tensor(row["input_ids"], dtype=torch.long, device=device).unsqueeze(0)
    labels = torch.tensor(row["labels"], dtype=torch.long, device=device)
    pos = torch.where(labels[1:] != -100)[0]
    if pos.numel() == 0 or labels[0] != -100:
        raise ValueError("Máscara causal de treino inválida.")
    # Evita construir [4096, vocabulário] para logits que nunca entram na loss.
    logits = modelo(input_ids=ids, logits_to_keep=pos, use_cache=False).logits[0]
    return cross_entropy(logits.float(), labels[pos + 1], reduction="sum")


def treinar(modelo, dados, device, otimizador, bf16, registrar):
    import torch

    torch.manual_seed(SEED)
    ordem = list(range(len(dados)))
    random.Random(SEED).shuffle(ordem)
    modelo.train()
    passos = []
    for inicio in range(0, len(ordem), ACUMULAR):
        indices = ordem[inicio : inicio + ACUMULAR]
        n = sum(sum(v != -100 for v in dados[i]["labels"][1:]) for i in indices)
        otimizador.zero_grad(set_to_none=True)
        soma = 0.0
        for i in indices:
            with torch.autocast(device_type=device.type, dtype=torch.bfloat16, enabled=bf16):
                perda = perda_assistente(modelo, dados[i], device)
            soma += perda.detach().item()
            (perda / n).backward()
        norm = torch.nn.utils.clip_grad_norm_(
            (p for p in modelo.parameters() if p.requires_grad), 1.0, error_if_nonfinite=True
        ).item()
        if not math.isfinite(soma) or norm <= 0:
            raise ValueError("Perda não finita ou gradiente nulo no SFT.")
        otimizador.step()
        passos.append(
            {
                "passo": len(passos) + 1,
                "exemplos": len(indices),
                "tokens_supervisionados": n,
                "nll_media": soma / n,
                "norma_gradiente_antes_do_corte": norm,
            }
        )
        registrar(passos)
    return passos


def preparar_modelo():
    import torch
    from peft import LoraConfig, get_peft_model
    from transformers import AutoConfig, BitsAndBytesConfig, Gemma4ForCausalLM, GenerationConfig

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    encaixe = importlib.import_module("00_teste_de_encaixe")
    if (
        not torch.cuda.is_available()
        or "L4" not in torch.cuda.get_device_name()
        or not torch.cuda.is_bf16_supported(including_emulation=False)
    ):
        raise ValueError("Esta receita exige uma L4 com BF16 nativo.")
    torch.manual_seed(SEED)
    cfg = AutoConfig.from_pretrained(MODELO, revision=REVISAO, token=False).text_config
    quant = BitsAndBytesConfig(
        load_in_4bit=True,
        bnb_4bit_quant_type="nf4",
        bnb_4bit_use_double_quant=True,
        bnb_4bit_compute_dtype=torch.bfloat16,
    )
    base, carga = Gemma4ForCausalLM.from_pretrained(
        MODELO,
        revision=REVISAO,
        token=False,
        config=cfg,
        dtype=torch.bfloat16,
        key_mapping={r"^model\.language_model\.": "model."},
        device_map={"": 0},
        quantization_config=quant,
        output_loading_info=True,
    )
    if carga.get("missing_keys") or carga.get("mismatched_keys") or not base.is_loaded_in_4bit:
        raise ValueError("A base de texto não carregou integralmente em NF4.")
    base.generation_config = GenerationConfig.from_pretrained(MODELO, revision=REVISAO, token=False)
    if set(base.generation_config.eos_token_id) != {1, 50, 106}:
        raise ValueError("Terminadores divergentes do E4B fixado.")
    alvos = encaixe.alvos_lora(base)
    if len(alvos) != 258 or len(set(alvos)) != 258:
        raise ValueError("Esperadas 258 projeções distintas do decodificador.")
    base.config.use_cache = False
    base.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
    cfg_lora = LoraConfig(
        r=16,
        lora_alpha=32,
        lora_dropout=0.0,
        bias="none",
        task_type="CAUSAL_LM",
        target_modules=alvos,
        revision=REVISAO,
    )
    modelo = get_peft_model(base, cfg_lora)
    # Igual ao GRPOTrainer fixado na L4: fatores da política QLoRA em BF16.
    treinaveis = []
    for nome, p in modelo.named_parameters():
        if p.requires_grad:
            treinaveis.append(nome)
            p.data = p.data.to(torch.bfloat16)
    if (
        len(treinaveis) != 516
        or any(".lora_" not in nome for nome in treinaveis)
        or sum(p.numel() for p in modelo.parameters() if p.requires_grad) != PARAMETROS_LORA
    ):
        raise ValueError("Apenas os 516 fatores LoRA devem receber gradiente.")
    return modelo, encaixe.versoes()


def carregar_para_dapo(base, pasta, revisao_base, alvos):
    """Retoma os fatores publicados pelo aquecimento após conferir a identidade da base e do treino."""
    from peft import LoraConfig, PeftModel
    from peft.tuners.tuners_utils import check_target_module_exists

    if (
        revisao_base != REVISAO
        or base.config.name_or_path != MODELO
        or not getattr(base, "is_loaded_in_4bit", False)
    ):
        raise ValueError("O aquecimento exige a mesma base E4B original em NF4.")
    config = json.loads((pasta / "config-efetiva.json").read_text())
    metricas = json.loads((pasta / "metricas.json").read_text())
    adaptador = pasta / "adaptador"
    cfg = adaptador / "adapter_config.json"
    pesos = adaptador / "adapter_model.safetensors"
    if (
        config["modelo"],
        config["revisao"],
        config["treino_sha256"],
        config["manifesto_sha256"],
    ) != (MODELO, REVISAO, SHA_TREINO, SHA_MANIFESTO):
        raise ValueError("Origem da rodada SFT incompatível com este braço DAPO.")
    if (
        metricas["estado"] != "concluido"
        or len(metricas["passos"]) != 7
        or metricas["sha256_adaptador"] != hashlib.sha256(pesos.read_bytes()).hexdigest()
        or metricas["sha256_config_adaptador"] != hashlib.sha256(cfg.read_bytes()).hexdigest()
    ):
        raise ValueError("A rodada está incompleta ou os arquivos PEFT divergiram.")
    peft = LoraConfig.from_pretrained(adaptador, local_files_only=True)
    encontrados = {
        nome for nome, _ in base.named_modules() if check_target_module_exists(peft, nome)
    }
    if (
        peft.base_model_name_or_path,
        peft.revision,
        peft.r,
        peft.lora_alpha,
        encontrados,
    ) != (MODELO, REVISAO, 16, 32, set(alvos)):
        raise ValueError("Configuração PEFT incompatível com o aquecimento.")
    modelo = PeftModel.from_pretrained(
        base, adaptador, is_trainable=True, autocast_adapter_dtype=False, local_files_only=True
    )
    if sum(p.numel() for p in modelo.parameters() if p.requires_grad) != PARAMETROS_LORA:
        raise ValueError("Número de parâmetros treináveis diferente do E4B r16.")
    return modelo, metricas["sha256_adaptador"]


def executar(args):
    from transformers import AutoTokenizer

    rows = ler_treino(args.treino, args.manifesto)
    if args.tokenizer_local:
        digests = {
            "tokenizer.json": "91d9cf86906f78e197021fda88214d448e5c120665d0243a8e776e046986c6bc",
            "tokenizer_config.json": "9f4fec4b1dc6ecddf8f4a92e9caea5971c0e67d81309f3f9066a2bee8c362633",
            "chat_template.jinja": "0a2c8073c878ab1da004bee933a998606537bbb62016310352c7285c3f01c5b5",
        }
        if any(
            hashlib.sha256((args.tokenizer_local / k).read_bytes()).hexdigest() != v
            for k, v in digests.items()
        ):
            raise ValueError("Tokenizador local diferente do snapshot E4B fixado.")
    tokenizer = AutoTokenizer.from_pretrained(
        args.tokenizer_local or MODELO,
        revision=REVISAO,
        token=False,
        local_files_only=bool(args.tokenizer_local),
    )
    dados = [tokenizar(tokenizer, r) for r in rows]
    contagens = sum((Counter(r["contagens"]) for r in dados), Counter())
    config = {
        "modelo": MODELO,
        "revisao": REVISAO,
        "quantizacao": "NF4 com quantização dupla",
        "dtype_calculo": "bfloat16",
        "rank": 16,
        "parametros_treinaveis": PARAMETROS_LORA,
        "otimizador": "AdamW, sem decaimento, LR constante",
        "gradient_checkpointing": True,
        "max_grad_norm": 1.0,
        "alpha": 32,
        "projecoes": 258,
        "catalogo": "duas ferramentas por Modalidade",
        "manifesto_sha256": SHA_MANIFESTO,
        "treino_sha256": SHA_TREINO,
        "epocas": 1,
        "microbatch": 1,
        "acumulacao": ACUMULAR,
        "lr": LR,
        "seed": SEED,
        "max_seq_length": JANELA,
        "truncamento": False,
        "exemplos": len(dados),
        "tokens": dict(contagens),
        "maximo": max(len(r["input_ids"]) for r in dados),
        "total_tokens": sum(contagens.values()),
    }
    if args.inspecionar:
        print(json.dumps(config, ensure_ascii=False))
        return
    import torch

    if args.saida is None:
        raise ValueError("Indique uma pasta de saída nova.")
    args.saida.mkdir(parents=True, exist_ok=False)
    inicio = time.monotonic()
    gravar(args.saida / "config-efetiva.json", config)
    metricas = {"estado": "iniciado", "passos": []}
    try:
        modelo, versoes = preparar_modelo()
        config.update(versoes=versoes, gpu=torch.cuda.get_device_name())
        gravar(args.saida / "config-efetiva.json", config)
        device = torch.device("cuda:0")
        optimizer = torch.optim.AdamW(
            (p for p in modelo.parameters() if p.requires_grad), lr=LR, weight_decay=0.0
        )

        def registrar(passos):
            metricas.update(estado="treino", passos=passos)
            gravar(args.saida / "metricas.json", metricas)

        treinar(modelo, dados, device, optimizer, True, registrar)
        temporario = args.saida / "adaptador-parcial"
        modelo.save_pretrained(temporario, safe_serialization=True, save_embedding_layers=False)
        conf = json.loads((temporario / "adapter_config.json").read_text())
        if (conf["base_model_name_or_path"], conf["revision"], conf["r"], conf["lora_alpha"]) != (
            MODELO,
            REVISAO,
            16,
            32,
        ):
            raise ValueError("Configuração PEFT não referencia a base e revisão esperadas.")
        sha = hashlib.sha256((temporario / "adapter_model.safetensors").read_bytes()).hexdigest()
        temporario.rename(args.saida / "adaptador")
        metricas.update(
            estado="concluido",
            sha256_adaptador=sha,
            sha256_config_adaptador=hashlib.sha256(
                (args.saida / "adaptador/adapter_config.json").read_bytes()
            ).hexdigest(),
            pico_cuda_bytes=torch.cuda.max_memory_allocated(),
        )
    except BaseException:
        metricas["estado"] = "interrompido"
        raise
    finally:
        metricas["segundos"] = time.monotonic() - inicio
        gravar(args.saida / "metricas.json", metricas)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--treino", type=Path, required=True)
    p.add_argument("--manifesto", type=Path, required=True)
    p.add_argument("--tokenizer-local", type=Path)
    p.add_argument("--inspecionar", action="store_true")
    p.add_argument("--saida", type=Path)
    executar(p.parse_args())
