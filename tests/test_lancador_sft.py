"""Exercita o lançador local com um executável Colab simulado no PATH."""

import fcntl
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tarfile
import textwrap
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[1]
LANCADOR = RAIZ / "colab/sft/01_rodar_sft.sh"

# Executável independente para que inclusive os subprocessos do lançador usem a mesma VM simulada.
CLI = r"""
import hashlib
import json
import os
import sys
import tarfile
from pathlib import Path

pasta = Path(os.environ["PASTA_COLAB_SIMULADA"])
estado = pasta / "sessao"
tentativas = pasta / "tentativas"
args = sys.argv[1:]
config = None
if args[:1] == ["--config"]:
    config = args[1]
    args = args[2:]
verbo = args[0]
evento = {"verbo": verbo, "args": args[1:], "config": config}
dados = b"adaptador-simulado\x00\xff"
if os.environ.get("TAR_AQUECIMENTO_SIMULADO"):
    dados=Path(os.environ["TAR_AQUECIMENTO_SIMULADO"]).read_bytes()
if verbo == "upload":
    arquivo = next((Path(s) for s in args[1:] if Path(s).is_file()), None)
    if arquivo:
        evento["nome"] = arquivo.name
        if tarfile.is_tarfile(arquivo):
            with tarfile.open(arquivo) as pacote:
                evento["conteudo"] = pacote.getnames()
                evento["sentinela"] = any(
                    b"CONTEUDO-PRIVADO-DO-HOLDOUT" in pacote.extractfile(m).read()
                    for m in pacote if m.isfile()
                )
        elif arquivo.is_file():
            evento["sentinela"] = b"CONTEUDO-PRIVADO-DO-HOLDOUT" in arquivo.read_bytes()
    if os.environ.get("TROCAR_ALIAS_UPLOAD"):
        estado.write_text("outro-alias")
    evento["diretorios"] = [s for s in args[1:] if Path(s).is_dir()]
with (pasta/"chamadas.jsonl").open("a") as f:
    f.write(json.dumps(evento) + "\n")
if verbo == "usage":
    taxa = os.environ["TAXA_SIMULADA"] if estado.exists() else "0.00"
    print(f"Current balance: 60.00 compute units\nUsage rate: {taxa}/hr\nActive assignments: {int(estado.exists())}")
elif verbo == "sessions":
    print(f"[{estado.read_text()}] endpoint-simulado | Hardware: L4" if estado.exists() else "[colab] No active sessions found on server.")
elif verbo == "new":
    n = int(tentativas.read_text()) if tentativas.is_file() else 0
    tentativas.write_text(str(n + 1))
    if n < int(os.environ["FALHAS_503"]):
        print("503 Service Unavailable", file=sys.stderr)
        sys.exit(1)
    sessao = args[args.index("-s") + 1]
    estado.write_text(sessao)
    print("Created session " + sessao)
elif verbo == "stop":
    if estado.exists() and estado.read_text() in args:
        estado.unlink()
        print("[colab] Session terminated.")
    else:
        sys.exit(19)
elif verbo in {"upload", "status"}:
    pass
elif verbo in {"exec", "ssh"}:
    comando = sys.stdin.read() if verbo=="exec" else args[-1]
    if verbo == "ssh" and comando.startswith("cat ") and comando.endswith("/adaptadores.tar.gz"):
        print("diagnóstico do canal SSH", file=sys.stderr)
        sys.stdout.buffer.write(dados[:3] if os.environ.get("TRUNCAR_SSH") else dados)
    elif "SFT_RC" in comando:
        print("SFT_RC="+os.environ["RETORNO_REMOTO"])
    else:
        print("INICIADO")
elif verbo == "download":
    nome = Path(args[-2]).name
    if os.environ.get("TROCAR_ALIAS_DOWNLOAD"):
        estado.write_text("outro-alias")
    conteudos = {"metricas.json": b"{}", "config-efetiva.json": b"{}",
                 "predicoes-valid.jsonl": b"{}\n", "vm.log": b"simulado", "etapa": b"fim",
                 "partes.txt": "".join(f"adaptador-parte-{i:04d}\n" for i in range(int(os.environ.get("NUM_PARTES", 1)))).encode(),
                 "adaptadores.sha256": hashlib.sha256(dados).hexdigest().encode() + b"  adaptadores.tar.gz\n",
                 "adaptador-parte-0000": dados[:2] if os.environ.get("TRUNCAR_PARTE") else dados}
    saidas = ("metricas.json", "config-efetiva.json", "predicoes-valid.jsonl")
    if "/sft-dapo-smoke-" in args[-2] or "/sft-aquecimento-dapo-" in args[-2]:
        conteudos["episodios.jsonl"] = b"{}\n"
        saidas = ("metricas.json", "config-efetiva.json", "episodios.jsonl")
    conteudos["resultados.sha256"] = "".join(
        f"{hashlib.sha256(conteudos[n]).hexdigest()}  {n}\n" for n in saidas
    ).encode()
    if os.environ.get("PREDICOES_CORROMPIDAS"):
        conteudos["predicoes-valid.jsonl"] += b"corrompido"
    if nome not in conteudos or os.environ["RETORNO_REMOTO"] != "0":
        sys.exit(8)
    Path(args[-1]).write_bytes(conteudos[nome])
else:
    raise SystemExit("comando simulado desconhecido: "+verbo)
"""


