"""
Agente avaliador — grafo multi-nó (fase-3-criterios.md). Duas camadas:

1. Paralela: 6 nós de pilar (uma competência cada, agnóstica de vaga) + 1 nó de
   texto/feedback (pontos fortes/fracos, feedback, e a extração das perguntas feitas
   nesta tentativa — sem chamada de LLM extra pra isso).
2. Sequencial, só do lado do Objetivo: agregação de `nota_geral` (paralela ao resto
   desta camada) → `objetivo_kb` (reescreve o KB da vaga/track + funde a lista de
   perguntas, sem duplicata) → `planejador_perguntas` (só roda depois, precisa da
   lista já atualizada). Em paralelo com esses dois: `usuario_kb` (comportamental,
   agnóstico de vaga, sem histórico de perguntas).

3. Fase MVP-3 (specs/fase-mvp-3-criterios.md): `analise_perguntas` roda em paralelo desde o
   início (análise por pergunta + 3 prioridades para o relatório), com os trechos citados
   conferidos contra a transcrição antes de sair.

Cada nó tem seu próprio modelo (todos `OPENAI_CHAT_MODEL` por ora, ver app/models.py; a
arquitetura não tem um `MODEL` único compartilhado — ver `NODE_MODELS`).
"""

import logging
import re
import time
import unicodedata
from pathlib import Path
from typing import Annotated, TypedDict

from langchain_openai import ChatOpenAI
from langgraph.graph import END, StateGraph
from pydantic import BaseModel, Field

from app.models import ANALISE_MODEL, CHAT_MODEL

logger = logging.getLogger("ensaia.avaliador")

_PROMPTS_DIR = Path(__file__).parent.parent / "prompts"

NODE_MODELS: dict[str, str] = {
    "escuta_resposta": CHAT_MODEL,
    "clareza": CHAT_MODEL,
    "exemplos_concretos": CHAT_MODEL,
    "fechamento": CHAT_MODEL,
    "estrutura_resposta": CHAT_MODEL,
    "concisao": CHAT_MODEL,
    "texto_feedback": CHAT_MODEL,
    "objetivo_kb": CHAT_MODEL,
    "planejador_perguntas": CHAT_MODEL,
    "usuario_kb": CHAT_MODEL,
    "analise_perguntas": ANALISE_MODEL,
}

MAX_TRECHO = 200

_PILARES: dict[str, str] = {
    "escuta_resposta": "pilar_escuta_resposta.md",
    "clareza": "pilar_clareza.md",
    "exemplos_concretos": "pilar_exemplos_concretos.md",
    "fechamento": "pilar_fechamento.md",
    "estrutura_resposta": "pilar_estrutura_resposta.md",
    "concisao": "pilar_concisao.md",
}


def build_llms(api_key: str) -> dict[str, ChatOpenAI]:
    return {name: ChatOpenAI(model=model, api_key=api_key) for name, model in NODE_MODELS.items()}


def _load_prompt(filename: str) -> str:
    return (_PROMPTS_DIR / filename).read_text(encoding="utf-8").strip()


def load_system_prompt() -> str:
    """Prompt do nó de texto/feedback — nome mantido por compatibilidade com o teste existente."""
    return _load_prompt("evaluator_system.md")


class HistoricoTentativa(TypedDict):
    numero: int
    notaGeral: str | None
    feedbackTexto: str | None


class PerguntaRespondida(TypedDict):
    pergunta: str
    respostaResumo: str
    qualidade: str


class PilarOutput(BaseModel):
    nota: float = Field(description="Nota de 0 a 10, pode ter uma casa decimal")


class PerguntaRespondidaSchema(BaseModel):
    pergunta: str
    resposta_resumo: str
    qualidade: str


class TextoFeedbackOutput(BaseModel):
    """Espelha o que `PythonVereditoLlmClient` (Kotlin) espera pra pontos_fortes/pontos_fracos/feedback_texto, mais a extração de perguntas."""

    pontos_fortes: list[str]
    pontos_fracos: list[str]
    feedback_texto: str
    perguntas: list[PerguntaRespondidaSchema]


