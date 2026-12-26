"""Recupera a Âncora da v12 por coordenadas de curadoria em Fontes locais, sem aprovar alvos."""

from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import re
import sqlite3
import subprocess
import tempfile
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from .fontes import FonteIndisponivel, _abrir_fluxo
from .v12 import ExemploV12

VERSAO = "localizadores-v2-01"


def sha(dados: bytes) -> str:
    return hashlib.sha256(dados).hexdigest()


def sha_arquivo(caminho: Path) -> str:
    with caminho.open("rb") as fluxo:
        return hashlib.file_digest(fluxo, "sha256").hexdigest()


class SemProva(ValueError):
    """Falta uma coordenada inequívoca da Âncora ou sua verificação falhou."""


@dataclass(frozen=True)
class Coordenada:
    arquivo: str
    membro: str = ""
    unidade: str = "linha"
    posicao: int | str = 1
    comprimento: int = 0


@dataclass(frozen=True)
class Pedido:
    coordenada: Coordenada
    hash_esperado: str = ""
    horario: str = ""
    grupo_sqlite: str = ""
    offset_filebeat: int | None = None
    hash_arquivo_esperado: str = ""


def data_utc(texto: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(texto)
        return dt.astimezone(UTC) if dt.tzinfo else None
    except (TypeError, ValueError):
        return None


def prova_antiga(processados: Path, exemplos: dict[str, ExemploV12]) -> dict:
    registros = {}
    for versao in (
        "piloto-ait-v2",
        "soc-triage-v3",
        "soc-triage-v4",
        "soc-triage-v5",
        "soc-triage-v6",
    ):
        for caminho in sorted((processados / versao / "fontes").glob("*.jsonl")):
            for linha in caminho.read_text().splitlines():
                item = json.loads(linha)
                e = exemplos.get(item.get("id"))
                if e is None or item.get("input") != e.entrada or item.get("group") != e.grupo:
                    continue
                if item.get("lines") and item.get("member"):
                    if e.id in registros and registros[e.id] != item:
                        raise SemProva(f"{e.id}: proveniências históricas conflitantes")
                    registros[e.id] = item
    return registros


def linha(arquivo: str, ref: dict, membro: str | None = None) -> Pedido:
    esperado = next(
        (
            ref[k]
            for k in (
                "sha256_line",
                "native_sha256",
                "sha256_native_line_exact",
                "sha256_native_record",
                "sha256",
            )
            if ref.get(k)
        ),
        "",
    )
    return Pedido(
        Coordenada(
            arquivo, ref.get("member", "") if membro is None else membro, posicao=ref["line"]
        ),
        esperado,
    )


def numeros(texto: str) -> list[int]:
    return [int(n) for n in re.findall(r"\d+", texto)]


def selecionar(x: ExemploV12, antigos, dedale, diarios, correcao) -> list[Pedido]:
    """Traduz coordenadas registradas. Uma lista com várias alternativas exige hora única."""
    bruto = x.nativo_bruto
    ref = x.meta.get("referencias_nativas") or []
    ancora = x.meta.get("ancora", "")
    familia = x.familia
    if x.id == correcao.get("id"):
        if (
            correcao["evidence"] != x.entrada
            or correcao["group"] != x.grupo
            or correcao["incident_id"] != x.incidente
        ):
            raise SemProva("correção com entrada ou grupo divergente da v12")
        ref = correcao["locator"][-1]
        if correcao["anchor"] != f"{ref['member']}:L{ref['line']}":
            raise SemProva("Âncora da correção divergente")
        return [linha(ref["archive"].removeprefix("data/raw/"), ref)]
    if x.meta and x.meta["projecao_sha256"] not in (x.sha256, sha((x.entrada + "\n").encode())):
        raise SemProva("hash da projeção de origem divergente da v12")
    if x.id in antigos:
        item = antigos[x.id]
        # O localizador do split guarda todos os números na ordem do arquivo de curadoria.
        declarado = f"{item['member']} ({', '.join(map(str, item['lines']))})"
        if declarado != x.localizador:
            raise SemProva("coordenadas da versão histórica divergem da v12")
        n = item.get("anchor_line")
        if n is None:
            # No piloto AIT, o sufixo do ID é o hash de grupo, membro e linha da Âncora.
            # A revisão v2 de Santos registrou explicitamente as mudanças posteriores.
            revisada = re.search(r"Âncora da revisão v2: linha (\d+)", item.get("review_notes", ""))
            candidatos = [
                i
                for i in item["lines"]
                if x.id.rsplit("-", 1)[-1] == sha(f"{x.grupo}\0{item['member']}\0{i}".encode())[:12]
            ]
            if len(candidatos) != 1:
                raise SemProva("ID do piloto não identifica uma única linha da versão histórica")
            n = int(revisada[1]) if revisada else candidatos[0]
        if n not in item["lines"]:
            raise SemProva("Âncora histórica fora das linhas citadas")
        horario_v12 = x.alvo.get("normalized_event", {}).get("timestamp") or ""
        if familia == "DED":
            d = dedale.get(x.id, {})
            candidatos = [r for r in d.get("source_lines", []) if r["record"] == n]
            if (
                len(candidatos) != 1
                or d.get("group") != x.grupo
                or d.get("incident") != x.incidente
            ):
                raise SemProva("proveniência DEDALE incompatível com a v12")
            r = candidatos[0]
            if r["timestamp_utc"] != d["anchor_utc"]:
                raise SemProva("registro DEDALE fora da Âncora")
            return [linha("dedale-v2/" + r["archive"], r)]
        if familia == "SG":
            return [
                Pedido(
                    Coordenada("security-gym-v4.1/campaigns_v2.db", unidade="events.id", posicao=n),
                    horario=horario_v12,
                    grupo_sqlite=x.grupo.split("/")[-1],
                )
            ]
        return [
            Pedido(
                Coordenada(f"{x.dataset}/{item['archive']}", item["member"], posicao=n),
                horario=horario_v12,
            )
        ]
    if familia == "OX":
        if isinstance(bruto, str):
            membro, numero = bruto.rsplit(":", 1)
            refs = [r for r in ref if r["member"] == membro and r["line"] == int(numero)]
            if len(refs) != 1:
                raise SemProva("Âncora textual não identifica uma referência")
            a = refs[0]
        else:
            a = bruto["anchor"]
        return [linha("organization-x-v1/organization-x.zip", a)]
    if familia in {"cc", "sg", "sg41-base"}:
        m = re.search(r":\s*([\d, ]+)(?:;|$)", bruto)
        if not m:
            raise SemProva("localizador textual sem posições")
        ancorada = re.search(r"âncora=(\d+)", bruto)
        posicoes = [int(ancorada[1])] if ancorada else numeros(m[1])
        if familia == "cc":
            pacote, membro = bruto.split(":", 1)[0].split("!")
            return [
                Pedido(
                    Coordenada("cyber-czech-v1.0.0/" + pacote, membro, posicao=n), horario=ancora
                )
                for n in posicoes
            ]
        arq = "benign_v4.db.zst" if familia == "sg41-base" else "campaigns_v2.db"
        return [
            Pedido(
                Coordenada("security-gym-v4.1/" + arq, unidade="events.id", posicao=n),
                horario=ancora,
                grupo_sqlite=x.grupo.split("/")[-1] if familia == "sg" else "",
            )
            for n in posicoes
        ]
    if familia == "SG":
        return [
            Pedido(
                Coordenada("security-gym-v4.1/campaigns_v2.db", unidade="events.id", posicao=n),
                bruto["sha256_raw_line"][str(n)],
                horario=ancora,
                grupo_sqlite=x.grupo.split("/")[-1],
            )
            for n in bruto["events"]
        ]
    if familia == "AITHTTP":
        fonte = bruto["source"]
        arquivo = (fonte.get("path") or fonte["archive"]).split("/data/raw/")[-1]
        membro = "" if "path" in fonte else fonte["member"]
        return [
            linha(arquivo, {**r, "line": r["record"]}, membro)
            for r in bruto["members"]
            if data_utc(r["observed_at"]) == data_utc(ancora)
        ]
    if familia.startswith("LAN07-"):
        return [
            Pedido(
                Coordenada(
                    "multisource-lan-v2.0/System_and_service_logs.zip", r["member"], "membro"
                ),
                r["sha256"],
                horario=ancora,
            )
            for r in ref
        ]
    if familia == "EVE" or familia == "LSPR24-U":
        candidatos = [r for r in bruto if data_utc(r["timestamp"]) == data_utc(ancora)]
        return [
            linha("suricata-sample-v4.0.0/release.zip", r)
            if familia == "EVE"
            else linha("locked-shields-2024/eve.log", r, "")
            for r in candidatos
        ]
    if familia in {"RIT4W", "CPTC4", "B2AUTH"}:
        if familia == "B2AUTH":
            n = re.fullmatch(r"auth-ordem.jsonl:L(\d+)", ancora)
            if not n:
                raise SemProva("Âncora sem posição no journal")
            return [
                Pedido(
                    Coordenada(
                        "splunk-bots-v2-prefixo/db_1503549177_1503458015_55-journal.gz",
                        unidade="byte",
                        posicao=r["offset"],
                        comprimento=r["length"],
                    ),
                    r["sha256_native_record"],
                )
                for r in bruto
                if r["line"] == int(n[1])
            ]
        a = bruto["anchor"]
        if a["archive_member"] in diarios:
            arq, membro = diarios[a["archive_member"]], ""
        else:
            # A cópia completa retida é a da etapa nacional, cujo lote conserva o nome do membro.
            if familia != "RIT4W" and "national" not in x.dataset:
                raise SemProva("membro do journal ausente do inventário local")
            arq, membro = "cptc4-rit-2019-national-archive/ids.tgz", a["archive_member"]
        return [
            Pedido(
                Coordenada(
                    arq,
                    membro,
                    "byte",
                    a["journal_uncompressed_byte_offset"],
                    a["journal_uncompressed_byte_length"],
                ),
                a["sha256"],
            )
        ]
    if familia == "RITW":
        a = bruto["anchor"]
        return [
            Pedido(
                Coordenada(
                    "cptc3-rit-network/" + a["member"], unidade="array", posicao=a["record"]
                ),
                a["sha256"],
            )
        ]
    if familia in {"WF", "WFX"}:
        refs = ref or bruto
        return [
            Pedido(
                Coordenada(
                    ("witfoo-precinct6-v2.1.0/" if ref else "witfoo-precinct6-ef20229/")
                    + r["member"],
                    r["org_id"],
                    "artifact_id",
                    r["artifact_id"],
                ),
                r.get("sha256_sanitized_message", ""),
                horario=ancora,
            )
            for r in refs
        ]
    if familia == "MSAS":
        return [
            Pedido(
                Coordenada(
                    "musar-msas/savestore-00.csv", unidade="filebeat", posicao=r["csv_record"]
                ),
                horario=ancora,
                offset_filebeat=r["auth_log_offset"],
                hash_arquivo_esperado=r["member_sha256"],
            )
            # MuSAR ordena o log local por (hora do syslog, offset, registro CSV).
            # O horário de coleta do Filebeat pode empatar para o lote inteiro.
            for r in bruto[-1:]
            if data_utc(r["observed_filebeat"]) == data_utc(ancora)
        ]
    if familia == "AINC09-SL100":
        return [
            Pedido(
                Coordenada("ainception-v1/" + bruto["archive"], bruto["member"], posicao=int(n)),
                h,
                horario=ancora,
            )
            for n, h in bruto["sha256_por_linha"].items()
        ]
    if familia.startswith("L09-") or familia in {"L11-LIB", "L11-HPC"}:
        # O construtor dos lotes ordena os eventos e grava a coordenada da Âncora por último.
        r = bruto["rows"][-1]
        if "logical_row" in r:
            return [
                Pedido(
                    Coordenada("linux-apt-v2/" + r["file"], r["location"], "csv", r["logical_row"]),
                    r["native_sha256"],
                )
            ]
        if "array_index_1_based" in r:
            return [
                Pedido(
                    Coordenada(
                        "cptc-linux-rit/" + r["file"],
                        unidade="array",
                        posicao=r["array_index_1_based"],
                    ),
                    r["native_sha256"],
                )
            ]
        if familia in {"L11-LIB", "L11-HPC"}:
            return [linha(r["archive"].removeprefix("data/raw/"), r, "")]
        arquivo = {
            "L09-AM": "attackmate-eval-v4/lateral_movement_attackmate.zip",
            "L09-CAM": "cam-lds/scenario_7.zip",
            "L09-FOX-AUTH": "ait-lds-v2.1/fox_no-pcaps.zip",
            "L09-FOX-HTTP": "ait-lds-v2.1/fox_no-pcaps.zip",
            "L09-MAWA": "mawa-v1/" + r.get("archive", ""),
        }[familia]
        return [linha(arquivo, r)]
    raise SemProva("localizador sem leitor para a Fonte declarada")


def inventario_diarios(raw: Path) -> dict:
    diarios = {}
    for f in sorted(raw.glob("cptc4-rit-*/recebimento*.json")):
        doc = json.loads(f.read_text())
        entradas = dict(doc.get("additional_journals", {}))
        if doc.get("archive_member"):
            entradas["journal.gz"] = doc
        for nome, info in entradas.items():
            caminho = f.parent / nome
            if caminho.is_file():
                diarios[info["archive_member"]] = caminho.relative_to(raw).as_posix()
    return diarios


def array_json(fluxo):
    """Lê o array de exportações Splunk em blocos, inclusive objetos que cruzam um bloco."""
    leitor = json.JSONDecoder()
    texto = fluxo.read(1)
    if texto != "[":
        raise SemProva("exportação Splunk não é um array")
    texto = ""
    while True:
        texto = texto.lstrip(" \t\r\n,")
        if texto.startswith("]"):
            return
        if texto:
            try:
                valor, fim = leitor.raw_decode(texto)
            except json.JSONDecodeError:
                pass
            else:
                yield valor
                texto = texto[fim:]
                continue
        bloco = fluxo.read(64 * 1024)
        if not bloco:
            raise SemProva("array Splunk incompleto")
        texto += bloco


@contextmanager
def sqlite_leitura(caminho):
    with tempfile.TemporaryDirectory(prefix="localizador-sqlite-") as tmp:
        if caminho.suffix == ".zst":
            temp = Path(tmp) / "fonte.db"
            with temp.open("xb") as destino:
                subprocess.run(["zstd", "-dc", str(caminho)], stdout=destino, check=True)
            caminho = temp
        banco = sqlite3.connect(caminho.as_uri() + "?mode=ro&immutable=1", uri=True)
        try:
            yield banco
        finally:
            banco.close()


def abrir_registros(raw: Path, pedidos: list[Pedido]):
    """Um grupo corresponde ao mesmo arquivo, membro e unidade; lê só o necessário."""
    c = pedidos[0].coordenada
    arquivo = (raw / c.arquivo).resolve()
    if not arquivo.is_relative_to(raw.resolve()) or not arquivo.is_file():
        raise SemProva("arquivo fora da Fonte ou ausente")
    hashes_arquivo = {p.hash_arquivo_esperado for p in pedidos if p.hash_arquivo_esperado}
    if hashes_arquivo and hashes_arquivo != {sha_arquivo(arquivo)}:
        raise SemProva("hash do arquivo de origem divergente")
    posicoes = {p.coordenada.posicao for p in pedidos}
    if c.unidade == "events.id":
        with sqlite_leitura(arquivo) as db:
            colunas = {r[1] for r in db.execute("pragma table_info(events)")}
            campanha = "campaign_id" if "campaign_id" in colunas else "NULL"
            for n in sorted(posicoes):
                rec = db.execute(
                    f"select raw_line,timestamp,{campanha} from events where id=?", (n,)
                ).fetchone()
                if rec:
                    yield n, rec[0].encode(), [rec[1]], rec[2]
        return
    if c.unidade == "artifact_id":
        import pyarrow.parquet as pq

        table = pq.read_table(
            arquivo,
            columns=["artifact_id", "org_id", "event_time", "message_sanitized"],
            filters=[("org_id", "=", c.membro), ("artifact_id", "in", list(posicoes))],
        )
        for r in table.to_pylist():
            mensagem = r["message_sanitized"]
            horarios = [datetime.fromtimestamp(r["event_time"], UTC).isoformat()]
            cabecalho = re.match(
                r"^(?:<\d+>(?:1 )?)?\s*(\d{4}-\d\d-\d\dT[\d:.]+(?:Z|[+-]\d\d:\d\d))", mensagem
            )
            if cabecalho:
                horarios.append(cabecalho[1])
            yield r["artifact_id"], mensagem.encode(), horarios, None
        return
    if c.unidade == "filebeat":
        with arquivo.open(encoding="utf-8-sig", newline="") as f:
            for n, r in enumerate(csv.DictReader(f), 2):
                if n in posicoes:
                    evt = json.loads(r["message"])
                    yield n, evt["message"].encode(), [evt["@timestamp"]], evt["log"]["offset"]
        return
    if c.unidade == "csv":
        with arquivo.open(encoding="utf-8-sig", newline="") as f:
            for n, r in enumerate(csv.reader(f), 1):
                if n not in posicoes:
                    continue
                # A fonte possui cabeçalhos repetidos. O produtor registra a célula do log
                # três colunas antes do valor de localização da linha.
                colunas = [i for i, cell in enumerate(r) if cell == c.membro and i >= 3]
                for col in colunas:
                    yield n, r[col - 3].encode(), [], None
        return
    with _abrir_fluxo(arquivo, c.membro or None) as (fluxo, _):
        if c.unidade == "membro":
            b = fluxo.read()
            yield 1, b, horarios_da_linha(b), None
        elif c.unidade == "byte":
            # No tar completo, o membro é o journal.gz.
            dados = gzip.GzipFile(fileobj=fluxo) if c.membro else fluxo
            for q in sorted({p.coordenada for p in pedidos}, key=lambda q: q.posicao):
                dados.seek(q.posicao)
                yield q.posicao, dados.read(q.comprimento), [], None
        elif c.unidade == "array":
            for n, obj in enumerate(array_json(io.TextIOWrapper(fluxo, encoding="utf-8")), 1):
                if n in posicoes:
                    b = obj["_raw"].encode()
                    tempos = horarios_da_linha(b) + [obj.get("_time", "").replace(" UTC", "+00:00")]
                    yield n, b, tempos, None
                if n >= max(posicoes):
                    break
        else:
            limite = max(posicoes)
            linhas = (
                gzip.GzipFile(fileobj=fluxo)
                if c.arquivo.endswith(".tgz") and c.membro.endswith(".gz")
                else fluxo
            )
            for n, b in enumerate(linhas, 1):
                if n in posicoes:
                    yield n, b, horarios_da_linha(b), None
                if n >= limite:
                    break


def horarios_da_linha(dados):
    texto = dados.decode("utf-8", errors="replace")
    if texto.startswith("{"):
        try:
            obj = json.loads(texto)
            # Fontes JSON guardam o timestamp no cabeçalho do evento; mensagens são Registro.
            obj = obj.get("_source", obj)
            return [obj.get(k) for k in ("@timestamp", "timestamp", "timegenerated") if obj.get(k)]
        except (ValueError, AttributeError):
            return []
    epoch = re.match(r"\S+ (\d{10}) ", texto)
    if epoch:
        return [datetime.fromtimestamp(int(epoch[1]), UTC).isoformat()]
    audit = re.search(r"^type=\w+ msg=audit\(([0-9]+(?:\.[0-9]+)?):", texto)
    if audit:
        return [datetime.fromtimestamp(float(audit[1]), UTC).isoformat()]
    fast = re.match(r"(\d\d/\d\d/\d{4}-[\d:.]+) ", texto)
    if fast:
        return [datetime.strptime(fast[1], "%m/%d/%Y-%H:%M:%S.%f").replace(tzinfo=UTC).isoformat()]
    apache = re.search(r"^[^\[]*\[([\w/:]+ [+-]\d{4})\]", texto)
    if apache:
        return [datetime.strptime(apache[1], "%d/%b/%Y:%H:%M:%S %z").isoformat()]
    return re.findall(r"^\s*(\d{4}-\d\d-\d\dT[\d:.]+(?:Z|[+-]\d\d:\d\d))", texto)


def recuperar(processados: Path, exemplos: dict, ids: list[str]) -> list[dict]:
    raw = processados.parent / "raw"
    antigos = prova_antiga(processados, exemplos)
    ded = processados / "soc-triage-v6/fontes/dedale-proveniencia.json"
    dedale = json.loads(ded.read_text())["cases"] if ded.is_file() else {}
    diarios = inventario_diarios(raw)
    corrigido = processados / "integracao-v10/p637.json"
    correcao = json.loads(corrigido.read_text()) if corrigido.is_file() else {}
    grupos = defaultdict(list)
    saida = {}
    acertos = defaultdict(list)
    falhas = {}
    for id_ in ids:
        x = exemplos[id_]
        linha_saida = {
            "id": id_,
            "grupo": x.grupo,
            "incidente": x.incidente,
            "split": x.split,
            "familia": x.familia,
            "sha256_entrada_v12": x.sha256,
        }
        saida[id_] = linha_saida
        try:
            pedidos = selecionar(x, antigos, dedale, diarios, correcao)
            if not pedidos:
                raise SemProva("nenhuma coordenada no horário da Âncora")
            for p in pedidos:
                c = p.coordenada
                grupos[c.arquivo, c.membro, c.unidade].append((id_, p))
        except SemProva as e:
            falhas[id_] = str(e)
    for _, itens in sorted(grupos.items()):
        consultas = defaultdict(list)
        for id_, p in itens:
            consultas[p.coordenada.posicao].append((id_, p))
        try:
            for n, b, horarios, extra in abrir_registros(raw, [p for _, p in itens]):
                digest = sha(b)
                for id_, p in consultas[n]:
                    if p.horario and (
                        data_utc(p.horario) is None
                        or data_utc(p.horario) not in [data_utc(t) for t in horarios]
                    ):
                        continue
                    if p.hash_esperado and p.hash_esperado not in {
                        digest,
                        sha(b.rstrip(b"\r\n")),
                        sha(b.rstrip(b"\r\n") + b"\n"),
                    }:
                        falhas[id_] = "hash histórico do registro divergente"
                        continue
                    if (
                        p.grupo_sqlite
                        and p.grupo_sqlite != extra
                        or p.offset_filebeat is not None
                        and p.offset_filebeat != extra
                    ):
                        continue
                    acertos[id_].append(
                        {
                            **asdict(p.coordenada),
                            "sha256_bytes_lidos": digest,
                            "sha256_de_origem": p.hash_esperado or None,
                            "horario_conferido": p.horario or None,
                        }
                    )
        except (
            OSError,
            EOFError,
            FonteIndisponivel,
            SemProva,
            sqlite3.Error,
            subprocess.CalledProcessError,
        ) as e:
            for id_, _ in itens:
                falhas[id_] = f"leitura incompleta ({type(e).__name__})"
    for id_, linha_saida in saida.items():
        itens = acertos[id_]
        if exemplos[id_].familia == "SG" and exemplos[id_].lote == "lote-08" and itens:
            # O lote ordena events pelo par (timestamp, id) e escolhe o último deles.
            itens = [max(itens, key=lambda c: c["posicao"])]
        if id_ not in falhas and len(itens) == 1:
            ancora = itens[0]
            prova = (
                "hash_historico_do_registro"
                if ancora["sha256_de_origem"]
                else "coordenada_e_horario"
                if ancora["horario_conferido"]
                else "coordenada_historica"
            )
            linha_saida.update(estado="localizador_verificado", prova=prova, ancora=ancora)
        else:
            motivo = falhas.get(id_) or (
                "Âncora ambígua" if itens else "nenhum registro confere na posição, hash ou horário"
            )
            linha_saida.update(
                estado="perda_de_localizador", motivo=motivo, coincidencias=len(itens)
            )
    return list(saida.values())
