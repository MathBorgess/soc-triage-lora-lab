import copy
import importlib.util
import os
from collections import Counter
from pathlib import Path

import pytest

ARQUIVO = Path(__file__).resolve().parents[1] / "colab/sft/aquecimento_v2.py"
spec = importlib.util.spec_from_file_location("aquecimento_v2", ARQUIVO)
sft = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sft)


def test_digests_rejeitam_dados_sem_autorizacao(tmp_path):
    for nome in ("manifesto.json", "train.jsonl"):
        (tmp_path / nome).write_text("{}")
    with pytest.raises(ValueError, match="manifesto"):
        sft.ler_treino(tmp_path / "train.jsonl", tmp_path / "manifesto.json")


def test_template_real_confere_autoria_em_todos_os_tokens_do_lote():
    if "SOC_V2_DATASET" not in os.environ:
        pytest.skip("Informe o lote oficial local para a auditoria integral.")
    from transformers import AutoTokenizer

    pasta = Path(os.environ["SOC_V2_DATASET"])
    tk = AutoTokenizer.from_pretrained(
        os.environ.get("SOC_V2_TOKENIZER", sft.MODELO), revision=sft.REVISAO, local_files_only=True
    )
    rows = sft.ler_treino(pasta / "train.jsonl", pasta / "manifesto.json")
    total = Counter()
    consultadas = chamadas = 0
    for r in rows:
        o = sft.tokenizar(tk, r)
        ids, lab = o["input_ids"], o["labels"]
        total.update(o["contagens"])
        assert len(ids) == len(lab) <= 4096
        sentinelas = {
            k: tk.convert_tokens_to_ids(k)
            for k in (
                "<|tool_call>",
                "<tool_call|>",
                "<|tool_response>",
                "<tool_response|>",
                "<turn|>",
            )
        }
        reais = [p for p, k in enumerate(ids) if k == sentinelas["<|tool_call>"]]
        assert len(reais) == len(r["sha256_respostas"])
        consultadas += bool(reais)
        chamadas += len(reais)
        for inicio in reais:
            fecho = ids.index(sentinelas["<tool_call|>"], inicio + 1)
            fim = ids.index(sentinelas["<tool_response|>"], fecho + 2)
            assert ids[fecho + 1] == sentinelas["<|tool_response>"]
            assert lab[inicio : fecho + 2] == ids[inicio : fecho + 2]
            assert all(t == -100 for t in lab[fecho + 2 : fim + 1])
        prompt = tk.apply_chat_template(
            r["messages"][:2],
            tools=r["tools"],
            add_generation_prompt=True,
            enable_thinking=False,
            return_dict=False,
        )
        assert lab[: len(prompt)] == [-100] * len(prompt)
        final = (ids.index(sentinelas["<tool_response|>"], reais[-1]) + 1) if reais else len(prompt)
        assert lab[final:-1] == ids[final:-1]
        assert lab[-2] == sentinelas["<turn|>"] and lab[-1] == -100
    assert (consultadas, chamadas) == (5, 9)
    assert total == {
        "prompt": 45794,
        "chamada": 305,
        "ferramenta": 3316,
        "relato": 9147,
        "formatacao": 21,
    }


def test_gradiente_gemma_cpu_equivale_a_cross_entropy_causal_e_salva_lora(tmp_path):
    torch = pytest.importorskip("torch")
    peft = pytest.importorskip("peft")
    from transformers import Gemma4ForCausalLM, Gemma4TextConfig

    torch.manual_seed(42)
    cfg = Gemma4TextConfig(
        vocab_size=64,
        hidden_size=32,
        intermediate_size=64,
        num_hidden_layers=1,
        num_attention_heads=4,
        num_key_value_heads=2,
        head_dim=8,
        global_head_dim=8,
        layer_types=["full_attention"],
        vocab_size_per_layer_input=64,
        hidden_size_per_layer_input=0,
        num_kv_shared_layers=0,
        max_position_embeddings=128,
    )
    base = Gemma4ForCausalLM(cfg)
    original = copy.deepcopy(base)
    lora = peft.LoraConfig(
        r=4,
        lora_alpha=8,
        lora_dropout=0.0,
        target_modules=["q_proj", "o_proj"],
        task_type="CAUSAL_LM",
    )
    mod = peft.get_peft_model(base, lora)
    row = {
        "input_ids": [2, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19],
        "labels": [-100, -100, -100, 11, 12, -100, -100, -100, 16, 17, 18, -100],
    }
    device = torch.device("cpu")
    ids = torch.tensor([row["input_ids"]])
    labels = torch.tensor(row["labels"])
    sparse = sft.perda_assistente(mod, row, device)
    sparse.backward()
    esperados = {k: p.grad.detach().clone() for k, p in mod.named_parameters() if p.requires_grad}
    mod.zero_grad(set_to_none=True)
    logits = mod(input_ids=ids, use_cache=False).logits[0]
    total = torch.nn.functional.cross_entropy(
        logits[:-1], labels[1:], ignore_index=-100, reduction="sum"
    )
    torch.testing.assert_close(total, sparse)
    total.backward()
    for k, p in mod.named_parameters():
        if p.requires_grad:
            torch.testing.assert_close(p.grad, esperados[k], atol=1e-6, rtol=1e-5)
        else:
            assert p.grad is None

    antes = {k: p.detach().clone() for k, p in mod.named_parameters() if p.requires_grad}
    opt = torch.optim.AdamW((p for p in mod.parameters() if p.requires_grad), lr=sft.LR)
    passos = sft.treinar(mod, [row] * 3, device, opt, False, lambda _: None)
    assert len(passos) == 1 and passos[0]["tokens_supervisionados"] == 15
    assert passos[0]["norma_gradiente_antes_do_corte"] > 0
    assert any(not torch.equal(p, antes[k]) for k, p in mod.named_parameters() if p.requires_grad)
    mod.save_pretrained(tmp_path, save_embedding_layers=False)
    restaurado = peft.PeftModel.from_pretrained(original, tmp_path, is_trainable=True)
    mod.eval()
    restaurado.eval()
    with torch.no_grad():
        torch.testing.assert_close(restaurado(ids).logits, mod(ids).logits)
    assert all(".lora_" in k for k, p in restaurado.named_parameters() if p.requires_grad)


