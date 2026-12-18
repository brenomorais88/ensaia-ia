"""A transcrição sempre pede português ao Whisper (achado do teste da Etapa 1 em HML)."""

from types import SimpleNamespace

from app.pipeline import stt


class _FakeTranscriptions:
    def __init__(self):
        self.chamadas = []

    def create(self, **kwargs):
        self.chamadas.append(kwargs)
        return SimpleNamespace(text="olá")


def _fake_client():
    transcriptions = _FakeTranscriptions()
    return SimpleNamespace(audio=SimpleNamespace(transcriptions=transcriptions)), transcriptions


def test_transcricao_fixa_o_idioma_em_portugues():
    client, transcriptions = _fake_client()
    assert stt.transcribe(client, b"audio", "audio/webm") == "olá"
    assert transcriptions.chamadas[0]["language"] == "pt"
    assert transcriptions.chamadas[0]["model"] == "whisper-1"
    assert transcriptions.chamadas[0]["prompt"] == stt.PROMPT_LITERAL


def test_extensao_segue_o_tipo_do_audio():
    client, transcriptions = _fake_client()
    stt.transcribe(client, b"audio", "audio/ogg")
    assert transcriptions.chamadas[0]["file"].name == "turno.ogg"