@pytest.fixture
def cli(tmp_path):
    binarios = tmp_path / "bin"
    binarios.mkdir()
    # O retry de capacidade usa a pausa real em produção. Neste subprocesso,
    # aceleramos somente time.sleep do lançador; nenhum limite de custo é removido.
    (tmp_path / "sitecustomize.py").write_text(
        "import sys, time\nif sys.argv[0].endswith('lancador.py'):\n    time.sleep = lambda segundos: None\n"
    )
    falso = binarios / "colab"
    falso.write_text(f"#!{sys.executable}\n" + textwrap.dedent(CLI))
    falso.chmod(0o755)
    dados = tmp_path / "splits"
    dados.mkdir()
    for nome in ("train", "valid"):
        (dados / f"{nome}.jsonl").write_text('{"messages":[]}\n')
    (dados / "test.jsonl").write_text("CONTEUDO-PRIVADO-DO-HOLDOUT")
    runs = tmp_path / "runs"
    runs.mkdir()

    def chamar(modo="smoke", teto="0.49", falhas=0, taxa="2.33", retorno=1, opcoes=()):
        env = {
            **os.environ,
            "TMPDIR": str(tmp_path),
            "PYTHONPATH": str(tmp_path),
            "PATH": str(binarios) + os.pathsep + os.environ["PATH"],
            "PASTA_COLAB_SIMULADA": str(tmp_path),
            "TETO_UNIDADES": teto,
            "FALHAS_503": str(falhas),
            "TAXA_SIMULADA": taxa,
            "RETORNO_REMOTO": str(retorno),
        }
        res = subprocess.run(
            ["bash", str(LANCADOR), modo, "--dados", str(dados), "--runs", str(runs), *opcoes],
            check=False,
            cwd=RAIZ,
            env=env,
            capture_output=True,
            text=True,
            # Encerrar exercita várias chamadas ao CLI simulado em subprocessos separados.
            # Reserve tempo de startup mesmo sob carga, preservando os prazos internos do lançador.
            timeout=45,
        )
        registro = tmp_path / "chamadas.jsonl"
        chamadas = (
            list(map(json.loads, registro.read_text().splitlines())) if registro.exists() else []
        )
        return res, chamadas

    return chamar


def test_teto_maior_que_o_protocolo_nao_aloca(cli):
    res, chamadas = cli(modo="run2", teto="6.01")
    assert res.returncode != 0
    assert not any(c["verbo"] == "new" for c in chamadas)


@pytest.mark.parametrize(
    ("modo", "teto", "opcoes"),
    [
        ("recuperar-bf16", "1.23", ["--recuperado", "origem"]),
        ("recuperar-bf16", "1.22", []),
        ("run0", "1.22", ["--recuperado", "origem"]),
    ],
)
def test_continuacao_recusa_teto_e_opcoes_fora_de_escopo_antes_de_alocar(cli, modo, teto, opcoes):
    res, chamadas = cli(modo=modo, teto=teto, opcoes=opcoes)
    assert res.returncode != 0
    assert not chamadas


def test_sem_tempo_restante_encerra_a_propria_vm_antes_do_envio(cli):
    res, chamadas = cli(taxa="10000.00")
    verbos = [c["verbo"] for c in chamadas]
    assert res.returncode != 0
    assert verbos.count("new") == 1 and verbos.count("stop") == 1, res.stdout + res.stderr
    abertura = next(c["args"] for c in chamadas if c["verbo"] == "new")
    encerramento = next(c["args"] for c in chamadas if c["verbo"] == "stop")
    assert abertura[abertura.index("-s") + 1] == encerramento[encerramento.index("-s") + 1]
    assert "upload" not in verbos
    assert "usage" in verbos[verbos.index("stop") + 1 :]


