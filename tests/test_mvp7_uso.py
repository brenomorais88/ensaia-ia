"""
Fase MVP-7 (specs/fase-mvp-7-criterios.md §5): o serviço de voz mede o uso de cada conexão
(segundos no Whisper, caracteres no Polly, tokens do entrevistador) e manda ao back uma vez,
sem atrasar a entrevista; e os logs não levam conteúdo da entrevista. Nada chama a OpenAI,
a AWS ou o back de verdade.
"""

import asyncio
import base64
import logging
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.agents.interviewer import FalaEntrevistador, uso_da_resposta
from app.main import app
from app.pipeline import stt
from app.uso import UsoConexao
from tests.test_mvp2_roteiro import AUDIO, START, _mint, _responder_ate_o_fim

client = TestClient(app)

FALA = "Me conte sobre um projeto difícil que você liderou."  # 51 caracteres
RESPOSTA = "Liderei a migração do sistema de pagamentos no banco XPTO."
USO_LLM = {"entrada": 1000, "cache": 400, "saida": 50}


@pytest.fixture
def pipeline(monkeypatch):
    estado = SimpleNamespace(transcricoes=0)

    def run(llm, contexto, turnos, retomada=False, estado_roteiro=None, despedida=None, **_):
        return FalaEntrevistador(FALA, "despedida" if despedida else "pergunta", uso=dict(USO_LLM))

    def transcribe(c, audio, mime, **kw):
        estado.transcricoes += 1
        return stt.Transcricao(RESPOSTA, 12.5)

    monkeypatch.setattr(main_module, "run_interviewer", run)
    monkeypatch.setattr(main_module.stt, "transcribe", transcribe)
    monkeypatch.setattr(main_module.tts, "synthesize", lambda c, texto: b"audio")
    return estado


def _esperar(envios, n=1, segundos=2.0):
    fim = time.time() + segundos
    while len(envios) < n and time.time() < fim:
        time.sleep(0.01)


def test_entrevista_completa_manda_um_uso_com_a_soma_certa(pipeline, uso_enviado):
    with client.websocket_connect(f"/interview?token={_mint()}") as ws:
        ws.send_json(START)
        mensagens = _responder_ate_o_fim(ws)
    assert mensagens[-1]["tipo"] == "fim"
    _esperar(uso_enviado)
    time.sleep(0.05)
    assert len(uso_enviado) == 1, "fim e o fechamento da conexão não mandam duas vezes"
    _, corpo = uso_enviado[0]
    respostas = pipeline.transcricoes  # 7 respostas
    falas = respostas + 1  # 7 perguntas + despedida
    assert corpo["audioSegundos"] == pytest.approx(12.5 * respostas)
    assert corpo["ttsCaracteres"] == len(FALA) * falas
    assert corpo["llmTokensEntrada"] == 1000 * falas
    assert corpo["llmTokensCache"] == 400 * falas
    assert corpo["llmTokensSaida"] == 50 * falas
    assert corpo["conexaoId"]


def test_queda_no_meio_manda_o_uso_parcial_uma_vez(pipeline, uso_enviado):
    with client.websocket_connect(f"/interview?token={_mint()}") as ws:
        ws.send_json(START)
        ws.receive_json()
        ws.send_json(AUDIO)
        ws.receive_json()
    _esperar(uso_enviado)
    time.sleep(0.05)
    assert len(uso_enviado) == 1
    corpo = uso_enviado[0][1]
    assert corpo["audioSegundos"] == pytest.approx(12.5)
    assert corpo["ttsCaracteres"] == len(FALA) * 2


def test_end_da_pessoa_manda_uma_vez(pipeline, uso_enviado):
    with client.websocket_connect(f"/interview?token={_mint()}") as ws:
        ws.send_json(START)
        ws.receive_json()
        ws.send_json({"tipo": "end"})
        assert ws.receive_json() == {"tipo": "encerrado"}
    _esperar(uso_enviado)
    time.sleep(0.05)
    assert len(uso_enviado) == 1


def test_back_fora_tenta_de_novo_uma_vez_e_so_loga(monkeypatch, caplog):
    chamadas = []

    def fora(base_url, token, tentativa_id, corpo):
        chamadas.append(corpo)
        return False

    monkeypatch.setattr(main_module, "enviar_uso", fora)
    corpo = UsoConexao(audio_segundos=3.0).corpo()
    with caplog.at_level(logging.WARNING, logger="ensaia.voz"):
        main_module.logger.propagate = True
        try:
            asyncio.run(main_module._enviar_uso(uuid4(), corpo))
        finally:
            main_module.logger.propagate = False
    assert len(chamadas) == 2
    assert any("uso_voz_perdido" in r.getMessage() for r in caplog.records)


