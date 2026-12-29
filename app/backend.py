"""
Contexto da entrevista vindo do backend Kotlin, servidor a servidor (Fase MVP-2:
`ensaia-back › specs/fase-mvp-2-criterios.md` §2.3). O que o avaliador aprendeu sobre a pessoa
não passa pelo navegador, e a vaga não pode ser trocada por quem abre o console.
"""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx

from app.auth import VEREDITO_SERVICE_TOKEN_HEADER

TIMEOUT_SEGUNDOS = 5.0


@dataclass(frozen=True)
class ContextoEntrevista:
    vaga_titulo: str
    vaga_descricao: str | None
    estilo_entrevistador: str | None
    senioridade: str | None
    kb_objetivo: str | None
    perguntas_sugeridas: str | None
    kb_usuario: str | None
    # M2 (fase-seguranca-prod-criterios §M2): conversa guardada no back. `None` = back antigo,
    # sem o campo; lista (mesmo vazia) = o back manda e os turnos do navegador são ignorados.
    turnos: list[Any] | None = None


class ContextoIndisponivel(Exception):
    pass


def buscar_contexto(base_url: str, token_servico: str, tentativa_id: UUID) -> ContextoEntrevista:
    """Bloqueante: chamar fora do event loop. Qualquer falha vira `ContextoIndisponivel`."""
    try:
        resposta = httpx.get(
            f"{base_url}/internal/tentativas/{tentativa_id}/contexto-entrevista",
            headers={VEREDITO_SERVICE_TOKEN_HEADER: token_servico},
            timeout=TIMEOUT_SEGUNDOS,
        )
    except httpx.HTTPError as erro:
        raise ContextoIndisponivel(type(erro).__name__) from None
    if resposta.status_code != 200:
        raise ContextoIndisponivel(f"status {resposta.status_code}")
    try:
        dados = resposta.json()
        titulo = dados["vagaTitulo"]
    except (ValueError, KeyError, TypeError):
        raise ContextoIndisponivel("resposta fora do formato") from None
    if not isinstance(titulo, str) or not titulo.strip():
        raise ContextoIndisponivel("vaga sem título")
    return ContextoEntrevista(
        vaga_titulo=titulo,
        vaga_descricao=dados.get("vagaDescricao"),
        estilo_entrevistador=dados.get("estiloEntrevistador"),
        senioridade=dados.get("senioridade"),
        kb_objetivo=dados.get("kbObjetivo"),
        perguntas_sugeridas=dados.get("perguntasSugeridas"),
        kb_usuario=dados.get("kbUsuario"),
        turnos=dados.get("turnos") if isinstance(dados.get("turnos"), list) else None,
    )


def enviar_uso(base_url: str, token_servico: str, tentativa_id: UUID, uso: dict) -> bool:
    """
    Fase MVP-7 §2: soma o uso de uma conexão no back. Bloqueante: chamar fora do event loop.
    Devolve `True` se o back aceitou (200), `False` em qualquer falha, sem lançar.
    """
    try:
        resposta = httpx.post(
            f"{base_url}/internal/tentativas/{tentativa_id}/uso-voz",
            headers={VEREDITO_SERVICE_TOKEN_HEADER: token_servico},
            json=uso,
            timeout=TIMEOUT_SEGUNDOS,
        )
    except httpx.HTTPError:
        return False
    return resposta.status_code == 200


def enviar_transcricao(base_url: str, token_servico: str, tentativa_id: UUID, turnos: list[dict[str, Any]]) -> bool:
    """
    M2: guarda no back a conversa como o servidor a viu, para o relatório não depender do
    navegador. Bloqueante: chamar fora do event loop. `True` se o back aceitou, `False` em
    qualquer falha, sem lançar.
    """
    try:
        resposta = httpx.post(
            f"{base_url}/internal/tentativas/{tentativa_id}/transcricao",
            headers={VEREDITO_SERVICE_TOKEN_HEADER: token_servico},
            json={"turnos": turnos},
            timeout=TIMEOUT_SEGUNDOS,
        )
    except httpx.HTTPError:
        return False
    return resposta.status_code == 200
