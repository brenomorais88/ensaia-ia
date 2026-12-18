"""
Uso medido de uma conexão de entrevista (Fase MVP-7, `specs/fase-mvp-7-criterios.md` §1):
segundos de áudio no Whisper, caracteres no Polly e tokens do entrevistador. O back soma por
Tentativa e calcula o custo com os preços do `app_config`.
"""

from dataclasses import dataclass, field
from uuid import uuid4


@dataclass
class UsoConexao:
    conexao_id: str = field(default_factory=lambda: uuid4().hex)
    audio_segundos: float = 0.0
    tts_caracteres: int = 0
    llm_tokens_entrada: int = 0
    llm_tokens_cache: int = 0
    llm_tokens_saida: int = 0
    enviado: bool = False

    def somar_llm(self, uso: dict | None) -> None:
        if not uso:
            return
        self.llm_tokens_entrada += int(uso.get("entrada", 0) or 0)
        self.llm_tokens_cache += int(uso.get("cache", 0) or 0)
        self.llm_tokens_saida += int(uso.get("saida", 0) or 0)

    def vazio(self) -> bool:
        return not (self.audio_segundos or self.tts_caracteres or self.llm_tokens_entrada or self.llm_tokens_saida)

    def corpo(self) -> dict:
        return {
            "conexaoId": self.conexao_id,
            "audioSegundos": round(self.audio_segundos, 3),
            "ttsCaracteres": self.tts_caracteres,
            "llmTokensEntrada": self.llm_tokens_entrada,
            "llmTokensCache": min(self.llm_tokens_cache, self.llm_tokens_entrada),
            "llmTokensSaida": self.llm_tokens_saida,
        }
