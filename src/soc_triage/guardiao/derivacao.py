"""Converte afirmações tipadas da curadoria em consultas verificáveis (ADR 0009)."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from .ambiente import AmbienteDeTreino
from .eventos import Evento
from .ferramentas import BLOQUEIO_HTTP, CATALOGO, JANELA_MAXIMA_S, Resposta, executar
from .tipos_de_contexto import segmentos_de_contexto, tipos_do_segmento

# Um molde só entra se pudermos conferir a linha inteira. O detector de vocabulário da v12
# apenas sinaliza prosa não coberta para revisão; não confirma afirmações.
_APACHE = re.compile(
    r"De (?P<inicio>\d\d:\d\d:\d\d) a (?P<fim>\d\d:\d\d:\d\d) "
    r"\((?P<duracao>[^;]+); âncora (?P<ancora>[^)]+)\): "
    r"(?P<total>\d+) requisiç(?:ão|ões) até a âncora; status (?P<status>\d{3}×\d+(?:, \d{3}×\d+)*)"
    r"(?:; caminhos distintos (?P<caminhos>\d+); user-agents distintos (?P<agentes>\d+))?\."
)
_ASSINATURAS = re.compile(
    r"(?:Até a âncora, na janela de|Na janela de) (?P<duracao>\d+ (?:s|min))"
    r"(?: \(o sensor duplica alertas\))?: (?:(?P<total>\d+) (?:registros?|alertas?); )?"
    r"(?:(?P<transacoes>\d+) transaç(?:ão|ões) HTTP \((?P<status>(?:\d{3}|sem status)×\d+(?:, (?:\d{3}|sem status)×\d+)*)\); assinaturas: )?"
    r'(?P<assinaturas>S\d+="[^"]+" ×\d+(?:; S\d+="[^"]+" ×\d+)*)\.'
)
_RESUMO_SSH = re.compile(
    r"Resumo da origem (?P<ip>[\d.]+), de (?P<min>\d+) min antes do primeiro aceite até a última linha: "
    r"(?:(?P<zero>nenhuma falha de senha, usuário inválido ou excesso de tentativas)|"
    r"(?P<falhas>\d+) falhas? de senha em (?P<conexoes>\d+) conexões? \((?P<conta>\S+) (?P<por_conta>\d+)\)); "
    r"(?P<aceites>\d+) aceites? por (?P<metodo>\S+) para (?P<usuario>[^;]+); "
    r"(?P<abertas>\d+) sess(?:ão aberta|ões abertas) e (?P<fechadas>\d+) encerradas?\."
)


class ParaRevisao(ValueError):
    """O alvo não pode ser construído com a Evidência disponível."""


@dataclass
class ConsultaCurada:
    linha: str
    nome: str
    argumentos: dict
    esperado: dict
    assinaturas: dict[str, int] = field(default_factory=dict)


def duracao_segundos(texto: str) -> int:
    if not re.fullmatch(r"(?:\d+ (?:h|min|s))(?: \d+ (?:min|s))*", texto):
        raise ParaRevisao("janela_sem_mapeamento")
    return sum(
        int(n) * {"h": 3600, "min": 60, "s": 1}[u] for n, u in re.findall(r"(\d+) (h|min|s)", texto)
    )


def planejar(entrada: str, ancora: Evento, citados: list[Evento]) -> list[ConsultaCurada]:
    consultas = []
    for linha in segmentos_de_contexto(entrada):
        if m := _APACHE.fullmatch(linha):
            segundos = duracao_segundos(m["duracao"])
            if segundos == 0:
                raise ParaRevisao("janela_zero_fora_do_catalogo")
            try:
                horario = datetime.strptime(m["ancora"], "%d/%b/%Y:%H:%M:%S %z")
            except ValueError as erro:
                raise ParaRevisao("relogio_curado_invalido") from erro
            if (
                horario != ancora.instante
                or horario.strftime("%H:%M:%S") != m["fim"]
                or (horario - timedelta(seconds=segundos)).strftime("%H:%M:%S") != m["inicio"]
            ):
                raise ParaRevisao("relogio_curado_diverge")
            esperado = {
                "requisicoes": int(m["total"]),
                "primeira": (horario - timedelta(seconds=segundos))
                .astimezone(UTC)
                .strftime("%Y-%m-%dT%H:%M:%SZ"),
                "ultima": horario.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "por_status": {k: int(v) for k, v in re.findall(r"(\d{3})×(\d+)", m["status"])},
            }
            if m["caminhos"] is not None:
                esperado.update(
                    caminhos_distintos=int(m["caminhos"]), user_agents_distintos=int(m["agentes"])
                )
            consultas.append(
                ConsultaCurada(
                    linha,
                    "requisicoes_do_cliente",
                    {"ip": ancora.ip, "janela_s": segundos},
                    esperado,
                )
            )
            bloqueios = {k: n for k, n in esperado["por_status"].items() if int(k) in BLOQUEIO_HTTP}
            if bloqueios:
                consultas.append(
                    ConsultaCurada(
                        linha,
                        "bloqueios_do_cliente",
                        {"ip": ancora.ip, "janela_s": segundos},
                        {
                            "bloqueios": sum(bloqueios.values()),
                            "por_status": bloqueios,
                            "requisicoes_do_cliente": esperado["requisicoes"],
                        },
                    )
                )
        elif m := _ASSINATURAS.fullmatch(linha):
            pares = re.findall(r'S\d+="([^"]+)" ×(\d+)', m["assinaturas"])
            contagens = Counter()
            for nome, n in pares:
                contagens[nome] += int(n)
            consultas.append(
                ConsultaCurada(
                    linha,
                    "alertas_do_ip",
                    {"ip": ancora.get("src_ip"), "janela_s": duracao_segundos(m["duracao"])},
                    {"alertas": int(m["total"]) if m["total"] else sum(contagens.values())},
                    dict(contagens),
                )
            )
            if m["transacoes"]:
                consultas.append(
                    ConsultaCurada(
                        linha,
                        "fluxos_entre",
                        {
                            "ip_a": ancora.get("src_ip"),
                            "ip_b": ancora.get("dest_ip"),
                            "janela_s": duracao_segundos(m["duracao"]),
                        },
                        {
                            "_transacoes_http": int(m["transacoes"]),
                            "_status_http": {
                                k: int(v)
                                for k, v in re.findall(r"(\d{3}|sem status)×(\d+)", m["status"])
                            },
                        },
                    )
                )
        elif m := _RESUMO_SSH.fullmatch(linha):
            aceites = [
                e.instante
                for e in citados
                if e.tipo == "aceite"
                and e.ip == m["ip"]
                and e.get("usuario") == m["usuario"]
                and e.instante
            ]
            if not aceites:
                raise ParaRevisao("primeiro_aceite_sem_localizador")
            janela = round((ancora.instante - min(aceites)).total_seconds()) + 60 * int(m["min"])
            esperado = {"falhas_de_senha": int(m["falhas"] or 0)}
            if m["zero"]:
                esperado.update(avisos_de_usuario_invalido=0, excesso_de_tentativas=0)
            else:
                if m["conta"] != m["usuario"] or m["por_conta"] != m["falhas"]:
                    raise ParaRevisao("conta_de_falhas_ambigua")
                esperado.update(conexoes=int(m["conexoes"]), contas_distintas=1)
            argumentos = {"ip": m["ip"], "janela_s": janela}
            if not m["zero"]:
                # O resumo também afirma quantas falhas vieram desta conta. Confira a atribuição
                # na resposta integral da consulta de IP, sem restringir e esconder outras contas.
                esperado["_usuario_das_falhas"] = m["conta"]
            consultas.append(ConsultaCurada(linha, "falhas_de_login", argumentos, esperado))
            consultas.append(
                ConsultaCurada(
                    linha,
                    "sessoes",
                    {"usuario": m["usuario"], "janela_s": janela},
                    {
                        "aceites": int(m["aceites"]),
                        "por_metodo": {m["metodo"]: int(m["aceites"])},
                        "origens": [m["ip"]],
                        "sessoes_abertas": int(m["abertas"]),
                        "sessoes_fechadas": int(m["fechadas"]),
                    },
                )
            )
        else:
            tipos = tipos_do_segmento(linha)
            if tipos & CATALOGO.keys():
                raise ParaRevisao("linha_curada_sem_comparador_integral")
            if not tipos:
                raise ParaRevisao("linha_de_contexto_sem_tipo")
    if any(CATALOGO[c.nome].modalidade != ancora.modalidade for c in consultas):
        raise ParaRevisao("modalidade_incompativel")
    if any(not 0 < c.argumentos["janela_s"] <= JANELA_MAXIMA_S for c in consultas):
        raise ParaRevisao("janela_fora_do_catalogo")
    return consultas


def conferir_consulta(ambiente: AmbienteDeTreino, consulta: ConsultaCurada) -> Resposta:
    resposta = executar(ambiente, consulta.nome, consulta.argumentos)
    if resposta.erro:
        raise ParaRevisao("argumentos_invalidos")
    for campo, esperado in consulta.esperado.items():
        if campo == "_usuario_das_falhas":
            if resposta.cortada or not all(
                re.search(r"\bfor (?:invalid user )?" + re.escape(esperado) + r" from ", linha)
                for linha in resposta.registro
            ):
                raise ParaRevisao("atribuicao_de_falhas_sem_evidencia")
        elif campo == "_transacoes_http":
            if resposta.contexto["por_tipo"].get("http", 0) != esperado:
                raise ParaRevisao("resposta_diverge:fluxos_entre.http")
        elif campo == "_status_http":
            # Só conte status quando a resposta mostra todas as transações HTTP do par.
            transacoes = [ln for ln in resposta.registro if ln.split(" | ", 2)[1:2] == ["http"]]
            if len(transacoes) != resposta.contexto["por_tipo"].get("http", 0):
                raise ParaRevisao("status_http_sem_evidencia_integral")
            status = Counter()
            for ln in transacoes:
                partes = ln.split(" | ")
                campos = next((parte for parte in partes[4:] if parte.startswith("http ")), "")
                achado = re.search(r"(?:^| )status=(\d{3})(?: |$)", campos)
                status[achado[1] if achado else "sem status"] += 1
            if status != esperado:
                raise ParaRevisao("resposta_diverge:fluxos_entre.status_http")
        elif resposta.contexto.get(campo) != esperado:
            raise ParaRevisao(f"resposta_diverge:{consulta.nome}.{campo}")
    if consulta.assinaturas:
        # O Registro limitado pode omitir a descrição de alguns IDs. Só a associação
        # observada entre ID e descrição pode traduzir as contagens calculadas.
        nomes = {}
        for linha in resposta.registro:
            m = re.fullmatch(r"\[(\d+)\] (.+)", (linha.split(" | ") + [""] * 5)[4])
            if m:
                nomes[m[1]] = m[2]
        obtidas = Counter()
        for identificador, total in resposta.contexto["por_assinatura_id"].items():
            if identificador not in nomes:
                raise ParaRevisao("assinatura_sem_evidencia")
            obtidas[nomes[identificador]] += total
        if obtidas != consulta.assinaturas:
            raise ParaRevisao("resposta_diverge:alertas_do_ip.assinaturas")
    return resposta
