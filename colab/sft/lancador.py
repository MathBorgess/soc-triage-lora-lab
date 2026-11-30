"""Controle local do Colab. Alocação, transferências e consultas têm prazo medido desde o pedido."""

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tarfile
import time
from datetime import UTC, datetime
from pathlib import Path

AQUI = Path(__file__).resolve().parent
REPO = AQUI.parents[1]
LIMITE = {"smoke": 0.49, "run2": 6.0}
RESERVA_STOP = 75


def gravar(pasta, dados):
    arq = pasta / "controle.json"
    tmp = arq.with_suffix(".tmp")
    tmp.write_text(json.dumps(dados, ensure_ascii=False, indent=2) + "\n")
    tmp.replace(arq)


def preparar(sessao, argumentos):
    parser = argparse.ArgumentParser()
    parser.add_argument("modo", choices=LIMITE)
    parser.add_argument("--dados", required=True, type=Path)
    parser.add_argument("--runs", required=True, type=Path)
    parser.add_argument(
        "--preset", type=Path, default=REPO / "configs/mlx/run2_qlora_all_linear.yaml"
    )
    parser.add_argument("--checkpointing", action="store_true")
    a = parser.parse_args(argumentos)
    teto = float(os.environ.get("TETO_UNIDADES", LIMITE[a.modo]))
    if not 0 < teto <= LIMITE[a.modo]:
        raise ValueError(f"TETO_UNIDADES deve estar entre zero (exclusivo) e {LIMITE[a.modo]}.")
    entradas = {
        "dados/train.jsonl": a.dados / "train.jsonl",
        "dados/valid.jsonl": a.dados / "valid.jsonl",
        "presets/" + a.preset.name: a.preset,
        "requirements-hf.txt": AQUI.parent / "requirements-hf.txt",
        **{nome: AQUI / nome for nome in ("na_vm.sh", "00_sft_peft.py", "avaliacao.py")},
    }
    for caminho in (REPO / "src/soc_triage").rglob("*.py"):
        entradas[caminho.relative_to(REPO).as_posix()] = caminho
    if not all(p.is_file() and not p.is_symlink() for p in entradas.values()):
        raise ValueError("Entradas incompletas ou simbólicas no pacote.")
    agora = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    pasta = a.runs.resolve() / f"{agora}-{sessao}"
    pasta.mkdir(parents=True, exist_ok=False)
    revisao = subprocess.run(
        ["git", "-C", str(REPO), "rev-parse", "HEAD"], check=True, text=True, capture_output=True
    ).stdout.strip()
    proveniencia = {
        "revisao_codigo": revisao,
        "sha256_arquivos_enviados": {
            nome: hashlib.sha256(caminho.read_bytes()).hexdigest()
            for nome, caminho in entradas.items()
        },
    }
    (pasta / "proveniencia.json").write_text(json.dumps(proveniencia, indent=2) + "\n")
    with tarfile.open(pasta / "entrada.tar.gz", "w:gz") as pacote:
        for nome, caminho in entradas.items():
            pacote.add(caminho, arcname=nome, recursive=False)
    gravar(
        pasta, {"sessao": sessao, "modo": a.modo, "teto": teto, "checkpointing": a.checkpointing}
    )
    print(pasta)


def cli(*args, prazo=20, entrada=None, verificar=True):
    r = subprocess.run(
        ["colab", *args], text=True, input=entrada, capture_output=True, timeout=prazo, check=False
    )
    if verificar and r.returncode:
        # O CLI pode devolver URLs/credenciais em tracebacks. Ficam fora da saída pública.
        raise RuntimeError(f"colab {args[0]} falhou ({r.returncode})")
    return r


def usage():
    saida = cli("usage", prazo=12).stdout

    def numero(rotulo):
        achado = re.search(rf"^{rotulo}: ([0-9.]+)", saida, re.MULTILINE)
        if not achado:
            raise ValueError("Formato desconhecido em colab usage.")
        valor = float(achado[1])
        if not math.isfinite(valor) or valor < 0:
            raise ValueError("Medição de consumo inválida.")
        return valor

    return {
        "saldo": numero("Current balance"),
        "taxa": numero("Usage rate"),
        "ativas": numero("Active assignments"),
    }


def restante(c, reserva=RESERVA_STOP):
    return c["fim"] - time.monotonic() - reserva


def prazo(c, maximo, reserva=RESERVA_STOP):
    disponivel = restante(c, reserva)
    if disponivel < 1:
        raise TimeoutError("Reserva para baixar resultados e encerrar a L4 atingida.")
    return min(maximo, disponivel)


def remoto(c, comando, limite=20):
    t = prazo(c, limite)
    return cli(
        "exec",
        "-s",
        c["sessao"],
        "--timeout",
        str(max(1, int(t) - 2)),
        prazo=t,
        entrada=comando + "\n",
    )


