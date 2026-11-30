"""Recompensa do RL do Guardião (ADR 0005, com os valores pré-registrados no ADR 0008).

- Relato reprovado no portão: −1.
- Relato errado: −custo/R, com o custo da Matriz de custo e R = 10 no treino.
- Relato certo: 1 − 0,5 × Peso de custo × custo de investigação, entre 0,5 e 1.

Relato certo é o que passa no portão e tem o mesmo Veredito da referência. O custo de investigação
é a média de duas frações, limitada a 1: as Chamadas desnecessárias divididas por 6 e os tokens
gerados divididos por 1.024. Só contam os tokens que o modelo gera; o chamador conta com o
tokenizer da rodada e exclui as respostas das ferramentas.

Chamada desnecessária (GLOSSARY.md) é a chamada duplicada, inválida, fora da janela permitida ou
além do mínimo de chamadas visto entre os Relatos corretos do mesmo Recorte:

- duplicada: mesmo nome e mesmos argumentos de uma chamada anterior do episódio;
- inválida: a ferramenta devolveu erro;
- fora da janela: ``janela_s`` fora de ``[1, janela_maxima_s]``. Com o catálogo atual, essa
  chamada também é inválida, mas a janela permitida fica como parâmetro;
- além do mínimo: entre as chamadas que não caem nos três casos acima (as úteis), as que passam
  do mínimo de chamadas úteis dos Relatos corretos do mesmo Recorte.

O mínimo depende de outros episódios, que o episódio sozinho não tem. Por isso ele é o parâmetro
``minimo_de_chamadas``. ``pontuar_grupo`` calcula o mínimo entre as trajetórias corretas do mesmo
grupo (as 8 do mesmo Recorte no RL). Quem preferir o mínimo visto em todo o histórico do treino
passa o valor a ``pontuar``. Sem o parâmetro, o episódio é a própria referência e nenhuma chamada
fica além do mínimo. Uma chamada cai em mais de um caso no máximo uma vez.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass

from soc_triage.schema import Verdict

from .ferramentas import JANELA_MAXIMA_S, Resposta
from .portao import ResultadoDoPortao, conferir
from .recorte import Recorte

R_DO_TREINO = 10.0
RAZOES_DA_AVALIACAO = (3.0, 10.0, 30.0)
PESOS_DE_CUSTO_DO_TREINO = (0.0, 0.25, 0.5, 0.75, 1.0)
RECOMPENSA_DO_PORTAO = -1.0
DIVISOR_DE_CHAMADAS = 6
DIVISOR_DE_TOKENS = 1024
FATOR_DO_CUSTO = 0.5

DUPLICADA = "duplicada"
INVALIDA = "invalida"
FORA_DA_JANELA = "fora_da_janela"
ALEM_DO_MINIMO = "alem_do_minimo"

# Matriz de custo do ADR 0008. Linha: Veredito de referência; coluna: Veredito do Relato.
# Cada célula é (custo fixo, múltiplo de R): custo = fixo + múltiplo × R.
MATRIZ_DE_CUSTO: dict[tuple[str, str], tuple[float, float]] = {
    ("malicious", "malicious"): (0.0, 0.0),
    ("malicious", "suspicious"): (1.0, 0.0),
    ("malicious", "benign"): (0.0, 1.0),
    ("malicious", "expected_admin"): (0.0, 1.0),
    ("suspicious", "malicious"): (0.5, 0.0),
    ("suspicious", "suspicious"): (0.0, 0.0),
    ("suspicious", "benign"): (0.0, 0.5),
    ("suspicious", "expected_admin"): (0.0, 0.5),
    ("benign", "malicious"): (1.5, 0.0),
    ("benign", "suspicious"): (1.0, 0.0),
    ("benign", "benign"): (0.0, 0.0),
    ("benign", "expected_admin"): (0.1, 0.0),
    ("expected_admin", "malicious"): (1.5, 0.0),
    ("expected_admin", "suspicious"): (1.0, 0.0),
    ("expected_admin", "benign"): (0.1, 0.0),
    ("expected_admin", "expected_admin"): (0.0, 0.0),
}


def custo_de_erro(referencia: Verdict, veredito: Verdict, r: float = R_DO_TREINO) -> float:
    """Custo da Matriz de custo para o par (referência, Relato), com R dado."""
    if r <= 0:
        raise ValueError("R precisa ser positivo")
    try:
        fixo, multiplo = MATRIZ_DE_CUSTO[(referencia, veredito)]
    except KeyError:
        raise ValueError(f"Veredito fora do contrato: {referencia!r}, {veredito!r}") from None
    return fixo + multiplo * r


def custo_de_investigacao(chamadas_desnecessarias: int, tokens_gerados: int) -> float:
    """Média das duas frações do ADR 0008, limitada a 1."""
    if chamadas_desnecessarias < 0 or tokens_gerados < 0:
        raise ValueError("Chamadas desnecessárias e tokens gerados não podem ser negativos")
    media = (chamadas_desnecessarias / DIVISOR_DE_CHAMADAS + tokens_gerados / DIVISOR_DE_TOKENS) / 2
    return min(1.0, media)


def recompensa(
    *,
    aprovado: bool,
    veredito_de_referencia: Verdict,
    veredito: Verdict | None,
    peso_de_custo: float,
    chamadas_desnecessarias: int,
    tokens_gerados: int,
    r: float = R_DO_TREINO,
) -> float:
    if not 0.0 <= peso_de_custo <= 1.0:
        raise ValueError("O Peso de custo fica entre 0 e 1")
    if not aprovado:
        return RECOMPENSA_DO_PORTAO
    if veredito is None:
        raise ValueError("Um Relato aprovado no portão tem Veredito")
    custo = custo_de_erro(veredito_de_referencia, veredito, r)
    if veredito != veredito_de_referencia:
        return -custo / r
    investigacao = custo_de_investigacao(chamadas_desnecessarias, tokens_gerados)
    return 1.0 - FATOR_DO_CUSTO * peso_de_custo * investigacao


# --------------------------------------------------------------------------------------
# Chamadas desnecessárias
# --------------------------------------------------------------------------------------


def _assinatura(resposta: Resposta) -> str:
    argumentos = {chave: valor for chave, valor in resposta.argumentos.items() if valor is not None}
    return json.dumps([resposta.nome, argumentos], sort_keys=True, ensure_ascii=False, default=str)


def _janela_permitida(resposta: Resposta, janela_maxima_s: int) -> bool:
    janela = resposta.argumentos.get("janela_s")
    if janela is None:
        return True
    valida = isinstance(janela, int) and not isinstance(janela, bool)
    return valida and 1 <= janela <= janela_maxima_s


def motivos_das_chamadas(
    chamadas: Sequence[Resposta],
    minimo_de_chamadas: int | None = None,
    janela_maxima_s: int = JANELA_MAXIMA_S,
) -> list[frozenset[str]]:
    """Motivos de cada chamada ser desnecessária, na ordem do episódio. Vazio é chamada útil."""
    vistas: set[str] = set()
    motivos: list[set[str]] = []
    for resposta in chamadas:
        atual: set[str] = set()
        assinatura = _assinatura(resposta)
        if assinatura in vistas:
            atual.add(DUPLICADA)
        vistas.add(assinatura)
        if resposta.erro is not None:
            atual.add(INVALIDA)
        if not _janela_permitida(resposta, janela_maxima_s):
            atual.add(FORA_DA_JANELA)
        motivos.append(atual)
    if minimo_de_chamadas is not None:
        if minimo_de_chamadas < 0:
            raise ValueError("O mínimo de chamadas não pode ser negativo")
        uteis = 0
        for atual in motivos:
            if not atual:
                uteis += 1
                if uteis > minimo_de_chamadas:
                    atual.add(ALEM_DO_MINIMO)
    return [frozenset(atual) for atual in motivos]


def chamadas_uteis(chamadas: Sequence[Resposta], janela_maxima_s: int = JANELA_MAXIMA_S) -> int:
    """Chamadas que não são duplicadas, inválidas nem fora da janela."""
    return sum(
        1 for motivos in motivos_das_chamadas(chamadas, None, janela_maxima_s) if not motivos
    )


def minimo_de_chamadas_uteis(
    trajetorias_corretas: Iterable[Sequence[Resposta]], janela_maxima_s: int = JANELA_MAXIMA_S
) -> int | None:
    """Mínimo de chamadas úteis entre os Relatos corretos do mesmo Recorte. Sem nenhum, None."""
    contagens = [chamadas_uteis(chamadas, janela_maxima_s) for chamadas in trajetorias_corretas]
    return min(contagens) if contagens else None


def contar_desnecessarias(
    chamadas: Sequence[Resposta],
    minimo_de_chamadas: int | None = None,
    janela_maxima_s: int = JANELA_MAXIMA_S,
) -> int:
    motivos = motivos_das_chamadas(chamadas, minimo_de_chamadas, janela_maxima_s)
    return sum(1 for atual in motivos if atual)


# --------------------------------------------------------------------------------------
# Episódio e grupo
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Trajetoria:
    """Um episódio: o texto final gerado, as respostas das chamadas e os tokens gerados."""

    texto: str
    chamadas: tuple[Resposta, ...]
    tokens_gerados: int


@dataclass(frozen=True)
class Pontuacao:
    recompensa: float
    portao: ResultadoDoPortao
    correto: bool
    custo_de_erro: float | None
    chamadas_desnecessarias: int
    custo_de_investigacao: float


def _correto(portao: ResultadoDoPortao, referencia: Verdict) -> bool:
    return portao.aprovado and portao.relato.triage.verdict == referencia


def _pontuacao(
    portao: ResultadoDoPortao,
    chamadas: Sequence[Resposta],
    *,
    veredito_de_referencia: Verdict,
    peso_de_custo: float,
    tokens_gerados: int,
    minimo_de_chamadas: int | None,
    r: float,
    janela_maxima_s: int,
) -> Pontuacao:
    veredito = portao.relato.triage.verdict if portao.aprovado else None
    desnecessarias = contar_desnecessarias(chamadas, minimo_de_chamadas, janela_maxima_s)
    valor = recompensa(
        aprovado=portao.aprovado,
        veredito_de_referencia=veredito_de_referencia,
        veredito=veredito,
        peso_de_custo=peso_de_custo,
        chamadas_desnecessarias=desnecessarias,
        tokens_gerados=tokens_gerados,
        r=r,
    )
    return Pontuacao(
        recompensa=valor,
        portao=portao,
        correto=_correto(portao, veredito_de_referencia),
        custo_de_erro=None
        if veredito is None
        else custo_de_erro(veredito_de_referencia, veredito, r),
        chamadas_desnecessarias=desnecessarias,
        custo_de_investigacao=custo_de_investigacao(desnecessarias, tokens_gerados),
    )


def pontuar(
    texto: str,
    recorte: Recorte,
    chamadas: Sequence[Resposta],
    *,
    veredito_de_referencia: Verdict,
    peso_de_custo: float,
    tokens_gerados: int,
    minimo_de_chamadas: int | None = None,
    r: float = R_DO_TREINO,
    janela_maxima_s: int = JANELA_MAXIMA_S,
    cwes_permitidos: Collection[str] | None = None,
) -> Pontuacao:
    """Passe o episódio pelo portão e calcule a recompensa."""
    return _pontuacao(
        conferir(texto, recorte, chamadas, cwes_permitidos=cwes_permitidos),
        chamadas,
        veredito_de_referencia=veredito_de_referencia,
        peso_de_custo=peso_de_custo,
        tokens_gerados=tokens_gerados,
        minimo_de_chamadas=minimo_de_chamadas,
        r=r,
        janela_maxima_s=janela_maxima_s,
    )


def pontuar_grupo(
    recorte: Recorte,
    trajetorias: Sequence[Trajetoria],
    *,
    veredito_de_referencia: Verdict,
    peso_de_custo: float,
    r: float = R_DO_TREINO,
    janela_maxima_s: int = JANELA_MAXIMA_S,
    cwes_permitidos: Collection[str] | None = None,
) -> list[Pontuacao]:
    """Pontue as trajetórias do mesmo Recorte, com o mínimo de chamadas tirado das corretas."""
    portoes = [
        conferir(trajetoria.texto, recorte, trajetoria.chamadas, cwes_permitidos=cwes_permitidos)
        for trajetoria in trajetorias
    ]
    minimo = minimo_de_chamadas_uteis(
        (
            trajetoria.chamadas
            for trajetoria, portao in zip(trajetorias, portoes, strict=True)
            if _correto(portao, veredito_de_referencia)
        ),
        janela_maxima_s,
    )
    return [
        _pontuacao(
            portao,
            trajetoria.chamadas,
            veredito_de_referencia=veredito_de_referencia,
            peso_de_custo=peso_de_custo,
            tokens_gerados=trajetoria.tokens_gerados,
            minimo_de_chamadas=minimo,
            r=r,
            janela_maxima_s=janela_maxima_s,
        )
        for trajetoria, portao in zip(trajetorias, portoes, strict=True)
    ]