def test_503_repetido_envia_so_material_autorizado_e_encerra_na_falha(cli):
    res, chamadas = cli(falhas=1)
    verbos = [c["verbo"] for c in chamadas]
    assert res.returncode != 0
    assert verbos.count("new") == 2 and verbos.count("stop") == 1, res.stdout + res.stderr
    uploads = [c for c in chamadas if c["verbo"] == "upload"]
    assert uploads
    nomes = set()
    for evento in uploads:
        assert not evento["diretorios"] and not evento.get("sentinela")
        if "nome" in evento:
            nomes.add(evento["nome"])
        nomes.update(Path(n).name for n in evento.get("conteudo", []))
    assert {"train.jsonl", "valid.jsonl"} <= nomes
    assert "test.jsonl" not in nomes


def opcoes_run0(tmp_path):
    config = tmp_path / "alias.json"
    config.write_text("{}")
    (tmp_path / "sessao").write_text("alias-local")
    return ["--sessao-existente", "alias-local", "--config-colab", str(config)]


PESOS_FIXTURE = {"adapter_config.json": b'{"r":32}', "adapter_model.safetensors": b"pesos"}


@pytest.fixture
def origem_run2(tmp_path):
    pasta = tmp_path / "rodada-origem"
    pasta.mkdir()
    controle = {
        "modo": "run2",
        "retorno": 0,
        "anexada": True,
        "processos_encerrados": True,
        "sessao_preservada": True,
        "endpoint": "endpoint-simulado",
        "remoto": "/content/sft-run2-abcdef012345",
    }
    (pasta / "controle.json").write_text(json.dumps(controle))
    valid = tmp_path / "splits/valid.jsonl"
    preset = RAIZ / "configs/mlx/run2_qlora_all_linear.yaml"
    hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (valid, preset)}
    config = {"modo": "run2", "etapa": "concluido", "treino": {"updates": 125}, "sha256": hashes}
    (pasta / "config-efetiva.json").write_text(json.dumps(config))
    (pasta / "metricas.json").write_text(json.dumps({"valid": {"examples": 177}}))
    (pasta / "predicoes-valid.jsonl").write_text("{}\n" * 177)
    arq = pasta / "adaptadores.tar.gz"
    with tarfile.open(arq, "w:gz") as pacote:
        for nome, dados in PESOS_FIXTURE.items():
            membro = tarfile.TarInfo("adaptadores/original/" + nome)
            membro.size = len(dados)
            pacote.addfile(membro, io.BytesIO(dados))
    (pasta / "adaptadores.sha256").write_text(
        f"{hashlib.sha256(arq.read_bytes()).hexdigest()}  adaptadores.tar.gz\n"
    )
    return pasta


@pytest.mark.parametrize("falha", ["tar", "pasta_remota", "etapa", "endpoint", "remapeado"])
def test_avaliacao_convertida_recusa_origem_ou_endpoint(
    cli, tmp_path, origem_run2, monkeypatch, falha
):
    if falha == "tar":
        (origem_run2 / "adaptadores.tar.gz").write_bytes(b"dados diferentes")
    elif falha == "remapeado":
        monkeypatch.setenv("TROCAR_ALIAS_UPLOAD", "1")
    else:
        arquivo = "config-efetiva.json" if falha == "etapa" else "controle.json"
        caminho = origem_run2 / arquivo
        dados = json.loads(caminho.read_text())
        chave, valor = {
            "etapa": ("etapa", "treinando"),
            "pasta_remota": ("remoto", "/content/../x"),
            "endpoint": ("endpoint", "outra-sessao"),
        }[falha]
        dados[chave] = valor
        caminho.write_text(json.dumps(dados))
    opcoes = [*opcoes_run0(tmp_path), "--origem-run2", str(origem_run2)]
    res, chamadas = cli(modo="run2-bf16", teto="2", retorno=0, opcoes=opcoes)
    assert res.returncode != 0
    assert not any(c["verbo"] == "stop" or "--lancar" in " ".join(c["args"]) for c in chamadas)
    if falha != "remapeado":
        assert not any(c["verbo"] == "upload" for c in chamadas)


