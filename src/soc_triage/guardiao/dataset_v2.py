"""Simulação local do contrato v2 sobre os Recortes sem mudança, com proveniência da v12."""

from __future__ import annotations

import hashlib
import json
import subprocess
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

from soc_triage.metrics import check_ioc_hallucinations
from soc_triage.schema import SocTriageEvent

from . import ferramentas, prompt_v2, relato
from . import revisao as revisao_humana
from .ambiente import AmbienteDeTreino
from .aprovacao_v2 import decisoes_do_recibo, objeto, sha_compativel
from .derivacao import ParaRevisao, conferir_consulta, planejar
from .fontes import Acervo
from .recompensa import pontuar
from .recorte import Linha, Recorte, Sinal, contem_reservado, contexto, escapar
from .reprojecao import CAMPOS_DO_ALVO, NUMERO, TECNICA, _iterar_eventos
from .revisao import nova_saida, sha256
from .tier import decidir_tier
from .v12 import (
    IndiceDeArquivos,
    carregar_exemplos,
    coletar,
    conferir,
    fontes_por_grupo,
    normalizar_localizador,
)

VERSAO = "trajetorias-0.2"
SPLITS = ("train", "valid", "test")
RISCO_DE_ENSAIO = "medium"


def linha_json(objeto):
    return json.dumps(objeto, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n"


def selecionar(dados, exemplos):
    """Compara a identidade de cada linha com a revisão v12 antes de selecionar a coorte."""
    grupos = {}
    for e in exemplos.values():
        if e.split not in SPLITS or grupos.setdefault(e.grupo, e.split) != e.split:
            raise ValueError("Grupo distribuído em splits incompatíveis")
    vistos = set()
    selecionados = {}
    for d in dados:
        id_ = d["id"]
        if id_ in vistos or id_ not in exemplos:
            raise ValueError("ID ausente da v12 ou repetido")
        vistos.add(id_)
        e = exemplos[id_]
        if (
            d["split"],
            d["grupo"],
            d["incidente"],
            d["modalidade"],
            d["sha256_entrada_v12"],
            d["rotulo_v12"],
        ) != (
            e.split,
            e.grupo,
            e.incidente,
            e.modalidade,
            e.sha256,
            {"veredito": e.veredito, "severidade": e.severidade, "alvo": e.alvo},
        ):
            raise ValueError(f"Reprojeção incompatível com a v12: {id_}")
        if d["estado"] == "sem_mudanca_detectada" and not d["motivos"]:
            selecionados[id_] = d
        elif d["estado"] != "fila_de_revisao" or not d["motivos"]:
            raise ValueError(f"Estado inconsistente: {id_}")
    return selecionados


def ler_aprovados(processados, entrada, pasta_aprovados, pacotes, dados):
    for pasta in (pasta_aprovados, pacotes):
        if pasta.resolve() != pasta or pasta.parent != processados:
            raise ValueError("Aprovados e pacotes devem ficar em data/processed.")
    manifesto = json.loads((pasta_aprovados / "manifesto.json").read_text())
    origem = json.loads((pacotes / "manifesto.json").read_text())
    if (
        manifesto["sha256_manifesto_pacotes"] != sha256(pacotes / "manifesto.json")
        or manifesto["versao"] != revisao_humana.VERSAO
        or origem["versao"] != manifesto["versao"]
        or manifesto["reprojecao"] != entrada.name
        or origem["reprojecao"] != entrada.name
        or manifesto["fontes"] != origem["fontes"]
        or manifesto["fontes"] != revisao_humana.fontes(processados, entrada.name)
    ):
        raise ValueError("Manifestos de revisão incompatíveis com a reprojeção.")
    linhas = {}
    for nome in ("aprovados.jsonl", "decisoes.jsonl"):
        f = pasta_aprovados / nome
        if f.is_symlink() or sha256(f) != manifesto["sha256"][nome]:
            raise ValueError(f"Hash inválido em {nome}")
        with f.open() as arquivo:
            linhas[nome] = revisao_humana.por_id(json.loads(l) for l in arquivo)
    aprovados = linhas["aprovados.jsonl"]
    if aprovados != {
        k: v for k, v in linhas["decisoes.jsonl"].items() if v["decisao"] != "descartar"
    }:
        raise ValueError("Conjunto aprovado diverge das decisões.")
    referencias = {d["id"]: d for d in dados if d["estado"] == "fila_de_revisao"}
    for id_, a in aprovados.items():
        d = referencias.get(id_)
        if (
            not d
            or a["decisao"] not in ("aprovar", "corrigir")
            or any(a[c] != d[c] for c in ("split", "grupo", "incidente", "hash_recorte"))
        ):
            raise ValueError("Decisão incompatível com o Recorte.")
    return (
        {i: referencias[i] for i in aprovados},
        aprovados,
        {
            "manifesto_aprovados": sha256(pasta_aprovados / "manifesto.json"),
            "manifesto_pacotes": manifesto["sha256_manifesto_pacotes"],
            **manifesto["sha256"],
        },
    )


def incorporar_decisao(recorte, decisao, exemplo):
    if not decisao.get("risco_de_falso_positivo"):
        raise ParaRevisao("risco_de_falso_positivo_aguarda_responsavel")
    if decisao["risco_de_falso_positivo"] not in ("low", "medium", "high"):
        raise ValueError("Risco oficial inválido.")
    if (decisao["veredito"], decisao["severidade"]) != (exemplo.veredito, exemplo.severidade):
        raise ParaRevisao("correcao_requer_alvo_e_justificativa_coerentes")
    linhas = decisao["contexto_curado"].splitlines()
    if any(contem_reservado(l) for l in linhas):
        raise ValueError("Contexto humano com delimitadores reservados")
    return replace(
        recorte,
        linhas=recorte.linhas + tuple(contexto(l, "curadoria") for l in linhas if l.strip()),
    )


def reconstituir(d):
    c = d["recorte"]
    recorte = Recorte(
        modalidade=c["modalidade"],
        perfil=c["perfil"],
        linhas=tuple(Linha(p, t) for p, t in c["linhas"]),
        sinais=tuple(Sinal(r, v, t, tuple(i)) for r, v, t, i in c["sinais"]),
        incompleto=tuple(c["incompleto"]),
    )
    if recorte.hash() != d["hash_recorte"] or recorte.texto_v2() != d["texto_v2"]:
        raise ValueError(f"Hash ou texto do Recorte divergente: {d['id']}")
    return recorte


def montar(d, exemplo, recorte, citados, ancora, ambiente, consultas, decisao=None):
    """Monta um exemplo de ensaio. O portão recebe exatamente o que foi mostrado ao modelo."""
    alvo = SocTriageEvent.model_validate(exemplo.alvo)
    if (alvo.triage.verdict, alvo.triage.severity) != (exemplo.veredito, exemplo.severidade):
        raise ValueError("Rótulo do alvo v12 diverge da revisão")
    if check_ioc_hallucinations(alvo, "\n".join(e.texto for e in citados))["hallucinated"]:
        raise ParaRevisao("ioc_ausente_no_log_nativo")
    if len(consultas) + 2 > relato.MAX_PASSOS:  # Também entram o fato da Âncora e a inferência.
        raise ParaRevisao("cadeia_excede_seis_passos")
    respostas = [conferir_consulta(ambiente, c) for c in consultas]
    # O Projetor de produção já fornece as contagens canônicas. As consultas reconstroem
    # as afirmações específicas das linhas curadas da v12 sem alterar o Recorte da r01.
    visiveis = [linha.renderizada() for linha in recorte.registro]
    visiveis += [texto for r in respostas for texto in r.para_template()["registro"]]
    if decisao:
        texto_visivel = "\n".join([recorte.texto_v2(), *visiveis])
        campos = alvo.normalized_event.model_dump()
        if any(
            campos[k] and campos[k].casefold() not in texto_visivel.casefold()
            for k in CAMPOS_DO_ALVO
        ):
            raise ParaRevisao("normalizacao_sem_sustentacao_literal")
        if set(NUMERO.findall(TECNICA.sub(" ", alvo.triage.rationale))) - set(
            NUMERO.findall(texto_visivel)
        ):
            raise ParaRevisao("justificativa_sem_sustentacao_literal")
    if any(escapar(e.texto) not in visiveis for e in citados):
        raise ParaRevisao("evidencia_nativa_ausente_do_registro")
    # Cita um trecho da Âncora ancorado num campo do alvo ou, se ausente, a linha inteira.
    campos = [
        alvo.normalized_event.process_or_action,
        *alvo.normalized_event.iocs,
        alvo.normalized_event.user,
        alvo.normalized_event.src_ip,
    ]
    texto_ancora = escapar(ancora.texto)
    termos = [valor for valor in campos if valor and valor in texto_ancora]
    trecho = termos[0] if termos else texto_ancora
    # Um IoC sozinho não mostra o ocorrido. Inclua o contexto textual imediato em volta do termo.
    if termos:
        pos = texto_ancora.index(trecho)
        trecho = texto_ancora[max(0, pos - 55) : pos + len(trecho) + 55]
    evidencias = [{"id": "e1", "origem": "recorte", "trecho": trecho}]
    cadeia = [{"tipo": "fato", "afirmacao": "A Âncora registra o trecho citado.", "ref": "e1"}]
    ref_contexto = None
    verificado = []
    mensagens = prompt_v2.build_chat_record_v2(recorte, 0.5)["messages"]
    for i, r in enumerate(respostas, 1):
        cid = f"c{i}"
        nome = r.nome
        mensagens.append(
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "type": "function",
                        "id": cid,
                        "function": {"name": nome, "arguments": r.argumentos},
                    }
                ],
                "tool_responses": [{"name": nome, "response": r.para_template()}],
            }
        )
        if r.linhas_encontradas:
            eid = f"e{len(evidencias) + 1}"
            # O campo calculado suporta a afirmação quantitativa. Uma linha solta do log
            # não prova o total da janela.
            campo = {
                "requisicoes_do_cliente": "requisicoes",
                "bloqueios_do_cliente": "bloqueios",
                "alertas_do_ip": "alertas",
                "fluxos_entre": "eventos",
                "falhas_de_login": "falhas_de_senha",
                "sessoes": "aceites",
            }[nome]
            quantidade = r.contexto[campo]
            achado = f"{nome} calculou {campo} igual a {quantidade}."
            evidencias.append({"id": eid, "origem": cid, "trecho": f"{campo}:{quantidade}"})
            cadeia.append({"tipo": "fato", "afirmacao": achado, "ref": eid})
            ref_contexto = eid
        else:
            achado = f"A consulta {nome} não encontrou linhas na janela."
            cadeia.append({"tipo": "ausencia", "afirmacao": achado, "ref": cid})
        verificado.append({"chamada": cid, "achado": achado})
    veredito = alvo.triage.verdict
    rebaixamento = bool(recorte.sinais) and veredito in relato.NAO_ALERTAS
    if rebaixamento and ref_contexto is None:
        # ADR 0003. Sem um fato calculado, cite a curadoria por inteiro. Cabeçalho,
        # declaração de Sinal e localização da Âncora não justificam o Rebaixamento.
        linhas = [l.texto for l in recorte.contexto if l.tipo == "curadoria" and l.texto.strip()]
        if not linhas:
            raise ParaRevisao("rebaixamento_sem_evidencia_de_contexto")
        if len(cadeia) + len(linhas) + 1 > relato.MAX_PASSOS:
            raise ParaRevisao("cadeia_excede_seis_passos")
        for linha in linhas:
            ref_contexto = f"e{len(evidencias) + 1}"
            evidencias.append({"id": ref_contexto, "origem": "recorte", "trecho": linha})
            cadeia.append(
                {
                    "tipo": "fato",
                    "afirmacao": "A curadoria registrou o trecho citado.",
                    "ref": ref_contexto,
                }
            )
    # A inferência e o Handoff reaproveitam a razão já curada. Códigos e textos longos
    # ficam só no rationale original; o portão continua verificando as restrições do Handoff.
    razao = alvo.triage.rationale.strip()
    afirmacao = (
        razao if 0 < len(razao) <= 200 else f"A curadoria classifica o Recorte como {veredito}."
    )
    ref = ref_contexto if rebaixamento else "e1"
    cadeia.append({"tipo": "inferencia", "afirmacao": afirmacao, "ref": ref, "veredito": veredito})
    base = {
        "log_source": alvo.log_source,
        "normalized_event": alvo.normalized_event,
        "triage": alvo.triage,
        "evidencia": evidencias,
        "cadeia_de_evidencias": cadeia,
        "hipotese_de_vulnerabilidade": None,
        "handoff": {
            "resumo": f"Triagem {veredito}, de severidade {alvo.triage.severity}. {afirmacao}",
            "verificado": verificado,
            "proximas_consultas": [],
        },
        "tier_sugerido": 1,
    }
    # O v1 não contém o Risco de falso positivo. As alternativas são ensaios de schema;
    # nenhuma delas vira decisão de curadoria. A representação central serve à tokenização.
    alternativas = {}
    riscos = (decisao["risco_de_falso_positivo"],) if decisao else ("low", RISCO_DE_ENSAIO, "high")
    for risco in riscos:
        modelo = relato.RelatoV2(**base, risco_de_falso_positivo=risco)
        modelo = modelo.model_copy(update={"tier_sugerido": decidir_tier(modelo).tier})
        texto = modelo.model_dump_json()
        pontuacao = pontuar(
            texto,
            recorte,
            respostas,
            veredito_de_referencia=veredito,
            peso_de_custo=0.5,
            tokens_gerados=0,
        )
        if not pontuacao.portao.aprovado or not pontuacao.correto:
            raise ParaRevisao("portao:" + ",".join(sorted(pontuacao.portao.regras)))
        if rebaixamento and not any(
            local.endswith(".contexto") for local in pontuacao.portao.localizacao[ref]
        ):
            raise ParaRevisao("rebaixamento_sem_evidencia_de_contexto")
        alternativas[risco] = {
            "sha256_relato": hashlib.sha256(texto.encode()).hexdigest(),
            "recompensa_de_ensaio": pontuacao.recompensa,
        }
        if decisao or risco == RISCO_DE_ENSAIO:
            mensagens.append({"role": "assistant", "content": texto})
    return {
        "id": exemplo.id,
        "grupo": exemplo.grupo,
        "incidente": exemplo.incidente,
        "split": exemplo.split,
        "simulacao": decisao is None,
        **(
            {"hash_recorte_com_contexto_humano": recorte.hash()}
            if decisao
            else {
                "risco_apenas_para_ensaio": RISCO_DE_ENSAIO,
                "alternativas_de_ensaio": alternativas,
            }
        ),
        "hash_recorte": d["hash_recorte"],
        "sha256_respostas": [r.hash() for r in respostas],
        "messages": mensagens,
        "tools": ferramentas.declaracoes((recorte.modalidade,)),
    }