class AnalisePerguntaSchema(BaseModel):
    numero: int = Field(description="Número da pergunta principal do roteiro, de 1 a 7")
    pergunta: str
    trecho: str = Field(description="Frase literal da pessoa, copiada da transcrição; vazio se não houver")
    nota: int = Field(description="Nota inteira de 0 a 10 para a resposta")
    faltou: str
    exemplo_melhor: str


class PrioridadeSchema(BaseModel):
    titulo: str
    como_treinar: str


class AnalisePerguntasOutput(BaseModel):
    perguntas: list[AnalisePerguntaSchema]
    prioridades: list[PrioridadeSchema] = Field(description="Exatamente 3 prioridades")


class ObjetivoKbOutput(BaseModel):
    kb_atualizado: str


class PlanejadorOutput(BaseModel):
    perguntas_sugeridas: str


class UsuarioKbOutput(BaseModel):
    kb_atualizado: str


def _build_user_content(
    transcript: object,
    historico: list[HistoricoTentativa],
    numero_tentativa: int | None = None,
    tentativas_anteriores: int | None = None,
) -> str:
    """Mesmo formato de `buildUserContent` no Kotlin — histórico primeiro, transcript depois."""
    if not historico:
        # Fase MVP-3 §1.8: "sem histórico" não é "primeira tentativa" (uma anterior pode ter
        # sido abandonada). Só chama de primeira quando o back confirma.
        if tentativas_anteriores == 0:
            historico_texto = "Nenhuma tentativa anterior neste Ensaio: esta é a primeira."
        else:
            historico_texto = (
                "Nenhuma tentativa anterior com relatório neste Ensaio. Não comente evolução e não diga "
                "que esta é a primeira tentativa."
            )
    else:
        historico_texto = "\n".join(
            f"Tentativa {t['numero']}: nota {t['notaGeral'] or 'N/A'} — {t['feedbackTexto'] or '(sem feedback)'}"
            for t in historico
        )
    return f"Histórico de tentativas anteriores:\n{historico_texto}\n\nTranscript da tentativa atual:\n{transcript}"


def _usage_from_raw(raw) -> dict:
    usage = raw.usage_metadata or {}
    cached = (usage.get("input_token_details") or {}).get("cache_read", 0)
    return {
        "input_tokens_fresh": max(usage.get("input_tokens", 0) - cached, 0),
        "input_tokens_cached": cached,
        "output_tokens": usage.get("output_tokens", 0),
    }


def _merge_perguntas(
    anteriores: list[PerguntaRespondida], novas: list[PerguntaRespondidaSchema]
) -> list[PerguntaRespondida]:
    """Funde a lista sem duplicar pergunta idêntica (mesmo texto exato) — garantido em
    código, não deixado a critério do LLM (fase-3-criterios.md)."""
    vistas = {p["pergunta"] for p in anteriores}
    merged: list[PerguntaRespondida] = list(anteriores)
    for p in novas:
        if p.pergunta not in vistas:
            merged.append({"pergunta": p.pergunta, "respostaResumo": p.resposta_resumo, "qualidade": p.qualidade})
            vistas.add(p.pergunta)
    return merged


def _normalizar(texto: str) -> str:
    sem_acento = "".join(c for c in unicodedata.normalize("NFD", texto.lower()) if unicodedata.category(c) != "Mn")
    return " ".join(re.sub(r"[^\w\s]", " ", sem_acento).split())


def _falas_da_pessoa(transcript: object) -> list[str]:
    if not isinstance(transcript, list):
        return [str(transcript)]
    return [str(t.get("texto", "")) for t in transcript if isinstance(t, dict) and t.get("role") == "user"]


def conferir_trechos(perguntas: list[dict], transcript: object, tentativa: str = "") -> list[dict]:
    """
    Fase MVP-3 §2: cada trecho citado precisa estar numa fala da pessoa (sem diferença de
    maiúscula, acento ou pontuação). O que não está vira `None`.
    """
    falas = [_normalizar(f) for f in _falas_da_pessoa(transcript)]
    conferidas = []
    for p in perguntas:
        trecho = (p.get("trecho") or "").strip()
        if trecho and not any(_normalizar(trecho) in f for f in falas if _normalizar(trecho)):
            logger.warning("trecho_removido (tentativa=%s, pergunta=%s)", tentativa, p.get("numero"))
            trecho = ""
        conferidas.append({**p, "trecho": trecho[:MAX_TRECHO] or None})
    return conferidas


