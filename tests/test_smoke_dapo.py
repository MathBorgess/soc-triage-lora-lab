"""Contrato do Ambiente e dos tokens que a loss DAPO recebe, sem dados do SOC ou GPU."""

import base64
import hashlib
import importlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "colab/rl"))
ep = importlib.import_module("episodios")
worker = importlib.import_module("00_smoke_dapo")
treino = importlib.import_module("treino_aprovado")


def entrada_aprovada():
    rec, amb = ep.cenario()
    registros = []
    for e in amb.eventos("linux_auth", 600):
        bruto = (e.texto + "\n").encode()
        registros.append(
            {
                "grupo": "grupo-falso",
                "split": "train",
                "fonte": e.fonte,
                "linha": e.linha,
                "modalidade": e.modalidade,
                "instante": e.instante.isoformat(),
                "bruto_b64": base64.b64encode(bruto).decode(),
                "sha256": hashlib.sha256(bruto).hexdigest(),
            }
        )
    return {
        "versao": "episodio-rl-treino-1",
        "id": "ex",
        "grupo": "grupo-falso",
        "split": "train",
        "simulacao": False,
        "recorte": rec.canonico(),
        "hash_recorte": rec.hash(),
        "revisao": {
            "decisao": "aprovar",
            "veredito": "benign",
            "risco_de_falso_positivo": "low",
            "sha256_manifesto": "f" * 64,
        },
        "ancora": {k: registros[-1][k] for k in ("fonte", "linha", "instante")},
        "eventos": registros,
    }


@pytest.mark.parametrize(
    "alteracao",
    [
        "valido",
        "simulacao",
        "split",
        "grupo",
        "hash",
        "bytes",
        "futuro",
        "desempate",
        "risco",
        "carimbo",
    ],
)
def test_pacote_curado_exige_decisao_rastreavel_e_escopo_da_ancora(tmp_path, alteracao):
    d = entrada_aprovada()
    if alteracao == "simulacao":
        d["simulacao"] = True
    if alteracao == "split":
        d["split"] = "valid"
    if alteracao == "grupo":
        d["eventos"][0]["grupo"] = "vizinho"
    if alteracao == "hash":
        d["hash_recorte"] = "c" * 64
    if alteracao == "bytes":
        d["eventos"][0]["bruto_b64"] = "Y29ycm9tcGlkbw=="
    if alteracao == "futuro":
        d["eventos"][0]["instante"] = "2026-01-10T08:03:05+00:00"
    if alteracao == "desempate":
        d["eventos"].append({**d["eventos"][-1], "linha": 50})
    if alteracao == "risco":
        d["revisao"]["risco_de_falso_positivo"] = None
    if alteracao == "carimbo":
        d["eventos"][0]["instante"] = "2026-01-10T07:59:00+00:00"
    arquivo = tmp_path / "treino-aprovado.jsonl"
    arquivo.write_text(json.dumps(d) + "\n")
    if alteracao != "valido":
        with pytest.raises(ValueError):
            treino.carregar(arquivo)
        return
    [(rec, amb, referencia)], digest = treino.carregar(arquivo)
    assert digest == hashlib.sha256(arquivo.read_bytes()).hexdigest()
    assert rec.hash() == d["hash_recorte"] and referencia == "benign"
    assert len(amb.eventos("linux_auth", 600)) == 2


class TokenizadorTeste:
    eos_token_id = 1

    @staticmethod
    def convert_tokens_to_ids(texto):
        return {"<|tool_response>": 50, "<turn|>": 10}[texto]

    @staticmethod
    def decode(ids, **kwargs):
        return ep.relato_fixture() if list(ids) == [3] else "{}"