def validar_destino(processados: Path, saida: Path):
    raiz = processados.parent.parent
    if (
        not processados.is_absolute()
        or processados != raiz / "data" / "processed"
        or processados.resolve() != processados
        or saida.parent != processados
        or saida.is_symlink()
        or saida.resolve().parent != processados
    ):
        raise ValueError(
            "A saída precisa ser uma pasta nova, diretamente em data/processed da cópia local."
        )
    if (raiz / ".git").exists() and subprocess.run(
        ["git", "-C", str(raiz), "check-ignore", "-q", "--", str(saida)], check=False
    ).returncode != 0:
        raise ValueError("A saída precisa ficar fora do Git.")


def construir(
    processados: Path,
    entrada: Path,
    saida: Path,
    *,
    aprovados: Path | None = None,
    pacotes: Path | None = None,
    propostas: Path | None = None,
    fichas: Path | None = None,
):
    validar_destino(processados, saida)
    if entrada.resolve().parent != processados:
        raise ValueError("A reprojeção precisa estar na mesma cópia local de data/processed.")
    if saida.exists():
        raise FileExistsError(saida)
    origem = json.loads((entrada / "manifesto.json").read_text())
    for nome in ("recortes.jsonl", "fila-de-revisao.csv", "fora-do-contrato.csv"):
        if sha256(entrada / nome) != origem["sha256"][nome]:
            raise ValueError(f"Hash inválido em {nome}")
    with (entrada / "recortes.jsonl").open() as f:
        dados = [json.loads(l) for l in f]
    exemplos = {e.id: e for e in carregar_exemplos(processados)}
    escolhidos = selecionar(dados, exemplos)
    if len(escolhidos) != origem["contagens"]["sem_mudanca_detectada"]:
        raise ValueError("Contagem de Recortes sem mudança diverge do manifesto")
    decisoes = {}
    hashes_aprovacao = {}
    if (aprovados is None) != (pacotes is None):
        raise ValueError("Indique juntos os aprovados e os pacotes originais.")
    if aprovados is not None:
        escolhidos, decisoes, hashes_aprovacao = ler_aprovados(
            processados, entrada, aprovados, pacotes, dados
        )
    if (propostas is None) != (fichas is None):
        raise ValueError("Indique juntos as propostas e as fichas com recibo.")
    if fichas is not None:
        if aprovados is None or pacotes is None:
            raise ValueError("O lote oficial precisa das decisões aplicadas e dos pacotes.")
        recibo = fichas / "recibo.json"
        meta = objeto(fichas / "manifesto.json")
        sha_compativel(recibo, meta["sha256_recibo"])
        sha_compativel(propostas / "manifesto.json", meta["sha256_propostas"])
        sha_compativel(pacotes / "manifesto.json", meta["sha256_pacotes"])
        sha_compativel(fichas / "decisoes-por-recorte.jsonl", meta["sha256_decisoes"])
        referencia = objeto(recibo)
        sha_compativel(entrada / "recortes.jsonl", referencia["sha256_recortes"])
        sha_compativel(
            processados / "soc-triage-v12/splits/revisao.csv", referencia["sha256_revisao_v12"]
        )
        sha_compativel(pacotes / "manifesto.json", referencia["sha256_manifesto_pacotes"])
        lote = decisoes_do_recibo(entrada, propostas, recibo, dados)
        gravadas = revisao_humana.por_id(
            json.loads(l) for l in (fichas / "decisoes-por-recorte.jsonl").read_bytes().splitlines()
        )
        fila = {d["id"] for d in dados if d["estado"] == "fila_de_revisao"}
        if lote != gravadas or set(decisoes) != fila or any(decisoes[i] != lote[i] for i in fila):
            raise ValueError("As decisões aplicadas e o lote do recibo divergem.")
        escolhidos, decisoes = {d["id"]: d for d in dados}, lote
        hashes_aprovacao.update(
            {
                "recibo": meta["sha256_recibo"],
                "manifesto_propostas": meta["sha256_propostas"],
                "decisoes_por_recorte": meta["sha256_decisoes"],
                "manifesto_fichas": sha256(fichas / "manifesto.json"),
            }
        )
    acervo = Acervo(processados.parent.parent)
    indice = IndiceDeArquivos(acervo.raiz)
    for e in exemplos.values():
        e.nativo, _ = normalizar_localizador(e.nativo_bruto, indice)
    fontes = fontes_por_grupo(exemplos.values())
    donos = defaultdict(set)
    for grupo, itens in fontes.items():
        for chave in itens:
            donos[chave].add(grupo)
    pedidas = defaultdict(set)
    for id_ in escolhidos:
        for n in exemplos[id_].nativo:
            pedidas[(exemplos[id_].modalidade, n.arquivo, n.membro)].add(n.linha)
    brutos = coletar((exemplos[id_] for id_ in escolhidos), (), acervo)
    citadas = {}
    for chave, numeros in sorted(pedidas.items()):
        for evento in _iterar_eventos(acervo, chave, linhas=numeros):
            citadas[chave, evento.linha] = evento
    pendentes = {}
    revisao = []
    faixas = defaultdict(list)
    hashes_nativos = {}
    for id_, d in escolhidos.items():
        e = exemplos[id_]
        recorte = reconstituir(d)
        try:
            if aprovados is not None:
                recorte = incorporar_decisao(recorte, decisoes[id_], e)
                if "contexto_da_curadoria" in d["motivos"] and not decisoes[id_]["contexto_curado"]:
                    raise ParaRevisao("falta_contexto_da_curadoria")
            refs = [((e.modalidade, n.arquivo, n.membro), n.linha) for n in e.nativo]
            a = d["ancora"]
            ref_ancora = ((e.modalidade, a["arquivo"], a["membro"]), a["linha"])
            if any(ref not in citadas for ref in refs) or ref_ancora not in refs:
                raise ParaRevisao("localizador_sem_linha")
            conferencia = conferir(e, brutos)
            if not conferencia.ok:
                raise ParaRevisao("linha_ou_sha_nativo_diverge")
            if check_ioc_hallucinations(
                SocTriageEvent.model_validate(e.alvo), "\n".join(conferencia.textos)
            )["hallucinated"]:
                raise ParaRevisao("ioc_ausente_nos_bytes_nativos")
            linhas = [citadas[ref] for ref in refs]
            ancora = citadas[ref_ancora]
            if not ancora.instante or any(
                not ev.instante
                or ev.instante > ancora.instante
                or (ev.fonte == ancora.fonte and ev.linha > ancora.linha)
                for ev in linhas
            ):
                raise ParaRevisao("linha_fora_da_ancora")
            hashes_nativos[id_] = hashlib.sha256(
                linha_json([(ev.fonte, ev.linha, ev.texto) for ev in linhas]).encode()
            ).hexdigest()
            consultas = planejar(e.entrada, ancora, linhas)
            chaves = [c for c in fontes[e.grupo] if c[0] == e.modalidade]
            if consultas:
                if any(len(donos[c]) != 1 for c in chaves):
                    raise ParaRevisao("fonte_compartilhada_sem_fronteira_de_incidente")
                inicio = ancora.instante - timedelta(
                    seconds=max(c.argumentos["janela_s"] for c in consultas)
                )
                for c in chaves:
                    faixas[c].append((inicio, ancora.instante))
            pendentes[id_] = (linhas, ancora, consultas, chaves, recorte)
        except ParaRevisao as erro:
            revisao.append({"id": id_, "split": e.split, "motivo": str(erro)})
    eventos = {c: list(_iterar_eventos(acervo, c, filtro=f)) for c, f in sorted(faixas.items())}
    por_split = {s: [] for s in SPLITS}
    for id_, (linhas, ancora, consultas, chaves, recorte) in pendentes.items():
        e = exemplos[id_]
        try:
            # Mesmo carimbo ainda pode conter linhas futuras na Fonte da Âncora.
            evs = (
                ev
                for c in chaves
                for ev in eventos.get(c, ())
                if (
                    (ev.fonte == ancora.fonte and ev.linha <= ancora.linha)
                    or (ev.fonte != ancora.fonte and ev.instante < ancora.instante)
                )
            )
            ambiente = AmbienteDeTreino(e.grupo, ancora.instante, evs if consultas else ())
            por_split[e.split].append(
                montar(
                    escolhidos[id_],
                    e,
                    recorte,
                    linhas,
                    ancora,
                    ambiente,
                    consultas,
                    decisoes.get(id_),
                )
            )
        except ParaRevisao as erro:
            revisao.append({"id": id_, "split": e.split, "motivo": str(erro)})
    saida.parent.mkdir(parents=True, exist_ok=True)
    with nova_saida(saida) as pasta:
        arquivos = {
            **{s + ".jsonl": r for s, r in por_split.items()},
            "revisao-trajetorias.jsonl": revisao,
        }
        for nome, rows in arquivos.items():
            (pasta / nome).write_text(
                "".join(linha_json(r) for r in sorted(rows, key=lambda r: r["id"])),
                encoding="utf-8",
            )
        manifesto = {
            "versao": saida.name,
            "tipo": "oficial"
            if fichas is not None
            else ("simulacao" if aprovados is None else "revisados"),
            "liberado_para_treino": fichas is not None,
            "split_autorizado_para_ajuste": "train" if fichas is not None else None,
            "versoes": {
                "construtor": VERSAO,
                "prompt": prompt_v2.VERSAO_PROMPT,
                "contrato": relato.VERSAO_CONTRATO,
                "ferramentas": ferramentas.VERSAO_CATALOGO,
                **origem["versoes"],
            },
            "sha256_entradas": {
                "manifesto_reprojecao": sha256(entrada / "manifesto.json"),
                "revisao_v12": sha256(processados / "soc-triage-v12/splits/revisao.csv"),
                **origem["sha256"],
                **hashes_aprovacao,
            },
            "sha256_evidencia_nativa": hashes_nativos,
            "sha256_membros_lidos": {
                f"{k[0]}::{k[1]}": t.sha256 for k, t in brutos.items() if not isinstance(t, str)
            },
            "sha256": {n: sha256(pasta / n) for n in arquivos},
            "processados": len(escolhidos),
            "por_split": {s: len(r) for s, r in por_split.items()},
            "com_chamadas": {
                s: sum(bool(r["sha256_respostas"]) for r in rows) for s, rows in por_split.items()
            },
            "revisao": dict(Counter(r["motivo"] for r in revisao)),
            "riscos_ensaiados": ["low", "medium", "high"] if aprovados is None else [],
            "recompensa": {"peso_de_custo": 0.5, "tokens_gerados_de_ensaio": 0},
        }
        (pasta / "manifesto.json").write_text(
            json.dumps(manifesto, ensure_ascii=False, indent=2) + "\n"
        )
    return manifesto
