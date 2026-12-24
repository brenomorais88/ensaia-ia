"""
Agente entrevistador — conduz a conversa ao vivo (fase-2-criterios.md). Prompt de
sistema estático (`app/prompts/interviewer_system.md`, comportamento/regras) +
contexto da vaga montado em runtime (mesmo espírito do `_build_user_content` do
avaliador) + histórico de turnos da sessão atual, mantido em memória só durante a
conexão do WebSocket.

Grafo de um nó só (LangGraph), mesmo padrão do avaliador — o entrevistador não precisa
de ramificação nenhuma pra decidir a próxima fala.

Fase MVP-2 (specs/fase-mvp-2-criterios.md): roteiro de 7 perguntas. O LLM devolve a fala e
o tipo dela em JSON; quem conta as perguntas e decide o fim é o servidor (`app/roteiro.py`).
"""

import json
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal, TypedDict

from langchain_openai import ChatOpenAI
from langgraph.graph import END, StateGraph

from app.models import CHAT_MODEL

MODEL = CHAT_MODEL  # mesmo modelo do avaliador (app/models.py)
_PROMPT_PATH = Path(__file__).parent.parent / "prompts" / "interviewer_system.md"
_RETOMADA_PROMPT_PATH = Path(__file__).parent.parent / "prompts" / "interviewer_retomada.md"
_DESPEDIDA_PROMPT_PATHS = {
    "roteiro": Path(__file__).parent.parent / "prompts" / "interviewer_despedida.md",
    "turnos": Path(__file__).parent.parent / "prompts" / "interviewer_despedida.md",
    "tempo": Path(__file__).parent.parent / "prompts" / "interviewer_despedida_tempo.md",
}

TipoFala = Literal["pergunta", "aprofundamento", "despedida"]
MotivoFim = Literal["roteiro", "tempo", "turnos"]

_ROTULO_SENIORIDADE = {
    "estagio": "Estágio",
    "junior": "Júnior",
    "pleno": "Pleno",
    "senior": "Sênior",
    "lideranca": "Liderança",
}


@dataclass(frozen=True)
class FalaEntrevistador:
    texto: str
    tipo: TipoFala
    # Fase MVP-7 §1: tokens da chamada (entrada, cache, saída), para o custo da sessão.
    uso: dict | None = field(default=None, compare=False)

INSTRUCAO_CUMPRIMENTO = "Esta é a primeira mensagem da sessão. Cumprimente brevemente e faça a primeira pergunta."

_ESTILO_PADRAO = "Tranquilo"
_DESCRICAO_POR_ESTILO: dict[str, str] = {
    "Tranquilo": "tom acolhedor, perguntas abertas, ritmo calmo.",
    "Duro": "tom desafiador, perguntas diretas, pouco espaço pra rodeios.",
    "Técnico": "foco em profundidade técnica da vaga, perguntas específicas de conhecimento.",
    "Comportamental": "perguntas situacionais (o que a pessoa fez em uma situação real do passado).",
}


def load_system_prompt() -> str:
    return _PROMPT_PATH.read_text(encoding="utf-8").strip()


def load_despedida_prompt(motivo: MotivoFim) -> str:
    return _DESPEDIDA_PROMPT_PATHS[motivo].read_text(encoding="utf-8").strip()


def parse_fala(conteudo: str, padrao: TipoFala) -> FalaEntrevistador:
    """
    Lê `{"fala": ..., "tipo": ...}`. Resposta fora do formato vira a fala inteira com o tipo
    padrão: o servidor corrige a contagem de qualquer jeito (app/roteiro.py).
    """
    texto, tipo = conteudo.strip(), padrao
    try:
        dados = json.loads(conteudo)
    except (TypeError, ValueError):
        dados = None
    if isinstance(dados, dict) and isinstance(dados.get("fala"), str) and dados["fala"].strip():
        texto = dados["fala"].strip()
        if dados.get("tipo") in ("pergunta", "aprofundamento", "despedida"):
            tipo = dados["tipo"]
    return FalaEntrevistador(texto=texto, tipo=tipo)


def load_retomada_prompt() -> str:
    """Instrução de retomada depois de uma queda (specs/fase-mvp-1-criterios.md §3.1)."""
    return _RETOMADA_PROMPT_PATH.read_text(encoding="utf-8").strip()


class Turno(TypedDict):
    role: str  # "user" | "assistant"
    content: str