def grupo_de_fixture(monkeypatch, tmp_path, trainer=None):
    monkeypatch.setattr(ep, "ids_respostas", lambda tokenizer, respostas, catalogo: [6, 7])
    rec, amb = ep.cenario()
    grupos = []

    def parsear(t, ids, **kwargs):
        return {"tool_calls": [{"function": ep.CONSULTA}]}

    tabela = {"grupo": (rec, amb, "benign", 0.5, rec.hash(), [2])}
    fn = worker.rodar_grupo(tabela, tmp_path / "episodios.jsonl", parsear, grupos)

    def turnos(entradas, images, campos, n):
        return (
            [[5, 50] if len(e) == 1 else [3 if i % 2 else 4, 10] for i, e in enumerate(entradas)],
            None,
            None,
        )

    if trainer is None:
        trainer = SimpleNamespace(
            processing_class=TokenizadorTeste(), generation_config=SimpleNamespace(max_new_tokens=8)
        )
    monkeypatch.setattr(trainer, "_generate_single_turn", turnos, raising=False)
    return fn, grupos, trainer


def test_chamadas_ferramenta_excluidas_dos_ids_pontuados_e_da_loss(monkeypatch, tmp_path):
    fn, grupos, trainer = grupo_de_fixture(monkeypatch, tmp_path)
    resultado = fn(["grupo"] * 8, trainer)
    assert resultado["env_mask"] == [[1, 1, 0, 0, 1, 1]] * 8
    assert grupos[0]["chamadas_espontaneas"] == 8 and grupos[0]["portoes_aprovados"] == 4
    assert grupos[0]["tokens_gerados"] == 32 and grupos[0]["tokens_externos_mascarados"] == 16
    assert min(resultado["pontos_guardiao"]) == -1 and max(resultado["pontos_guardiao"]) > 0.5
    assert len((tmp_path / "episodios.jsonl").read_text().splitlines()) == 8


def test_setima_chamada_e_resposta_externa_grande_encerram_sem_relato(monkeypatch):
    rec, amb = ep.cenario()
    token = TokenizadorTeste()
    calls = [{"function": ep.CONSULTA}]
    parsear = lambda *a, **k: {"tool_calls": calls}
    monkeypatch.setattr(ep, "ids_respostas", lambda t, rs, catalogo: [7])
    e = ep.Episodio([2], ep.ferramentas.declaracoes((rec.modalidade,)))
    for _ in range(7):
        e.turno([5, 50], token, amb, parsear, 768)
    assert len(e.respostas) == 6 and e.fim == "consulta_invalida_ou_limite"
    e = ep.Episodio([2], ep.ferramentas.declaracoes((rec.modalidade,)))
    e.turno([5, 50], token, amb, parsear, 3)
    assert e.fim == "sem_espaco_para_resposta_e_relato"
    assert ep.pontuar(rec, 0.25, [e])[0].recompensa == -1