def test_avaliacao_convertida_usa_apenas_hashes_locais_e_confere_arquivos_remotos(
    cli, tmp_path, origem_run2
):
    opcoes = [*opcoes_run0(tmp_path), "--origem-run2", str(origem_run2)]
    res, chamadas = cli(modo="run2-bf16", teto="2", retorno=0, opcoes=opcoes)
    assert res.returncode == 0, res.stderr
    [upload] = [c for c in chamadas if c["verbo"] == "upload"]
    assert [n for n in upload["conteudo"] if n.startswith("dados/")] == ["dados/valid.jsonl"]
    assert not any(n.endswith((".safetensors", ".tar.gz")) for n in upload["conteudo"])
    assert "origem-adaptador.json" in upload["conteudo"]
    assert not any("adaptador" in c["args"][-2] for c in chamadas if c["verbo"] == "download")
    [pasta] = (tmp_path / "runs").glob("*sft-run2-bf16*")
    assert json.loads((pasta / "controle.json").read_text())["stop_confirmado"]
    assert (pasta / "resultados.sha256").is_file()
    manifesto = pasta / "origem-adaptador.json"
    origem = json.loads(manifesto.read_text())
    assert origem["sha256_arquivos"] == {
        n: hashlib.sha256(v).hexdigest() for n, v in PESOS_FIXTURE.items()
    }
    remoto = tmp_path.resolve() / Path(origem["remoto"]).name / "saida/adaptadores/original"
    remoto.mkdir(parents=True)
    for nome, dados in PESOS_FIXTURE.items():
        (remoto / nome).write_bytes(dados)
    spec = importlib.util.spec_from_file_location("lancador_vm", RAIZ / "colab/sft/lancador.py")
    lancador = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lancador)
    assert lancador.conferir_adaptador_na_vm(manifesto, tmp_path.resolve()) == remoto
    arquivo = remoto / "adapter_model.safetensors"
    arquivo.write_bytes(b"outros pesos remotos")
    with pytest.raises(ValueError, match="divergiu"):
        lancador.conferir_adaptador_na_vm(manifesto, tmp_path.resolve())
    arquivo.unlink()
    arquivo.symlink_to(remoto / "adapter_config.json")
    with pytest.raises(ValueError, match="divergiu"):
        lancador.conferir_adaptador_na_vm(manifesto, tmp_path.resolve())


@pytest.mark.parametrize("preservar", [True, False])
def test_run0_envia_apenas_validacao_confere_hashes_e_encerra(cli, tmp_path, preservar):
    opcoes = opcoes_run0(tmp_path)
    if preservar:
        opcoes.append("--preservar-sessao")
    # A ausência do treino também confirma que o pacote nunca tentou lê-lo.
    (tmp_path / "splits/train.jsonl").unlink()
    res, chamadas = cli(modo="run0", teto="2", retorno=0, opcoes=opcoes)
    assert res.returncode == 0, res.stderr
    [upload] = [c for c in chamadas if c["verbo"] == "upload"]
    assert [nome for nome in upload["conteudo"] if nome.startswith("dados/")] == [
        "dados/valid.jsonl"
    ]
    assert not upload["sentinela"]
    [pasta] = (tmp_path / "runs").glob("*sft-run0*")
    nomes = {"metricas.json", "config-efetiva.json", "predicoes-valid.jsonl", "resultados.sha256"}
    assert all((pasta / n).is_file() for n in nomes)
    assert {Path(c["args"][-2]).name for c in chamadas if c["verbo"] == "download"} == (
        nomes | {"vm.log", "etapa"}
    )
    assert not list(pasta.glob("adaptador*"))
    controle = json.loads((pasta / "controle.json").read_text())
    assert controle["teto"] == 2 and controle["processos_encerrados"]
    assert controle.get("stop_confirmado", False) != preservar
    assert controle.get("sessao_preservada", False) == preservar
    assert not any(c["verbo"] == "new" for c in chamadas)


def test_dapo_envia_somente_episodios_de_treino_e_verifica_resultados(cli, tmp_path):
    opcoes = opcoes_run0(tmp_path)
    (tmp_path / "splits" / "treino-aprovado.jsonl").write_text("{}\n")
    res, chamadas = cli(modo="dapo-smoke", teto="1.5", retorno=0, opcoes=opcoes)
    assert res.returncode == 0, res.stderr
    upload = next(c for c in chamadas if c["verbo"] == "upload")
    assert [n for n in upload["conteudo"] if n.startswith("dados/")] == [
        "dados/treino-aprovado.jsonl"
    ]
    assert "colab/rl/00_smoke_dapo.py" in upload["conteudo"]
    [rodada] = (tmp_path / "runs").glob("*sft-dapo-smoke*")
    assert (rodada / "episodios.jsonl").is_file()
    assert json.loads((rodada / "controle.json").read_text())["stop_confirmado"]


