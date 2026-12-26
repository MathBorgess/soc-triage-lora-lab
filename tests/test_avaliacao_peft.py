import json
import runpy
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from soc_triage.evaluation import meets_targets, score_response, summarize

AVALIAR = runpy.run_path(str(Path(__file__).parents[1] / "colab/sft/avaliacao.py"))["avaliar"]
SAIDA = json.dumps(
    {
        "log_source": "linux_auth",
        "normalized_event": {"iocs": ["203.0.113.1"]},
        "triage": {"verdict": "benign", "severity": "info", "rationale": "Rotina."},
    }
)


class Entrada(dict):
    def to(self, dispositivo):
        assert dispositivo.type == "cpu"
        return self


class Tokenizer:
    pad_token_id = 0

    def apply_chat_template(self, mensagens, **opcoes):
        assert [m["role"] for m in mensagens] == ["system", "user"]
        assert opcoes == {
            "tokenize": True,
            "add_generation_prompt": True,
            "enable_thinking": False,
            "return_dict": False,
            "truncation": False,
        }
        return [2, 3] if "curto" in mensagens[1]["content"] else [2, 4, 5]

    def pad(self, entradas, **opcoes):
        assert opcoes == {
            "padding": True,
            "padding_side": "left",
            "return_attention_mask": True,
            "return_tensors": "pt",
        }
        ids = entradas["input_ids"]
        largura = max(map(len, ids))
        input_ids = np.array([[0] * (largura - len(s)) + s for s in ids])
        return Entrada(input_ids=input_ids, attention_mask=(input_ids != 0).astype(int))

    def decode(self, tokens, **opcoes):
        assert opcoes == {"skip_special_tokens": False, "clean_up_tokenization_spaces": False}
        return "".join({7: SAIDA, 8: "", 11: "<|think|>"}[t] for t in tokens)


class Modelo:
    generation_config = SimpleNamespace(eos_token_id=[1, 106, 50])

    def __init__(self):
        self.em_avaliacao = False

    def eval(self):
        self.em_avaliacao = True

    def get_input_embeddings(self):
        return SimpleNamespace(weight=SimpleNamespace(device=SimpleNamespace(type="cpu")))

    def generate(self, input_ids, attention_mask, streamer, **opcoes):
        assert self.em_avaliacao
        assert opcoes == {
            "do_sample": False,
            "num_beams": 1,
            "max_new_tokens": 512,
            "eos_token_id": [1, 106, 50],
            "pad_token_id": 0,
            "use_cache": True,
            "return_dict_in_generate": False,
        }
        assert input_ids.tolist() == [[0, 2, 3], [2, 4, 5], [2, 4, 5]]
        assert attention_mask.tolist() == [[0, 1, 1], [1, 1, 1], [1, 1, 1]]
        # A terceira sequência esgota a janela. A primeira e a segunda param em EOS
        # diferentes; os zeros após a parada são padding e o token especial 11 é texto.
        respostas = np.array(
            [
                [7, 106] + [0] * 510,
                [11, 7, 8, 50] + [0] * 508,
                [8] * 512,
            ]
        )
        streamer.put(input_ids)
        for passo in respostas.T:
            streamer.put(passo)
        streamer.end()
        return np.concatenate([input_ids, respostas], axis=1)


def registro(texto):
    return {
        "messages": [
            {"role": "system", "content": "Triagem em JSON."},
            {"role": "user", "content": texto},
            {"role": "assistant", "content": SAIDA},
        ]
    }


