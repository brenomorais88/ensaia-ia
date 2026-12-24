"""
STT (speech-to-text) do pipeline em cascata (plano-arquitetura.md). Um turno = um arquivo de
áudio completo (apertar-pra-falar, sem streaming parcial), então basta o endpoint síncrono de
transcrição.

Fase da transcrição (specs/fase-mvp-stt-criterios.md): modelo por configuração (padrão
`gpt-transcribe`, que substitui o `whisper-1` desligado em 26/02/2027), lista de termos técnicos
e da vaga no contexto, e áudio sem fala que não vira resposta.
"""

import logging
import re
import unicodedata
from io import BytesIO
from pathlib import Path

from openai import OpenAI

from app.pipeline import duracao_audio

logger = logging.getLogger("ensaia.voz")

_EXTENSION_BY_MIME_TYPE: dict[str, str] = {
    "audio/webm": "webm",
    "audio/ogg": "ogg",
    "audio/mp4": "mp4",
    "audio/mpeg": "mp3",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
}

MODELO_PADRAO = "gpt-transcribe"

# A entrevista é só em português (decisão do MVP, 17/12). Sem fixar o idioma, a transcrição
# tenta adivinhar a partir do áudio, e uma resposta curta ou mal gravada pode virar texto em
# outra língua (visto em HML: um áudio em português transcrito em italiano).
IDIOMA = "pt"

# Termos técnicos que a transcrição errava (24/12: "tecniciana" por Tech Lead, "Ector" por Ktor).
# O arquivo é conteúdo versionado, como os outros prompts: acrescentar termos é só editar.
TERMOS = " ".join((Path(__file__).parent.parent / "prompts" / "stt_termos.md").read_text(encoding="utf-8").split())

# Fase MVP-2 §5: a transcrição tende a "limpar" a fala. Pedir a fala como foi dita mantém as
# hesitações; o avaliador cita trechos literais e depende disso. O pedido é descritivo e não um
# exemplo de fala: em 24/12 o exemplo antigo ("a gente fez, né, uma parada meio que...") voltava
# como resposta quando o áudio não tinha fala.
CONTEXTO_LITERAL = (
    "Resposta falada numa entrevista de emprego, em português do Brasil. Transcreva exatamente como "
    "foi dito, com hesitações e repetições."
)

# Uma fala com menos que isso não é resposta (fase-mvp-stt-criterios.md §2.10).
SEGUNDOS_MINIMOS = 1.0

_HESITACOES = {"e", "eh", "é", "hã", "ha", "hum", "hm", "humm", "ahn", "ah", "né", "ne", "tipo", "então", "entao", "assim", "aí", "ai", "uh", "um", "ok"}


class Transcricao(str):
    """
    O texto transcrito, com a duração do áudio em `segundos` (a transcrição é cobrada por
    minuto) e `sem_fala` quando o áudio não trouxe uma resposta. É um `str` para quem só quer
    o texto continuar igual.
    """

    segundos: float = 0.0
    sem_fala: bool = False

    def __new__(cls, texto: str, segundos: float = 0.0, sem_fala: bool = False):
        obj = super().__new__(cls, texto)
        obj.segundos = segundos
        obj.sem_fala = sem_fala
        return obj


def build_client(api_key: str) -> OpenAI:
    return OpenAI(api_key=api_key)


def montar_prompt(vaga_titulo: str | None) -> str:
    partes = [CONTEXTO_LITERAL]
    if vaga_titulo and vaga_titulo.strip():
        partes.append(f"Vaga: {vaga_titulo.strip()}.")
    partes.append(f"Termos que podem aparecer: {TERMOS}")
    return " ".join(partes)


def _normalizar(texto: str) -> str:
    sem_acento = "".join(c for c in unicodedata.normalize("NFD", texto.lower()) if unicodedata.category(c) != "Mn")
    return " ".join(re.sub(r"[^\w\s]", " ", sem_acento).split())


def sem_fala(texto: str, prompt: str) -> bool:
    """Vazio, só hesitação, ou pedaço do próprio contexto devolvido pelo modelo (§2.9)."""
    normal = _normalizar(texto)
    if not normal:
        return True
    hesitacoes = {_normalizar(h) for h in _HESITACOES}
    palavras = normal.split()
    if all(palavra in hesitacoes for palavra in palavras):
        return True
    # Eco do contexto: um trecho de 4 palavras ou mais, inteiro, igual ao que foi pedido. Uma
    # resposta curta e de verdade ("Java e Kotlin") tem menos que isso e passa.
    return len(palavras) >= 4 and f" {normal} " in f" {_normalizar(prompt)} "


def _duracao(result, audio_bytes: bytes, mime_type: str) -> tuple[float, str]:
    """A duração que a API devolver; se não vier, a medida no próprio arquivo (§2.3)."""
    candidatos = [getattr(result, "duration", None)]
    uso = getattr(result, "usage", None)
    if uso is not None:
        candidatos.append(getattr(uso, "seconds", None) if not isinstance(uso, dict) else uso.get("seconds"))
    for valor in candidatos:
        try:
            if valor is not None and float(valor) > 0:
                return float(valor), "api"
        except (TypeError, ValueError):
            continue
    medida = duracao_audio.medir(audio_bytes, mime_type)
    if medida is not None:
        return medida, "arquivo"
    return 0.0, "desconhecida"


def transcribe(
    client: OpenAI, audio_bytes: bytes, mime_type: str, *, modelo: str = MODELO_PADRAO, vaga_titulo: str | None = None
) -> Transcricao:
    tipo = mime_type.split(";")[0].strip()
    extension = _EXTENSION_BY_MIME_TYPE.get(tipo, "webm")
    audio_file = BytesIO(audio_bytes)
    audio_file.name = f"turno.{extension}"

    prompt = montar_prompt(vaga_titulo)
    argumentos = {"model": modelo, "file": audio_file, "language": IDIOMA, "prompt": prompt}
    # Só o whisper-1 devolve a duração no `verbose_json`; os modelos novos aceitam `json`.
    argumentos["response_format"] = "verbose_json" if modelo == "whisper-1" else "json"
    result = client.audio.transcriptions.create(**argumentos)

    segundos, origem = _duracao(result, audio_bytes, mime_type)
    if origem == "desconhecida":
        logger.warning("Duração do áudio desconhecida (modelo=%s, tipo=%s): o custo do turno fica sem a transcrição", modelo, tipo)
    texto = (getattr(result, "text", "") or "").strip()
    vazio = (origem != "desconhecida" and segundos < SEGUNDOS_MINIMOS) or sem_fala(texto, prompt)
    return Transcricao(texto, segundos, sem_fala=vazio)