def sessoes():
    saida = cli("sessions", prazo=8).stdout
    return {
        endpoint: nome
        for nome, endpoint in re.findall(
            r"^\[([^\]]+)\]\s+(\S+)\s+\| Hardware:", saida, re.MULTILINE
        )
    }


def alocar(pasta, c):
    for tentativa in range(1, 4):
        antes = usage()
        if antes["saldo"] < c["teto"]:
            raise ValueError("Saldo do plano insuficiente para o teto solicitado.")
        c["sessoes_antes"] = list(sessoes())
        inicio = time.monotonic()
        # A medição seguinte substitui a tarifa histórica assim que a alocação responde.
        c.update(antes=antes, inicio=inicio, fim=inicio + c["teto"] * 3600 / 2.33, pedido=True)
        gravar(pasta, c)
        r = cli("new", "-s", c["sessao"], "--gpu", "L4", prazo=prazo(c, 45), verificar=False)
        if not r.returncode:
            c["alocada"] = True
            gravar(pasta, c)
            print("L4 alocada pelo CLI.", flush=True)
            atuais = sessoes()
            c["endpoint"] = next((e for e, n in atuais.items() if n == c["sessao"]), None)
            depois = usage()
            if depois["ativas"] == antes["ativas"] + 1:
                taxa = depois["taxa"] - antes["taxa"]
            else:
                taxa = depois["taxa"]
            if taxa <= 0:
                raise ValueError("Tarifa da L4 indisponível.")
            c.update(taxa=taxa, fim=inicio + c["teto"] * 3600 / (max(taxa, 2.33) + 0.01))
            gravar(pasta, c)
            return
        if "503" not in (r.stderr + r.stdout):
            raise RuntimeError(
                "O Colab recusou a alocação: "
                + (r.stdout + r.stderr).strip().splitlines()[-1][:240]
            )
        if set(sessoes()) - set(c["sessoes_antes"]):
            raise RuntimeError("Alocação incerta após a recusa. Conferir sessões.")
        c["pedido"] = False
        gravar(pasta, c)
        print(f"L4 indisponível (503), tentativa {tentativa}/3.", flush=True)
        if tentativa < 3:
            time.sleep(25 * tentativa)
    raise RuntimeError("Três recusas de capacidade 503.")


def executar(pasta, c):
    alocar(pasta, c)
    # Se o Mac perder a conexão ou dormir, a VM também conhece o próprio prazo.
    # A margem inclui a latência da consulta que instala o temporizador.
    segundos = max(1, int(restante(c, 30)))
    remoto(
        c,
        "import threading, os\nfrom google.colab import runtime\n"
        "assert os.environ.get('TBE_RUNTIME_ADDR'), 'Gestão de runtime indisponível'\n"
        f"_fim_sft = threading.Timer({segundos}, runtime.unassign)\n"
        "_fim_sft.daemon = True\n_fim_sft.start()",
    )
    cli(
        "upload",
        "-s",
        c["sessao"],
        str(pasta / "entrada.tar.gz"),
        "/content/entrada.tar.gz",
        prazo=prazo(c, 60),
    )
    opcoes = " --checkpointing" if c["checkpointing"] else ""
    comando = (
        "!mkdir -p /content/sft && tar -xzf /content/entrada.tar.gz -C /content/sft && "
        f"(cd /content/sft && setsid nohup bash na_vm.sh {c['modo']}{opcoes} "
        ">>/content/sft/vm.log 2>&1 </dev/null &)"
    )
    try:
        remoto(c, comando)
    except (TimeoutError, subprocess.TimeoutExpired, RuntimeError):
        pass  # O disparo pode ter ocorrido. A trava remota torna a repetição idempotente.
    inicio = time.monotonic()
    repetido = False
    falhas = 0
    anterior = None
    while restante(c) > 20:
        try:
            resp = remoto(
                c,
                "!cd /content/sft && (test ! -f retorno || sed 's/^/SFT_RC=/' retorno); test ! -f /content/sft/etapa || sed 's/^/SFT_ETAPA=/' /content/sft/etapa",
            )
            falhas = 0
            rc = re.search(r"SFT_RC=(\d+)", resp.stdout)
            etapa = re.search(r"SFT_ETAPA=(\w+)", resp.stdout)
            if rc:
                c["retorno"] = int(rc[1])
                gravar(pasta, c)
                if c["retorno"]:
                    raise ValueError(f"Treinador terminou com código {c['retorno']}.")
                return
            if etapa and etapa[1] != anterior:
                anterior = etapa[1]
                print("Na L4:", anterior, flush=True)
            if not etapa and time.monotonic() - inicio > 20 and not repetido:
                repetido = True
                remoto(c, comando)
        except (subprocess.TimeoutExpired, RuntimeError):
            falhas += 1
            if falhas >= 5:
                raise RuntimeError("Cinco consultas consecutivas à VM falharam.") from None
        time.sleep(min(12, max(0, restante(c) - 18)))
    raise TimeoutError("Teto de unidades interrompeu o trabalho na L4.")


