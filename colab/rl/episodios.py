"""Smoke de infraestrutura com um Recorte artificial e consultas ao Ambiente do Guardião."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime

from soc_triage.guardiao import ferramentas
from soc_triage.guardiao.ambiente import AmbienteDeTreino
from soc_triage.guardiao.eventos import ler
from soc_triage.guardiao.prompt_v2 import build_chat_record_v2
from soc_triage.guardiao.recompensa import Trajetoria, pontuar_grupo
from soc_triage.guardiao.recorte import Recorte, contexto, registro

CONSULTA = {"name": "sessoes", "arguments": {"usuario": "leitor", "janela_s": 600}}
FATO = "Accepted publickey for leitor from 192.0.2.10"
MAX_CHAMADAS = 6
GERACOES = 8
TETO_GERADOS = 768


def cenario():
    textos = [
        f"2026-01-10T08:00:00Z demo sshd[10]: {FATO} port 10001 ssh2",
        "2026-01-10T08:00:02Z demo sshd[10]: pam_unix(sshd:session): session opened for user leitor",
        "2026-01-10T08:00:50Z demo sshd[10]: pam_unix(sshd:session): session closed for user leitor",
    ]
    recorte = Recorte(
        "linux_auth",
        (
            contexto("Exercício sintético. A conta de leitura usa autenticação por chave."),
            contexto("Janela disponível para consulta: 600 segundos. Âncora: abertura da sessão."),
            registro(textos[1]),
        ),
    )
    eventos = [ler("linux_auth", t, "auth-sintetico", n) for n, t in enumerate(textos, 1)]
    ambiente = AmbienteDeTreino(
        "sintetico-smoke", datetime(2026, 1, 10, 8, 0, 2, tzinfo=UTC), eventos
    )
    return recorte, ambiente


def relato_fixture():
    return json.dumps(
        {
            "log_source": "linux_auth",
            "normalized_event": {"user": "leitor", "iocs": []},
            "evidencia": [{"id": "e1", "origem": "c1", "trecho": FATO}],
            "cadeia_de_evidencias": [
                {
                    "tipo": "fato",
                    "afirmacao": "A sessão da conta de leitura usou chave pública.",
                    "ref": "e1",
                    "veredito": "benign",
                }
            ],
            "triage": {
                "verdict": "benign",
                "severity": "info",
                "rationale": "Uso por chave previsto para a conta de leitura.",
            },
            "risco_de_falso_positivo": "low",
            "hipotese_de_vulnerabilidade": None,
            "handoff": {
                "resumo": "A conta de leitura abriu sessão por chave pública.",
                "verificado": [
                    {"chamada": "c1", "achado": "Aceite por chave para a conta de leitura."}
                ],
                "proximas_consultas": [],
                "criterio": None,
                "validacao_em_laboratorio": None,
            },
            "tier_sugerido": 1,
        },
        ensure_ascii=False,
    )


def renderizar(tokenizer, mensagens, gerar, catalogo):
    return tokenizer.apply_chat_template(
        mensagens,
        tools=catalogo,
        tokenize=True,
        add_generation_prompt=gerar,
        enable_thinking=False,
        return_dict=False,
    )


def prompt(tokenizer, recorte, peso):
    return renderizar(
        tokenizer,
        build_chat_record_v2(recorte, peso)["messages"],
        True,
        ferramentas.declaracoes((recorte.modalidade,)),
    )


def turno_consulta(tokenizer, funcao, catalogo):
    """IDs da consulta na gramática Gemma, incluindo o token de pedido de resposta."""
    msg = [{"role": "user", "content": "."}]
    chamada = {
        "role": "assistant",
        "content": "",
        "tool_calls": [{"type": "function", "function": funcao}],
    }
    prefixo = renderizar(tokenizer, msg, True, catalogo)
    completo = renderizar(tokenizer, [*msg, chamada], False, catalogo)
    if completo[: len(prefixo)] != prefixo:
        raise ValueError("A consulta do Gemma não preservou o prefixo do assistente.")
    return completo[len(prefixo) :]


def ids_respostas(tokenizer, respostas, catalogo):
    """Somente a parte que o Ambiente acrescenta após o token <|tool_response> do modelo."""
    msg = [{"role": "user", "content": "."}]
    chamada = {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {"type": "function", "function": {"name": r.nome, "arguments": {}}} for r in respostas
        ],
    }
    prefixo = renderizar(tokenizer, [*msg, chamada], False, catalogo)
    chamada["tool_responses"] = [{"name": r.nome, "response": r.para_template()} for r in respostas]
    completo = renderizar(tokenizer, [*msg, chamada], True, catalogo)
    if completo[: len(prefixo)] != prefixo or len(completo) <= len(prefixo):
        raise ValueError("Resposta de ferramenta fora do template pinado.")
    return completo[len(prefixo) :]


@dataclass
class Episodio:
    prompt_ids: list[int]
    catalogo: list[dict]
    ids: list[int] = field(default_factory=list)
    mascara: list[int] = field(default_factory=list)
    respostas: list = field(default_factory=list)
    texto: str = ""
    fim: str | None = None

    def acrescentar(self, tokens, modelo):
        self.ids.extend(tokens)
        self.mascara.extend([int(modelo)] * len(tokens))

    def saldo_modelo(self, teto):
        return min(teto - len(self.ids), TETO_GERADOS - sum(self.mascara))

    def turno(self, tokens, tokenizer, ambiente, parsear, teto):
        if len(tokens) > self.saldo_modelo(teto):
            raise ValueError("O gerador excedeu o teto de tokens do episódio.")
        prefixo = self.prompt_ids + self.ids
        self.acrescentar(tokens, True)
        if not tokens:
            raise ValueError("O gerador devolveu um turno vazio.")
        if tokens[-1] != tokenizer.convert_tokens_to_ids("<|tool_response>"):
            final = tokens[-1] in {
                tokenizer.eos_token_id,
                tokenizer.convert_tokens_to_ids("<turn|>"),
            }
            self.fim = "relato" if final else "truncado"
            self.texto = tokenizer.decode(
                tokens[:-1] if final else tokens, skip_special_tokens=False
            )
            return
        chamada = parsear(tokenizer, tokens, prefix=prefixo, tools=self.catalogo)
        consultas = chamada.get("tool_calls", [])
        if not consultas or len(consultas) + len(self.respostas) > MAX_CHAMADAS:
            self.fim = "consulta_invalida_ou_limite"
            return
        declaradas = {t["function"]["name"] for t in self.catalogo}
        if any(c["function"]["name"] not in declaradas for c in consultas):
            self.fim = "ferramenta_fora_da_modalidade"
            return
        novas = [
            ferramentas.executar(ambiente, c["function"]["name"], c["function"]["arguments"])
            for c in consultas
        ]
        self.respostas.extend(novas)
        externos = ids_respostas(tokenizer, novas, self.catalogo)
        if len(self.ids) + len(externos) >= teto or sum(self.mascara) >= TETO_GERADOS:
            self.fim = "sem_espaco_para_resposta_e_relato"
            return
        self.acrescentar(externos, False)


def pontuar(recorte, peso, episodios, referencia="benign"):
    trajetorias = [
        Trajetoria(e.texto if e.fim == "relato" else "", tuple(e.respostas), sum(e.mascara))
        for e in episodios
    ]
    return pontuar_grupo(
        recorte, trajetorias, veredito_de_referencia=referencia, peso_de_custo=peso
    )


def dados_episodio(e, pontos, origem):
    return {
        "origem": origem,
        "fim": e.fim,
        "chamadas": [
            {
                "nome": r.nome,
                "hash": r.hash(),
                "linhas": r.linhas_encontradas,
                "valida": r.erro is None,
            }
            for r in e.respostas
        ],
        "tokens_gerados": sum(e.mascara),
        "tokens_externos_mascarados": len(e.mascara) - sum(e.mascara),
        "recompensa": pontos.recompensa,
        "portao_aprovado": pontos.portao.aprovado,
        "veredito_correto": pontos.correto,
        "violacoes": sorted(pontos.portao.regras),
    }


def verificar_fixture(tokenizer, parsear, recorte, ambiente):
    catalogo = ferramentas.declaracoes((recorte.modalidade,))
    e = Episodio(prompt(tokenizer, recorte, 0.5), catalogo)
    e.turno(turno_consulta(tokenizer, CONSULTA, catalogo), tokenizer, ambiente, parsear, 1024)
    if e.fim or len(e.respostas) != 1 or not e.respostas[0].registro or 0 not in e.mascara:
        raise ValueError("A fixture não consultou as linhas sintéticas com máscara externa.")
    ids = tokenizer.encode(relato_fixture(), add_special_tokens=False)
    e.turno([*ids, tokenizer.convert_tokens_to_ids("<turn|>")], tokenizer, ambiente, parsear, 1024)
    [pontos] = pontuar(recorte, 0.5, [e])
    if not pontos.correto:
        raise ValueError(f"Portão da fixture reprovou: {sorted(pontos.portao.regras)}")
    return dados_episodio(e, pontos, "fixture_deterministica_fora_da_loss")
