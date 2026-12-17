"""Registros em memória da entrevista ao vivo (specs/fase-mvp-1-criterios.md §3.2 e §3.3).

Valem para um worker uvicorn só, que é como o serviço roda (`Dockerfile`). Com mais de um
worker, cada um teria o seu registro e as regras abaixo deixariam de valer.
"""

import time
from uuid import UUID

from fastapi import WebSocket


class ConexoesAtivas:
    """Uma conexão ativa por Tentativa: a mais nova toma o lugar da anterior."""

    def __init__(self) -> None:
        self._por_tentativa: dict[UUID, WebSocket] = {}

    def registrar(self, tentativa_id: UUID, websocket: WebSocket) -> WebSocket | None:
        """Registra a conexão e devolve a anterior da mesma Tentativa, se houver (quem chama fecha)."""
        anterior = self._por_tentativa.get(tentativa_id)
        self._por_tentativa[tentativa_id] = websocket
        return anterior if anterior is not websocket else None

    def ativa(self, tentativa_id: UUID, websocket: WebSocket) -> bool:
        return self._por_tentativa.get(tentativa_id) is websocket

    def remover(self, tentativa_id: UUID, websocket: WebSocket) -> None:
        """Remove só se ainda for esta a conexão registrada (nunca a mais nova que tomou o lugar)."""
        if self._por_tentativa.get(tentativa_id) is websocket:
            del self._por_tentativa[tentativa_id]


class TokensUsados:
    """Token de voz de uso único: guarda a assinatura até a validade dele."""

    def __init__(self) -> None:
        self._validade_por_assinatura: dict[str, int] = {}

    def consumir(self, assinatura: str, exp_epoch_seconds: int, agora: int | None = None) -> bool:
        """`True` na primeira vez; `False` se o token já foi usado. Descarta os vencidos."""
        agora = int(time.time()) if agora is None else agora
        for chave, validade in list(self._validade_por_assinatura.items()):
            if validade < agora:
                del self._validade_por_assinatura[chave]
        if assinatura in self._validade_por_assinatura:
            return False
        self._validade_por_assinatura[assinatura] = exp_epoch_seconds
        return True

    def __len__(self) -> int:
        return len(self._validade_por_assinatura)