def test_back_fora_nao_atrasa_a_entrevista(pipeline, monkeypatch):
    def lento_e_fora(base_url, token, tentativa_id, corpo):
        time.sleep(1)
        return False

    monkeypatch.setattr(main_module, "enviar_uso", lento_e_fora)
    with client.websocket_connect(f"/interview?token={_mint()}") as ws:
        ws.send_json(START)
        ws.receive_json()
        inicio = time.monotonic()
        ws.send_json({"tipo": "end"})
        assert ws.receive_json() == {"tipo": "encerrado"}
        assert time.monotonic() - inicio < 0.5


def test_audio_longo_nao_soma_audio(pipeline, uso_enviado):
    grande = base64.b64encode(b"x" * (main_module.MAX_AUDIO_BYTES + 10)).decode("ascii")
    with client.websocket_connect(f"/interview?token={_mint()}") as ws:
        ws.send_json(START)
        ws.receive_json()
        ws.send_json({"tipo": "audio", "audioBase64": grande, "mimeType": "audio/webm"})
        assert ws.receive_json()["codigo"] == "AUDIO_LONGO"
    _esperar(uso_enviado)
    assert uso_enviado[0][1]["audioSegundos"] == 0
    assert pipeline.transcricoes == 0


def test_transcricao_no_whisper_pede_verbose_json_e_devolve_os_segundos():
    chamadas = []

    class _T:
        def create(self, **kw):
            chamadas.append(kw)
            return SimpleNamespace(text="olá", duration=7.25)

    resultado = stt.transcribe(SimpleNamespace(audio=SimpleNamespace(transcriptions=_T())), b"a", "audio/webm", modelo="whisper-1")
    assert resultado == "olá" and resultado.segundos == 7.25
    assert chamadas[0]["response_format"] == "verbose_json"


def test_uso_da_resposta_le_tokens_do_langchain():
    raw = SimpleNamespace(usage_metadata={"input_tokens": 900, "output_tokens": 40, "input_token_details": {"cache_read": 300}})
    assert uso_da_resposta(raw) == {"entrada": 900, "cache": 300, "saida": 40}
    assert uso_da_resposta(SimpleNamespace()) == {"entrada": 0, "cache": 0, "saida": 0}


def test_corpo_nunca_tem_cache_maior_que_a_entrada():
    uso = UsoConexao()
    uso.somar_llm({"entrada": 10, "cache": 50, "saida": 1})
    assert uso.corpo()["llmTokensCache"] == 10


def test_logs_da_entrevista_nao_levam_transcricao_fala_nem_token(pipeline, caplog, monkeypatch):
    def falha_na_voz(c, texto):
        raise RuntimeError("polly fora")

    token = _mint()
    with caplog.at_level(logging.DEBUG):
        main_module.logger.propagate = True
        logging.getLogger("ensaia").propagate = True
        try:
            with client.websocket_connect(f"/interview?token={token}") as ws:
                ws.send_json(START)
                ws.receive_json()
                monkeypatch.setattr(main_module.tts, "synthesize", falha_na_voz)
                ws.send_json(AUDIO)
                assert ws.receive_json()["codigo"] == "VOZ_FALHOU"
        finally:
            main_module.logger.propagate = False
            logging.getLogger("ensaia").propagate = False
    texto = "\n".join(r.getMessage() + (str(r.exc_info[1]) if r.exc_info else "") for r in caplog.records)
    assert RESPOSTA not in texto
    assert FALA not in texto
    assert token not in texto
    assert token.split(":")[-1] not in texto


def test_url_do_websocket_sai_do_log_do_uvicorn_sem_o_token():
    """A linha que o uvicorn escreve para cada conexão não leva o token de voz."""
    registro = logging.LogRecord(
        "uvicorn.error", logging.INFO, __file__, 0,
        '%s - "WebSocket %s" [accepted]', ("172.18.0.1:35374", "/interview?token=abc%3Adef%3A123%3Asig"), None,
    )
    for f in logging.getLogger("uvicorn.error").filters:
        f.filter(registro)
    mensagem = registro.getMessage()
    assert "abc" not in mensagem and "sig" not in mensagem
    assert "/interview?token=***" in mensagem
