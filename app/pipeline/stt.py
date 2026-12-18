"""
STT (speech-to-text) do pipeline em cascata (plano-arquitetura.md) — Whisper via API
da OpenAI. Um turno = um arquivo de áudio completo (apertar-pra-falar, sem streaming
parcial), então basta o endpoint síncrono de transcrição.
"""

from io import BytesIO

from openai import OpenAI

_EXTENSION_BY_MIME_TYPE: dict[str, str] = {
    "audio/webm": "webm",
    "audio/ogg": "ogg",
    "audio/mp4": "mp4",
    "audio/mpeg": "mp3",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
}


# A entrevista é só em português (decisão do MVP, 17/12). Sem fixar o idioma, o Whisper
# tenta adivinhar a partir do áudio, e uma resposta curta ou mal gravada pode virar texto
# em outra língua (visto em HML: um áudio em português transcrito em italiano).
IDIOMA = "pt"

# Fase MVP-2 §5: o Whisper tende a "limpar" a fala (tira hesitações, corrige a frase). Um
# prompt no mesmo estilo de fala espontânea faz ele transcrever o que a pessoa disse de fato;
# o avaliador da Etapa 3 cita trechos literais e depende disso.
PROMPT_LITERAL = "Hã, então, é... tipo, eu acho que, assim, a gente fez, né, uma parada meio que..."


class Transcricao(str):
    """
    O texto transcrito, com a duração do áudio em `segundos` (Fase MVP-7 §1: o Whisper cobra por
    minuto). É um `str` para quem só quer o texto continuar igual.
    """

    segundos: float = 0.0

    def __new__(cls, texto: str, segundos: float = 0.0):
        obj = super().__new__(cls, texto)
        obj.segundos = segundos
        return obj


def build_client(api_key: str) -> OpenAI:
    return OpenAI(api_key=api_key)


def transcribe(client: OpenAI, audio_bytes: bytes, mime_type: str) -> Transcricao:
    extension = _EXTENSION_BY_MIME_TYPE.get(mime_type, "webm")
    audio_file = BytesIO(audio_bytes)
    audio_file.name = f"turno.{extension}"

    # `verbose_json` traz `duration` (segundos), que é o que o Whisper cobra. O texto é o mesmo.
    result = client.audio.transcriptions.create(
        model="whisper-1", file=audio_file, language=IDIOMA, prompt=PROMPT_LITERAL, response_format="verbose_json",
    )
    duracao = getattr(result, "duration", None)
    try:
        segundos = max(float(duracao), 0.0) if duracao is not None else 0.0
    except (TypeError, ValueError):
        segundos = 0.0
    return Transcricao(result.text, segundos)