@pytest.mark.parametrize("gerador", ["controlado", "transformers"])
def test_trl_dapo_cpu_reduz_mascara_real_em_uma_atualizacao(monkeypatch, tmp_path, gerador):
    """Compara trajetórias controladas e geração HF num Trainer, com loss e backward reais."""
    pytest.importorskip("trl")
    import torch
    from datasets import Dataset
    from tokenizers import Tokenizer, models
    from transformers import GPT2Config, GPT2LMHeadModel, PreTrainedTokenizerFast
    from trl import GRPOConfig, GRPOTrainer

    torch.manual_seed(42)
    voc = {f"t{i}": i for i in range(51)}
    for i, valor in [
        (0, "<pad>"),
        (1, "<eos>"),
        (3, ep.relato_fixture()),
        (4, "{}"),
        (10, "<turn|>"),
        (50, "<|tool_response>"),
    ]:
        del voc[f"t{i}"]
        voc[valor] = i
    tk = PreTrainedTokenizerFast(
        tokenizer_object=Tokenizer(models.WordLevel(voc, unk_token="t2")),
        pad_token="<pad>",
        eos_token="<eos>",
    )
    model = GPT2LMHeadModel(
        GPT2Config(
            vocab_size=51,
            n_layer=1,
            n_head=1,
            n_embd=8,
            n_positions=16,
            bos_token_id=2,
            eos_token_id=[1, 10, 50],
            pad_token_id=0,
        )
    )
    fn, grupos, controle = grupo_de_fixture(monkeypatch, tmp_path)
    args = GRPOConfig(
        output_dir=str(tmp_path),
        max_steps=1,
        per_device_train_batch_size=1,
        gradient_accumulation_steps=8,
        steps_per_generation=8,
        num_generations=8,
        use_cpu=True,
        bf16=False,
        fp16=False,
        gradient_checkpointing=False,
        max_completion_length=8,
        loss_type="dapo",
        epsilon_high=0.28,
        mask_truncated_completions=True,
        beta=0,
        logging_steps=1,
        report_to="none",
        save_strategy="no",
        disable_tqdm=True,
    )
    trainer = GRPOTrainer(
        model=model,
        args=args,
        train_dataset=Dataset.from_list([{"prompt": "grupo"}]),
        processing_class=tk,
        reward_funcs=worker.recompensa_oficial,
        rollout_func=fn,
    )
    if gerador == "controlado":
        monkeypatch.setattr(trainer, "_generate_single_turn", controle._generate_single_turn)
    else:
        # Exercita transformers.generate com logits reais, inclusive o caminho de grupo sem variância.
        monkeypatch.setattr(ep, "TETO_GERADOS", 4)
        trainer.generation_config.suppress_tokens = [3, 50]
    pesar = trainer._compute_loss
    mascaras = []

    def medir_perda(model, inputs, *args, **kwargs):
        mascaras.extend((inputs["completion_mask"] * inputs["tool_mask"]).tolist())
        return pesar(model, inputs, *args, **kwargs)

    monkeypatch.setattr(trainer, "_compute_loss", medir_perda)
    trainer.train()
    assert trainer.state.global_step == 1
    normas = [x["grad_norm"] for x in trainer.state.log_history if "grad_norm" in x]
    if gerador == "controlado":
        assert grupos[0]["portoes_aprovados"] == 4
        assert mascaras == [[1, 1, 0, 0, 1, 1]] * 8
        assert any(n > 0 for n in normas)
    else:
        assert grupos[0]["chamadas_espontaneas"] == 0
        assert grupos[0]["recompensas"] == [-1] * 8
        assert grupos[0]["sem_variancia"] and normas == [0]


def test_janela_limita_orcamentos_e_catalogo_do_recorte(monkeypatch):
    assert worker.teto_episodio(1958, 1536) == 1536
    assert worker.teto_episodio(3000, 1536) == 1096
    with pytest.raises(ValueError, match="768"):
        worker.teto_episodio(3330, 1536)

    rec, amb = ep.cenario()
    t = TokenizadorTeste()
    catalogo = ep.ferramentas.declaracoes((rec.modalidade,))
    e = ep.Episodio([2], catalogo)
    funcao = {"name": "requisicoes_do_cliente", "arguments": {}}

    def parsear(*args, tools, **kwargs):
        assert tools == catalogo
        return {"tool_calls": [{"function": funcao}]}

    e.turno([5, 50], t, amb, parsear, 1536)
    assert e.fim == "ferramenta_fora_da_modalidade" and not e.respostas

    e = ep.Episodio([2], catalogo)
    e.acrescentar([6] * 600, False)
    e.acrescentar([7] * 700, True)
    assert e.saldo_modelo(1536) == 68
    assert e.saldo_modelo(1310) == 10
    with pytest.raises(ValueError, match="teto"):
        e.turno([3] * 69, t, amb, parsear, 1536)


def test_importador_preserva_cr_usado_no_hash_da_observacao(tmp_path):
    d = entrada_aprovada()
    e = d["eventos"][0]
    bruto = base64.b64decode(e["bruto_b64"]).removesuffix(b"\n") + b"\r\n"
    e.update(bruto_b64=base64.b64encode(bruto).decode(), sha256=hashlib.sha256(bruto).hexdigest())
    _, ambiente, _ = treino.ler_caso(d)
    assert ambiente.eventos("linux_auth", 600)[0].texto.endswith("\r")
