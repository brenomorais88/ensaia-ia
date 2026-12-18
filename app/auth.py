"""Autenticação servidor-servidor pro `POST /veredito` — mesmo padrão do
`INTERNAL_JOBS_TOKEN`/`ASAAS_WEBHOOK_TOKEN` do backend Kotlin: segredo compartilhado
simples, comparado em tempo constante, nunca autenticação de usuário."""

import hashlib
import hmac
from dataclasses import dataclass
from uuid import UUID

VEREDITO_SERVICE_TOKEN_HEADER = "x-veredito-service-token"


def verify_veredito_service_token(provided: str | None, expected: str) -> bool:
    if provided is None:
        return False
    return hmac.compare_digest(provided, expected)


@dataclass(frozen=True)
class VoiceTokenClaims:
    tentativa_id: UUID
    exp_epoch_seconds: int
    assinatura: str
    # Fase MVP-2 §2.2: quando a entrevista precisa acabar. None em token antigo (4 partes).
    fim_sessao_epoch_seconds: int | None = None


def verify_voice_token(token: str | None, secret: str, now_epoch_seconds: int) -> UUID | None:
    claims = verify_voice_token_claims(token, secret, now_epoch_seconds)
    return claims.tentativa_id if claims else None


def verify_voice_token_claims(token: str | None, secret: str, now_epoch_seconds: int) -> VoiceTokenClaims | None:
    """
    Reimplementação exata de `VoiceToken.verify` (`ensa-ia-back`,
    `security/VoiceToken.kt`) — token efêmero pro handshake do `WebSocket /interview`
    (fase-2-criterios.md). Formato desde a Fase MVP-2:
    `"$tentativaId:$userId:$expEpochSeconds:$fimSessaoEpochSeconds:$hmacHex"`. O formato
    antigo, sem `fimSessao`, continua aceito durante o deploy.
    """
    if not token:
        return None

    parts = token.split(":")
    if len(parts) == 5:
        tentativa_id_raw, user_id_raw, exp_raw, fim_raw, signature_raw = parts
        payload = f"{tentativa_id_raw}:{user_id_raw}:{exp_raw}:{fim_raw}"
    elif len(parts) == 4:
        tentativa_id_raw, user_id_raw, exp_raw, signature_raw = parts
        fim_raw = None
        payload = f"{tentativa_id_raw}:{user_id_raw}:{exp_raw}"
    else:
        return None
    expected_signature = hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(expected_signature, signature_raw):
        return None

    if not exp_raw.isdigit():
        return None
    if now_epoch_seconds > int(exp_raw):
        return None

    if fim_raw is not None and not fim_raw.isdigit():
        return None

    try:
        return VoiceTokenClaims(UUID(tentativa_id_raw), int(exp_raw), signature_raw, int(fim_raw) if fim_raw else None)
    except ValueError:
        return None
