"""Controle local do Colab. Alocação, transferências e consultas têm prazo medido desde o pedido."""

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

AQUI = Path(__file__).resolve().parent
REPO = AQUI.parents[1]
LIMITE = {
    "smoke": 0.49,
    "run2": 6.0,
    "run0": 2.0,
    "run2-bf16": 2.0,
    "recuperar-bf16": 1.22,
    "dapo-smoke": 1.5,
    "aquecimento-dapo": None,
}
AVALIACOES = {"run0", "run2-bf16", "recuperar-bf16"}
ARQUIVOS_ORIGINAL = ("adapter_config.json", "adapter_model.safetensors")
RESULTADOS = ("metricas.json", "config-efetiva.json", "predicoes-valid.jsonl")
ARQUIVOS_AQUECIMENTO = (
    "config-efetiva.json",
    "metricas.json",
    "adaptador/adapter_config.json",
    "adaptador/adapter_model.safetensors",
)
RESERVA_STOP = 75
INTERVALO_SALDO = 20
CONSULTA_SALDO = 12
# Margem de planejamento: no smoke a conta debitou mais 0,19 unidade entre a
# saída do worker e a conferência do arquivo. O saldo tem resolução de 0,01.
MARGEM_DEBITO_L4 = 0.20
RESERVA_TRANSFERENCIA = 45


def gravar(pasta, dados):
    arq = pasta / "controle.json"
    tmp = arq.with_suffix(".tmp")
    tmp.write_text(json.dumps(dados, ensure_ascii=False, indent=2) + "\n")
    tmp.replace(arq)


def hash_arquivo(caminho):
    with caminho.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def origem_run2(pasta, valid, preset):
    controle = json.loads((pasta / "controle.json").read_text())
    config = json.loads((pasta / "config-efetiva.json").read_text())
    metricas = json.loads((pasta / "metricas.json").read_text())
    remoto = controle.get("remoto", "")
    if (
        controle.get("modo") != "run2"
        or controle.get("retorno") != 0
        or not all(
            controle.get(k)
            for k in ("anexada", "processos_encerrados", "sessao_preservada", "endpoint")
        )
        or controle.get("stop_confirmado")
        or not re.fullmatch(r"/content/sft-run2-[0-9a-f]{12}", remoto)
        or config.get("modo") != "run2"
        or config.get("etapa") != "concluido"
        or config.get("treino", {}).get("updates") != 125
        or metricas.get("valid", {}).get("examples") != 177
    ):
        raise ValueError("Origem do Run 2 incompleta ou sem sessão preservada.")
    with (pasta / "predicoes-valid.jsonl").open("rb") as f:
        if sum(1 for linha in f if linha.strip()) != 177:
            raise ValueError("Predições incompletas na origem do Run 2.")
    for caminho in (valid, preset):
        if config["sha256"].get(caminho.name) != hash_arquivo(caminho):
            raise ValueError("O preset e a validação devem ser os usados no Run 2.")
    arq = pasta / "adaptadores.tar.gz"
    manifesto = (pasta / "adaptadores.sha256").read_text().strip()
    esperado = re.fullmatch(r"([a-f0-9]{64})\s+adaptadores\.tar\.gz", manifesto)
    if not esperado or hash_arquivo(arq) != esperado[1]:
        raise ValueError("SHA-256 do arquivo de adaptadores da origem divergiu.")
    nomes = {f"adaptadores/original/{nome}": nome for nome in ARQUIVOS_ORIGINAL}
    hashes = {}
    # Releia apenas os membros de nomes fixos, sem extrair o arquivo no disco.
    with tarfile.open(arq, "r|gz") as pacote:
        for membro in pacote:
            nome = nomes.get(membro.name)
            if nome:
                if nome in hashes or not membro.isfile() or not membro.size:
                    raise ValueError("Membro do adaptador convertido inválido ou duplicado.")
                with pacote.extractfile(membro) as f:
                    hashes[nome] = hashlib.file_digest(f, "sha256").hexdigest()
    if hashes.keys() != set(ARQUIVOS_ORIGINAL):
        raise ValueError("Pesos ou configuração do adaptador convertido ausentes.")
    return controle["endpoint"], {
        "remoto": remoto,
        "sha256_tar": esperado[1],
        "sha256_arquivos": hashes,
    }


def conferir_adaptador_na_vm(manifesto, raiz=Path("/content")):
    """A raiz da VM é fixa no executável. O teste usa um diretório temporário."""
    origem = json.loads(manifesto.read_text())
    remoto = origem.get("remoto", "")
    if not re.fullmatch(r"/content/sft-run2-[0-9a-f]{12}", remoto):
        raise ValueError("Caminho remoto do Run 2 inválido.")
    pasta = raiz / Path(remoto).name / "saida/adaptadores/original"
    hashes = origem["sha256_arquivos"]
    if pasta.resolve(strict=True) != pasta or set(hashes) != set(ARQUIVOS_ORIGINAL):
        raise ValueError("Diretório remoto ou manifesto do adaptador inválido.")
    for nome in ARQUIVOS_ORIGINAL:
        arq = pasta / nome
        if arq.is_symlink() or not arq.is_file() or hash_arquivo(arq) != hashes[nome]:
            raise ValueError(f"Arquivo do adaptador divergiu na VM: {nome}.")
    return pasta


