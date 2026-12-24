"""
Fase MVP-1 (specs/fase-mvp-1-criterios.md §4): retomada com turnos anteriores, uma conexão por
Tentativa, token de uso único, turnos sem travar o event loop, erros com código. STT, LLM e
Polly sempre simulados: nenhuma chamada paga.
"""

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import socket
import threading
import time
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
import uvicorn
import websockets
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient

import app.main as main_module
from app.agents import interviewer
from app.agents.interviewer import FalaEntrevistador
from app.main import app

client = TestClient(app)
START = {"tipo": "start", "vagaTitulo": "Engenheiro", "vagaDescricao": None, "estiloEntrevistador": None}
AUDIO = {"tipo": "audio", "audioBase64": base64.b64encode(b"som").decode("ascii"), "mimeType": "audio/webm"}


def _mint(tentativa_id: UUID, exp: int | None = None) -> str:
    exp = exp if exp is not None else int(time.time()) + 120
    payload = f"{tentativa_id}:{uuid4()}:{exp}"
    secret = main_module.settings.voice_token_secret
    signature = hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}:{signature}"


@pytest.fixture
def pipeline(monkeypatch):
    """Pipeline simulado que registra cada chamada ao entrevistador."""
    estado = SimpleNamespace(chamadas=[], falhar_stt=False, falhar_llm=False, falhar_tts=False, atraso_stt=0.0)

    def transcribe(c, audio, mime, **kw):
        if estado.atraso_stt:
            time.sleep(estado.atraso_stt)
        if estado.falhar_stt:
            raise RuntimeError("detalhe interno do Whisper")
        return "minha resposta secreta"

    def run(llm, contexto, turnos, retomada=False, **kwargs):
        estado.chamadas.append({"turnos": [dict(t) for t in turnos], "retomada": retomada})
        if estado.falhar_llm:
            raise RuntimeError("detalhe interno do LLM")
        return FalaEntrevistador(f"pergunta {len(estado.chamadas)}", "despedida" if kwargs.get("despedida") else "pergunta")

    def synthesize(c, texto):
        if estado.falhar_tts:
            raise RuntimeError("detalhe interno do Polly")
        return b"audio"

    monkeypatch.setattr(main_module.stt, "transcribe", transcribe)
    monkeypatch.setattr(main_module, "run_interviewer", run)
    monkeypatch.setattr(main_module.tts, "synthesize", synthesize)
    return estado


# --- §3.1 retomada: o que o LLM recebe ---


class _LlmQueCaptura:
    def __init__(self):
        self.mensagens = None

    def invoke(self, mensagens):
        self.mensagens = mensagens
        return SimpleNamespace(content="ok")


def test_sem_turnos_anteriores_o_llm_recebe_a_instrucao_de_cumprimento():
    llm = _LlmQueCaptura()
    interviewer.run_interviewer(llm, "contexto", [])
    assert llm.mensagens[-1]["content"] == interviewer.INSTRUCAO_CUMPRIMENTO


def test_retomada_manda_o_historico_e_a_instrucao_de_retomada_sem_cumprimento():
    llm = _LlmQueCaptura()
    turnos = [{"role": "assistant", "content": "Fale de você."}, {"role": "user", "content": "Sou dev."},
              {"role": "assistant", "content": "Qual seu maior desafio?"}]
    interviewer.run_interviewer(llm, "contexto", turnos, retomada=True)
    conteudos = [m["content"] for m in llm.mensagens]
    assert "Qual seu maior desafio?" in conteudos
    assert conteudos[-1] == interviewer.load_retomada_prompt()
    assert interviewer.INSTRUCAO_CUMPRIMENTO not in conteudos


def test_start_com_turnos_anteriores_retoma_pelo_websocket(pipeline):
    anteriores = [{"role": "assistant", "texto": "Fale de você."}, {"role": "user", "texto": "Sou dev."},
                  {"role": "assistant", "texto": "Qual seu maior desafio?"}]
    with client.websocket_connect(f"/interview?token={_mint(uuid4())}") as ws:
        ws.send_json({**START, "turnosAnteriores": anteriores})
        primeira = ws.receive_json()
    assert primeira["tipo"] == "pergunta" and primeira["textoUsuario"] is None
    assert pipeline.chamadas[0]["retomada"] is True
    assert pipeline.chamadas[0]["turnos"][-1] == {"role": "assistant", "content": "Qual seu maior desafio?"}


