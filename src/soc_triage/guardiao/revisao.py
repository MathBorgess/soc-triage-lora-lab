"""Pacotes de Evidência para a decisão humana sobre a fila do ADR 0012."""

from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import get_args

from soc_triage.runlog import sha256
from soc_triage.schema import Severity, Verdict

from .fontes import Acervo
from .recorte import contem_reservado
from .relato import RiscoDeFalsoPositivo
from .v12 import IndiceDeArquivos, carregar_exemplos, conferir, normalizar_localizador

DECISAO = (
    "decisao",
    "veredito_revisado",
    "severidade_revisada",
    "contexto_curado",
    "nota",
    "risco_de_falso_positivo",
)
FICHA = ("id", "hash_recorte", *DECISAO)
REFERENCIA = (
    "id",
    "split",
    "grupo",
    "incidente",
    "modalidade",
    "veredito_v12",
    "severidade_v12",
    "motivos",
    "detalhes",
    "texto_v2",
    "entrada_v12",
    "linhas_nativas_v12",
    "justificativa_v12",
    "hash_recorte",
    "sha256_entrada_v12",
)
COLUNAS = (*REFERENCIA, *DECISAO)
VERSAO = "revisao-v2-2"


def pasta(processados: Path, nome: str) -> Path:
    if not nome or Path(nome).name != nome or nome in {".", ".."}:
        raise ValueError("Escolha um nome de pasta dentro de data/processed.")
    return processados / nome


@contextmanager
def nova_saida(destino: Path) -> Iterator[Path]:
    if destino.exists() or destino.is_symlink():
        raise FileExistsError(f"A pasta {destino.name} já existe.")
    with TemporaryDirectory(dir=destino.parent) as temporario:
        preparo = Path(temporario) / "preparo"
        preparo.mkdir(mode=0o700)
        yield preparo
        preparo.rename(destino)


def ler_csv(caminho: Path, colunas=None) -> list[dict]:
    with caminho.open(encoding="utf-8-sig", newline="") as arquivo:
        leitor = csv.DictReader(arquivo, strict=True)
        nomes = leitor.fieldnames or []
        if len(set(nomes)) != len(nomes) or (colunas and set(nomes) != set(colunas)):
            raise ValueError(f"Colunas inválidas em {caminho.name}.")
        itens = list(leitor)
        if any(None in item or None in item.values() for item in itens):
            raise ValueError(f"Colunas ausentes ou excedentes em {caminho.name}.")
        return itens


def por_id(linhas) -> dict:
    indice = {}
    for linha in linhas:
        chave = linha["id"]
        if not chave or chave in indice:
            raise ValueError(f"ID vazio ou duplicado: {chave!r}.")
        indice[chave] = linha
    return indice


def fontes(processados: Path, reprojecao: str) -> dict:
    origem = pasta(processados, reprojecao)
    manifesto = json.loads((origem / "manifesto.json").read_text(encoding="utf-8"))
    arquivos = {}
    for nome in ("recortes.jsonl", "fila-de-revisao.csv"):
        atual = sha256(origem / nome)
        if atual != manifesto["sha256"][nome]:
            raise ValueError(f"O SHA-256 de {nome} diverge do manifesto da reprojeção.")
        arquivos[nome] = atual
    arquivos["revisao.csv"] = sha256(processados / "soc-triage-v12" / "splits" / "revisao.csv")
    return arquivos


def celula(texto: str) -> str:
    # O Registro pode começar com uma fórmula. A planilha deve mostrá-lo como texto.
    if texto.lstrip().startswith(("=", "+", "-", "@")) or texto.startswith(("\t", "\r", "\n")):
        return "'" + texto
    return texto


