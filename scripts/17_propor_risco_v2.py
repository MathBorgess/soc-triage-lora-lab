"""Prepara propostas de Risco de falso positivo para revisão, sem aplicar decisões."""

import argparse
import csv
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

PRIVILEGIADA = r"(?:root|admin(?:istrator)?|postgres|mysql|oracle|backup|ansible|deploy|jenkins)"
SESSAO_PRIVILEGIADA = re.compile(
    rf"(?:Accepted (?:password|publickey|keyboard-interactive[^ ]*) for |session opened for user )({PRIVILEGIADA})\b",
    re.IGNORECASE,
)
HTTP = re.compile(r'"(GET|HEAD|POST|PUT|PATCH|DELETE|OPTIONS) ([^ ]+) HTTP/[\d.]+" (\d{3})\b')
ADMIN_HTTP = re.compile(
    r"/(phpmyadmin|wp-admin|jenkins|manager/html|webmin|kibana|grafana)(?:/|$)", re.IGNORECASE
)
ESTATICO = re.compile(r"\.(?:ico|css|js|woff2?|ttf|png|gif|jpe?g|svg)$", re.IGNORECASE)


def proposta(modalidade, linhas):
    # Só o Registro entra aqui. Veredito, severidade, risco de ensaio e split não influem na regra.
    candidatos = []
    for i, texto in enumerate(linhas, 1):
        if modalidade == "linux_auth":
            match = SESSAO_PRIVILEGIADA.search(texto)
            if match:
                return (
                    "high",
                    i,
                    match.group(),
                    "Sessão de uma conta privilegiada ou de serviço estabelecida. Uma contenção da conta pode interromper manutenção ou automação legítima.",
                )
            if re.search(r"\bsudo(?:\[\d+\])?:.*\bUSER=root\b.*\bCOMMAND=", texto):
                return (
                    "high",
                    i,
                    "sudo / USER=root / COMMAND",
                    "Execução registrada com privilégio de root. Suspender a identidade durante uma operação legítima pode interromper administração do host.",
                )
            if re.search(
                r"Accepted (password|publickey)|session opened for user", texto, re.IGNORECASE
            ):
                candidatos.append(
                    (
                        "medium",
                        i,
                        "autenticação aceita ou sessão aberta",
                        "Uma contenção pode retirar o acesso de uma conta em uso. O Registro não estabelece função crítica ou alcance compartilhado.",
                    )
                )
            elif re.search(r"invalid user|user unknown", texto, re.IGNORECASE):
                candidatos.append(
                    (
                        "low",
                        i,
                        "identidade informada como inválida",
                        "Uma investigação limitada a esta tentativa recusada tem baixo impacto direto sobre uma conta ativa. Bloquear também o endereço de origem exigiria revisar a proposta.",
                    )
                )
        elif modalidade == "apache":
            m = HTTP.search(texto)
            if not m:
                continue
            metodo, caminho, status = m.groups()
            caminho = caminho.split("?", 1)[0]
            status = int(status)
            admin = ADMIN_HTTP.search(caminho)
            if admin and 200 <= status < 300 and metodo in ("POST", "PUT", "PATCH", "DELETE"):
                return (
                    "high",
                    i,
                    f"{metodo} /{admin[1]} (…) HTTP {status}",
                    "A aplicação aceitou uma operação de escrita em interface administrativa. Uma contenção do acesso pode interromper uma mudança legítima de serviço.",
                )
            if metodo in ("POST", "PUT", "PATCH", "DELETE") or admin:
                candidatos.append(
                    (
                        "medium",
                        i,
                        f"{metodo} HTTP {status}",
                        "Há uma operação de aplicação ou um caminho de administração. Interromper o cliente pode afetar trabalho legítimo, mas o Registro não demonstra dependência crítica.",
                    )
                )
            elif metodo in ("GET", "HEAD") and ESTATICO.search(caminho):
                candidatos.append(
                    (
                        "low",
                        i,
                        f"{metodo} de recurso estático / HTTP {status}",
                        "Uma resposta limitada ao acesso a um recurso estático tem impacto localizado. O Registro não justifica extrapolar para o bloqueio de um serviço inteiro.",
                    )
                )
        elif modalidade == "suricata":
            try:
                e = json.loads(texto)
            except ValueError:
                continue
            if not isinstance(e, dict):
                continue
            proto = str(e.get("app_proto") or e.get("event_type", "")).lower()
            if proto in ("krb5", "kerberos", "ldap", "ldaps", "dhcp"):
                candidatos.append(
                    (
                        "high",
                        i,
                        f"protocolo {proto}",
                        "O fluxo observa um protocolo de identidade ou configuração de rede. Uma contenção no serviço pode interferir com autenticação ou conectividade de outros clientes.",
                    )
                )
            elif proto in ("dns", "smb", "rdp", "ssh", "nfs", "smtp", "tls", "http"):
                candidatos.append(
                    (
                        "medium",
                        i,
                        f"protocolo {proto}",
                        "Uma contenção pode afetar clientes legítimos deste serviço. O Registro não comprova função central, redundância ou número de dependentes.",
                    )
                )
    for nivel in ("high", "medium"):
        for item in candidatos:
            if item[0] == nivel:
                return item
    # A afirmação de baixo dano requer que a janela inteira sustente o alcance limitado.
    if candidatos and len(candidatos) == len(linhas):
        return candidatos[-1]
    return (
        "medium",
        len(linhas),
        "Âncora do Registro",
        "O Registro permite localizar o evento, mas não demonstra o alcance de uma contenção. Proposta provisória para impacto operacional incerto; confirmar papel do ativo e da identidade.",
    )


