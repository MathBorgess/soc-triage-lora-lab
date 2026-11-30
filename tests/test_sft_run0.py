"""Contrato do Run 0 pelo mesmo comando da L4, usando módulos de GPU simulados."""

import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

RAIZ = Path(__file__).resolve().parents[1]
SCRIPT = RAIZ / "colab/sft/00_sft_peft.py"
PRESET = RAIZ / "configs/mlx/run2_qlora_all_linear.yaml"
ORIGEM = "google/gemma-4-E4B-it"
REVISAO = "4ecc2ba63bcac23ba4a767fc87025b1450f84c9c"


@pytest.fixture
def run0(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("sft_run0", SCRIPT)
    sft = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sft)
    linha = {"messages": [{"role": r, "content": "x"} for r in ("system", "user", "assistant")]}
    dados = tmp_path / "dados"
    dados.mkdir()
    valid = dados / "valid.jsonl"
    valid.write_text((json.dumps(linha) + "\n") * 177)
    digest = hashlib.sha256(valid.read_bytes()).hexdigest()
    monkeypatch.setattr(sft, "VALID_V12_SHA256", digest)
    saida = tmp_path / "saida"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(SCRIPT),
            "--modo",
            "run0",
            "--preset",
            str(PRESET),
            "--dados",
            str(dados),
            "--saida",
            str(saida),
        ],
    )
    monkeypatch.setattr(sft.metadata, "version", lambda nome: "teste")

    eventos = []
    cuda = SimpleNamespace(
        is_available=lambda: True,
        is_bf16_supported=lambda **kwargs: True,
        get_device_name=lambda _: "NVIDIA L4",
        reset_peak_memory_stats=lambda: None,
        synchronize=lambda: None,
        max_memory_allocated=lambda: 15000,
    )
    monkeypatch.setitem(
        sys.modules,
        "torch",
        SimpleNamespace(cuda=cuda, bfloat16="bfloat16", version=SimpleNamespace(cuda="13.0")),
    )

    class Tokenizer:
        pad_token_id = 0

        def apply_chat_template(
            self, mensagens, *, tokenize, add_generation_prompt, enable_thinking
        ):
            assert not tokenize and not enable_thinking
            return "pergunta" if add_generation_prompt else "pergunta+alvo"

        def encode(self, texto, *, add_special_tokens):
            assert not add_special_tokens
            return list(texto.encode())

    tokenizer = Tokenizer()

    def carregar_tokenizer(origem, *, revision):
        assert (origem, revision) == (ORIGEM, REVISAO)
        eventos.append("tokenizer")
        return tokenizer

    eos = [1, 106, 50]

    def geracao(origem, *, revision):
        assert (origem, revision) == (ORIGEM, REVISAO)
        return SimpleNamespace(eos_token_id=eos)

    monkeypatch.setitem(
        sys.modules,
        "transformers",
        SimpleNamespace(
            AutoTokenizer=SimpleNamespace(from_pretrained=carregar_tokenizer),
            GenerationConfig=SimpleNamespace(from_pretrained=geracao),
            set_seed=lambda seed: eventos.append(seed),
        ),
    )

    class Gemma4ForCausalLM:
        dtype = "bfloat16"
        config = SimpleNamespace(use_cache=False)

        def requires_grad_(self, habilitado):
            assert not habilitado
            eventos.append("congelado")

    modelo = Gemma4ForCausalLM()

    def carregar_original(origem, revisao, device):
        assert (origem, revisao, device) == (ORIGEM, REVISAO, 0)
        eventos.append("original")
        return modelo, {"missing_keys": [], "mismatched_keys": []}

    monkeypatch.setattr(sft, "carregar_texto_original", carregar_original)
    for nome in ("treinar", "preparar_base", "carregar_residuo"):
        monkeypatch.setattr(
            sft, nome, lambda *a, **kw: pytest.fail("acessou caminho de treino no Run 0")
        )

    def arquivo_cache(origem, nome, *, revision, local_files_only):
        assert (origem, revision, local_files_only) == (ORIGEM, REVISAO, True)
        path = tmp_path / nome
        path.write_text(nome)
        return str(path)

    monkeypatch.setitem(
        sys.modules, "huggingface_hub", SimpleNamespace(hf_hub_download=arquivo_cache)
    )

    def avaliar(base, tok, rows, output, *, batch_size):
        assert base is modelo and tok is tokenizer and base.config.use_cache
        assert base.generation_config.eos_token_id == eos and batch_size == 4
        assert len(rows) == 177 and all(row == linha for row in rows)
        assert not (output / "adaptadores").exists()
        eventos.append("avaliacao")
        return {"resources": {"wall_seconds": 35.0}}

    monkeypatch.setitem(
        sys.modules, "avaliacao", SimpleNamespace(MAX_NOVOS_TOKENS=512, avaliar=avaliar)
    )
    return sft, valid, saida, digest, eventos


def test_avalia_original_com_os_mesmos_parametros_e_referencias(run0):
    sft, valid, saida, digest, eventos = run0
    sft.main()
    registro = json.loads((saida / "config-efetiva.json").read_text())
    assert eventos == [42, "tokenizer", "original", "congelado", "avaliacao"]
    assert (
        set(registro["inspecao"]) == {"valid"} and registro["inspecao"]["valid"]["exemplos"] == 177
    )
    assert registro["data"]["valid"] == {"path": str(valid), "sha256": digest}
    assert registro["model"] == ORIGEM and registro["source_revision"] == REVISAO
    assert registro["model_config_sha256"] == hashlib.sha256(b"config.json").hexdigest()
    assert registro["mapeamento"]["quantizacao"] == "bf16" and registro["adapter_path"] is None
    assert registro["generation"]["max_tokens"] == 512 and registro["generation_eos"] == [
        1,
        106,
        50,
    ]
    assert registro["disable_thinking"] and registro["etapa"] == "concluido"
    assert registro["pico_cuda_bytes"] == 15000 and registro["segundos_avaliacao"] == 35.0
    assert "treino" not in registro and not (saida / "adaptadores").exists()


@pytest.mark.parametrize("alteracao", ["contagem", "hash"])
def test_recusa_validacao_diferente_antes_de_carregar_pesos(run0, alteracao):
    sft, valid, saida, _, eventos = run0
    bruto = valid.read_text()
    valid.write_text(
        bruto + bruto.splitlines(keepends=True)[0]
        if alteracao == "contagem"
        else bruto.replace("x", "y")
    )
    with pytest.raises(ValueError, match="177 exemplos"):
        sft.main()
    assert "original" not in eventos
    assert "erro" in json.loads((saida / "config-efetiva.json").read_text())


def test_recusa_checkpointing_no_run0(run0):
    sft, _, _, _, _ = run0
    with pytest.raises(ValueError, match="Checkpointing"):
        sft.mapear({}, "run0", checkpointing=True)


@pytest.mark.parametrize("falha", ["missing_keys", "mismatched_keys", "dtype", "quantizado"])
def test_recusa_pesos_ausentes_incompativeis_ou_quantizados(run0, monkeypatch, falha):
    sft, _, _, _, eventos = run0
    original = sft.carregar_texto_original

    def carregar_com_erro(*args):
        modelo, carga = original(*args)
        if falha == "dtype":
            modelo.dtype = "float16"
        elif falha == "quantizado":
            modelo.is_quantized = True
        else:
            carga[falha] = ["model.norm.weight"]
        return modelo, carga

    monkeypatch.setattr(sft, "carregar_texto_original", carregar_com_erro)
    with pytest.raises(ValueError, match="incompatíveis|original em BF16"):
        sft.main()
    assert "avaliacao" not in eventos