def recuperacao_local(acao, *caminhos):
    # A pontuação usa a mesma versão das dependências de avaliação do laboratório.
    subprocess.run(
        [
            "uv",
            "run",
            "--frozen",
            "--project",
            str(REPO),
            "python",
            str(AQUI / "recuperacao.py"),
            acao,
            *map(str, caminhos),
        ],
        check=True,
    )


def preparar(sessao, argumentos):
    parser = argparse.ArgumentParser()
    parser.add_argument("modo", choices=LIMITE)
    parser.add_argument("--dados", type=Path)
    parser.add_argument(
        "--episodios", type=Path, help="Arquivo treino-aprovado.jsonl para DAPO após SFT."
    )
    parser.add_argument("--runs", required=True, type=Path)
    parser.add_argument(
        "--preset", type=Path, default=REPO / "configs/mlx/run2_qlora_all_linear.yaml"
    )
    parser.add_argument("--origem-run2", type=Path)
    parser.add_argument("--origem-aquecimento", type=Path)
    parser.add_argument("--recuperado", type=Path)
    parser.add_argument("--checkpointing", action="store_true")
    parser.add_argument("--sessao-existente")
    parser.add_argument("--config-colab", type=Path)
    parser.add_argument("--preservar-sessao", action="store_true")
    a = parser.parse_args(argumentos)
    if (a.modo == "recuperar-bf16") != (a.recuperado is not None):
        parser.error("--recuperado é obrigatório e exclusivo de recuperar-bf16")
    aquecimento = a.modo == "aquecimento-dapo"
    retomada = a.origem_aquecimento is not None
    if retomada and (a.modo != "dapo-smoke" or a.dados is None):
        parser.error("--origem-aquecimento exige dapo-smoke com --dados do treino aprovado.")
    if (
        aquecimento
        and a.preset.resolve() != (REPO / "configs/mlx/run2_qlora_all_linear.yaml").resolve()
    ):
        parser.error("O aquecimento usa o snapshot E4B fixado no preset original.")
    if bool(a.episodios) != aquecimento:
        parser.error("--episodios é obrigatório e exclusivo do aquecimento-dapo")
    if aquecimento and (a.dados is None or not os.environ.get("TETO_UNIDADES")):
        parser.error("O aquecimento exige --dados e TETO_UNIDADES explícito para as duas etapas.")
    if a.modo == "dapo-smoke" or aquecimento:
        if not a.sessao_existente or a.checkpointing:
            parser.error("O smoke DAPO usa a sessão L4 existente e a receita do worker de RL")
    elif a.dados is None:
        parser.error("--dados é obrigatório para a ablação")
    if (a.modo == "run2-bf16") != (a.origem_run2 is not None):
        parser.error("--origem-run2 é obrigatório e exclusivo de run2-bf16")
    if a.modo in AVALIACOES:
        if a.modo != "recuperar-bf16" and not a.sessao_existente:
            parser.error("A avaliação exige a mesma sessão existente do Run 2")
        if a.checkpointing:
            parser.error("--checkpointing é uma opção de treino")
    if bool(a.sessao_existente) != bool(a.config_colab):
        parser.error("--sessao-existente e --config-colab devem ser usados juntos")
    if a.preservar_sessao and not a.sessao_existente:
        parser.error("--preservar-sessao exige uma sessão existente")
    if a.config_colab and not a.config_colab.is_file():
        parser.error("O arquivo de configuração do alias é necessário")
    teto = float(os.environ.get("TETO_UNIDADES", LIMITE[a.modo]))
    if (
        not math.isfinite(teto)
        or teto <= 0
        or (LIMITE[a.modo] is not None and teto > LIMITE[a.modo])
    ):
        raise ValueError(f"TETO_UNIDADES deve estar entre zero (exclusivo) e {LIMITE[a.modo]}.")
    entradas = {
        "presets/" + a.preset.name: a.preset,
        "requirements-hf.txt": AQUI.parent / "requirements-hf.txt",
        **{nome: AQUI / nome for nome in ("na_vm.sh", "00_sft_peft.py", "avaliacao.py")},
    }
    if a.modo == "dapo-smoke" or aquecimento:
        entradas["colab/00_teste_de_encaixe.py"] = AQUI.parent / "00_teste_de_encaixe.py"
        worker = AQUI.parent / "rl" / "00_smoke_dapo.py"
        entradas["colab/rl/00_smoke_dapo.py"] = worker
        for arquivo in worker.parent.glob("*.py"):
            entradas["colab/rl/" + arquivo.name] = arquivo
        if aquecimento:
            sys.path.insert(0, str(REPO / "src"))
            from soc_triage.guardiao.treino_oficial import SHA_EPISODIOS, ler_treino

            entradas.update(
                {
                    "dados/train.jsonl": a.dados / "train.jsonl",
                    "dados/manifesto.json": a.dados / "manifesto.json",
                    "dados/treino-aprovado.jsonl": a.episodios,
                    "colab/sft/aquecimento_v2.py": AQUI / "aquecimento_v2.py",
                }
            )
            if (
                a.episodios.name != "treino-aprovado.jsonl"
                or a.episodios.is_symlink()
                or hash_arquivo(a.episodios) != SHA_EPISODIOS
            ):
                raise ValueError("Episódios diferentes da seleção privada aprovada.")
            ler_treino(entradas["dados/train.jsonl"], entradas["dados/manifesto.json"])
            for raiz in (REPO, a.runs.resolve(), *a.runs.resolve().parents):
                if (raiz / ".git").exists() and a.runs.resolve().is_relative_to(raiz):
                    ignorado = subprocess.run(
                        [
                            "git",
                            "-C",
                            str(raiz),
                            "check-ignore",
                            "-q",
                            "--",
                            str(a.runs.resolve() / "rodada"),
                        ],
                        check=False,
                    )
                    if ignorado.returncode:
                        raise ValueError("A pasta de artefatos privados precisa ficar fora do Git.")
                    break
        elif a.dados is not None:
            entradas["dados/treino-aprovado.jsonl"] = a.dados / "treino-aprovado.jsonl"
        if retomada:
            sys.path.insert(0, str(REPO / "src"))
            from soc_triage.guardiao.treino_oficial import SHA_EPISODIOS

            if hash_arquivo(entradas["dados/treino-aprovado.jsonl"]) != SHA_EPISODIOS:
                raise ValueError("Episódios diferentes da seleção privada aprovada.")
            conferir_arquivos_aquecimento(a.origem_aquecimento)
            entradas["colab/sft/aquecimento_v2.py"] = AQUI / "aquecimento_v2.py"
            for nome in ARQUIVOS_AQUECIMENTO:
                entradas["aquecimento-recolhido/" + nome] = a.origem_aquecimento / nome
    else:
        entradas["dados/valid.jsonl"] = a.dados / "valid.jsonl"
        if a.modo not in AVALIACOES:
            entradas["dados/train.jsonl"] = a.dados / "train.jsonl"
    for caminho in (REPO / "src/soc_triage").rglob("*.py"):
        entradas[caminho.relative_to(REPO).as_posix()] = caminho
    if not all(p.is_file() and not p.is_symlink() for p in entradas.values()):
        raise ValueError("Entradas incompletas ou simbólicas no pacote.")
    endpoint_origem = None
    if a.origem_run2:
        endpoint_origem, origem = origem_run2(
            a.origem_run2, entradas["dados/valid.jsonl"], a.preset
        )
    agora = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    pasta = a.runs.resolve() / f"{agora}-{sessao}"
    pasta.mkdir(parents=True, exist_ok=False)
    if a.recuperado:
        recuperacao_local("preparar", a.recuperado, entradas["dados/valid.jsonl"], a.preset, pasta)
        entradas["plano-recuperacao.json"] = pasta / "plano-recuperacao.json"
        entradas["recuperacao.py"] = AQUI / "recuperacao.py"
    if a.origem_run2:
        manifesto = pasta / "origem-adaptador.json"
        manifesto.write_text(json.dumps(origem, indent=2) + "\n")
        entradas[manifesto.name] = manifesto
        entradas["lancador.py"] = Path(__file__).resolve()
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
        pasta,
        {
            "endpoint_origem_run2": endpoint_origem,
            "valid_local": str((a.dados / "valid.jsonl").resolve()) if a.recuperado else None,
            "sessao": a.sessao_existente or sessao,
            "modo": a.modo,
            "teto": teto,
            "checkpointing": a.checkpointing,
            "existente": bool(a.sessao_existente),
            "remoto": "/content/" + sessao if a.sessao_existente else "/content/sft",
            "preservar": a.preservar_sessao,
            "retomada_aquecimento": retomada,
            "sha256_pacote": hash_arquivo(pasta / "entrada.tar.gz")
            if aquecimento or retomada
            else None,
            "config_colab": str(a.config_colab.resolve()) if a.config_colab else None,
        },
    )
    print(pasta)