def preparar(processados: Path, reprojecao: str, saida: str) -> dict:
    origem = pasta(processados, reprojecao)
    hashes = fontes(processados, reprojecao)
    fila = por_id(ler_csv(origem / "fila-de-revisao.csv"))
    with (origem / "recortes.jsonl").open(encoding="utf-8") as arquivo:
        recortes = por_id(json.loads(linha) for linha in arquivo)
    if set(fila) != {i for i, r in recortes.items() if r["estado"] == "fila_de_revisao"}:
        raise ValueError("Os IDs da fila divergem da reprojeção.")

    exemplos = [e for e in carregar_exemplos(processados) if e.id in fila]
    if {e.id for e in exemplos} != set(fila):
        raise ValueError("Faltam exemplos da fila na v12.")
    raiz = processados.parent.parent
    indice, acervo = IndiceDeArquivos(raiz), Acervo(raiz)
    pedidos = defaultdict(set)
    for e in exemplos:
        e.nativo, motivo = normalizar_localizador(e.nativo_bruto, indice)
        if not e.nativo:
            raise ValueError(f"{e.id}: {motivo}")
        for linha in e.nativo:
            pedidos[linha.arquivo, linha.membro].add(linha.linha)
    lidos = {(a, m): acervo.trechos(a, m or None, nums) for (a, m), nums in pedidos.items()}

    grupos = defaultdict(list)
    for e in exemplos:
        recorte, item = recortes[e.id], fila[e.id]
        if (
            (e.sha256, e.split, e.grupo, e.incidente)
            != (
                recorte["sha256_entrada_v12"],
                recorte["split"],
                recorte["grupo"],
                recorte["incidente"],
            )
            or (
                item["hash_recorte"],
                item["split"],
                item["modalidade"],
                item["veredito_v12"],
                item["severidade_v12"],
            )
            != (recorte["hash_recorte"], e.split, e.modalidade, e.veredito, e.severidade)
            or recorte["rotulo_v12"]
            != {"alvo": e.alvo, "veredito": e.veredito, "severidade": e.severidade}
        ):
            raise ValueError(f"{e.id}: a referência da v12 diverge da reprojeção.")
        prova = conferir(e, lidos)
        if not prova.ok:
            raise ValueError(f"{e.id}: uma linha citada pela v12 não confere.")
        citadas = [
            {"arquivo": n.arquivo, "membro": n.membro, "linha": n.linha, "texto": texto}
            for n, texto in zip(e.nativo, prova.textos, strict=True)
        ]
        linha = {
            **item,
            "grupo": e.grupo,
            "incidente": e.incidente,
            "texto_v2": recorte["texto_v2"],
            "entrada_v12": e.entrada,
            "linhas_nativas_v12": json.dumps(citadas, ensure_ascii=False),
            "justificativa_v12": e.alvo["triage"]["rationale"],
            "sha256_entrada_v12": e.sha256,
        }
        grupos[e.grupo].append({campo: celula(linha.get(campo, "")) for campo in COLUNAS})

    pacotes = {}
    with nova_saida(pasta(processados, saida)) as destino:
        (destino / "fichas").mkdir()
        for numero, (grupo, linhas) in enumerate(sorted(grupos.items()), 1):
            splits = {linha["split"] for linha in linhas}
            if len(splits) != 1:
                raise ValueError("Grupo atravessa splits da v12.")
            nome = f"pacote-{numero:03d}.csv"
            with (destino / nome).open("w", encoding="utf-8", newline="") as arquivo:
                escritor = csv.DictWriter(arquivo, fieldnames=COLUNAS, lineterminator="\n")
                escritor.writeheader()
                escritor.writerows(linhas)
            with (destino / "fichas" / nome).open("w", encoding="utf-8", newline="") as arquivo:
                ficha = csv.DictWriter(
                    arquivo, fieldnames=FICHA, extrasaction="ignore", lineterminator="\n"
                )
                ficha.writeheader()
                ficha.writerows(linhas)
            pacotes[nome] = {
                "grupo": grupo,
                "split": splits.pop(),
                "itens": len(linhas),
                "sha256": sha256(destino / nome),
                "sha256_ficha": sha256(destino / "fichas" / nome),
            }
        manifesto = {
            "versao": VERSAO,
            "reprojecao": reprojecao,
            "fontes": hashes,
            "itens": len(fila),
            "pacotes": pacotes,
        }
        gravar_manifesto(destino, manifesto)
    return manifesto