def test_dapo_rejeita_peso_adulterado_antes_de_aplicar_peft(tmp_path):
    import hashlib
    import json
    from types import SimpleNamespace

    pytest.importorskip("peft")
    pasta = tmp_path / "adaptador"
    pasta.mkdir()
    (pasta / "adapter_model.safetensors").write_bytes(b"corrompido")
    (pasta / "adapter_config.json").write_text("{}")
    (tmp_path / "config-efetiva.json").write_text(
        json.dumps(
            {
                "modelo": sft.MODELO,
                "revisao": sft.REVISAO,
                "treino_sha256": sft.SHA_TREINO,
                "manifesto_sha256": sft.SHA_MANIFESTO,
            }
        )
    )
    (tmp_path / "metricas.json").write_text(
        json.dumps(
            {
                "estado": "concluido",
                "passos": [{}] * 7,
                "sha256_adaptador": hashlib.sha256(b"peso").hexdigest(),
            }
        )
    )
    base = SimpleNamespace(config=SimpleNamespace(name_or_path=sft.MODELO), is_loaded_in_4bit=True)
    with pytest.raises(ValueError, match="divergiram"):
        sft.carregar_para_dapo(base, tmp_path, sft.REVISAO, [])


def test_dapo_aceita_os_sufixos_peft_que_representam_os_alvos(tmp_path, monkeypatch):
    import hashlib
    import json

    torch = pytest.importorskip("torch")
    peft = pytest.importorskip("peft")
    from transformers import PretrainedConfig

    base = torch.nn.Module()
    base.bloco = torch.nn.ModuleDict({"q_proj": torch.nn.Linear(16, 16)})
    base.config = PretrainedConfig(name_or_path=sft.MODELO)
    base.name_or_path = sft.MODELO
    original = copy.deepcopy(base)
    modelo = peft.get_peft_model(
        base, peft.LoraConfig(r=16, lora_alpha=32, target_modules=["q_proj"], revision=sft.REVISAO)
    )
    pasta = tmp_path / "adaptador"
    modelo.save_pretrained(pasta)
    (tmp_path / "config-efetiva.json").write_text(
        json.dumps(
            {
                "modelo": sft.MODELO,
                "revisao": sft.REVISAO,
                "treino_sha256": sft.SHA_TREINO,
                "manifesto_sha256": sft.SHA_MANIFESTO,
            }
        )
    )
    digest = hashlib.sha256((pasta / "adapter_model.safetensors").read_bytes()).hexdigest()
    (tmp_path / "metricas.json").write_text(
        json.dumps(
            {
                "estado": "concluido",
                "passos": [{}] * 7,
                "sha256_adaptador": digest,
                "sha256_config_adaptador": hashlib.sha256(
                    (pasta / "adapter_config.json").read_bytes()
                ).hexdigest(),
            }
        )
    )
    original.is_loaded_in_4bit = True
    monkeypatch.setattr(sft, "PARAMETROS_LORA", 512)
    with pytest.raises(ValueError, match="PEFT incompatível"):
        sft.carregar_para_dapo(original, tmp_path, sft.REVISAO, ["outro.q_proj"])
    _, obtido = sft.carregar_para_dapo(original, tmp_path, sft.REVISAO, ["bloco.q_proj"])
    assert obtido == digest


def test_geometria_de_todas_as_projecoes_e4b_em_meta():
    if "SOC_V2_TOKENIZER" not in os.environ:
        pytest.skip("Informe o snapshot oficial local para inspeção de arquitetura.")
    pytest.importorskip("torch")
    peft = pytest.importorskip("peft")
    import runpy

    from accelerate import init_empty_weights
    from transformers import AutoConfig, Gemma4ForCausalLM

    encaixe = runpy.run_path(str(ARQUIVO.parents[1] / "00_teste_de_encaixe.py"))
    cfg = AutoConfig.from_pretrained(
        os.environ["SOC_V2_TOKENIZER"], local_files_only=True
    ).text_config
    with init_empty_weights():
        base = Gemma4ForCausalLM(cfg)
        alvos = encaixe["alvos_lora"](base)
        modelo = peft.get_peft_model(
            base, peft.LoraConfig(r=16, lora_alpha=32, target_modules=alvos, task_type="CAUSAL_LM")
        )
    assert len(alvos) == 258
    fatores = [p for p in modelo.parameters() if p.requires_grad]
    assert len(fatores) == 516 and sum(p.numel() for p in fatores) == sft.PARAMETROS_LORA
