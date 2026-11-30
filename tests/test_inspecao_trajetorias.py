import json
import runpy
from pathlib import Path

modulo = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "scripts/16_inspecionar_trajetorias.py")
)
inspecionar = modulo["inspecionar"]


def test_proposta_usa_template_com_ferramentas_e_preserva_holdout(tmp_path):
    class Tokenizer:
        def apply_chat_template(self, mensagens, **opcoes):
            assert opcoes == {
                "tools": [{"type": "function"}],
                "tokenize": True,
                "add_generation_prompt": False,
                "enable_thinking": False,
                "truncation": False,
                "return_dict": False,
            }
            risco = json.loads(mensagens[-1]["content"])["risco_de_falso_positivo"]
            return [1] * (1025 if risco == "high" else 1024)

    registro = {
        "simulacao": True,
        "risco_apenas_para_ensaio": "medium",
        "messages": [
            {"role": "assistant", "tool_calls": [{"type": "function"}]},
            {"role": "tool", "content": "resultado"},
            {"role": "assistant", "content": '{"risco_de_falso_positivo":"medium"}'},
        ],
        "tools": [{"type": "function"}],
    }
    (tmp_path / "train.jsonl").write_text(json.dumps(registro) + "\n")
    (tmp_path / "valid.jsonl").touch()
    (tmp_path / "test.jsonl").write_text("hold-out indisponível")
    resultado = inspecionar(tmp_path, Tokenizer())
    assert resultado["janela_proposta"] == 1280
    treino = resultado["splits"]["train"]
    assert treino["com_chamadas"] == treino["acima_de_1024"] == 1
    assert treino["histograma"] == {"1025-1280": 1}
    assert resultado["splits"]["valid"]["maximo"] == 0


def test_alvo_oficial_mede_o_texto_curado_sem_reescrever():
    texto = '{"risco_de_falso_positivo": "low"}'
    assert modulo["alvos_para_medicao"]({"simulacao": False}, texto) == [texto]