def test_aquecimento_dapo_cli_recolhe_e_encerra_mesmo_endpoint(cli, tmp_path, monkeypatch):
    if not (os.getenv("SOC_V2_DATASET") and os.getenv("SOC_V2_EPISODIOS")):
        pytest.skip("Requer as entradas oficiais no Mac.")
    from test_lancador_aquecimento_v2 import tar_do_adaptador

    tar_do_adaptador(tmp_path)
    monkeypatch.setenv("TAR_AQUECIMENTO_SIMULADO", str(tmp_path / "adaptadores.tar.gz"))
    opcoes = [
        *opcoes_run0(tmp_path),
        "--dados",
        os.environ["SOC_V2_DATASET"],
        "--episodios",
        os.environ["SOC_V2_EPISODIOS"],
    ]
    resultado, chamadas = cli(modo="aquecimento-dapo", teto="1.25", retorno=0, opcoes=opcoes)
    assert resultado.returncode == 0, resultado.stderr
    [pasta] = (tmp_path / "runs").iterdir()
    controle = json.loads((pasta / "controle.json").read_text())
    assert controle["aquecimento_recolhido"] and controle["stop_confirmado"]
    assert (pasta / "aquecimento/adaptador/adapter_model.safetensors").read_bytes() == b"fatores"
    assert (pasta / "episodios.jsonl").read_bytes() == b"{}\n"
    assert not any(c["verbo"] == "new" for c in chamadas)
    [upload] = [c for c in chamadas if c["verbo"] == "upload"]
    assert {n for n in upload["conteudo"] if n.startswith("dados/")} == {
        "dados/train.jsonl",
        "dados/manifesto.json",
        "dados/treino-aprovado.jsonl",
    }
    assert any(controle["sha256_pacote"] in c["args"][-1] for c in chamadas if c["verbo"] == "ssh")


def test_run0_hash_divergente_falha_e_limpa(cli, tmp_path, monkeypatch):
    opcoes = opcoes_run0(tmp_path)
    monkeypatch.setenv("PREDICOES_CORROMPIDAS", "1")
    res, chamadas = cli(modo="run0", teto="2", retorno=0, opcoes=opcoes)
    assert res.returncode != 0 and "SHA-256" in res.stderr
    [pasta] = (tmp_path / "runs").glob("*sft-run0*")
    assert not (pasta / "predicoes-valid.jsonl").exists()
    assert not list(pasta.glob(".resultados-*"))
    assert any(c["verbo"] == "stop" for c in chamadas)


@pytest.mark.parametrize(
    "teto,existente,opcoes",
    [("2.01", True, []), ("2", False, []), ("2", True, ["--checkpointing"])],
)
def test_run0_recusa_gasto_ou_opcoes_fora_da_autorizacao(cli, tmp_path, teto, existente, opcoes):
    args = opcoes_run0(tmp_path) if existente else []
    res, chamadas = cli(modo="run0", teto=teto, opcoes=[*args, *opcoes])
    assert res.returncode != 0
    assert chamadas == []


def test_resultados_e_partes_chegam_antes_da_parada(cli, tmp_path):
    res, chamadas = cli(retorno=0)
    assert res.returncode == 0, res.stdout + res.stderr
    [pasta] = (tmp_path / "runs").glob("*sft-smoke*")
    assert (pasta / "adaptadores.tar.gz").read_bytes() == b"adaptador-simulado\x00\xff"
    assert (pasta / "metricas.json").is_file()
    verbos = [c["verbo"] for c in chamadas]
    assert "download" in verbos[: verbos.index("stop")]
    assert not (tmp_path / "sessao").exists()


def test_respostas_503_nao_param_uma_sessao_que_nao_foi_alocada(cli):
    res, chamadas = cli(falhas=3)
    verbos = [c["verbo"] for c in chamadas]
    assert res.returncode != 0 and verbos.count("new") == 3
    assert "upload" not in verbos and "stop" not in verbos


def test_segundo_disparo_com_trava_em_uso_nao_aloca(cli, tmp_path):
    pasta = tmp_path / f"soc-triage-sft-{os.getuid()}"
    pasta.mkdir()
    with (pasta / "l4.lock").open("w") as trava:
        fcntl.flock(trava, fcntl.LOCK_EX | fcntl.LOCK_NB)
        res, chamadas = cli()
    assert res.returncode != 0
    assert not chamadas


@pytest.mark.parametrize(
    "modo,retorno,preservar,parou",
    [
        ("smoke", 1, True, False),
        ("smoke", 0, False, False),
        ("run2", 0, False, True),
    ],
)
def test_ssh_na_sessao_existente(cli, tmp_path, modo, retorno, preservar, parou):
    config = tmp_path / "alias.json"
    config.write_text("{}")
    (tmp_path / "sessao").write_text("alias-local")
    opcoes = ["--sessao-existente", "alias-local", "--config-colab", str(config)]
    if preservar:
        opcoes.append("--preservar-sessao")
    res, chamadas = cli(modo=modo, retorno=retorno, opcoes=opcoes)
    assert (res.returncode == 0) == (retorno == 0), res.stdout + res.stderr
    assert all(c["config"] == str(config) for c in chamadas)
    verbos = [c["verbo"] for c in chamadas]
    assert "new" not in verbos and "exec" not in verbos
    assert ("stop" in verbos) == parou
    assert "ssh" in verbos and "upload" in verbos
    ssh = [c["args"][-1] for c in chamadas if c["verbo"] == "ssh"]
    assert all("unassign" not in cmd for cmd in ssh)
    assert any("--parar" in cmd for cmd in ssh)
    assert any("--lancar" in cmd for cmd in ssh)
    assert not any("/content/sft/" in cmd for cmd in ssh)
    [controle] = (tmp_path / "runs").glob("*/controle.json")
    estado = json.loads(controle.read_text())
    assert estado["processos_encerrados"]
    assert estado.get("stop_confirmado", False) == parou
    assert estado.get("sessao_preservada", False) != parou