def build_contexto_vaga(
    vaga_titulo: str,
    vaga_descricao: str | None,
    estilo_entrevistador: str | None,
    kb_objetivo: str | None = None,
    perguntas_sugeridas: str | None = None,
    kb_usuario: str | None = None,
    senioridade: str | None = None,
) -> str:
    """
    `kb_objetivo`/`perguntas_sugeridas`/`kb_usuario` vêm do avaliador da tentativa
    anterior deste mesmo Objetivo (fase-3-criterios.md) — desde a Fase MVP-2 o serviço de voz
    busca no Kotlin, servidor a servidor (app/backend.py). Ausentes na primeira tentativa de um
    Objetivo novo, sem problema (entrevista roda só com a vaga).
    """
    estilo = estilo_entrevistador or _ESTILO_PADRAO
    estilo_descricao = _DESCRICAO_POR_ESTILO.get(estilo, _DESCRICAO_POR_ESTILO[_ESTILO_PADRAO])
    descricao = vaga_descricao or "(não informada)"
    contexto = (
        f"Vaga: {vaga_titulo}\n"
        f"Descrição da vaga: {descricao}\n"
        f"Estilo da entrevista: {estilo} — {estilo_descricao}\n"
        f"Senioridade da vaga: {_ROTULO_SENIORIDADE.get(senioridade or '', 'não informada')}"
    )
    if kb_objetivo:
        contexto += f"\n\nO que já se sabe sobre a pessoa nesta vaga/track (tentativas anteriores):\n{kb_objetivo}"
    if perguntas_sugeridas:
        contexto += f"\n\nSugestão do que explorar nesta entrevista:\n{perguntas_sugeridas}"
    if kb_usuario:
        contexto += f"\n\nPerfil comportamental conhecido da pessoa (de outras vagas também):\n{kb_usuario}"
    return contexto


class InterviewerState(TypedDict):
    contexto_vaga: str
    turnos: list[Turno]
    retomada: bool
    estado_roteiro: str | None
    despedida: MotivoFim | None
    resposta: str | None
    uso: dict | None


def uso_da_resposta(result) -> dict:
    """Tokens de uma resposta do LangChain: entrada total (cache incluído), parte em cache e saída."""
    usage = getattr(result, "usage_metadata", None) or {}
    return {
        "entrada": int(usage.get("input_tokens", 0) or 0),
        "cache": int((usage.get("input_token_details") or {}).get("cache_read", 0) or 0),
        "saida": int(usage.get("output_tokens", 0) or 0),
    }


def _generate_node(state: InterviewerState, llm: ChatOpenAI) -> InterviewerState:
    messages: list[dict] = [{"role": "system", "content": load_system_prompt()}]

    messages.append({"role": "system", "content": f"Contexto da vaga:\n{state['contexto_vaga']}"})

    # specs/fase-mvp-cache-criterios.md: o cache de prompt da OpenAI reaproveita o maior começo igual
    # entre chamadas. O estado do roteiro muda a cada turno; antes da conversa, ele quebrava o começo
    # logo depois do contexto. Agora vem depois do histórico, que só cresce.
    if not state["turnos"]:
        if state.get("estado_roteiro"):
            messages.append({"role": "system", "content": state["estado_roteiro"]})
        messages.append({"role": "user", "content": INSTRUCAO_CUMPRIMENTO})
    else:
        messages.extend({"role": t["role"], "content": t["content"]} for t in state["turnos"])
        if state.get("estado_roteiro"):
            messages.append({"role": "system", "content": state["estado_roteiro"]})
        if state.get("despedida"):
            messages.append({"role": "user", "content": load_despedida_prompt(state["despedida"])})
        elif state.get("retomada"):
            messages.append({"role": "user", "content": load_retomada_prompt()})

    result = llm.invoke(messages)
    return {**state, "resposta": result.content, "uso": uso_da_resposta(result)}


def build_graph(llm: ChatOpenAI):
    graph = StateGraph(InterviewerState)
    graph.add_node("generate", lambda state: _generate_node(state, llm))
    graph.set_entry_point("generate")
    graph.add_edge("generate", END)
    return graph.compile()


def run_interviewer(
    llm: ChatOpenAI,
    contexto_vaga: str,
    turnos: list[Turno],
    retomada: bool = False,
    estado_roteiro: str | None = None,
    despedida: MotivoFim | None = None,
    tentativa_id: str | None = None,
) -> FalaEntrevistador:
    """
    `retomada=True` só na primeira fala de uma conexão que recebeu `turnosAnteriores`.
    `despedida` pede a fala final (fim do roteiro, do tempo ou dos turnos).
    """
    app = build_graph(llm)
    result = app.invoke(
        {
            "contexto_vaga": contexto_vaga,
            "turnos": turnos,
            "retomada": retomada,
            "estado_roteiro": estado_roteiro,
            "despedida": despedida,
            "resposta": None,
            "uso": None,
        },
        # LangSmith (Fase MVP-7 §3): o trace leva o id da Tentativa para achar a sessão.
        config={"run_name": "entrevistador", "metadata": {"tentativa_id": tentativa_id}, "tags": ["entrevistador"]},
    )
    return replace(parse_fala(result["resposta"], "despedida" if despedida else "pergunta"), uso=result.get("uso"))
