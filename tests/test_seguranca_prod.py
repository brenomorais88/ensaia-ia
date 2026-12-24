"""Fase segurança para PROD (specs/fase-seguranca-prod-criterios.md)."""

from unittest.mock import patch

from app import config
from app.main import FOLGA_AUDIO_SEGUNDOS, MENSAGENS_ERRO, audio_excede_tempo
from app.pipeline import tts


def test_audio_dentro_do_tempo_mais_folga_passa():
    assert not audio_excede_tempo(0, 0)
    assert not audio_excede_tempo(FOLGA_AUDIO_SEGUNDOS, 0)
    assert not audio_excede_tempo(600 + FOLGA_AUDIO_SEGUNDOS, 600)


def test_audio_acima_do_tempo_decorrido_e_recusado():
    assert audio_excede_tempo(FOLGA_AUDIO_SEGUNDOS + 1, 0)
    assert audio_excede_tempo(900, 300)


def test_mensagem_de_audio_excessivo_existe():
    assert "AUDIO_EXCESSIVO" in MENSAGENS_ERRO


def test_chaves_aws_sao_opcionais(monkeypatch):
    monkeypatch.delenv("AWS_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("AWS_SECRET_ACCESS_KEY", raising=False)
    s = config.load_settings()
    assert s.aws_access_key_id is None and s.aws_secret_access_key is None


def test_polly_sem_chaves_usa_cadeia_padrao():
    with patch("app.pipeline.tts.boto3.client") as client:
        tts.build_client(None, None, "us-east-1")
    client.assert_called_once_with("polly", region_name="us-east-1")


def test_prompt_recusa_pedidos_fora_da_entrevista():
    texto = open("app/prompts/interviewer_system.md", encoding="utf-8").read()
    assert "fora da entrevista" in texto