def test_teto_sem_tempo_para_upload_preserva_endpoint_autorizado(cli, tmp_path):
    config = tmp_path / "alias.json"
    config.write_text("{}")
    (tmp_path / "sessao").write_text("alias-local")
    opcoes = [
        "--sessao-existente",
        "alias-local",
        "--config-colab",
        str(config),
        "--preservar-sessao",
    ]
    res, chamadas = cli(taxa="10000", opcoes=opcoes)
    assert res.returncode != 0
    assert not {"upload", "new", "stop"} & {c["verbo"] for c in chamadas}
    [controle] = (tmp_path / "runs").glob("*/controle.json")
    estado = json.loads(controle.read_text())
    assert estado["processos_encerrados"] and estado["sessao_preservada"]


def test_nao_para_alias_redefinido_durante_o_download(cli, tmp_path, monkeypatch):
    config = tmp_path / "alias.json"
    config.write_text("{}")
    (tmp_path / "sessao").write_text("alias-local")
    monkeypatch.setenv("TROCAR_ALIAS_DOWNLOAD", "1")
    res, chamadas = cli(
        modo="run2",
        retorno=0,
        opcoes=["--sessao-existente", "alias-local", "--config-colab", str(config)],
    )
    assert res.returncode != 0 and "alias mudou" in res.stderr
    assert not any(c["verbo"] == "stop" for c in chamadas)


@pytest.mark.parametrize("truncar,parte_ruim", [(False, False), (True, False), (True, True)])
def test_recolhe_binario_por_ssh_e_recupera_stream_truncado(
    cli, tmp_path, monkeypatch, truncar, parte_ruim
):
    config = tmp_path / "alias.json"
    config.write_text("{}")
    (tmp_path / "sessao").write_text("alias-local")
    if truncar:
        monkeypatch.setenv("TRUNCAR_SSH", "1")
    if parte_ruim:
        monkeypatch.setenv("TRUNCAR_PARTE", "1")
    res, chamadas = cli(
        retorno=0,
        opcoes=[
            "--sessao-existente",
            "alias-local",
            "--config-colab",
            str(config),
            "--preservar-sessao",
        ],
    )
    assert (res.returncode == 0) != parte_ruim, res.stderr
    [pasta] = (tmp_path / "runs").glob("*sft-smoke*")
    assert (pasta / "ssh-download.log").read_text().strip() == "diagnóstico do canal SSH"
    destino = pasta / "adaptadores.tar.gz"
    if parte_ruim:
        assert "SHA-256" in res.stderr and not destino.exists()
    else:
        assert destino.read_bytes() == b"adaptador-simulado\x00\xff"
    assert not list(pasta.glob(".ssh-*"))
    assert not list(pasta.glob(".partes-*"))
    [stream] = [
        i
        for i, c in enumerate(chamadas)
        if c["verbo"] == "ssh"
        and c["args"][-1].startswith("cat ")
        and c["args"][-1].endswith("/adaptadores.tar.gz")
    ]
    origens = [Path(c["args"][-2]).name for c in chamadas[:stream] if c["verbo"] == "download"]
    assert "adaptadores.sha256" in origens
    fallback = [
        Path(c["args"][-2]).name for c in chamadas[stream + 1 :] if c["verbo"] == "download"
    ]
    assert fallback == (["partes.txt", "adaptador-parte-0000"] if truncar else [])


def test_stream_truncado_sem_prazo_para_42_partes(cli, tmp_path, monkeypatch):
    config = tmp_path / "alias.json"
    config.write_text("{}")
    (tmp_path / "sessao").write_text("alias-local")
    monkeypatch.setenv("TRUNCAR_SSH", "1")
    monkeypatch.setenv("NUM_PARTES", "42")
    res, chamadas = cli(
        teto="0.065",
        retorno=0,
        opcoes=[
            "--sessao-existente",
            "alias-local",
            "--config-colab",
            str(config),
            "--preservar-sessao",
        ],
    )
    assert res.returncode != 0 and "Reserva insuficiente" in res.stderr
    assert not any(
        c["verbo"] == "download" and "adaptador-parte-" in c["args"][-2] for c in chamadas
    )
    [pasta] = (tmp_path / "runs").glob("*sft-smoke*")
    assert not (pasta / "adaptadores.tar.gz").exists()


