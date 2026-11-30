"""Portão do Relato v2: a validação por código que a recompensa exige.

O portão é tudo ou nada (ADR 0005 e emenda de 29/11/2026 do ADR 0001). Um Relato que viola
qualquer regra recebe −1 na recompensa, e uma Cadeia de evidências longa não ganha nada por ser
longa. O mesmo portão serve de Validador do Runtime agêntico: um Relato reprovado vai ao SOC
marcado como inválido, com as violações como motivo.

O portão recebe o texto que o modelo gerou, o Recorte e as respostas das chamadas de Ferramenta
de leitura do episódio, na ordem em que foram feitas. A chamada de índice ``i`` recebe o
identificador ``c{i + 1}``.

Onde se procura um trecho literal (busca exata, sensível a maiúsculas):

- no Recorte, em cada linha do que o modelo viu: o Contexto, as declarações de Sinal e de Recorte
  incompleto e o Registro já escapado. Um trecho não atravessa linhas;
- na resposta de uma chamada válida, no texto que o template do Gemma 4 mostra ao modelo
  (``format_tool_response_block``), partido nos delimitadores de string ``<|"|>``. Assim
  ``falhas_de_senha:5`` e cada linha de Registro devolvida são literais, mas um trecho que
  atravessa um delimitador não é.

Os IoCs e endereços do ``normalized_event`` seguem a métrica do contrato v1: busca literal e
insensível a maiúsculas.

Regras e códigos (``Violacao.regra``):

- ``json_invalido`` e ``schema_invalido``: a saída não é JSON puro ou não cabe no schema.
- ``evidencia_id_repetido``, ``evidencia_de_chamada_inexistente``,
  ``evidencia_de_chamada_invalida`` e ``evidencia_nao_literal``: toda Evidência está literalmente
  na origem declarada, que é o Recorte ou uma resposta que a ferramenta realmente devolveu.
- ``ioc_nao_literal``: IoCs e endereços literais no Recorte ou nas respostas.
- ``fato_sem_evidencia``: todo fato cita uma Evidência que existe e foi encontrada.
- ``ausencia_sem_chamada_vazia``: uma ausência cita uma chamada válida que voltou sem linhas.
- ``referencia_inexistente``: a referência de uma inferência existe.
- ``evidencia_vazia_em_benigno`` e ``benigno_so_com_ausencia``: num Veredito não-Alerta, nenhuma
  Evidência vem de busca vazia (ADR 0005) e algum fato sustenta o Veredito (ADR 0001).
- ``chamada_fora_da_cadeia``: toda chamada feita aparece na Cadeia, citada direto ou pela origem
  de uma Evidência citada.
- ``conclusao_ausente``, ``conclusao_divergente`` e ``conclusao_antes_do_fim``: o último passo, e
  só ele, traz o ``veredito``, igual ao Veredito da triagem.
- ``hipotese_sem_evidencia``, ``componente_nao_literal``, ``cve_nao_literal`` e
  ``cwe_fora_da_lista``: a Hipótese de vulnerabilidade cita Evidência que existe, e o componente
  e o CVE são literais. A CWE só é conferida quando a lista fechada é informada.
- ``handoff_resumo_longo``, ``handoff_chamada_inexistente``, ``handoff_consulta_invalida``,
  ``handoff_consulta_nao_literal``, ``handoff_hipotese_incompleta``,
  ``handoff_criterio_sem_hipotese`` e ``handoff_com_codigo``: o Handoff é válido.

Limites declarados:

- "Nenhum passo contradiz o Contexto" só é conferido na parte determinística: a ausência que
  contradiria a contagem que a ferramenta calculou e a Evidência fora da origem declarada. A
  contradição semântica entre uma afirmação e o Contexto não é checável por código.
- A ausência de exploit e de código no Handoff é conferida por heurística (``parece_codigo``).
  Ela pega marcas de código e de linha de comando, mas não prova que o texto é inofensivo.
- A lista fechada de CWE ainda não existe. Sem ela, a CWE só tem o formato conferido pelo schema.
- A contagem de frases do resumo usa pontuação final seguida de espaço. Abreviações contam como
  fim de frase.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field

from pydantic import ValidationError

from . import ferramentas
from .ferramentas import ChamadaInvalida, Resposta
from .recorte import Recorte
from .relato import MAX_FRASES_DO_RESUMO, NAO_ALERTAS, RelatoV2

JSON_INVALIDO = "json_invalido"
SCHEMA_INVALIDO = "schema_invalido"
EVIDENCIA_ID_REPETIDO = "evidencia_id_repetido"
EVIDENCIA_DE_CHAMADA_INEXISTENTE = "evidencia_de_chamada_inexistente"
EVIDENCIA_DE_CHAMADA_INVALIDA = "evidencia_de_chamada_invalida"
EVIDENCIA_NAO_LITERAL = "evidencia_nao_literal"
IOC_NAO_LITERAL = "ioc_nao_literal"
FATO_SEM_EVIDENCIA = "fato_sem_evidencia"
AUSENCIA_SEM_CHAMADA_VAZIA = "ausencia_sem_chamada_vazia"
REFERENCIA_INEXISTENTE = "referencia_inexistente"
EVIDENCIA_VAZIA_EM_BENIGNO = "evidencia_vazia_em_benigno"
BENIGNO_SO_COM_AUSENCIA = "benigno_so_com_ausencia"
CHAMADA_FORA_DA_CADEIA = "chamada_fora_da_cadeia"
CONCLUSAO_AUSENTE = "conclusao_ausente"
CONCLUSAO_DIVERGENTE = "conclusao_divergente"
CONCLUSAO_ANTES_DO_FIM = "conclusao_antes_do_fim"
HIPOTESE_SEM_EVIDENCIA = "hipotese_sem_evidencia"
COMPONENTE_NAO_LITERAL = "componente_nao_literal"
CVE_NAO_LITERAL = "cve_nao_literal"
CWE_FORA_DA_LISTA = "cwe_fora_da_lista"
HANDOFF_RESUMO_LONGO = "handoff_resumo_longo"
HANDOFF_CHAMADA_INEXISTENTE = "handoff_chamada_inexistente"
HANDOFF_CONSULTA_INVALIDA = "handoff_consulta_invalida"
HANDOFF_CONSULTA_NAO_LITERAL = "handoff_consulta_nao_literal"
HANDOFF_HIPOTESE_INCOMPLETA = "handoff_hipotese_incompleta"
HANDOFF_CRITERIO_SEM_HIPOTESE = "handoff_criterio_sem_hipotese"
HANDOFF_COM_CODIGO = "handoff_com_codigo"

ORIGEM_RECORTE = "recorte"
ASPAS_GEMMA4 = '<|"|>'

_FIM_DE_FRASE = re.compile(r"(?<=[.!?…])\s+")
# Marcas de código e de linha de comando. É heurística: não prova que o texto é inofensivo.
_CODIGO = re.compile(
    r"`"
    r"|<\s*script\b|<\?php|#!/"
    r"|\$\(|\$\{"
    r"|\|\s*(?:ba|z)?sh\b|&&|\|\|"
    r"|;\s*(?:rm|curl|wget|nc|bash|sh|chmod)\b"
    r"|\b(?:curl|wget)\s+(?:-|https?://)"
    r"|\bnc\s+-"
    r"|\b(?:python3?|perl|ruby|php|node|bash|sh|zsh|powershell(?:\.exe)?)\s+-[cCeE]\b"
    r"|\bInvoke-(?:Expression|WebRequest)\b"
    r"|\b(?:eval|exec|system)\s*\("
    r"|^\s*(?:import|from)\s+\w+"
    r"|\bdef\s+\w+\s*\(",
    re.IGNORECASE | re.MULTILINE,
)


@dataclass(frozen=True)
class Violacao:
    regra: str
    detalhe: str


@dataclass(frozen=True)
class ResultadoDoPortao:
    """Resultado do portão. ``localizacao`` diz onde cada Evidência foi encontrada."""

    relato: RelatoV2 | None
    violacoes: tuple[Violacao, ...]
    localizacao: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    @property
    def aprovado(self) -> bool:
        return self.relato is not None and not self.violacoes

    @property
    def regras(self) -> frozenset[str]:
        return frozenset(v.regra for v in self.violacoes)


@dataclass(frozen=True)
class Segmento:
    """Texto contínuo que o modelo viu, com o lugar de onde veio."""

    local: str
    texto: str


def identificador_da_chamada(indice: int) -> str:
    return f"c{indice + 1}"


def formatar_argumento(valor: object) -> str:
    """Reproduz ``format_argument`` do template do Gemma 4 com ``escape_keys=False``."""
    if valor is None:
        return "null"
    if isinstance(valor, str):
        return ASPAS_GEMMA4 + valor + ASPAS_GEMMA4
    if isinstance(valor, bool):
        return "true" if valor else "false"
    if isinstance(valor, Mapping):
        itens = sorted(valor.items(), key=lambda par: str(par[0]).lower())
        return "{" + ",".join(f"{chave}:{formatar_argumento(v)}" for chave, v in itens) + "}"
    if isinstance(valor, (list, tuple)):
        return "[" + ",".join(formatar_argumento(item) for item in valor) + "]"
    return str(valor)


def segmentos_do_recorte(recorte: Recorte) -> list[Segmento]:
    """Linhas do Recorte como o modelo as vê em ``texto_v2``, sem os delimitadores de seção."""
    contexto = [linha.texto for linha in recorte.contexto]
    declarados = recorte.linhas_de_contexto_v2()[len(contexto) :]
    segmentos = [Segmento("recorte.contexto", texto) for texto in contexto]
    segmentos += [Segmento("recorte.sinal", texto) for texto in declarados]
    segmentos += [Segmento("recorte.registro", linha.renderizada()) for linha in recorte.registro]
    return segmentos


def segmentos_da_resposta(identificador: str, resposta: Resposta) -> list[Segmento]:
    """Texto da resposta como o template do Gemma 4 o mostra. Chamada inválida não tem nenhum."""
    if resposta.erro is not None:
        return []
    corpo = resposta.para_template()
    calculado = {chave: valor for chave, valor in corpo.items() if chave != "registro"}
    texto = ",".join(
        f"{chave}:{formatar_argumento(valor)}"
        for chave, valor in sorted(calculado.items(), key=lambda par: par[0].lower())
    )
    segmentos = [
        Segmento(f"{identificador}.contexto", parte) for parte in texto.split(ASPAS_GEMMA4) if parte
    ]
    segmentos += [Segmento(f"{identificador}.registro", linha) for linha in corpo["registro"]]
    return segmentos


def contar_frases(texto: str) -> int:
    return len([parte for parte in _FIM_DE_FRASE.split(texto.strip()) if parte.strip()])


def parece_codigo(texto: str) -> bool:
    return _CODIGO.search(texto) is not None


class _Episodio:
    """Recorte e chamadas de um episódio, com as buscas literais que o portão usa."""

    def __init__(self, recorte: Recorte, chamadas: Sequence[Resposta]):
        self.recorte = segmentos_do_recorte(recorte)
        self.chamadas = {identificador_da_chamada(i): r for i, r in enumerate(chamadas)}
        self.respostas = {
            identificador: segmentos_da_resposta(identificador, resposta)
            for identificador, resposta in self.chamadas.items()
        }

    def todos(self) -> list[Segmento]:
        return self.recorte + [s for segmentos in self.respostas.values() for s in segmentos]

    def valida(self, identificador: str) -> bool:
        resposta = self.chamadas.get(identificador)
        return resposta is not None and resposta.erro is None

    def vazia(self, identificador: str) -> bool:
        """Chamada válida que voltou sem linhas: a busca vazia dos ADRs 0001 e 0005."""
        return self.valida(identificador) and self.chamadas[identificador].linhas_encontradas == 0

    @staticmethod
    def _locais(trecho: str, segmentos: list[Segmento]) -> tuple[str, ...]:
        return tuple(dict.fromkeys(s.local for s in segmentos if trecho in s.texto))

    def localizar(self, trecho: str, origem: str) -> tuple[str, ...]:
        if origem == ORIGEM_RECORTE:
            return self._locais(trecho, self.recorte)
        return self._locais(trecho, self.respostas.get(origem, []))

    def literal(self, valor: str) -> bool:
        return bool(self._locais(valor, self.todos()))

    def literal_sem_caixa(self, valor: str) -> bool:
        alvo = valor.casefold()
        return any(alvo in s.texto.casefold() for s in self.todos())


def conferir(
    texto: str,
    recorte: Recorte,
    chamadas: Sequence[Resposta] = (),
    *,
    cwes_permitidos: Collection[str] | None = None,
) -> ResultadoDoPortao:
    """Passe o texto gerado pelo portão inteiro: JSON, schema e regras."""
    try:
        relato = RelatoV2.model_validate_json(texto)
    except ValidationError as erro:
        tipos = {item["type"] for item in erro.errors()}
        regra = JSON_INVALIDO if "json_invalid" in tipos else SCHEMA_INVALIDO
        return ResultadoDoPortao(None, (Violacao(regra, str(erro)),))
    return conferir_relato(relato, recorte, chamadas, cwes_permitidos=cwes_permitidos)


def conferir_relato(
    relato: RelatoV2,
    recorte: Recorte,
    chamadas: Sequence[Resposta] = (),
    *,
    cwes_permitidos: Collection[str] | None = None,
) -> ResultadoDoPortao:
    """Confira as regras de um Relato que já passou no schema."""
    episodio = _Episodio(recorte, chamadas)
    violacoes: list[Violacao] = []
    localizacao = _regras_da_evidencia(relato, episodio, violacoes)
    _regra_dos_iocs(relato, episodio, violacoes)
    _regras_da_cadeia(relato, episodio, localizacao, violacoes)
    _regras_da_hipotese(relato, episodio, cwes_permitidos, violacoes)
    _regras_do_handoff(relato, episodio, violacoes)
    return ResultadoDoPortao(relato, tuple(violacoes), localizacao)


def _regras_da_evidencia(
    relato: RelatoV2, episodio: _Episodio, violacoes: list[Violacao]
) -> dict[str, tuple[str, ...]]:
    localizacao: dict[str, tuple[str, ...]] = {}
    for evidencia in relato.evidencia:
        if evidencia.id in localizacao:
            violacoes.append(Violacao(EVIDENCIA_ID_REPETIDO, evidencia.id))
            continue
        localizacao[evidencia.id] = ()
        origem = evidencia.origem
        if origem != ORIGEM_RECORTE and origem not in episodio.chamadas:
            violacoes.append(
                Violacao(EVIDENCIA_DE_CHAMADA_INEXISTENTE, f"{evidencia.id} cita {origem}")
            )
            continue
        if origem != ORIGEM_RECORTE and not episodio.valida(origem):
            violacoes.append(
                Violacao(EVIDENCIA_DE_CHAMADA_INVALIDA, f"{evidencia.id} cita {origem}")
            )
            continue
        locais = episodio.localizar(evidencia.trecho, origem)
        if not locais:
            violacoes.append(
                Violacao(EVIDENCIA_NAO_LITERAL, f"{evidencia.id} não está literal em {origem}")
            )
        localizacao[evidencia.id] = locais
    return localizacao


def _regra_dos_iocs(relato: RelatoV2, episodio: _Episodio, violacoes: list[Violacao]) -> None:
    evento = relato.normalized_event
    candidatos: dict[str, str] = {}
    for valor in [*evento.iocs, evento.src_ip, evento.dst_ip]:
        if valor is not None:
            candidatos.setdefault(valor.casefold(), valor)
    for valor in candidatos.values():
        if not episodio.literal_sem_caixa(valor):
            violacoes.append(Violacao(IOC_NAO_LITERAL, valor))


def _regras_da_cadeia(
    relato: RelatoV2,
    episodio: _Episodio,
    localizacao: Mapping[str, tuple[str, ...]],
    violacoes: list[Violacao],
) -> None:
    passos = relato.cadeia_de_evidencias
    evidencias = {}
    for evidencia in relato.evidencia:
        evidencias.setdefault(evidencia.id, evidencia)
    encontradas = {identificador for identificador, locais in localizacao.items() if locais}

    for numero, passo in enumerate(passos, 1):
        ref = passo.ref
        if passo.tipo == "fato":
            if ref not in encontradas:
                violacoes.append(Violacao(FATO_SEM_EVIDENCIA, f"passo {numero} cita {ref}"))
        elif passo.tipo == "ausencia":
            if not episodio.vazia(ref):
                violacoes.append(Violacao(AUSENCIA_SEM_CHAMADA_VAZIA, f"passo {numero} cita {ref}"))
        elif ref not in evidencias and ref not in episodio.chamadas:
            violacoes.append(Violacao(REFERENCIA_INEXISTENTE, f"passo {numero} cita {ref}"))

    if relato.triage.verdict in NAO_ALERTAS:
        for evidencia in evidencias.values():
            if episodio.vazia(evidencia.origem):
                violacoes.append(
                    Violacao(EVIDENCIA_VAZIA_EM_BENIGNO, f"{evidencia.id} vem de busca vazia")
                )
        sustenta = any(
            passo.tipo == "fato"
            and passo.ref in encontradas
            and not episodio.vazia(evidencias[passo.ref].origem)
            for passo in passos
        )
        if not sustenta:
            violacoes.append(
                Violacao(BENIGNO_SO_COM_AUSENCIA, f"nenhum fato sustenta {relato.triage.verdict}")
            )

    citadas: set[str] = set()
    for passo in passos:
        if passo.ref in episodio.chamadas:
            citadas.add(passo.ref)
        elif passo.ref in evidencias:
            citadas.add(evidencias[passo.ref].origem)
    for identificador in episodio.chamadas:
        if identificador not in citadas:
            violacoes.append(Violacao(CHAMADA_FORA_DA_CADEIA, identificador))

    for numero, passo in enumerate(passos[:-1], 1):
        if passo.veredito is not None:
            violacoes.append(Violacao(CONCLUSAO_ANTES_DO_FIM, f"passo {numero}"))
    ultimo = passos[-1]
    if ultimo.veredito is None:
        violacoes.append(Violacao(CONCLUSAO_AUSENTE, f"passo {len(passos)}"))
    elif ultimo.veredito != relato.triage.verdict:
        violacoes.append(
            Violacao(
                CONCLUSAO_DIVERGENTE,
                f"cadeia conclui {ultimo.veredito}, triagem diz {relato.triage.verdict}",
            )
        )


def _regras_da_hipotese(
    relato: RelatoV2,
    episodio: _Episodio,
    cwes_permitidos: Collection[str] | None,
    violacoes: list[Violacao],
) -> None:
    hipotese = relato.hipotese_de_vulnerabilidade
    if hipotese is None:
        return
    ids = {evidencia.id for evidencia in relato.evidencia}
    for identificador in hipotese.evidencia:
        if identificador not in ids:
            violacoes.append(Violacao(HIPOTESE_SEM_EVIDENCIA, identificador))
    if not episodio.literal(hipotese.componente):
        violacoes.append(Violacao(COMPONENTE_NAO_LITERAL, hipotese.componente))
    if hipotese.cve is not None and not episodio.literal(hipotese.cve):
        violacoes.append(Violacao(CVE_NAO_LITERAL, hipotese.cve))
    if cwes_permitidos is not None and hipotese.cwe not in cwes_permitidos:
        violacoes.append(Violacao(CWE_FORA_DA_LISTA, hipotese.cwe))


def _regras_do_handoff(relato: RelatoV2, episodio: _Episodio, violacoes: list[Violacao]) -> None:
    handoff = relato.handoff
    frases = contar_frases(handoff.resumo)
    if frases > MAX_FRASES_DO_RESUMO:
        violacoes.append(Violacao(HANDOFF_RESUMO_LONGO, f"{frases} frases"))
    for item in handoff.verificado:
        if item.chamada not in episodio.chamadas:
            violacoes.append(Violacao(HANDOFF_CHAMADA_INEXISTENTE, item.chamada))
    for consulta in handoff.proximas_consultas:
        try:
            ferramentas.validar(consulta.nome, consulta.argumentos)
        except ChamadaInvalida as erro:
            violacoes.append(Violacao(HANDOFF_CONSULTA_INVALIDA, f"{consulta.nome}: {erro}"))
            continue
        for argumento, valor in consulta.argumentos.items():
            if isinstance(valor, str) and not episodio.literal(valor):
                violacoes.append(
                    Violacao(HANDOFF_CONSULTA_NAO_LITERAL, f"{consulta.nome}.{argumento}={valor}")
                )

    tem_hipotese = relato.hipotese_de_vulnerabilidade is not None
    campos = (handoff.criterio, handoff.validacao_em_laboratorio)
    if tem_hipotese and any(campo is None for campo in campos):
        violacoes.append(
            Violacao(HANDOFF_HIPOTESE_INCOMPLETA, "faltam critério ou validação em laboratório")
        )
    if not tem_hipotese and any(campo is not None for campo in campos):
        violacoes.append(
            Violacao(HANDOFF_CRITERIO_SEM_HIPOTESE, "critério ou validação sem Hipótese")
        )

    textos = [handoff.resumo, *(item.achado for item in handoff.verificado)]
    textos += [campo for campo in campos if campo is not None]
    for texto in textos:
        if parece_codigo(texto):
            violacoes.append(Violacao(HANDOFF_COM_CODIGO, texto[:80]))