def test_avaliacao_preserva_formato_e_separa_o_alvo(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(inference_mode=nullcontext))
    rows = [registro("curto 203.0.113.1"), registro("longo"), registro("longo 2"), {}]
    relatorio = AVALIAR(Modelo(), Tokenizer(), rows, tmp_path, limit=3, batch_size=3)
    linhas = [json.loads(s) for s in (tmp_path / "predicoes-valid.jsonl").read_text().splitlines()]
    assert [
        (l["index"], l["prompt_tokens"], l["generation_tokens"], l["finish_reason"]) for l in linhas
    ] == [(0, 2, 2, "stop"), (1, 3, 4, "stop"), (2, 3, 512, "length")]
    assert [l["response"] for l in linhas] == [SAIDA, "<|think|>" + SAIDA, ""]
    assert [l["valid"] for l in linhas] == [True, False, False]
    for i, l in enumerate(linhas):
        assert l["split"] == "valid"
        assert l["generation_tps"] > 0
        esperado = score_response(l["response"], rows[i]["messages"][1]["content"])
        assert {k: l[k] for k in esperado} == esperado
    assert relatorio == json.loads((tmp_path / "metricas.json").read_text())
    resumo = summarize(linhas)
    assert relatorio["valid"] == {
        **resumo,
        "targets": meets_targets(resumo),
        "mean_generation_tps": sum(l["generation_tps"] for l in linhas) / len(linhas),
    }
    assert relatorio["resources"]["limit"] == 3
    assert relatorio["resources"]["peak_memory_gb"] == 0
    with pytest.raises(FileExistsError):
        AVALIAR(Modelo(), Tokenizer(), rows, tmp_path, limit=3, batch_size=3)


def test_oom_diminui_o_lote_sem_repetir_predicoes(tmp_path, monkeypatch):
    class FaltaMemoria(RuntimeError):
        pass

    torch = SimpleNamespace(
        inference_mode=nullcontext,
        OutOfMemoryError=FaltaMemoria,
        cuda=SimpleNamespace(
            reset_peak_memory_stats=lambda dispositivo: None,
            empty_cache=lambda: None,
            max_memory_allocated=lambda dispositivo: 1000,
        ),
    )
    monkeypatch.setitem(sys.modules, "torch", torch)
    chamadas = []
    avaliar = AVALIAR.__globals__

    def simular(model, tokenizer, lote, dispositivo, eos):
        chamadas.append([linha["messages"][1]["content"] for linha in lote])
        if len(lote) >= 3 or (len(lote) == 2 and chamadas[-1][0] == "c2"):
            raise FaltaMemoria("simulação")
        relogio = SimpleNamespace(passos=[0, 1], tokens_por_segundo=lambda n: 1)
        return [1] * len(lote), [[7, 106]] * len(lote), relogio

    monkeypatch.setitem(avaliar, "gerar_lote", simular)
    modelo = Modelo()
    modelo.get_input_embeddings = lambda: SimpleNamespace(
        weight=SimpleNamespace(device=SimpleNamespace(type="cuda"))
    )
    AVALIAR(modelo, Tokenizer(), [registro(f"c{i}") for i in range(5)], tmp_path, batch_size=4)
    assert chamadas == [
        ["c0", "c1", "c2", "c3"],
        ["c0", "c1"],
        ["c2", "c3"],
        ["c2"],
        ["c3"],
        ["c4"],
    ]
    rs = [json.loads(s) for s in (tmp_path / "predicoes-valid.jsonl").read_text().splitlines()]
    assert [r["index"] for r in rs] == [0, 1, 2, 3, 4]


def test_recuperacao_confere_primeiro_lote_e_mantem_fronteiras_ate_176(tmp_path, monkeypatch):
    modelo = Modelo()
    tok = Tokenizer()
    monkeypatch.setitem(
        sys.modules,
        "torch",
        SimpleNamespace(inference_mode=nullcontext, OutOfMemoryError=MemoryError),
    )
    lotes = []

    def gerar(model, t, lote, dispositivo, eos):
        ids = [int(l["messages"][1]["content"]) for l in lote]
        lotes.append(ids)
        return (
            [3] * len(ids),
            [[7, 106]] * len(ids),
            SimpleNamespace(passos=[1, 2], tokens_por_segundo=lambda _: 1.0),
        )

    monkeypatch.setitem(AVALIAR.__globals__, "gerar_lote", gerar)
    conferidos = []
    AVALIAR(
        modelo,
        tok,
        [registro(str(i)) for i in range(148, 177)],
        tmp_path,
        inicio_indice=148,
        conferir_primeiro_lote=lambda lote: conferidos.extend(r["index"] for r in lote),
    )
    assert conferidos == list(range(148, 152))
    assert lotes == [list(range(i, min(i + 4, 177))) for i in range(148, 177, 4)]
