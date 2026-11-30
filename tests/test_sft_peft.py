"""Contrato de mapeamento dos presets e máscara do SFT PEFT sem dependência de CUDA."""

import runpy
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

RAIZ = Path(__file__).resolve().parents[1]
SFT = runpy.run_path(str(RAIZ / "colab/sft/00_sft_peft.py"))
CONFIGS = RAIZ / "configs/mlx"


@pytest.mark.parametrize(
    ("nome", "atualizacoes", "r", "alpha", "quant", "checkpointing"),
    [
        ("run1_qlora_attn", 125, 16, 32, "nf4", False),
        ("run2_qlora_all_linear", 125, 16, 32, "nf4", False),
        ("run3_lora_bf16", 125, 16, 32, "bf16", True),
        ("run4_qlora_r8", 125, 8, 16, "nf4", False),
        ("run4_qlora_r64", 125, 64, 128, "nf4", False),
    ],
)
def test_matriz_dos_presets(nome, atualizacoes, r, alpha, quant, checkpointing):
    preset = yaml.safe_load((CONFIGS / (nome + ".yaml")).read_text())
    plano = SFT["mapear"](preset, "completo")
    assert (plano["max_steps"], plano["r"], plano["lora_alpha"]) == (atualizacoes, r, alpha)
    assert (plano["quantizacao"], plano["gradient_checkpointing"]) == (quant, checkpointing)
    assert plano["gradient_accumulation_steps"] * plano["max_steps"] == preset["iters"]
    assert plano["learning_rate"] == 1.0e-4 and plano["weight_decay"] == 0
    assert plano["lr_scheduler_type"] == "constant" and plano["warmup_steps"] == 0
    assert plano["mask_prompt"] and not plano["enable_thinking"] and plano["seed"] == 42
    smoke = SFT["mapear"](preset, "smoke", checkpointing=True)
    assert smoke["max_steps"] == 2 and smoke["gradient_checkpointing"]


def test_chaves_apenas_nos_blocos_de_texto_kv_opcionais_quando_realmente_compartilhado():
    keys = ["self_attn.q_proj", "self_attn.v_proj"]

    def bloco(shared):
        return SimpleNamespace(
            self_attn=SimpleNamespace(is_kv_shared_layer=shared),
            named_modules=lambda: [(k, object()) for k in (keys[:1] if shared else keys)],
        )

    modelo = SimpleNamespace(
        model=SimpleNamespace(layers=[bloco(False), bloco(True)]),
        vision_tower=SimpleNamespace(layers=[bloco(False)]),
    )
    alvos = SFT["alvos_textuais"](modelo, keys, ["self_attn.v_proj"])
    assert alvos == [
        "model.layers.0.self_attn.q_proj",
        "model.layers.0.self_attn.v_proj",
        "model.layers.1.self_attn.q_proj",
    ]
    modelo.model.layers[1].self_attn.is_kv_shared_layer = False
    with pytest.raises(ValueError, match="obrigatória"):
        SFT["alvos_textuais"](modelo, keys, ["self_attn.v_proj"])


class Tokenizer:
    def __init__(self, prefixo="prompt", completo="prompt{}"):
        self.prefixo, self.completo = prefixo, completo

    def apply_chat_template(self, mensagens, *, tokenize, add_generation_prompt, enable_thinking):
        assert not tokenize and not enable_thinking
        assert len(mensagens) == (2 if add_generation_prompt else 3)
        return self.prefixo if add_generation_prompt else self.completo

    def encode(self, texto, *, add_special_tokens):
        assert not add_special_tokens
        return [ord(c) for c in texto]


ROW = {"messages": [{"role": role, "content": "x"} for role in ("system", "user", "assistant")]}


def test_rotulos_somente_na_resposta_e_falhas_contadas_no_split():
    t, info = SFT["inspecionar"](Tokenizer(), [ROW], 8)
    assert t[0]["labels"] == [-100] * 6 + [ord("{"), ord("}")]
    assert info == {
        "exemplos": 1,
        "prefixos_divergentes": 0,
        "truncamentos": 0,
        "sem_resposta": 0,
        "max_tokens": 8,
    }
    _, falhas = SFT["inspecionar"](Tokenizer(prefixo="outro"), [ROW, ROW], 6)
    assert falhas["prefixos_divergentes"] == falhas["truncamentos"] == 2


def test_prefixo_textual_nao_implica_prefixo_de_ids():
    class Merge(Tokenizer):
        def encode(self, texto, **kwargs):
            return [1, 2, 3] if texto == "prompt" else [1, 2, 4, 5]

    _, r = SFT["inspecionar"](Merge(), [ROW], 100)
    assert r["prefixos_divergentes"] == 1


def test_treino_percorre_microbatches_completos_atraves_das_epocas():
    ordem = list(SFT["ordem_de_treino"](7, 16, 42))
    assert ordem == list(SFT["ordem_de_treino"](7, 16, 42))
    assert len(ordem) == 16
    assert set(ordem[:7]) == set(ordem[7:14]) == set(range(7))