def formatar_transcript_numerado(transcript: object) -> str:
    """Transcrição legível para a análise, com o número e o tipo de cada fala do entrevistador."""
    if not isinstance(transcript, list):
        return str(transcript)
    linhas = []
    for t in transcript:
        if not isinstance(t, dict):
            continue
        if t.get("role") == "assistant":
            marca = ""
            if isinstance(t.get("numeroPergunta"), int):
                marca = f" — pergunta {t['numeroPergunta']}, {t.get('tipoFala') or 'pergunta'}"
            linhas.append(f"[Entrevistador{marca}] {t.get('texto', '')}")
        else:
            linhas.append(f"[Pessoa] {t.get('texto', '')}")
    return "\n".join(linhas)


class EvaluatorState(TypedDict):
    transcript: object
    historico_anterior: list[HistoricoTentativa]
    numero_tentativa: int | None
    tentativas_anteriores: int | None
    kb_objetivo_anterior: str | None
    perguntas_anteriores: list[PerguntaRespondida]
    kb_usuario_anterior: str | None

    nota_escuta_resposta: float
    nota_clareza: float
    nota_exemplos_concretos: float
    nota_fechamento: float
    nota_estrutura_resposta: float
    nota_concisao: float
    nota_geral: float

    pontos_fortes: list[str]
    pontos_fracos: list[str]
    feedback_texto: str
    perguntas_desta_tentativa: list[PerguntaRespondidaSchema]

    kb_objetivo_atualizado: str
    perguntas_atualizadas: list[PerguntaRespondida]
    perguntas_sugeridas: str
    kb_usuario_atualizado: str

    analise_perguntas: list[dict] | None
    prioridades: list[dict] | None

    usages: Annotated[list[dict], lambda a, b: a + b]


def _user_content(state: EvaluatorState) -> str:
    return _build_user_content(
        state["transcript"], state["historico_anterior"], state.get("numero_tentativa"), state.get("tentativas_anteriores")
    )


def _analise_perguntas_node(state: EvaluatorState, llm) -> dict:
    structured_llm = llm.with_structured_output(AnalisePerguntasOutput, include_raw=True)
    result = structured_llm.invoke(
        [
            {"role": "system", "content": _load_prompt("analise_perguntas.md")},
            {"role": "user", "content": f"Transcrição da entrevista:\n{formatar_transcript_numerado(state['transcript'])}"},
        ],
    )
    parsed: AnalisePerguntasOutput = result["parsed"]
    perguntas = sorted(
        (
            {
                "numero": p.numero,
                "pergunta": p.pergunta.strip(),
                "trecho": p.trecho,
                "nota": min(max(p.nota, 0), 10),
                "faltou": p.faltou.strip(),
                "exemploMelhor": p.exemplo_melhor.strip(),
            }
            for p in parsed.perguntas
            if 1 <= p.numero <= 7
        ),
        key=lambda p: p["numero"],
    )[:7]
    prioridades = [{"titulo": p.titulo.strip(), "comoTreinar": p.como_treinar.strip()} for p in parsed.prioridades][:3]
    return {
        "analise_perguntas": conferir_trechos(perguntas, state["transcript"]) or None,
        # Menos de 3 não vale como "as 3 prioridades": o relatório mostra o formato antigo.
        "prioridades": prioridades if len(prioridades) == 3 else None,
        "usages": [_usage_from_raw(result["raw"])],
    }


def _pilar_node(state: EvaluatorState, llm, prompt_filename: str, state_key: str) -> dict:
    structured_llm = llm.with_structured_output(PilarOutput, include_raw=True)
    result = structured_llm.invoke(
        [
            {"role": "system", "content": _load_prompt(prompt_filename)},
            {"role": "user", "content": _user_content(state)},
        ],
    )
    return {state_key: result["parsed"].nota, "usages": [_usage_from_raw(result["raw"])]}


