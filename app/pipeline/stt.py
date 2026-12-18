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


def build_client(api_key: str) -> OpenAI:
    return OpenAI(api_key=api_key)


def transcribe(client: OpenAI, audio_bytes: bytes, mime_type: str) -> str:
    extension = _EXTENSION_BY_MIME_TYPE.get(mime_type, "webm")
    audio_file = BytesIO(audio_bytes)
    audio_file.name = f"turno.{extension}"

    result = client.audio.transcriptions.create(model="whisper-1", file=audio_file, language=IDIOMA, prompt=PROMPT_LITERAL)
    return result.text