def baixar(pasta, c, origem, nome, maximo=25):
    destino = pasta / nome
    tmp = destino.with_suffix(destino.suffix + ".parcial")
    r = cli(
        "download",
        "-s",
        c["sessao"],
        "/content/sft/" + origem,
        str(tmp),
        prazo=prazo(c, maximo, RESERVA_STOP - 12),
        verificar=False,
    )
    if not r.returncode and tmp.is_file():
        tmp.replace(destino)
        return True
    return False


def recolher(pasta, c):
    obrigatorios = ("metricas.json", "config-efetiva.json", "predicoes-valid.jsonl")
    # Sempre tente o diagnóstico primeiro se o treino foi interrompido.
    ordem = [
        "vm.log",
        "etapa",
        *("saida/" + n for n in obrigatorios),
        "saida/treino-metricas.jsonl",
    ]
    for origem in ordem:
        baixar(pasta, c, origem, Path(origem).name, 8)
    sucesso = c.get("retorno") == 0
    if sucesso and not all((pasta / n).is_file() for n in obrigatorios):
        raise RuntimeError("Métricas, configuração ou predições ausentes.")
    if not baixar(pasta, c, "partes.txt", "partes.txt") or not baixar(
        pasta, c, "adaptadores.sha256", "adaptadores.sha256"
    ):
        if sucesso:
            raise RuntimeError("Manifesto do adaptador ausente.")
        return
    partes = (pasta / "partes.txt").read_text().splitlines()
    if not partes or partes != [f"adaptador-parte-{i:04d}" for i in range(len(partes))]:
        raise ValueError("Sequência inválida no manifesto de partes.")
    esperado = (pasta / "adaptadores.sha256").read_text().split()[0]
    arquivo = pasta / "adaptadores.tar.gz.parcial"
    digest = hashlib.sha256()
    with arquivo.open("xb") as reunido:
        for parte in partes:
            if not baixar(pasta, c, parte, parte, 30):
                raise RuntimeError("Parte ausente do adaptador.")
            caminho = pasta / parte
            dados = caminho.read_bytes()
            digest.update(dados)
            reunido.write(dados)
            caminho.unlink()
    if digest.hexdigest() != esperado:
        raise ValueError("SHA-256 dos adaptadores divergiu no download.")
    arquivo.rename(pasta / "adaptadores.tar.gz")


def encerrar(pasta, c):
    try:
        if c.get("alocada"):
            recolher(pasta, c)
    finally:
        if c.get("pedido"):
            # Um timeout durante 'new' também pode ter criado a sessão nomeada no servidor.
            parado = False
            for _ in range(3):
                try:
                    r = cli("stop", "-s", c["sessao"], prazo=10, verificar=False)
                    atuais = sessoes()
                    resposta = "Session terminated" in r.stdout
                    if c.get("endpoint"):
                        ausente = c["endpoint"] not in atuais
                    else:
                        ausente = not (set(atuais) - set(c["sessoes_antes"]))
                    if not r.returncode and ausente and (resposta or not c.get("alocada")):
                        parado = True
                        break
                except (RuntimeError, subprocess.TimeoutExpired):
                    continue
            if not parado:
                raise RuntimeError("Encerramento da L4 sem confirmação.")
            c["stop_confirmado"] = True
            c["instante_stop"] = time.monotonic()
            gravar(pasta, c)
        if "antes" in c:
            fim = usage()
            c["uso_conta_unidades"] = round(c["antes"]["saldo"] - fim["saldo"], 2)
            if c.get("alocada") and c.get("taxa"):
                c["estimativa_sessao_unidades"] = round(
                    c["taxa"] * (c["instante_stop"] - c["inicio"]) / 3600, 3
                )
            print(
                "Variação do saldo da conta durante a tentativa:",
                c["uso_conta_unidades"],
                flush=True,
            )
        gravar(pasta, c)


if __name__ == "__main__":
    try:
        acao = sys.argv[1]
        if acao == "preparar":
            preparar(sys.argv[2], sys.argv[3:])
        else:
            pasta = Path(sys.argv[2])
            controle = json.loads((pasta / "controle.json").read_text())
            if acao == "executar":
                executar(pasta, controle)
            elif acao == "encerrar":
                encerrar(pasta, controle)
            else:
                raise ValueError("Ação inválida.")
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as erro:
        sys.exit(str(erro))