def comando_cli(c, *args):
    config = ["--config", c["config_colab"]] if c.get("config_colab") else []
    return ["colab", *config, *args]


def cli(c, *args, prazo=20, entrada=None, verificar=True):
    r = subprocess.run(
        comando_cli(c, *args),
        text=True,
        input=entrada,
        capture_output=True,
        timeout=prazo,
        check=False,
    )
    if verificar and r.returncode:
        # O CLI pode devolver URLs/credenciais em tracebacks. Ficam fora da saída pública.
        raise RuntimeError(f"colab {args[0]} falhou ({r.returncode})")
    return r


def usage(c, limite=CONSULTA_SALDO):
    saida = cli(c, "usage", prazo=limite).stdout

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


def atualizar_orcamento(c, leitura, instante):
    """A conta pode incluir outras sessões e receber créditos durante o trabalho."""
    anterior = c.get("monitor_saldo", {})
    referencia = anterior.get("saldo_anterior", c["antes"]["saldo"])
    queda = max(0.0, round(referencia - leitura["saldo"], 2))
    quedas = round(anterior.get("quedas_observadas", 0) + queda, 2)
    maior = max(anterior.get("maior_queda", 0), queda)
    taxa = max(c["taxa"], leitura["taxa"])
    disponivel = min(leitura["saldo"], c["teto"] - quedas)
    # Não estenda o prazo original se o saldo aumentar ou a tarifa diminuir.
    # Este prazo máximo continua valendo para a transferência e o stop.
    c["fim"] = min(c["fim"], instante + max(0, disponivel) * 3600 / taxa)
    # O tamanho do salto só é uma margem. Não o some ao consumo temporal nem
    # à queda efetivamente observada. Com zero lançamentos observados, o prazo
    # temporal ainda protege o início de uma rodada curta.
    margem = max(MARGEM_DEBITO_L4, maior) if quedas else 0.0
    reserva_s = RESERVA_STOP + RESERVA_TRANSFERENCIA + INTERVALO_SALDO + CONSULTA_SALDO
    c["monitor_saldo"] = {
        "saldo_anterior": leitura["saldo"],
        "variacao_liquida": round(c["antes"]["saldo"] - leitura["saldo"], 2),
        "quedas_observadas": quedas,
        "maior_queda": maior,
        "margem_debito": margem,
        "taxa_conta": leitura["taxa"],
        "instante": instante,
        "leituras": anterior.get("leituras", 0) + 1,
    }
    return disponivel <= 0 or (quedas > 0 and disponivel <= margem + reserva_s * taxa / 3600)