def _texto_feedback_node(state: EvaluatorState, llm) -> dict:
    structured_llm = llm.with_structured_output(TextoFeedbackOutput, include_raw=True)
    result = structured_llm.invoke(
        [
            {"role": "system", "content": load_system_prompt()},
            {"role": "user", "content": _user_content(state)},
        ],
    )
    parsed = result["parsed"]
    return {
        "pontos_fortes": parsed.pontos_fortes,
        "pontos_fracos": parsed.pontos_fracos,
        "feedback_texto": parsed.feedback_texto,
        "perguntas_desta_tentativa": parsed.perguntas,
        "usages": [_usage_from_raw(result["raw"])],
    }


def _agregacao_node(state: EvaluatorState) -> dict:
    pilares = [
        state["nota_escuta_resposta"],
        state["nota_clareza"],
        state["nota_exemplos_concretos"],
        state["nota_fechamento"],
        state["nota_estrutura_resposta"],
        state["nota_concisao"],
    ]
    return {"nota_geral": sum(pilares) / len(pilares)}


def _objetivo_kb_node(state: EvaluatorState, llm) -> dict:
    anterior = state["kb_objetivo_anterior"] or "(nenhum ainda — esta é a primeira tentativa desta vaga/track.)"
    resumo_tentativa = (
        f"Pontos fortes: {'; '.join(state['pontos_fortes']) or '(nenhum)'}\n"
        f"Pontos fracos: {'; '.join(state['pontos_fracos']) or '(nenhum)'}\n"
        f"Feedback: {state['feedback_texto']}"
    )
    structured_llm = llm.with_structured_output(ObjetivoKbOutput, include_raw=True)
    result = structured_llm.invoke(
        [
            {"role": "system", "content": _load_prompt("objetivo_kb_writer.md")},
            {
                "role": "user",
                "content": f"Base de conhecimento anterior:\n{anterior}\n\nTentativa mais recente:\n{resumo_tentativa}",
            },
        ],
    )
    perguntas_atualizadas = _merge_perguntas(state["perguntas_anteriores"], state["perguntas_desta_tentativa"])
    return {
        "kb_objetivo_atualizado": result["parsed"].kb_atualizado,
        "perguntas_atualizadas": perguntas_atualizadas,
        "usages": [_usage_from_raw(result["raw"])],
    }


def _planejador_perguntas_node(state: EvaluatorState, llm) -> dict:
    perguntas = state["perguntas_atualizadas"]
    if not perguntas:
        return {"perguntas_sugeridas": ""}

    lista = "\n".join(
        f"- \"{p['pergunta']}\" — resposta: {p['respostaResumo']} (qualidade: {p['qualidade']})" for p in perguntas
    )
    structured_llm = llm.with_structured_output(PlanejadorOutput, include_raw=True)
    result = structured_llm.invoke(
        [
            {"role": "system", "content": _load_prompt("planejador_perguntas.md")},
            {"role": "user", "content": f"Perguntas já feitas nesta vaga/track, com qualidade da resposta:\n{lista}"},
        ],
    )
    return {"perguntas_sugeridas": result["parsed"].perguntas_sugeridas, "usages": [_usage_from_raw(result["raw"])]}


def _usuario_kb_node(state: EvaluatorState, llm) -> dict:
    anterior = state["kb_usuario_anterior"] or "(nenhum ainda.)"
    resumo_tentativa = (
        f"Pontos fortes: {'; '.join(state['pontos_fortes']) or '(nenhum)'}\n"
        f"Pontos fracos: {'; '.join(state['pontos_fracos']) or '(nenhum)'}\n"
        f"Feedback: {state['feedback_texto']}"
    )
    structured_llm = llm.with_structured_output(UsuarioKbOutput, include_raw=True)
    result = structured_llm.invoke(
        [
            {"role": "system", "content": _load_prompt("usuario_kb_writer.md")},
            {
                "role": "user",
                "content": f"Base de conhecimento anterior:\n{anterior}\n\nTentativa mais recente:\n{resumo_tentativa}",
            },
        ],
    )
    return {"kb_usuario_atualizado": result["parsed"].kb_atualizado, "usages": [_usage_from_raw(result["raw"])]}


