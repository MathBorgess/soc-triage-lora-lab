"""Smoke DAPO do E4B em NF4/BF16, com o Ambiente, portão e recompensa do Guardião."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import math
import random
import sys
import time
from pathlib import Path

from episodios import (
    GERACOES,
    TETO_GERADOS,
    Episodio,
    cenario,
    dados_episodio,
    pontuar,
    prompt,
    verificar_fixture,
)

from soc_triage.guardiao.ferramentas import VERSAO_CATALOGO, declaracoes
from soc_triage.guardiao.prompt_v2 import VERSAO_PROMPT
from soc_triage.guardiao.recompensa import PESOS_DE_CUSTO_DO_TREINO, R_DO_TREINO

JANELA_V2 = 4096
TETO_COM_OBSERVACOES_CURADO = 1536


def teto_episodio(tokens_prompt, teto_com_observacoes):
    restante = JANELA_V2 - tokens_prompt
    if restante < TETO_GERADOS:
        raise ValueError("A janela de 4096 precisa reservar 768 tokens para o modelo.")
    return min(restante, teto_com_observacoes)


def gravar(path, valor):
    temporario = path.with_suffix(".tmp")
    temporario.write_text(json.dumps(valor, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    temporario.replace(path)


def recompensa_oficial(pontos_guardiao, **kwargs):
    return pontos_guardiao


def rodar_grupo(cenarios, diario, parsear, grupos, teto_com_observacoes=TETO_GERADOS):
    def rollout(prompts, trainer):
        if len(prompts) != GERACOES or len(set(prompts)) != 1:
            raise ValueError("DAPO espera oito trajetórias do mesmo Recorte e Peso de custo.")
        recorte, ambiente, referencia, peso, chave, entrada = cenarios[prompts[0]]
        tokenizer = trainer.processing_class
        catalogo = declaracoes((recorte.modalidade,))
        teto = teto_episodio(len(entrada), teto_com_observacoes)
        episodios = [Episodio(entrada, catalogo) for _ in prompts]
        # _generate_single_turn da versão pinada usa transformers.generate e remove o padding pós-EOS.
        # Com num_iterations=1 e sem vLLM, TRL computa os log-probs da política diretamente na loss.
        while pendentes := [e for e in episodios if e.fim is None]:
            for i in range(0, len(pendentes), 4):
                lote = pendentes[i : i + 4]
                disponivel = min(e.saldo_modelo(teto) for e in lote)
                if disponivel <= 0:
                    raise ValueError("Episódio aberto após o fim do orçamento de tokens.")
                # Um turno curto de outra trajetória não pode cortar a geração dos pares.
                for saldo in sorted({e.saldo_modelo(teto) for e in lote}):
                    pares = [e for e in lote if e.saldo_modelo(teto) == saldo]
                    anterior = trainer.generation_config.max_new_tokens
                    trainer.generation_config.max_new_tokens = saldo
                    try:
                        novos, _, _ = trainer._generate_single_turn(
                            [e.prompt_ids + e.ids for e in pares], None, {}, 1
                        )
                    finally:
                        trainer.generation_config.max_new_tokens = anterior
                    for e, novos_ids in zip(pares, novos, strict=True):
                        e.turno(novos_ids, tokenizer, ambiente, parsear, teto)
        pontos = pontuar(recorte, peso, episodios, referencia=referencia)
        registros = [
            dict(
                dados_episodio(e, p, "politica"),
                grupo=len(grupos) + 1,
                hash_recorte=chave,
                peso_de_custo=peso,
            )
            for e, p in zip(episodios, pontos, strict=True)
        ]
        with diario.open("a") as f:
            for linha in registros:
                f.write(json.dumps(linha, ensure_ascii=False) + "\n")
        valores = [p.recompensa for p in pontos]
        grupos.append(
            {
                "recompensas": valores,
                "sem_variancia": max(valores) == min(valores),
                "portoes_aprovados": sum(p.portao.aprovado for p in pontos),
                "chamadas_espontaneas": sum(len(e.respostas) for e in episodios),
                "tokens_gerados": sum(sum(e.mascara) for e in episodios),
                "tokens_externos_mascarados": sum(e.mascara.count(0) for e in episodios),
                "respostas_truncadas": sum(e.fim == "truncado" for e in episodios),
            }
        )
        print(f"grupo {len(grupos)}: {grupos[-1]}", flush=True)
        return {
            "prompt_ids": [e.prompt_ids for e in episodios],
            "completion_ids": [e.ids for e in episodios],
            "env_mask": [e.mascara for e in episodios],
            "logprobs": None,
            "pontos_guardiao": valores,
        }

    return rollout


def executar(args, config, metricas):
    import torch
    from datasets import Dataset
    from peft import LoraConfig
    from transformers import (
        AutoConfig,
        AutoTokenizer,
        BitsAndBytesConfig,
        Gemma4ForCausalLM,
        GenerationConfig,
        set_seed,
    )
    from treino_aprovado import carregar
    from trl import GRPOConfig, GRPOTrainer
    from trl.chat_template_utils import add_response_schema, parse_response

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    encaixe = importlib.import_module("00_teste_de_encaixe")
    set_seed(42)
    modelo_id, rev = encaixe.MODELOS["e4b"]
    if (
        not torch.cuda.is_available()
        or "L4" not in torch.cuda.get_device_name(0)
        or not torch.cuda.is_bf16_supported(including_emulation=False)
    ):
        raise ValueError("Esta rodada exige uma NVIDIA L4 com BF16 nativo.")
    config.update(
        modelo=modelo_id,
        revisao=rev,
        gpu=torch.cuda.get_device_name(0),
        versoes=encaixe.versoes(),
        base="nf4",
        calculo="bf16",
        quantizacao_dupla=True,
        arm="RL sem SFT",
        inicializacao="LoRA nova",
        politica_v2_qualidade="não avaliada",
        use_vllm=False,
    )
    tokenizer = AutoTokenizer.from_pretrained(modelo_id, revision=rev, token=False)
    if getattr(tokenizer, "response_template", None) is None:
        tokenizer = add_response_schema(tokenizer)
    recorte, ambiente = cenario()
    fixture = verificar_fixture(tokenizer, parse_response, recorte, ambiente)
    config["fixture"] = fixture
    (args.saida / "episodios.jsonl").write_text(json.dumps(fixture, ensure_ascii=False) + "\n")
    if args.treino_aprovado:
        casos, dados_hash = carregar(args.treino_aprovado)
        config["sha256_treino_aprovado"] = dados_hash
    else:
        casos = [(recorte, ambiente, "benign")]
    rng = random.Random(42)
    teto_continuacao = config["teto_tokens_com_observacoes"]
    tabela = {}
    linhas = []
    for i in range(args.passos):
        rec, amb, referencia = casos[i % len(casos)]
        peso = rng.choice(PESOS_DE_CUSTO_DO_TREINO)
        ids = prompt(tokenizer, rec, peso)
        teto_episodio(len(ids), teto_continuacao)
        chave = f"{rec.hash()}-{i}"
        tabela[chave] = (rec, amb, referencia, peso, rec.hash(), ids)
        linhas.append({"prompt": chave})
    config.update(
        tokens_dos_prompts=[len(v[-1]) for v in tabela.values()],
        pesos_de_custo=[v[3] for v in tabela.values()],
        tetos_de_continuacao_por_prompt=[
            teto_episodio(len(v[-1]), teto_continuacao) for v in tabela.values()
        ],
    )
    gravar(args.saida / "config-efetiva.json", config)
    print("Carregando o decodificador do E4B em NF4", flush=True)
    cfg = AutoConfig.from_pretrained(modelo_id, revision=rev, token=False)
    modelo, carga = Gemma4ForCausalLM.from_pretrained(
        modelo_id,
        revision=rev,
        token=False,
        config=cfg.text_config,
        dtype=torch.bfloat16,
        key_mapping={r"^model\.language_model\.": "model."},
        output_loading_info=True,
        device_map={"": 0},
        quantization_config=BitsAndBytesConfig(
            load_in_4bit=True,
            bnb_4bit_compute_dtype=torch.bfloat16,
            bnb_4bit_quant_type="nf4",
            bnb_4bit_use_double_quant=True,
        ),
    )
    if carga.get("missing_keys") or carga.get("mismatched_keys") or not modelo.is_loaded_in_4bit:
        raise ValueError("Pesos de texto ausentes, incompatíveis ou fora de NF4.")
    modelo.generation_config = GenerationConfig.from_pretrained(
        modelo_id, revision=rev, token=False
    )
    config["eos"] = modelo.generation_config.eos_token_id
    if set(config["eos"]) != {1, 50, 106}:
        raise ValueError("Terminadores divergentes da revisão do Gemma 4.")
    alvos = encaixe.alvos_lora(modelo)
    peft = LoraConfig(
        r=16, lora_alpha=32, lora_dropout=0.0, task_type="CAUSAL_LM", target_modules=alvos
    )
    if args.adaptador_sft:
        from sft.aquecimento_v2 import carregar_para_dapo

        modelo, digest = carregar_para_dapo(modelo, args.adaptador_sft, rev, alvos)
        peft = None
        config.update(
            arm="SFT v2 seguido de RL", inicializacao="QLoRA SFT v2", sha256_adaptador_sft=digest
        )
    opcoes = GRPOConfig(
        output_dir=str(args.saida / "temporarios"),
        max_steps=args.passos,
        per_device_train_batch_size=1,
        gradient_accumulation_steps=GERACOES,
        steps_per_generation=GERACOES,
        num_generations=GERACOES,
        num_iterations=1,
        max_completion_length=teto_continuacao,
        bf16=True,
        fp16=False,
        gradient_checkpointing=True,
        gradient_checkpointing_kwargs={"use_reentrant": False},
        loss_type="dapo",
        epsilon_high=0.28,
        mask_truncated_completions=True,
        beta=0.0,
        learning_rate=1e-5,
        weight_decay=0.0,
        lr_scheduler_type="constant",
        logging_steps=1,
        report_to="none",
        save_strategy="no",
        use_vllm=False,
        seed=42,
        chat_template_kwargs={"enable_thinking": False},
    )
    config.update(
        loss_type=opcoes.loss_type,
        epsilon_high=opcoes.epsilon_high,
        beta=opcoes.beta,
        mask_truncated_completions=opcoes.mask_truncated_completions,
        numero_de_alvos=len(alvos),
    )
    trainer = GRPOTrainer(
        model=modelo,
        args=opcoes,
        train_dataset=Dataset.from_list(linhas),
        processing_class=tokenizer,
        peft_config=peft,
        reward_funcs=recompensa_oficial,
        rollout_func=rodar_grupo(
            tabela,
            args.saida / "episodios.jsonl",
            parse_response,
            metricas["grupos"],
            teto_continuacao,
        ),
    )
    if trainer.accelerator.num_processes != 1:
        raise ValueError("O smoke exige apenas uma L4.")
    config["treinaveis"] = encaixe.contar_dtypes(trainer.model, so_treinaveis=True)
    config["status"] = "treino"
    gravar(args.saida / "config-efetiva.json", config)
    print("Iniciando DAPO com o portão e a recompensa v2", flush=True)
    inicio = time.monotonic()
    treino = trainer.train()
    torch.cuda.synchronize()
    metricas.update(
        passos_trl=trainer.state.global_step,
        segundos_de_treino=time.monotonic() - inicio,
        pico_cuda_bytes=torch.cuda.max_memory_allocated(),
        loss_treino=treino.training_loss,
        log_trl=trainer.state.log_history,
    )
    # Um diagnóstico não finito continua legível no JSON e reprova o smoke.
    for linha in trainer.state.log_history:
        for nome, valor in linha.items():
            if isinstance(valor, float) and not math.isfinite(valor):
                linha[nome] = str(valor)
    if not math.isfinite(treino.training_loss):
        metricas["loss_treino"] = str(treino.training_loss)
        raise ValueError("A loss média de treino não é finita.")
    if any(isinstance(x.get("loss"), str) for x in trainer.state.log_history):
        raise ValueError("Loss de passo não finita.")
    normas = [float(x["grad_norm"]) for x in trainer.state.log_history if "grad_norm" in x]
    if (
        trainer.state.global_step != args.passos
        or len(metricas["grupos"]) != args.passos
        or len(normas) != args.passos
        or not all(math.isfinite(n) for n in normas)
    ):
        raise ValueError(
            "Passos, grupos ou normas de gradiente da execução incompletos ou não finitos."
        )
    metricas.update(
        normas_de_gradiente=normas,
        tokens_gerados_por_segundo_de_treino=(
            sum(g["tokens_gerados"] for g in metricas["grupos"]) / metricas["segundos_de_treino"]
        ),
        gradiente_nao_nulo_observado=any(n > 0 for n in normas),
        chamadas_espontaneas=sum(g["chamadas_espontaneas"] for g in metricas["grupos"]),
    )
    config["status"] = "concluido"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--saida", type=Path, required=True)
    parser.add_argument("--passos", type=int, choices=(1, 2, 3), default=3)
    parser.add_argument("--treino-aprovado", type=Path)
    parser.add_argument(
        "--adaptador-sft", type=Path, help="Pasta da rodada de aquecimento v2 concluída."
    )
    args = parser.parse_args()
    if args.adaptador_sft and not args.treino_aprovado:
        parser.error("O braço aquecido precisa dos episódios curados de treino.")
    args.saida.mkdir(parents=True, exist_ok=True)
    if any(
        (args.saida / n).exists()
        for n in ("config-efetiva.json", "metricas.json", "episodios.jsonl")
    ):
        parser.error("A pasta de resultados já contém uma rodada.")
    config = {
        "status": "preparando",
        "passos_solicitados": args.passos,
        "seed": 42,
        "geracoes": GERACOES,
        "versao_prompt": VERSAO_PROMPT,
        "versao_catalogo": VERSAO_CATALOGO,
        "r_custo_treino": R_DO_TREINO,
        "sha256_worker": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "dados": "treino_aprovado" if args.treino_aprovado else "sintetico",
        "teto_tokens_gerados": TETO_GERADOS,
        "janela_total": JANELA_V2,
        "teto_tokens_com_observacoes": TETO_COM_OBSERVACOES_CURADO
        if args.treino_aprovado
        else TETO_GERADOS,
    }
    metricas = {"grupos": []}
    inicio = time.monotonic()
    try:
        gravar(args.saida / "config-efetiva.json", config)
        executar(args, config, metricas)
    except Exception as erro:
        config.update(status="erro", erro=f"{type(erro).__name__}: {erro}")
        raise
    finally:
        metricas.update(status=config["status"], segundos_totais=time.monotonic() - inicio)
        gravar(args.saida / "config-efetiva.json", config)
        gravar(args.saida / "metricas.json", metricas)


if __name__ == "__main__":
    main()