@pytest.mark.parametrize(
    "saida",
    [
        "completa",
        "incompleta",
        "adaptadores",
        "treino",
        "convertido",
        "origem_adulterada",
        "recuperacao",
    ],
)
def test_worker_grava_manifesto_apenas_na_avaliacao_completa(tmp_path, saida):
    modo = "run2-bf16" if saida in {"convertido", "origem_adulterada"} else "run0"
    if saida == "recuperacao":
        modo = "recuperar-bf16"
    (tmp_path / "na_vm.sh").write_bytes((RAIZ / "colab/sft/na_vm.sh").read_bytes())
    dados = tmp_path / "dados"
    dados.mkdir()
    (dados / "valid.jsonl").write_text("{}\n")
    if saida == "treino":
        (dados / "train.jsonl").write_text("{}\n")
    (tmp_path / "presets").mkdir()
    (tmp_path / "presets/fixture.yaml").touch()
    binarios = tmp_path / "bin"
    binarios.mkdir()
    gpu = binarios / "nvidia-smi"
    gpu.write_text("#!/bin/sh\necho 'NVIDIA L4'\n")
    gpu.chmod(0o755)
    adaptador = tmp_path.resolve() / "sft-run2-abcdef012345/saida/adaptadores/original"
    if modo == "run2-bf16":
        adaptador.mkdir(parents=True)
        for nome, conteudo in PESOS_FIXTURE.items():
            (adaptador / nome).write_bytes(conteudo)
        if saida == "origem_adulterada":
            (adaptador / "adapter_config.json").write_bytes(b"alterado")
        manifesto = {
            "remoto": "/content/sft-run2-abcdef012345",
            "sha256_arquivos": {n: hashlib.sha256(v).hexdigest() for n, v in PESOS_FIXTURE.items()},
        }
        (tmp_path / "origem-adaptador.json").write_text(json.dumps(manifesto))
        # Chama a mesma conferência da VM com a raiz temporária da fixture.
        (tmp_path / "lancador.py").write_bytes((RAIZ / "colab/sft/lancador.py").read_bytes())
        py3 = binarios / "python3"
        py3.write_text(
            f"#!{sys.executable}\n"
            + textwrap.dedent("""
            import sys
            from pathlib import Path
            sys.path.insert(0, str(Path.cwd()))
            from lancador import conferir_adaptador_na_vm
            assert sys.argv[1:] == ["lancador.py", "conferir-adaptador"]
            print(conferir_adaptador_na_vm(Path("origem-adaptador.json"), Path.cwd()))
        """)
        )
        py3.chmod(0o755)
    python = binarios / "python"
    python.write_text(
        f"#!{sys.executable}\n"
        + textwrap.dedent(
            """\
            import os
            import sys
            from pathlib import Path

            if sys.argv[1:3] == ["-m", "pip"]:
                sys.exit(0)
            modo = os.environ["MODO_TESTADO"]
            extra = ["--adaptador", os.environ["ADAPTADOR_TESTADO"]] if modo == "run2-bf16" else []
            if modo == "recuperar-bf16":
                assert os.environ["HF_HUB_DISABLE_IMPLICIT_TOKEN"] == "1"
                if sys.argv[1:] == ["recuperacao.py", "baixar", "adaptador-publicado"]:
                    Path("origem-publica-verificada").touch()
                    print("adaptador-publicado")
                    sys.exit(0)
                assert Path("origem-publica-verificada").exists()
                modo = "run2-bf16"
                extra = ["--adaptador", "adaptador-publicado", "--recuperacao", "plano-recuperacao.json"]
            assert sys.argv[1:] == [
                "-u", "00_sft_peft.py", "--modo", modo, "--preset", "presets/fixture.yaml",
                "--dados", "dados", "--saida", "saida", *extra,
            ]
            Path("worker-executado").touch()
            for nome in ("metricas.json", "config-efetiva.json", "predicoes-valid.jsonl"):
                if nome.startswith("predicoes") and os.environ["SAIDA_SIMULADA"] == "incompleta":
                    continue
                (Path("saida") / nome).write_bytes(nome.encode() + b"\\n")
            if os.environ["SAIDA_SIMULADA"] == "adaptadores":
                Path("saida/adaptadores").mkdir()
            """
        )
    )
    python.chmod(0o755)
    env = {
        **os.environ,
        "PATH": str(binarios) + os.pathsep + os.environ["PATH"],
        "SAIDA_SIMULADA": saida,
        "MODO_TESTADO": modo,
        "ADAPTADOR_TESTADO": str(adaptador),
    }
    res = subprocess.run(
        ["bash", str(tmp_path / "na_vm.sh"), modo], env=env, timeout=10, check=False
    )
    esperado = {
        "completa": 0,
        "incompleta": 65,
        "adaptadores": 65,
        "treino": 64,
        "convertido": 0,
        "origem_adulterada": 1,
        "recuperacao": 0,
    }[saida]
    assert res.returncode == esperado
    assert (tmp_path / "retorno").read_text().strip() == str(esperado)
    assert (tmp_path / "worker-executado").exists() == (
        saida not in {"treino", "origem_adulterada"}
    )
    assert not list(tmp_path.glob("adaptador*"))
    manifesto = tmp_path / "resultados.sha256"
    if esperado == 0:
        linhas = manifesto.read_text().splitlines()
        for linha in linhas:
            digest, nome = linha.split("  ")
            assert hashlib.sha256((tmp_path / "saida" / nome).read_bytes()).hexdigest() == digest
        assert len(linhas) == 3
    else:
        assert not manifesto.exists()