def gravar_manifesto(destino: Path, manifesto: dict) -> None:
    (destino / "manifesto.json").write_text(
        json.dumps(manifesto, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def interpretar(linha: dict) -> dict:
    decisao, veredito, severidade, contexto, nota, risco = (linha[k].strip() for k in DECISAO)
    if decisao not in {"aprovar", "corrigir", "descartar"}:
        raise ValueError(f"{linha['id']}: decisão ausente ou inválida.")
    if veredito and veredito not in get_args(Verdict):
        raise ValueError(f"{linha['id']}: Veredito revisado inválido.")
    if severidade and severidade not in get_args(Severity):
        raise ValueError(f"{linha['id']}: Severidade revisada inválida.")
    if risco and risco not in get_args(RiscoDeFalsoPositivo):
        raise ValueError(f"{linha['id']}: Risco de falso positivo inválido.")
    original = (linha["veredito_v12"], linha["severidade_v12"])
    if decisao == "corrigir" and not (veredito and severidade):
        raise ValueError(f"{linha['id']}: corrigir exige Veredito e Severidade.")
    if decisao == "aprovar" and (veredito or original[0], severidade or original[1]) != original:
        raise ValueError(f"{linha['id']}: para mudar o rótulo, use corrigir.")
    if decisao == "descartar" and any((veredito, severidade, contexto, risco)):
        raise ValueError(f"{linha['id']}: descarte conflita com os campos revisados.")
    if contem_reservado(contexto):
        raise ValueError(f"{linha['id']}: Contexto curado contém delimitador reservado.")
    return {
        **{k: linha[k] for k in ("id", "split", "grupo", "incidente", "hash_recorte")},
        "decisao": decisao,
        "nota": nota,
        "risco_de_falso_positivo": risco or None,
        "contexto_curado": contexto,
        "veredito": veredito or original[0],
        "severidade": severidade or original[1],
    }


def aplicar(processados: Path, pacotes: str, decisoes: list[Path], saida: str) -> dict:
    origem = pasta(processados, pacotes)
    manifesto = json.loads((origem / "manifesto.json").read_text(encoding="utf-8"))
    if manifesto["versao"] != VERSAO or manifesto["fontes"] != fontes(
        processados, manifesto["reprojecao"]
    ):
        raise ValueError("O pacote diverge da versão ou das fontes da reprojeção.")

    modelos = {}
    grupos = {}
    for nome, meta in manifesto["pacotes"].items():
        modelo = pasta(origem, nome)
        if sha256(modelo) != meta["sha256"]:
            raise ValueError(f"{nome}: o modelo foi alterado. Revise uma cópia.")
        linhas = ler_csv(modelo, COLUNAS)
        modelos.update(por_id(linhas))
        grupos[linhas[0]["grupo"]] = {l["id"] for l in linhas}

    registros, arquivos = {}, []
    for caminho in decisoes:
        itens = por_id(ler_csv(caminho))
        conjunto = set(itens)
        if not conjunto or conjunto - modelos.keys() or conjunto & registros.keys():
            raise ValueError("Pacote vazio, ID desconhecido ou ID já aplicado nesta seleção.")
        grupo = modelos[next(iter(itens))]["grupo"]
        if conjunto != grupos[grupo]:
            raise ValueError("O arquivo deve conter as decisões de um grupo completo.")
        for chave, linha in itens.items():
            if set(linha) not in (set(FICHA), set(COLUNAS)):
                raise ValueError("Colunas inválidas na ficha de decisão.")
            if any(linha[k] != modelos[chave][k] for k in REFERENCIA if k in linha):
                raise ValueError(f"{chave}: a Evidência ou a identificação foi alterada.")
            registros[chave] = interpretar({**modelos[chave], **linha})
        arquivos.append({"grupo": grupo, "sha256": sha256(caminho)})

    if not registros:
        raise ValueError("Escolha pelo menos um pacote preenchido.")
    with nova_saida(pasta(processados, saida)) as destino:
        with (
            (destino / "aprovados.jsonl").open("w", encoding="utf-8") as aprovados,
            (destino / "decisoes.jsonl").open("w", encoding="utf-8") as todas,
        ):
            for _, linha in sorted(registros.items()):
                texto = json.dumps(linha, ensure_ascii=False, sort_keys=True) + "\n"
                todas.write(texto)
                if linha["decisao"] != "descartar":
                    aprovados.write(texto)
        resultado = {
            "versao": VERSAO,
            "reprojecao": manifesto["reprojecao"],
            "fontes": manifesto["fontes"],
            "sha256_manifesto_pacotes": sha256(origem / "manifesto.json"),
            "pacotes_decididos": arquivos,
            "contagens": dict(Counter(l["decisao"] for l in registros.values())),
            "pendentes": len(modelos) - len(registros),
            "sha256": {
                nome: sha256(destino / nome) for nome in ("aprovados.jsonl", "decisoes.jsonl")
            },
        }
        gravar_manifesto(destino, resultado)
    return resultado