def gerar(reprojecao, simulacao, saida):
    entrada = reprojecao / "recortes.jsonl"
    recortes = [json.loads(l) for l in entrada.read_bytes().splitlines()]
    simulados = {
        json.loads(l)["id"]
        for s in ("train", "valid", "test")
        for l in (simulacao / f"{s}.jsonl").read_bytes().splitlines()
    }
    propostas = []
    for row in recortes:
        registros = [v for k, v in row["recorte"]["linhas"] if k == "registro"]
        if not registros:
            raise ValueError(f"Registro vazio para {row['id']}")
        nivel, indice, evidencia, motivo = proposta(row["modalidade"], registros)
        situacao = "alvo_de_ensaio" if row["id"] in simulados else row["estado"]
        propostas.append(
            {
                "id": row["id"],
                "split": row["split"],
                "grupo": row["grupo"],
                "modalidade": row["modalidade"],
                "situacao": situacao,
                "hash_recorte": row["hash_recorte"],
                "proposta_risco": nivel,
                "linha_no_registro": indice,
                "sinal_observado": evidencia,
                "justificativa_do_dano": motivo,
                "risco_decidido": "",
                "nota_do_responsavel": "",
            }
        )
    if len({r["id"] for r in propostas}) != len(propostas):
        raise ValueError("IDs duplicados na reprojeção")
    saida.mkdir(mode=0o700, parents=True, exist_ok=False)
    contagens = {}
    arquivos = {}
    for split in sorted({r["split"] for r in propostas}):
        linhas = [r for r in propostas if r["split"] == split]
        arquivo = saida / f"propostas-{split}.csv"
        with arquivo.open("x", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(linhas[0]))
            writer.writeheader()
            writer.writerows(linhas)
        contagens[split] = dict(Counter(r["proposta_risco"] for r in linhas))
        arquivos[arquivo.name] = hashlib.sha256(arquivo.read_bytes()).hexdigest()
    manifesto = {
        "estado": "propostas_para_revisao_humana",
        "criterio": "Dano de tratar como hostil um Recorte legítimo",
        "sha256_reprojecao": hashlib.sha256(entrada.read_bytes()).hexdigest(),
        "recortes": len(propostas),
        "contagens": contagens,
        "sha256_propostas": arquivos,
        "situacoes": dict(Counter(r["situacao"] for r in propostas)),
    }
    (saida / "manifesto.json").write_text(
        json.dumps(manifesto, ensure_ascii=False, indent=2) + "\n"
    )
    return manifesto


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for nome in ("reprojecao", "simulacao", "saida"):
        parser.add_argument(f"--{nome}", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(gerar(args.reprojecao, args.simulacao, args.saida), ensure_ascii=False))
