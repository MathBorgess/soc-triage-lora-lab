"""Importação fechada do pacote de episódios revisados, exportado no Mac."""

import base64
import hashlib
import json
import re
from datetime import datetime, timedelta

from soc_triage.guardiao.ambiente import JANELA_MAXIMA_S, AmbienteDeTreino
from soc_triage.guardiao.eventos import RelogioSyslog, ler
from soc_triage.guardiao.recorte import Linha, Recorte, Sinal


def ler_caso(d):
    if (
        d["versao"] != "episodio-rl-treino-1"
        or d["split"] != "train"
        or d["simulacao"] is not False
    ):
        raise ValueError("Somente episódios revisados do split train.")
    grupo = d["grupo"]
    revisao = d["revisao"]
    if (
        not grupo
        or not d["id"]
        or revisao["decisao"] not in {"aprovar", "corrigir"}
        or revisao["risco_de_falso_positivo"] not in {"low", "medium", "high"}
        or revisao["veredito"] not in {"benign", "expected_admin", "suspicious", "malicious"}
        or not re.fullmatch(r"[0-9a-f]{64}", revisao["sha256_manifesto"])
    ):
        raise ValueError("Referência humana, proveniência ou grupo ausente.")
    c = d["recorte"]
    recorte = Recorte(
        c["modalidade"],
        tuple(Linha(p, t) for p, t in c["linhas"]),
        tuple(Sinal(r, v, t, tuple(i)) for r, v, t, i in c["sinais"]),
        tuple(c["incompleto"]),
        c["perfil"],
    )
    if recorte.canonico() != c or recorte.hash() != d["hash_recorte"]:
        raise ValueError("Hash do Recorte v2 divergiu.")
    ancora = d["ancora"]
    fim = datetime.fromisoformat(ancora["instante"])
    if fim.tzinfo is None:
        raise ValueError("A Âncora exige fuso.")
    fonte_ancora, linha_ancora = ancora["fonte"], ancora["linha"]
    encontrados = set()
    eventos = []
    for linha in d["eventos"]:
        if linha["grupo"] != grupo or linha["split"] != "train":
            raise ValueError("Evento externo ao grupo ou split aprovado.")
        chave = (linha["fonte"], linha["linha"])
        if chave in encontrados or not isinstance(chave[1], int) or chave[1] < 1:
            raise ValueError("Localizador de evento repetido ou inválido.")
        encontrados.add(chave)
        bruto = base64.b64decode(linha["bruto_b64"], validate=True)
        if hashlib.sha256(bruto).hexdigest() != linha["sha256"]:
            raise ValueError("Bytes do evento divergem do SHA-256.")
        instante = datetime.fromisoformat(linha["instante"])
        if (
            instante.tzinfo is None
            or not fim - timedelta(seconds=JANELA_MAXIMA_S) <= instante <= fim
        ):
            raise ValueError("Evento fora da janela temporal da Âncora.")
        if instante == fim and (chave[0] != fonte_ancora or chave[1] > linha_ancora):
            raise ValueError("Ordem em relação à Âncora ambígua ou posterior.")
        evento = ler(
            linha["modalidade"],
            bruto.removesuffix(b"\n").decode(errors="replace"),
            *chave,
            RelogioSyslog(instante.year),
        )
        if evento.instante != instante:
            raise ValueError("Carimbo dos bytes diverge do evento declarado.")
        if chave == (fonte_ancora, linha_ancora) and instante != fim:
            raise ValueError("Hora da Âncora divergiu.")
        eventos.append(evento)
    if (fonte_ancora, linha_ancora) not in encontrados:
        raise ValueError("O Ambiente precisa incluir a linha da Âncora.")
    return recorte, AmbienteDeTreino(grupo, fim, eventos), revisao["veredito"]


def carregar(path):
    if path.name != "treino-aprovado.jsonl" or not path.is_file() or path.is_symlink():
        raise ValueError("Entrada de treino aprovada inválida.")
    bruto = path.read_bytes()
    linhas = [json.loads(x) for x in bruto.splitlines() if x.strip()]
    ids = {d["id"] for d in linhas}
    if not linhas or len(ids) != len(linhas):
        raise ValueError("A seleção de treino está vazia ou repete um Recorte.")
    return [ler_caso(d) for d in linhas], hashlib.sha256(bruto).hexdigest()