def test_start_sem_turnos_anteriores_nao_e_retomada(pipeline):
    with client.websocket_connect(f"/interview?token={_mint(uuid4())}") as ws:
        ws.send_json(START)
        ws.receive_json()
    assert pipeline.chamadas[0] == {"turnos": [], "retomada": False}


@pytest.mark.parametrize(
    "turnos_anteriores",
    [
        [{"role": "user", "texto": "a"}] * 41,
        [{"role": "user", "texto": "a" * 20_001}, {"role": "assistant", "texto": "b" * 20_000}],
        [{"role": "sistema", "texto": "a"}],
        [{"role": "user", "texto": "   "}],
        "não é lista",
    ],
    ids=["41-turnos", "40001-caracteres", "role-invalido", "texto-vazio", "nao-lista"],
)
def test_turnos_anteriores_invalidos_dao_retomada_invalida_e_fecham_4400(pipeline, turnos_anteriores):
    with client.websocket_connect(f"/interview?token={_mint(uuid4())}") as ws:
        ws.send_json({**START, "turnosAnteriores": turnos_anteriores})
        erro = ws.receive_json()
        assert erro == {"tipo": "erro", "codigo": "RETOMADA_INVALIDA", "mensagem": main_module.MENSAGENS_ERRO["RETOMADA_INVALIDA"]}
        with pytest.raises(WebSocketDisconnect) as fechou:
            ws.receive_json()
    assert fechou.value.code == 4400
    assert pipeline.chamadas == []


# --- §3.3 token de uso único ---


def test_mesmo_token_usado_duas_vezes_e_recusado_com_4401(pipeline):
    token = _mint(uuid4())
    with client.websocket_connect(f"/interview?token={token}") as ws:
        ws.send_json(START)
        ws.receive_json()
    with pytest.raises(WebSocketDisconnect) as fechou, client.websocket_connect(f"/interview?token={token}"):
        pass
    assert fechou.value.code == 4401


def test_tokens_vencidos_saem_do_registro():
    from app.sessions import TokensUsados

    registro = TokensUsados()
    assert registro.consumir("a", exp_epoch_seconds=100, agora=50)
    assert not registro.consumir("a", exp_epoch_seconds=100, agora=60)
    assert registro.consumir("b", exp_epoch_seconds=300, agora=200)
    assert len(registro) == 1  # "a" venceu e foi descartado


# --- §2.3 / §3.4 erros e ordem de gravação ---


@pytest.mark.parametrize(
    ("falha", "codigo", "detalhe"),
    [("falhar_stt", "TRANSCRICAO_FALHOU", "Whisper"), ("falhar_llm", "ENTREVISTADOR_FALHOU", "LLM"),
     ("falhar_tts", "VOZ_FALHOU", "Polly")],
)
def test_falha_em_cada_etapa_da_codigo_amigavel_e_a_conexao_continua(pipeline, falha, codigo, detalhe):
    with client.websocket_connect(f"/interview?token={_mint(uuid4())}") as ws:
        ws.send_json(START)
        ws.receive_json()

        setattr(pipeline, falha, True)
        ws.send_json(AUDIO)
        erro = ws.receive_json()
        assert erro == {"tipo": "erro", "codigo": codigo, "mensagem": main_module.MENSAGENS_ERRO[codigo]}
        assert detalhe not in erro["mensagem"]

        setattr(pipeline, falha, False)
        ws.send_json(AUDIO)
        assert ws.receive_json()["tipo"] == "pergunta"


def test_mensagem_invalida_nao_derruba(pipeline):
    with client.websocket_connect(f"/interview?token={_mint(uuid4())}") as ws:
        ws.send_json(START)
        ws.receive_json()
        ws.send_json({"tipo": "desconhecido"})
        assert ws.receive_json()["codigo"] == "MENSAGEM_INVALIDA"
        ws.send_json({"tipo": "audio", "audioBase64": "%%% não é base64"})
        assert ws.receive_json()["codigo"] == "MENSAGEM_INVALIDA"
        ws.send_json(AUDIO)
        assert ws.receive_json()["tipo"] == "pergunta"