# O worker substitui somente o Python da GPU. setsid, timeout, sinais, /proc e a limpeza são reais.
CARGA_LINUX = r"""
set -euo pipefail
origem=$1
trabalho=$2
mkdir -p "$trabalho/bin"
cat > "$trabalho/bin/python" <<'SHELL'
#!/usr/bin/env bash
set -euo pipefail
if [[ ${1:-} == -m && ${2:-} == venv ]]; then
  dir=${!#}
  mkdir -p "$dir/bin"
  ln -s "$0" "$dir/bin/python"
elif [[ ${1:-} == -m && ${2:-} == pip ]]; then
  bash -c 'trap "" TERM; exec sleep 80' &
  filho=$!
  echo "$filho" > filho.pid
  wait "$filho"
fi
SHELL
chmod +x "$trabalho/bin/python"
export PATH="$trabalho/bin:$PATH"
setsid sleep 80 &
sentinela=$!
limpar_fixture() {
  for script in "$trabalho"/sft-*/na_vm.sh; do
    if [[ -f "$script" ]]; then bash "$script" --parar; fi
  done
  kill "$sentinela" 2>/dev/null || true
  wait "$sentinela" 2>/dev/null || true
}
trap limpar_fixture EXIT
ativos() { ps -eo pid=,pgid=,stat= | awk -v g="$1" '$2==g && $3 !~ /^Z/ {print $1}'; }
for modo in parar prazo; do
  if [[ $modo == parar ]]; then
    rodada=smoke; id=100000000001; segundos=26
  else
    rodada=run0; id=100000000002; segundos=3
  fi
  dir="$trabalho/sft-$rodada-$id"
  mkdir -p "$dir/presets" "$dir/dados"
  echo '{}' > "$dir/dados/valid.jsonl"
  cp "$origem" "$dir/na_vm.sh"
  touch "$dir/presets/fixture.yaml"
  (cd "$dir" && bash na_vm.sh --lancar "$(( $(date +%s) + segundos ))" "$rodada")
  for i in {1..30}; do [[ -s "$dir/filho.pid" ]] && break; sleep .1; done
  grupo=$(cat "$dir/grupo.pid")
  filho=$(cat "$dir/filho.pid")
  [[ $(ps -o pgid= -p "$filho" | tr -d ' ') == "$grupo" ]]
  if [[ $modo == parar ]]; then
    (cd "$dir" && bash na_vm.sh --parar)
    # Um disparo atrasado e uma segunda limpeza não reanimam a rodada.
    (cd "$dir" && bash na_vm.sh --lancar "$(( $(date +%s) + 20 ))" smoke && bash na_vm.sh --parar)
    [[ $(cat "$dir/grupo.pid") == "$grupo" ]]
  fi
  for i in {1..80}; do [[ -z $(ativos "$grupo") ]] && break; sleep .15; done
  [[ -z $(ativos "$grupo") ]]
  kill -0 "$sentinela"
  echo "$modo grupo=$grupo filho=$filho sentinela=$sentinela verificado"
done
"""


@pytest.mark.skipif(sys.platform != "linux", reason="verificação do PGID depende do /proc Linux")
def test_processo_real_ssh_teto_e_sinais_restritos(tmp_path):
    subprocess.run(
        ["bash", "-c", CARGA_LINUX, "--", str(RAIZ / "colab/sft/na_vm.sh"), str(tmp_path)],
        check=True,
        timeout=35,
    )