def _medido(nome: str, funcao):
    """Fase MVP-3 §5: tempo de cada nó no log, sem conteúdo."""

    def no(state):
        inicio = time.monotonic()
        try:
            return funcao(state)
        finally:
            logger.info("no=%s duracao_ms=%d", nome, int((time.monotonic() - inicio) * 1000))

    return no


def build_graph(llms: dict[str, ChatOpenAI]):
    graph = StateGraph(EvaluatorState)

    for nome, prompt_filename in _PILARES.items():
        state_key = f"nota_{nome}"
        graph.add_node(
            nome,
            _medido(nome, lambda state, _llm=llms[nome], _pf=prompt_filename, _sk=state_key: _pilar_node(state, _llm, _pf, _sk)),
        )

    graph.add_node("texto_feedback", _medido("texto_feedback", lambda state: _texto_feedback_node(state, llms["texto_feedback"])))
    graph.add_node("agregacao", _agregacao_node)
    graph.add_node("objetivo_kb", _medido("objetivo_kb", lambda state: _objetivo_kb_node(state, llms["objetivo_kb"])))
    graph.add_node(
        "planejador_perguntas",
        _medido("planejador_perguntas", lambda state: _planejador_perguntas_node(state, llms["planejador_perguntas"])),
    )
    graph.add_node("usuario_kb", _medido("usuario_kb", lambda state: _usuario_kb_node(state, llms["usuario_kb"])))
    # Sem LLM para a análise (testes antigos), o grafo roda como antes da Fase MVP-3.
    if "analise_perguntas" in llms:
        graph.add_node(
            "analise_perguntas",
            _medido("analise_perguntas", lambda state: _analise_perguntas_node(state, llms["analise_perguntas"])),
        )
        graph.set_entry_point("analise_perguntas")
        graph.add_edge("analise_perguntas", END)

    for nome in _PILARES:
        graph.set_entry_point(nome)
        graph.add_edge(nome, "agregacao")
    graph.set_entry_point("texto_feedback")

    graph.add_edge("agregacao", END)
    graph.add_edge("texto_feedback", "objetivo_kb")
    graph.add_edge("texto_feedback", "usuario_kb")
    graph.add_edge("objetivo_kb", "planejador_perguntas")
    graph.add_edge("planejador_perguntas", END)
    graph.add_edge("usuario_kb", END)

    return graph.compile()


def run_evaluator(
    llms: dict[str, ChatOpenAI],
    transcript: object,
    historico_anterior: list[HistoricoTentativa],
    kb_objetivo_anterior: str | None = None,
    perguntas_anteriores: list[PerguntaRespondida] | None = None,
    kb_usuario_anterior: str | None = None,
    numero_tentativa: int | None = None,
    tentativas_anteriores: int | None = None,
    tentativa_id: str | None = None,
) -> EvaluatorState:
    app = build_graph(llms)
    inicio = time.monotonic()
    result = app.invoke(
        {
            "transcript": transcript,
            "historico_anterior": historico_anterior,
            "numero_tentativa": numero_tentativa,
            "tentativas_anteriores": tentativas_anteriores,
            "analise_perguntas": None,
            "prioridades": None,
            "kb_objetivo_anterior": kb_objetivo_anterior,
            "perguntas_anteriores": perguntas_anteriores or [],
            "kb_usuario_anterior": kb_usuario_anterior,
            "usages": [],
        },
        # LangSmith (Fase MVP-7 §3): o trace leva o id da Tentativa para achar a sessão.
        config={"run_name": "avaliador", "metadata": {"tentativa_id": tentativa_id, "numero_tentativa": numero_tentativa}, "tags": ["avaliador"]},
    )
    logger.info("grafo do avaliador duracao_ms=%d", int((time.monotonic() - inicio) * 1000))
    return result