def test_falha_do_polly_nao_deixa_pergunta_perdida_no_historico(pipeline):
    with client.websocket_connect(f"/interview?token={_mint(uuid4())}") as ws:
        ws.send_json(START)
        ws.receive_json()  # pergunta 1
        pipeline.falhar_tts = True
        ws.send_json(AUDIO)
        assert ws.receive_json()["codigo"] == "VOZ_FALHOU"  # pergunta 2 gerada, mas nunca enviada
        pipeline.falhar_tts = False
        ws.send_json(AUDIO)
        ws.receive_json()
    ultima = pipeline.chamadas[-1]["turnos"]
    assert [t["content"] for t in ultima] == ["pergunta 1", "minha resposta secreta"]


def test_log_da_falha_tem_tentativa_e_codigo_mas_nao_a_transcricao(pipeline, caplog):
    tentativa = uuid4()
    with caplog.at_level(logging.ERROR, logger="ensaia.voz"), client.websocket_connect(f"/interview?token={_mint(tentativa)}") as ws:
        ws.send_json(START)
        ws.receive_json()
        pipeline.falhar_llm = True
        ws.send_json(AUDIO)
        ws.receive_json()
    texto = "\n".join(r.getMessage() for r in caplog.records)
    assert str(tentativa) in texto and "ENTREVISTADOR_FALHOU" in texto
    assert "minha resposta secreta" not in texto


# --- §3.2 e §3.4 com servidor de verdade (um event loop, como em produção) ---


@pytest.fixture
def servidor():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        porta = s.getsockname()[1]
    config = uvicorn.Config(app, host="127.0.0.1", port=porta, log_level="warning", ws="auto")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield porta
    server.should_exit = True
    thread.join(timeout=5)


async def _abrir(porta: int, tentativa: UUID):
    ws = await websockets.connect(f"ws://127.0.0.1:{porta}/interview?token={_mint(tentativa)}")
    await ws.send(json.dumps(START))
    assert json.loads(await ws.recv())["tipo"] == "pergunta"
    return ws


def test_segunda_conexao_da_mesma_tentativa_derruba_a_primeira_com_4409(pipeline, servidor):
    async def cenario():
        tentativa = uuid4()
        primeira = await _abrir(servidor, tentativa)
        segunda = await _abrir(servidor, tentativa)
        with pytest.raises(websockets.ConnectionClosed) as fechou:
            await asyncio.wait_for(primeira.recv(), timeout=3)
        assert fechou.value.rcvd.code == 4409
        await segunda.send(json.dumps(AUDIO))
        assert json.loads(await asyncio.wait_for(segunda.recv(), timeout=3))["tipo"] == "pergunta"
        await segunda.close()

    asyncio.run(cenario())


def test_duas_sessoes_nao_esperam_uma_pela_outra(pipeline, servidor):
    async def cenario():
        a = await _abrir(servidor, uuid4())
        b = await _abrir(servidor, uuid4())
        pipeline.atraso_stt = 1.0
        inicio = time.monotonic()
        await asyncio.gather(a.send(json.dumps(AUDIO)), b.send(json.dumps(AUDIO)))
        await asyncio.gather(asyncio.wait_for(a.recv(), 5), asyncio.wait_for(b.recv(), 5))
        decorrido = time.monotonic() - inicio
        await a.close()
        await b.close()
        return decorrido

    assert asyncio.run(cenario()) < 1.6


def test_health_responde_rapido_durante_um_turno_lento(pipeline, servidor):
    async def cenario():
        ws = await _abrir(servidor, uuid4())
        pipeline.atraso_stt = 1.0
        await ws.send(json.dumps(AUDIO))
        await asyncio.sleep(0.2)  # o turno já está no meio da transcrição
        async with httpx.AsyncClient() as http:
            inicio = time.monotonic()
            resposta = await http.get(f"http://127.0.0.1:{servidor}/health")
            decorrido = time.monotonic() - inicio
        await asyncio.wait_for(ws.recv(), 5)
        await ws.close()
        return resposta.status_code, decorrido

    status, decorrido = asyncio.run(cenario())
    assert status == 200
    assert decorrido < 0.2