def monitorar_orcamento(pasta, c):
    agora = time.monotonic()
    if agora < c.get("proxima_consulta_saldo", -1):
        return
    c["proxima_consulta_saldo"] = agora + INTERVALO_SALDO
    limite = prazo(c, CONSULTA_SALDO)
    try:
        leitura = usage(c, limite)
    except (RuntimeError, ValueError, subprocess.TimeoutExpired):
        c["falhas_consulta_saldo"] = c.get("falhas_consulta_saldo", 0) + 1
        gravar(pasta, c)
        if c["falhas_consulta_saldo"] >= 2:
            raise TimeoutError(
                "Saldo da conta indisponível em duas consultas. Encerrando a rodada."
            ) from None
        return
    c["falhas_consulta_saldo"] = 0
    interromper = atualizar_orcamento(c, leitura, agora)
    gravar(pasta, c)
    if interromper:
        raise TimeoutError("A queda observada do saldo atingiu a reserva para recolher e encerrar.")


def restante(c, reserva=RESERVA_STOP):
    return c["fim"] - time.monotonic() - reserva


def prazo(c, maximo, reserva=RESERVA_STOP):
    disponivel = restante(c, reserva)
    if disponivel < 1:
        raise TimeoutError("Reserva para baixar resultados e encerrar a L4 atingida.")
    return min(maximo, disponivel)


def remoto(c, comando, limite=20):
    t = prazo(c, limite)
    if c.get("existente"):
        return cli(c, "ssh", "-s", c["sessao"], "--", comando.removeprefix("!"), prazo=t)
    return cli(
        c,
        "exec",
        "-s",
        c["sessao"],
        "--timeout",
        str(max(1, int(t) - 2)),
        prazo=t,
        entrada=comando + "\n",
    )


def sessoes(c):
    saida = cli(c, "sessions", prazo=8).stdout
    return {
        endpoint: nome
        for nome, endpoint in re.findall(
            r"^\[([^\]]+)\]\s+(\S+)\s+\| Hardware:", saida, re.MULTILINE
        )
    }


