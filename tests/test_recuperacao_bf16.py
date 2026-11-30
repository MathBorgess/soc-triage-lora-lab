import hashlib
import importlib
import json
import sys
from pathlib import Path

import pytest

from soc_triage.evaluation import score_response

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "colab/sft"))
rec = importlib.import_module("recuperacao")


def salvar(p, d):
    p.write_text(json.dumps(d, ensure_ascii=False))


def jsonl(linhas):
    return b"".join((json.dumps(d, ensure_ascii=False) + "\n").encode() for d in linhas)


@pytest.fixture
def caso(tmp_path, monkeypatch):
    rows = []
    pred = []
    for i in range(177):
        log = f"Exemplo sintético {i}"
        alvo = {
            "log_source": "apache",
            "normalized_event": {"iocs": []},
            "triage": {"verdict": "benign", "severity": "info", "rationale": log},
        }
        texto = json.dumps(alvo, ensure_ascii=False)
        rows.append(
            {
                "messages": [
                    {"role": "system", "content": "v1"},
                    {"role": "user", "content": log},
                    {"role": "assistant", "content": texto},
                ]
            }
        )
        pred.append(
            dict(
                index=i,
                split="valid",
                true_log_source="apache",
                true_verdict="benign",
                response=texto,
                prompt_tokens=9,
                generation_tokens=32,
                generation_tps=12.5,
                finish_reason="stop",
                **score_response(texto, log),
            )
        )
    valid = tmp_path / "valid.jsonl"
    valid.write_bytes(jsonl(rows))
    preset = tmp_path / "run2.yaml"
    preset.write_text("fixture")
    monkeypatch.setattr(rec, "SHA_VALID", rec.sha(valid))
    origem = tmp_path / "anterior/recuperado"
    origem.mkdir(parents=True)
    saida = tmp_path / "nova"
    saida.mkdir()
    salvar(origem.parent / "controle.json", {"modo": "run2-bf16", "retorno": 0})
    geracao = {
        "temperature": 0.0,
        "max_tokens": 512,
        "seed": 42,
        "do_sample": False,
        "num_beams": 1,
        "batch_size_inicial": 4,
    }
    cfg = {
        "modo": "run2-bf16",
        "etapa": "geracao_gulosa_validacao",
        "origem_adaptador": {"sha256_arquivos": rec.HASHES},
        "sha256": {"valid.jsonl": rec.sha(valid), preset.name: rec.sha(preset)},
        "generation": geracao,
        "gpu": "NVIDIA L4",
        "dtype": "torch.bfloat16",
        "model": "fixture",
        "source_revision": "rev",
        "generation_eos": [1, 106, 50],
        "disable_thinking": True,
        "prompt_version": "v1",
        "cuda_torch": "cuda",
        "versoes": {k: "pin" for k in ("torch", "peft", "transformers", "accelerate")},
    }
    salvar(origem / "config-efetiva.json", cfg)
    (origem / "predicoes-valid.jsonl").write_bytes(jsonl(pred[:152]))
    salvar(
        origem / "proveniencia.json",
        {
            "indices": [0, 151],
            "retorno_vm": 0,
            "resultado_completo_remoto_recuperado": False,
            "sha256": {
                n: rec.sha(origem / n) for n in ("config-efetiva.json", "predicoes-valid.jsonl")
            },
        },
    )
    return valid, preset, origem, saida, cfg, pred


def segmento_falso(caso):
    valid, preset, origem, saida, cfg, pred = caso
    rec.preparar(origem, valid, preset, saida)
    segmento = saida / "segmento"
    segmento.mkdir()
    cfg = {**cfg, "etapa": "concluido", "origem_adaptador": {"revisao_publica": rec.REVISAO}}
    salvar(segmento / "config-efetiva.json", cfg)
    salvar(
        segmento / "metricas.json",
        {"resources": {"wall_seconds": 12.0, "peak_memory_gb": 13.0, "limit": None}},
    )
    (segmento / "predicoes-valid.jsonl").write_bytes(jsonl(pred[148:]))
    hashes_segmento(segmento)
    return segmento


def hashes_segmento(seg):
    (seg / "resultados.sha256").write_text(
        "".join(
            f"{rec.sha(seg / n)}  {n}\n"
            for n in ("metricas.json", "config-efetiva.json", "predicoes-valid.jsonl")
        )
    )


def test_recuperacao_confere_replay_e_preserva_bytes_de_152(caso):
    valid, _, origem, saida, _, pred = caso
    segmento = segmento_falso(caso)
    rec.compor(saida, segmento, valid)
    final = saida / "composicao"
    assert (
        (final / "predicoes-valid.jsonl")
        .read_bytes()
        .startswith((origem / "predicoes-valid.jsonl").read_bytes())
    )
    assert rec.carregar_linhas((final / "predicoes-valid.jsonl").read_bytes()) == pred
    m = rec.carregar_json(final / "metricas.json")
    assert m["valid"]["examples"] == 177 and m["valid"]["valid_responses"] == 177
    assert m["resources"]["wall_seconds"] is None and m["resources"]["peak_memory_gb"] is None
    assert m["resources"]["segunda_vm_inclui_replay_de_quatro"]["wall_seconds"] == 12
    assert m["composicao"]["indices_segunda_vm"] == [152, 176]


@pytest.mark.parametrize(
    "problema", ["texto_replay", "ordem", "fim", "peso", "escore", "sha", "prefixo"]
)
def test_recuperacao_recusa_material_ou_config_inconsistente(caso, problema):
    valid, _, _, saida, _, _ = caso
    seg = segmento_falso(caso)
    arq = seg / "predicoes-valid.jsonl"
    registros = rec.carregar_linhas(arq.read_bytes())
    if problema == "texto_replay":
        registros[2]["response"] += " "
    if problema == "ordem":
        registros[-1]["index"] = 175
    if problema == "fim":
        registros.pop()
    if problema == "escore":
        registros[-1]["valid"] = False
    if problema == "peso":
        cfg = rec.carregar_json(seg / "config-efetiva.json")
        cfg["source_revision"] = "outra"
        salvar(seg / "config-efetiva.json", cfg)
    arq.write_bytes(jsonl(registros))
    hashes_segmento(seg)
    if problema == "sha":
        arq.write_bytes(arq.read_bytes() + b"{}\n")
    if problema == "prefixo":
        (saida / "prefixo-local.jsonl").write_bytes(b"{}\n")
    with pytest.raises(ValueError):
        rec.compor(saida, seg, valid)
    assert not (saida / "composicao").exists()


def test_download_publico_fixa_revisao_hash_e_token_false(tmp_path, monkeypatch):
    import huggingface_hub

    dados = {"adapter_config.json": b"{}", "adapter_model.safetensors": b"fake"}
    monkeypatch.setattr(rec, "HASHES", {n: hashlib.sha256(v).hexdigest() for n, v in dados.items()})

    def obter(repo, nome, *, revision, token, local_dir):
        assert repo == rec.MODELO and revision == rec.REVISAO and token is False
        p = local_dir / nome
        p.write_bytes(dados[nome])
        return str(p)

    monkeypatch.setattr(huggingface_hub, "hf_hub_download", obter)
    assert rec.baixar_publicado(tmp_path / "ok") == tmp_path / "ok"
    dados["adapter_config.json"] = b"alterado"
    with pytest.raises(ValueError, match="SHA-256"):
        rec.baixar_publicado(tmp_path / "falha")
