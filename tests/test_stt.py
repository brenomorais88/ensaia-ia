"""Transcrição (specs/fase-mvp-stt-criterios.md): modelo, termos, duração e áudio sem fala."""

import subprocess
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.pipeline import duracao_audio, stt


class _FakeTranscriptions:
    def __init__(self, resposta):
        self.chamadas = []
        self.resposta = resposta

    def create(self, **kwargs):
        self.chamadas.append(kwargs)
        return self.resposta


def _fake_client(texto="Trabalhei três anos com Kotlin na JVM.", **extra):
    transcriptions = _FakeTranscriptions(SimpleNamespace(text=texto, **extra))
    return SimpleNamespace(audio=SimpleNamespace(transcriptions=transcriptions)), transcriptions


# --- §2.1 e §2.2: modelo e idioma ---

def test_modelo_padrao_e_gpt_transcribe_em_portugues():
    client, t = _fake_client(usage=SimpleNamespace(type="duration", seconds=12.0))
    assert stt.transcribe(client, b"audio", "audio/webm") == "Trabalhei três anos com Kotlin na JVM."
    chamada = t.chamadas[0]
    assert chamada["model"] == "gpt-transcribe"
    assert chamada["language"] == "pt"
    assert chamada["response_format"] == "json"


def test_modelo_vem_da_chamada(monkeypatch):
    client, t = _fake_client(duration=3.0)
    stt.transcribe(client, b"audio", "audio/webm", modelo="whisper-1")
    assert t.chamadas[0]["model"] == "whisper-1"
    assert t.chamadas[0]["response_format"] == "verbose_json"


def test_config_le_o_modelo_da_variavel(monkeypatch):
    from app import config

    for nome in config._REQUIRED:
        monkeypatch.setenv(nome, "x")
    monkeypatch.setenv("STT_MODEL", "whisper-1")
    assert config.load_settings().stt_model == "whisper-1"
    monkeypatch.delenv("STT_MODEL")
    assert config.load_settings().stt_model == "gpt-transcribe"


def test_extensao_segue_o_tipo_do_audio_mesmo_com_codec():
    client, t = _fake_client(duration=3.0)
    stt.transcribe(client, b"audio", "audio/ogg;codecs=opus")
    assert t.chamadas[0]["file"].name == "turno.ogg"


# --- §2.5 a §2.8: termos e vaga ---

def test_termos_e_vaga_chegam_no_contexto():
    client, t = _fake_client(duration=3.0)
    stt.transcribe(client, b"audio", "audio/webm", vaga_titulo="Backend Pleno Java · Facebook")
    prompt = t.chamadas[0]["prompt"]
    for termo in ("Tech Lead", "Ktor", "Koin", "JVM", "Spring Boot", "idempotência"):
        assert termo in prompt
    assert "Vaga: Backend Pleno Java · Facebook." in prompt
    assert "hesitações" in prompt


def test_lista_de_termos_vem_do_arquivo():
    arquivo = Path(stt.__file__).parent.parent / "prompts" / "stt_termos.md"
    assert "Tech Lead" in arquivo.read_text(encoding="utf-8")
    assert "Tech Lead" in stt.TERMOS


def test_contexto_nao_tem_mais_o_exemplo_de_fala_que_voltava_como_resposta():
    assert "uma parada meio que" not in stt.montar_prompt("Qualquer vaga")


# --- §2.3: duração ---

def test_duracao_da_api_tem_prioridade():
    client, _ = _fake_client(usage=SimpleNamespace(type="duration", seconds=42.5))
    assert stt.transcribe(client, b"audio", "audio/webm").segundos == 42.5


def test_sem_duracao_da_api_mede_o_arquivo(monkeypatch):
    monkeypatch.setattr(duracao_audio, "medir", lambda dados, mime: 9.5)
    client, _ = _fake_client()
    assert stt.transcribe(client, b"audio", "audio/webm").segundos == 9.5


def test_sem_duracao_nenhuma_fica_zero_e_nao_descarta(monkeypatch):
    monkeypatch.setattr(duracao_audio, "medir", lambda dados, mime: None)
    client, _ = _fake_client()
    resultado = stt.transcribe(client, b"audio", "audio/webm")
    assert resultado.segundos == 0.0 and not resultado.sem_fala


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg só gera o áudio de teste")
@pytest.mark.parametrize("formato,mime", [("webm", "audio/webm;codecs=opus"), ("ogg", "audio/ogg")])
def test_medir_le_webm_e_ogg_gerados(tmp_path, formato, mime):
    arquivo = tmp_path / f"a.{formato}"
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=3", "-c:a", "libopus",
         *(["-live", "1"] if formato == "webm" else []), str(arquivo)],
        check=True,
    )
    assert duracao_audio.medir(arquivo.read_bytes(), mime) == pytest.approx(3.0, abs=0.1)


def test_medir_nao_quebra_com_lixo():
    assert duracao_audio.medir(b"\x1a\x45\xdf\xa3lixo", "audio/webm") is None
    assert duracao_audio.medir(b"qualquer coisa", "audio/mp4") is None


# --- §2.9 e §2.10: áudio sem fala ---

@pytest.mark.parametrize(
    "texto",
    [
        "",
        "   ",
        "é... né...",
        "Hum, então, tipo...",
        "Tech Lead, Staff Engineer, Engineering Manager, Product Manager",
        "Resposta falada numa entrevista de emprego",
    ],
)
def test_texto_sem_fala_e_marcado(texto):
    client, _ = _fake_client(texto=texto, duration=4.0)
    assert stt.transcribe(client, b"audio", "audio/webm").sem_fala


def test_audio_curto_e_marcado():
    client, _ = _fake_client(texto="Sim.", duration=0.6)
    assert stt.transcribe(client, b"audio", "audio/webm").sem_fala


@pytest.mark.parametrize("texto", ["Sim.", "Java e Kotlin.", "Usei Ktor e Koin no backend, com deploy na AWS."])
def test_resposta_de_verdade_passa(texto):
    client, _ = _fake_client(texto=texto, duration=4.0)
    resultado = stt.transcribe(client, b"audio", "audio/webm")
    assert resultado == texto and not resultado.sem_fala
