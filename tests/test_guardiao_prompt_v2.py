import hashlib

import pytest

from soc_triage import prompts as prompts_v1
from soc_triage.guardiao import prompt_v2
from soc_triage.guardiao.prompt_v2 import (
    SYSTEM_PROMPT_V2,
    VERSAO_PROMPT,
    build_chat_record_v2,
    mensagem_do_usuario,
)
from soc_triage.guardiao.recorte import TOKENS_GEMMA4
from soc_triage.guardiao.relato import RelatoV2

# SHA-256 do prompt de sistema do contrato v1 em 29/11/2026. O v2 não pode mudar o v1.
SHA_DO_PROMPT_V1 = "999a849a3e9d47bc1aa9088b7606c2511a1f11df32291a9eb254539976712bc2"


def test_versoes_separadas():
    assert VERSAO_PROMPT == "prompt-v2.0"
    assert prompts_v1.PROMPT_VERSION == "v1"
    assert hashlib.sha256(prompts_v1.SYSTEM_PROMPT.encode()).hexdigest() == SHA_DO_PROMPT_V1
    assert SYSTEM_PROMPT_V2 != prompts_v1.SYSTEM_PROMPT


def test_prompt_lista_as_chaves_do_relato_na_ordem_do_schema():
    posicoes = [SYSTEM_PROMPT_V2.index(f"- {campo}") for campo in RelatoV2.model_fields]
    assert posicoes == sorted(posicoes)


@pytest.mark.parametrize(
    "termo",
    ["fato", "ausencia", "inferencia", "veredito", "c1", "e1", "CWE-000", "até 3 frases", "audit"],
)
def test_prompt_descreve_as_regras_do_portao(termo):
    assert termo in SYSTEM_PROMPT_V2


def test_prompt_nao_tem_token_reservado_do_gemma():
    assert not any(token in SYSTEM_PROMPT_V2 for token in TOKENS_GEMMA4)


def test_mensagem_do_usuario_traz_peso_e_recorte(recorte_v2):
    mensagem = mensagem_do_usuario(recorte_v2, 0.25)
    primeira, resto = mensagem.split("\n", 1)
    assert primeira == "Peso de custo: 0.25"
    assert resto == recorte_v2.texto_v2()
    assert "<|tool_call>" not in mensagem


@pytest.mark.parametrize(("peso", "texto"), [(0, "0"), (1, "1"), (0.5, "0.5"), (0.75, "0.75")])
def test_formata_o_peso_de_custo(peso, texto):
    assert prompt_v2.formatar_peso_de_custo(peso) == texto


@pytest.mark.parametrize("peso", [-0.25, 1.25, True])
def test_rejeita_peso_fora_do_intervalo(recorte_v2, peso):
    with pytest.raises(ValueError):
        mensagem_do_usuario(recorte_v2, peso)


def test_registro_de_chat_para_inferencia_e_treino(recorte_v2):
    alvo = '{"log_source": "linux_auth"}'
    prompt = [
        {"role": "system", "content": SYSTEM_PROMPT_V2},
        {"role": "user", "content": mensagem_do_usuario(recorte_v2, 1.0)},
    ]
    assert build_chat_record_v2(recorte_v2, 1.0) == {"messages": prompt}
    assert build_chat_record_v2(recorte_v2, 1.0, alvo) == {
        "messages": prompt + [{"role": "assistant", "content": alvo}]
    }