def alocar(pasta, c):
    for tentativa in range(1, 4):
        antes = usage(c)
        if antes["saldo"] < c["teto"]:
            raise ValueError("Saldo do plano insuficiente para o teto solicitado.")
        c["sessoes_antes"] = list(sessoes(c))
        inicio = time.monotonic()
        # A medição seguinte substitui a tarifa histórica assim que a alocação responde.
        c.update(antes=antes, inicio=inicio, fim=inicio + c["teto"] * 3600 / 2.33, pedido=True)
        gravar(pasta, c)
        r = cli(c, "new", "-s", c["sessao"], "--gpu", "L4", prazo=prazo(c, 45), verificar=False)
        if not r.returncode:
            c["alocada"] = True
            gravar(pasta, c)
            print("L4 alocada pelo CLI.", flush=True)
            atuais = sessoes(c)
            c["endpoint"] = next((e for e, n in atuais.items() if n == c["sessao"]), None)
            depois = usage(c)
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
        if set(sessoes(c)) - set(c["sessoes_antes"]):
            raise RuntimeError("Alocação incerta após a recusa. Conferir sessões.")
        c["pedido"] = False
        gravar(pasta, c)
        print(f"L4 indisponível (503), tentativa {tentativa}/3.", flush=True)
        if tentativa < 3:
            time.sleep(25 * tentativa)
    raise RuntimeError("Três recusas de capacidade 503.")


def executar(pasta, c):
    if c.get("existente"):
        inicio = time.monotonic()
        endpoints = [ep for ep, nome in sessoes(c).items() if nome == c["sessao"]]
        if len(endpoints) != 1:
            raise ValueError("Alias não identifica uma sessão existente no servidor.")
        if c["modo"] == "run2-bf16" and endpoints[0] != c["endpoint_origem_run2"]:
            raise ValueError("A sessão existente não corresponde ao endpoint do Run 2.")
        antes = usage(c)
        if antes["saldo"] < c["teto"] or antes["taxa"] <= 0:
            raise ValueError("Saldo ou tarifa da sessão existente insuficiente.")
        # A taxa da conta é um limite conservador enquanto o navegador permanece aberto.
        taxa = max(2.33, antes["taxa"])
        c.update(
            antes=antes,
            inicio=inicio,
            fim=inicio + c["teto"] * 3600 / (taxa + 0.01),
            taxa=taxa,
            endpoint=endpoints[0],
            anexada=True,
        )
        gravar(pasta, c)
        pasta_vm = c["remoto"]
        remoto(
            c,
            f"nvidia-smi --query-gpu=name --format=csv,noheader | grep -q 'L4' && mkdir -m 700 {pasta_vm}",
        )
        entrada = pasta_vm + "/entrada.tar.gz"
    else:
        alocar(pasta, c)
        segundos = max(1, int(restante(c, 30)))
        remoto(
            c,
            "import threading, os\nfrom google.colab import runtime\n"
            "assert os.environ.get('TBE_RUNTIME_ADDR'), 'Gestão de runtime indisponível'\n"
            f"_fim_sft = threading.Timer({segundos}, runtime.unassign)\n"
            "_fim_sft.daemon = True\n_fim_sft.start()",
        )
        entrada = "/content/entrada.tar.gz"
    monitorar_orcamento(pasta, c)
    if c.get("sha256_pacote") and sessoes(c).get(c["endpoint"]) != c["sessao"]:
        raise ValueError("O endpoint da L4 mudou antes da transferência do treino.")
    pacote = pasta / "entrada.tar.gz"
    partes = []
    if c.get("retomada_aquecimento"):
        # Limita o tamanho de cada requisição base64 da API de conteúdo.
        with (
            tempfile.TemporaryDirectory(dir=pasta, prefix=".envio-") as temporario,
            pacote.open("rb") as origem,
        ):
            while bloco := origem.read(10 * 1024 * 1024):
                nome = f"entrada-parte-{len(partes):04d}"
                local = Path(temporario) / nome
                local.write_bytes(bloco)
                monitorar_orcamento(pasta, c)
                cli(
                    c,
                    "upload",
                    "-s",
                    c["sessao"],
                    str(local),
                    c["remoto"] + "/" + nome,
                    prazo=prazo(c, 60),
                )
                partes.append(nome)
    else:
        cli(c, "upload", "-s", c["sessao"], str(pacote), entrada, prazo=prazo(c, 60))
    opcoes = " --checkpointing" if c["checkpointing"] else ""
    pasta_vm = c["remoto"]
    if c.get("existente"):
        # Repetir um disparo SSH incerto conserva o vencimento original.
        vencimento = int(time.time() + restante(c, 45))
        conferir = ""
        if c.get("sha256_pacote"):
            digest = c["sha256_pacote"]
            if not re.fullmatch("[0-9a-f]{64}", digest):
                raise ValueError("SHA inválido para o pacote privado.")
            conferir = f"echo '{digest}  entrada.tar.gz' | sha256sum -c - && "
        if partes:
            conferir = f"cat {' '.join(partes)} > entrada.tar.gz && " + conferir
        comando = (
            f"cd {pasta_vm} && {conferir}tar -xzf entrada.tar.gz && "
            f"bash na_vm.sh --lancar {vencimento} {c['modo']}{opcoes}"
        )
    else:
        comando = (
            f"!mkdir -p {pasta_vm} && tar -xzf {entrada} -C {pasta_vm} && "
            f"(cd {pasta_vm} && setsid nohup bash na_vm.sh {c['modo']}{opcoes} "
            f">>{pasta_vm}/vm.log 2>&1 </dev/null &)"
        )
    monitorar_orcamento(pasta, c)

    def lancar():
        if c["modo"] == "run2-bf16" and sessoes(c).get(c["endpoint_origem_run2"]) != c["sessao"]:
            raise ValueError("O endpoint do Run 2 mudou antes do disparo.")
        if c.get("sha256_pacote") and sessoes(c).get(c["endpoint"]) != c["sessao"]:
            raise ValueError("O endpoint da L4 mudou antes do disparo.")
        remoto(c, comando)

    try:
        lancar()
    except (TimeoutError, subprocess.TimeoutExpired, RuntimeError):
        pass  # O disparo pode ter ocorrido. A trava remota torna a repetição idempotente.
    inicio = time.monotonic()
    repetido = False
    falhas = 0
    anterior = None
    while restante(c) > 20:
        monitorar_orcamento(pasta, c)
        try:
            resp = remoto(
                c,
                f"!cd {pasta_vm} && {{ (test ! -f retorno || sed 's/^/SFT_RC=/' retorno); test ! -f etapa || sed 's/^/SFT_ETAPA=/' etapa; }}",
            )
            falhas = 0
            rc = re.search(r"SFT_RC=(\d+)", resp.stdout)
            etapa = re.search(r"SFT_ETAPA=(\w+)", resp.stdout)
            if rc:
                c["retorno"] = int(rc[1])
                gravar(pasta, c)
                if c["retorno"]:
                    raise ValueError(f"Worker terminou com código {c['retorno']}.")
                return
            if etapa and etapa[1] != anterior:
                anterior = etapa[1]
                print("Na L4:", anterior, flush=True)
            if (
                c["modo"] == "aquecimento-dapo"
                and etapa
                and etapa[1] == "dapo"
                and not c.get("aquecimento_recolhido")
            ):
                recolher_aquecimento(pasta, c, obrigatorio=True)
            if not etapa and time.monotonic() - inicio > 20 and not repetido:
                repetido = True
                lancar()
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
        c,
        "download",
        "-s",
        c["sessao"],
        c["remoto"] + "/" + origem,
        str(tmp),
        prazo=prazo(c, maximo, RESERVA_STOP - 12),
        verificar=False,
    )
    if not r.returncode and tmp.is_file():
        tmp.replace(destino)
        return True
    return False


def adaptadores_por_ssh(pasta, c, esperado):
    limite = prazo(c, 180, RESERVA_STOP - 12)
    nome = "adaptadores.tar.gz"
    comando = comando_cli(c, "ssh", "-s", c["sessao"], "--", f"cat {c['remoto']}/{nome}")
    with tempfile.TemporaryDirectory(dir=pasta, prefix=".ssh-") as diretorio:
        parcial = Path(diretorio) / nome
        with (
            parcial.open("w+b") as tmp,
            (pasta / "ssh-download.log").open("ab") as log,
            subprocess.Popen(
                comando, stdin=subprocess.DEVNULL, stdout=tmp, stderr=log, start_new_session=True
            ) as processo,
        ):
            try:
                if processo.wait(timeout=limite):
                    return False
            except subprocess.TimeoutExpired:
                # O CLI pode ter um ssh e um proxy filhos, todos exclusivos desta transferência.
                try:
                    os.killpg(processo.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                return False
            tmp.seek(0)
            if hashlib.file_digest(tmp, "sha256").hexdigest() != esperado:
                return False
        parcial.replace(pasta / nome)
    return True


def recolher_avaliacao(pasta, c):
    nomes = (
        ("metricas.json", "config-efetiva.json", "episodios.jsonl")
        if c["modo"] in {"dapo-smoke", "aquecimento-dapo"}
        else RESULTADOS
    )
    manifesto = "resultados.sha256"
    if c.get("retorno") != 0:
        parciais = pasta / "parciais"
        parciais.mkdir(exist_ok=True)
        for nome in nomes:
            baixar(parciais, c, "saida/" + nome, nome, 8)
        return

    with tempfile.TemporaryDirectory(dir=pasta, prefix=".resultados-") as diretorio:
        temporario = Path(diretorio)
        if not baixar(temporario, c, manifesto, manifesto):
            raise RuntimeError("Manifesto SHA-256 da avaliação ausente.")
        for nome in nomes:
            if not baixar(temporario, c, "saida/" + nome, nome):
                raise RuntimeError(f"Resultado da avaliação ausente: {nome}.")
        # A ordem e os nomes são fixos. Nunca use caminhos do manifesto para acessar o disco.
        calculado = [
            f"{hashlib.sha256((temporario / nome).read_bytes()).hexdigest()}  {nome}"
            for nome in nomes
        ]
        if (temporario / manifesto).read_text().splitlines() != calculado:
            raise ValueError("SHA-256 dos resultados da avaliação divergiu.")
        for nome in (*nomes, manifesto):
            (temporario / nome).replace(pasta / nome)


def recolher(pasta, c):
    if c["modo"] == "aquecimento-dapo":
        # O SFT pode ter concluído antes de uma falha do DAPO. Recolha sua política primeiro.
        recolher_aquecimento(pasta, c, obrigatorio=c.get("retorno") == 0)
    if c["modo"] in {"dapo-smoke", "aquecimento-dapo"}:
        recolher_avaliacao(pasta, c)
        for nome in ("etapa", "vm.log"):
            try:
                baixar(pasta, c, nome, nome, 8)
            except (TimeoutError, subprocess.TimeoutExpired):
                # Um diagnóstico auxiliar não deve invalidar os resultados já verificados.
                continue
        return
    for nome in ("vm.log", "etapa"):
        baixar(pasta, c, nome, nome, 8)
    if c["modo"] == "recuperar-bf16":
        segmento = pasta / "segmento"
        segmento.mkdir(exist_ok=True)
        recolher_avaliacao(segmento, c)
        if c.get("retorno") == 0:
            recuperacao_local("compor", pasta, segmento, c["valid_local"])
        return
    if c["modo"] in AVALIACOES:
        recolher_avaliacao(pasta, c)
        return
    for nome in (*RESULTADOS, "treino-metricas.jsonl"):
        baixar(pasta, c, "saida/" + nome, nome, 8)
    sucesso = c.get("retorno") == 0
    if sucesso and not all((pasta / n).is_file() for n in RESULTADOS):
        raise RuntimeError("Métricas, configuração ou predições ausentes.")
    recolher_adaptador(pasta, c)


def recolher_aquecimento(pasta, c, obrigatorio):
    if c.get("aquecimento_recolhido"):
        return
    if sessoes(c).get(c["endpoint"]) != c["sessao"]:
        raise ValueError("A identidade da sessão mudou antes da coleta.")
    if baixar(pasta, c, "adaptadores.sha256", "adaptadores.sha256"):
        recolher_adaptador(pasta, c, manifesto_baixado=True)
        conferir_aquecimento(pasta)
        c["aquecimento_recolhido"] = True
        gravar(pasta, c)
    elif obrigatorio:
        raise RuntimeError("O SFT terminou sem o manifesto do adaptador.")


def recolher_adaptador(pasta, c, manifesto_baixado=False):
    sucesso = c.get("retorno") == 0
    if not manifesto_baixado and not baixar(pasta, c, "adaptadores.sha256", "adaptadores.sha256"):
        if sucesso:
            raise RuntimeError("Manifesto do adaptador ausente.")
        return
    manifesto = (pasta / "adaptadores.sha256").read_text().strip()
    hash_remoto = re.fullmatch(r"([a-f0-9]{64})\s+adaptadores\.tar\.gz", manifesto)
    if not hash_remoto:
        raise ValueError("Manifesto SHA-256 dos adaptadores inválido.")
    esperado = hash_remoto[1]
    if c.get("existente") and adaptadores_por_ssh(pasta, c, esperado):
        return
    if not baixar(pasta, c, "partes.txt", "partes.txt"):
        raise RuntimeError("Manifesto de partes do adaptador ausente.")
    partes = (pasta / "partes.txt").read_text().splitlines()
    if not partes or partes != [f"adaptador-parte-{i:04d}" for i in range(len(partes))]:
        raise ValueError("Sequência inválida no manifesto de partes.")
    if c.get("existente") and restante(c, RESERVA_STOP - 12) < len(partes):
        # Cada comando precisa de pelo menos um segundo de orçamento.
        raise TimeoutError("Reserva insuficiente para recuperar os adaptadores em partes.")
    digest = hashlib.sha256()
    with tempfile.TemporaryDirectory(dir=pasta, prefix=".partes-") as diretorio:
        temporario = Path(diretorio)
        arquivo = temporario / "adaptadores.tar.gz"
        with arquivo.open("xb") as reunido:
            for parte in partes:
                if not baixar(temporario, c, parte, parte, 30):
                    raise RuntimeError("Parte ausente do adaptador.")
                caminho = temporario / parte
                dados = caminho.read_bytes()
                digest.update(dados)
                reunido.write(dados)
                caminho.unlink()
        if digest.hexdigest() != esperado:
            raise ValueError("SHA-256 dos adaptadores divergiu no download.")
        arquivo.replace(pasta / arquivo.name)


def conferir_arquivos_aquecimento(pasta):
    pesos = [pasta / nome for nome in ARQUIVOS_AQUECIMENTO]
    if pasta.is_symlink() or any(
        not arquivo.is_file() or arquivo.is_symlink() for arquivo in pesos
    ):
        raise ValueError("Arquivos do aquecimento ausentes ou fora da pasta esperada.")
    config, metricas = (json.loads(arquivo.read_text()) for arquivo in pesos[:2])
    sys.path.insert(0, str(REPO / "src"))
    from soc_triage.guardiao.treino_oficial import SHA_MANIFESTO, SHA_TREINO

    if (
        metricas["estado"] != "concluido"
        or len(metricas["passos"]) != 7
        or config["manifesto_sha256"] != SHA_MANIFESTO
        or config["treino_sha256"] != SHA_TREINO
        or hash_arquivo(pesos[2]) != metricas["sha256_config_adaptador"]
        or hash_arquivo(pesos[3]) != metricas["sha256_adaptador"]
    ):
        raise ValueError("Rodada ou SHA-256 interno do aquecimento inválido.")


def conferir_aquecimento(pasta):
    """Abra apenas os membros fixos da rodada, após conferir o tar e os hashes internos."""
    with tempfile.TemporaryDirectory(dir=pasta, prefix=".aquecimento-") as tmp:
        destino = Path(tmp) / "aquecimento"
        (destino / "adaptador").mkdir(parents=True)
        with tarfile.open(pasta / "adaptadores.tar.gz", "r|gz") as tar:
            restantes = {"aquecimento/" + n for n in ARQUIVOS_AQUECIMENTO}
            for membro in tar:
                if membro.name not in restantes or not membro.isfile() or membro.size > 100_000_000:
                    raise ValueError("Membro inesperado no pacote do aquecimento.")
                restantes.remove(membro.name)
                with (Path(tmp) / membro.name).open("xb") as f:
                    shutil.copyfileobj(tar.extractfile(membro), f)
        if restantes:
            raise ValueError("Pacote do aquecimento incompleto.")
        conferir_arquivos_aquecimento(destino)
        destino.rename(pasta / "aquecimento")


def encerrar(pasta, c):
    resultados_recolhidos = False
    try:
        if c.get("anexada"):
            if (
                c["modo"] == "run2-bf16"
                and sessoes(c).get(c["endpoint_origem_run2"]) != c["sessao"]
            ):
                raise ValueError("O endpoint do Run 2 mudou antes de recolher a avaliação.")
            caminho = c["remoto"]
            # O marcador impede que um disparo tardio inicie após o cancelamento.
            cmd = (
                f"if test -d {caminho}; then cd {caminho} && touch .encerrar && "
                "if test -f na_vm.sh; then bash na_vm.sh --parar; fi; fi"
            )
            cli(c, "ssh", "-s", c["sessao"], "--", cmd, prazo=16)
            c["processos_encerrados"] = True
            gravar(pasta, c)
        if c.get("alocada") or c.get("anexada"):
            recolher(pasta, c)
            resultados_recolhidos = True
    finally:
        preservar = c.get("preservar") or (
            c["modo"] == "smoke" and c.get("retorno") == 0 and resultados_recolhidos
        )
        if c.get("anexada") and preservar:
            if sessoes(c).get(c["endpoint"]) != c["sessao"]:
                raise RuntimeError("Sessão a preservar ausente após a limpeza dos processos.")
            c["sessao_preservada"] = True
            c["fim_da_rodada"] = time.monotonic()
            gravar(pasta, c)
            print(
                "Sessão existente preservada. A VM continua consumindo unidades até o stop.",
                flush=True,
            )
        if c.get("pedido") or (c.get("anexada") and not preservar):
            # Um timeout durante 'new' também pode ter criado a sessão nomeada no servidor.
            parado = False
            for _ in range(3):
                try:
                    if c.get("anexada"):
                        atuais = sessoes(c)
                        if c["endpoint"] not in atuais:
                            parado = True
                            break
                        if atuais[c["endpoint"]] != c["sessao"]:
                            raise ValueError("O alias mudou de endpoint antes do stop.")
                    r = cli(c, "stop", "-s", c["sessao"], prazo=10, verificar=False)
                    atuais = sessoes(c)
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
            fim = usage(c)
            c["uso_conta_unidades"] = round(c["antes"]["saldo"] - fim["saldo"], 2)
            if (c.get("alocada") or c.get("anexada")) and c.get("taxa"):
                c["estimativa_sessao_unidades"] = round(
                    c["taxa"]
                    * (c.get("instante_stop", c.get("fim_da_rodada")) - c["inicio"])
                    / 3600,
                    3,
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
        if acao == "conferir-adaptador":
            print(conferir_adaptador_na_vm(Path("origem-adaptador.json")))
        elif acao == "preparar":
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
