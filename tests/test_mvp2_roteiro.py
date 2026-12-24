"""
Fase MVP-2 (specs/fase-mvp-2-criterios.md §7): roteiro de 7 perguntas contado pelo servidor,
fim pelo servidor (roteiro, tempo, turnos), contexto vindo do backend, limite de áudio e prazo
no token. LLM, Whisper, Polly e backend sempre simulados: nenhuma chamada paga.
"""

import base64
import hashlib
import hmac
import time
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient

import app.main as main_module
from app.agents import interviewer
from app.agents.interviewer import FalaEntrevistador, build_contexto_vaga, parse_fala
from app.auth import verify_voice_token_claims
from app.backend import ContextoEntrevista, ContextoIndisponivel
from app.main import app
from app.roteiro import MAX_RESPOSTAS, TOTAL_PERGUNTAS, EstadoRoteiro

client = TestClient(app)
START = {"tipo": "start"}
AUDIO = {"tipo": "audio", "audioBase64": base64.b64encode(b"som").decode("ascii"), "mimeType": "audio/webm"}


def _mint(tentativa_id: UUID | None = None, fim: int | None = None, exp: int | None = None) -> str:
    tentativa_id = tentativa_id or uuid4()
    exp = exp if exp is not None else int(time.time()) + 120
    fim = fim if fim is not None else int(time.time()) + 25 * 60
    payload = f"{tentativa_id}:{uuid4()}:{exp}:{fim}"
    secret = main_module.settings.voice_token_secret
    assinatura = hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}:{assinatura}"


@pytest.fixture
def entrevista(monkeypatch):
    """
    Entrevistador simulado: `roteiro` é a lista de tipos que ele devolve, um por chamada
    (depois dela, sempre "pergunta"). Registra os argumentos de cada chamada.
    """
    estado = SimpleNamespace(roteiro=[], chamadas=[], transcricoes=0)

    def run(llm, contexto, turnos, retomada=False, estado_roteiro=None, despedida=None, **_):
        estado.chamadas.append(
            {"contexto": contexto, "turnos": [dict(t) for t in turnos], "estado_roteiro": estado_roteiro,
             "despedida": despedida, "retomada": retomada}
        )
        if despedida:
            return FalaEntrevistador(f"tchau ({despedida})", "despedida")
        tipo = estado.roteiro.pop(0) if estado.roteiro else "pergunta"
        return FalaEntrevistador(f"fala {len(estado.chamadas)}", tipo)

    def transcribe(c, audio, mime, **kw):
        estado.transcricoes += 1
        return f"resposta {estado.transcricoes}"

    monkeypatch.setattr(main_module, "run_interviewer", run)
    monkeypatch.setattr(main_module.stt, "transcribe", transcribe)
    monkeypatch.setattr(main_module.tts, "synthesize", lambda c, texto: b"audio")
    return estado


def _responder_ate_o_fim(ws, limite: int = 30) -> list[dict]:
    mensagens = [ws.receive_json()]
    for _ in range(limite):
        ws.send_json(AUDIO)
        msg = ws.receive_json()
        mensagens.append(msg)
        if msg.get("tipoFala") == "despedida":
            mensagens.append(ws.receive_json())  # fim
            return mensagens
    raise AssertionError("a entrevista não terminou")


# --- roteiro e fim ---


def test_entrevista_completa_tem_7_perguntas_despedida_e_fim(entrevista):
    with client.websocket_connect(f"/interview?token={_mint()}") as ws:
        ws.send_json(START)
        mensagens = _responder_ate_o_fim(ws)
        perguntas = [m for m in mensagens if m.get("tipo") == "pergunta"]
        assert [m["numeroPergunta"] for m in perguntas[:-1]] == list(range(1, 8))
        assert all(m["totalPerguntas"] == TOTAL_PERGUNTAS for m in perguntas)
        assert perguntas[-1]["tipoFala"] == "despedida"
        assert perguntas[-1]["textoUsuario"] == "resposta 7"
        assert mensagens[-1] == {"tipo": "fim", "motivo": "roteiro"}
        with pytest.raises(WebSocketDisconnect) as fechou:
            ws.receive_json()
        assert fechou.value.code == 1000
    assert entrevista.chamadas[-1]["despedida"] == "roteiro"


def test_aprofundamento_nao_avanca_e_o_segundo_seguido_avanca(entrevista):
    entrevista.roteiro = ["pergunta", "aprofundamento", "aprofundamento"]
    with client.websocket_connect(f"/interview?token={_mint()}") as ws:
        ws.send_json(START)
        primeira = ws.receive_json()
        ws.send_json(AUDIO)
        aprofundamento = ws.receive_json()
        ws.send_json(AUDIO)
        segundo = ws.receive_json()
    assert (primeira["numeroPergunta"], primeira["tipoFala"]) == (1, "pergunta")
    assert (aprofundamento["numeroPergunta"], aprofundamento["tipoFala"]) == (1, "aprofundamento")
    assert (segundo["numeroPergunta"], segundo["tipoFala"]) == (2, "pergunta")
    assert "já houve aprofundamento" in entrevista.chamadas[-1]["estado_roteiro"]


def test_despedida_antecipada_e_pedida_de_novo(entrevista):
    entrevista.roteiro = ["pergunta", "despedida", "pergunta"]
    with client.websocket_connect(f"/interview?token={_mint()}") as ws:
        ws.send_json(START)
        ws.receive_json()
        ws.send_json(AUDIO)
        msg = ws.receive_json()
    assert (msg["tipo"], msg["tipoFala"], msg["numeroPergunta"]) == ("pergunta", "pergunta", 2)
    assert entrevista.chamadas[-1]["turnos"][-1]["content"] == main_module.INSTRUCAO_NAO_E_O_FIM


def test_despedida_antecipada_duas_vezes_vira_erro_e_nao_conta_a_resposta(entrevista):
    entrevista.roteiro = ["pergunta", "despedida", "despedida", "pergunta"]
    with client.websocket_connect(f"/interview?token={_mint()}") as ws:
        ws.send_json(START)
        ws.receive_json()
        ws.send_json(AUDIO)
        erro = ws.receive_json()
        ws.send_json(AUDIO)
        msg = ws.receive_json()
    assert erro["codigo"] == "ENTREVISTADOR_FALHOU"
    assert msg["numeroPergunta"] == 2


def test_tempo_acabando_vira_despedida_depois_da_resposta(entrevista):
    with client.websocket_connect(f"/interview?token={_mint(fim=int(time.time()) + 90)}") as ws:
        ws.send_json(START)
        ws.receive_json()
        # Faltam 90 s; a despedida começa 60 s antes do fim, então qualquer resposta depois de 30 s encerra.
        main_module.time.time = lambda real=time.time: real() + 40
        try:
            ws.send_json(AUDIO)
            despedida = ws.receive_json()
            fim = ws.receive_json()
        finally:
            main_module.time.time = time.time
    assert despedida["tipoFala"] == "despedida"
    assert fim == {"tipo": "fim", "motivo": "tempo"}


def test_pessoa_parada_ate_o_fim_do_tempo_o_servidor_encerra(entrevista):
    with client.websocket_connect(f"/interview?token={_mint(fim=int(time.time()) + 61)}") as ws:
        ws.send_json(START)
        ws.receive_json()
        despedida = ws.receive_json()  # sem mandar nada: o temporizador dispara
        fim = ws.receive_json()
    assert despedida["tipoFala"] == "despedida"
    assert fim == {"tipo": "fim", "motivo": "tempo"}
    assert entrevista.chamadas[-1]["despedida"] == "tempo"


def test_limite_de_respostas_encerra_com_turnos():
    estado = EstadoRoteiro(fim_sessao=int(time.time()) + 3600, numero_pergunta=3)
    for _ in range(MAX_RESPOSTAS):
        estado.registrar_resposta()
    assert estado.motivo_fim(int(time.time())) == "turnos"


def test_despedida_que_falha_ainda_manda_fim(entrevista, monkeypatch):
    original = main_module.run_interviewer

    def run(llm, contexto, turnos, **kw):
        if kw.get("despedida"):
            raise RuntimeError("LLM fora")
        return original(llm, contexto, turnos, **kw)

    monkeypatch.setattr(main_module, "run_interviewer", run)
    with client.websocket_connect(f"/interview?token={_mint()}") as ws:
        ws.send_json(START)
        mensagens = _responder_ate_o_fim(ws)
    assert mensagens[-2]["textoAssistente"] == main_module.DESPEDIDA_RESERVA
    assert mensagens[-1]["tipo"] == "fim"


# --- retomada ---


def test_retomada_com_numero_continua_na_mesma_pergunta(entrevista):
    anteriores = [
        {"role": "assistant", "texto": "p1", "numeroPergunta": 1, "tipoFala": "pergunta"},
        {"role": "user", "texto": "r1"},
        {"role": "assistant", "texto": "p2", "numeroPergunta": 2, "tipoFala": "pergunta"},
        {"role": "user", "texto": "r2"},
        {"role": "assistant", "texto": "p3", "numeroPergunta": 3, "tipoFala": "pergunta"},
    ]
    with client.websocket_connect(f"/interview?token={_mint()}") as ws:
        ws.send_json({**START, "turnosAnteriores": anteriores})
        refeita = ws.receive_json()
        ws.send_json(AUDIO)
        proxima = ws.receive_json()
    assert (refeita["numeroPergunta"], refeita["tipoFala"]) == (3, "pergunta")
    assert proxima["numeroPergunta"] == 4
    assert entrevista.chamadas[0]["retomada"] is True


def test_retomada_sem_numero_conta_pelas_falas(entrevista):
    anteriores = [
        {"role": "assistant", "texto": "p1"}, {"role": "user", "texto": "r1"},
        {"role": "assistant", "texto": "p2"}, {"role": "user", "texto": "r2"},
    ]
    with client.websocket_connect(f"/interview?token={_mint()}") as ws:
        ws.send_json({**START, "turnosAnteriores": anteriores})
        msg = ws.receive_json()
    assert msg["numeroPergunta"] == 3


def test_retomada_depois_de_responder_a_7a_vai_direto_para_a_despedida(entrevista):
    anteriores = []
    for n in range(1, 8):
        anteriores += [{"role": "assistant", "texto": f"p{n}", "numeroPergunta": n, "tipoFala": "pergunta"},
                       {"role": "user", "texto": f"r{n}"}]
    with client.websocket_connect(f"/interview?token={_mint()}") as ws:
        ws.send_json({**START, "turnosAnteriores": anteriores})
        despedida = ws.receive_json()
        fim = ws.receive_json()
    assert despedida["tipoFala"] == "despedida"
    assert fim == {"tipo": "fim", "motivo": "roteiro"}


# --- contexto, áudio e token ---


def test_contexto_vem_do_backend_e_o_start_e_ignorado(entrevista, monkeypatch):
    contexto = ContextoEntrevista("Coordenador de Tecnologia", "Pix", "Duro", "lideranca", "Fala bem de Pix",
                                  "Explorar conflito", "Responde rápido")
    pedidos = []
    monkeypatch.setattr(main_module, "buscar_contexto", lambda url, token, tid: pedidos.append((url, token, tid)) or contexto)
    tentativa_id = uuid4()
    with client.websocket_connect(f"/interview?token={_mint(tentativa_id)}") as ws:
        ws.send_json({**START, "vagaTitulo": "Vaga trocada pelo console", "kbObjetivo": "inventado"})
        ws.receive_json()
    texto = entrevista.chamadas[0]["contexto"]
    assert "Coordenador de Tecnologia" in texto and "Vaga trocada" not in texto and "inventado" not in texto
    assert "Liderança" in texto and "Explorar conflito" in texto and "Responde rápido" in texto
    assert pedidos == [(main_module.settings.backend_internal_url, main_module.settings.veredito_service_token, tentativa_id)]


def test_backend_fora_da_contexto_falhou_e_fecha_4503(entrevista, monkeypatch):
    def falha(url, token, tid):
        raise ContextoIndisponivel("status 500")

    monkeypatch.setattr(main_module, "buscar_contexto", falha)
    with client.websocket_connect(f"/interview?token={_mint()}") as ws:
        ws.send_json(START)
        erro = ws.receive_json()
        with pytest.raises(WebSocketDisconnect) as fechou:
            ws.receive_json()
    assert erro["codigo"] == "CONTEXTO_FALHOU"
    assert fechou.value.code == main_module.CLOSE_CONTEXTO_FALHOU
    assert entrevista.chamadas == []


def test_audio_acima_do_limite_e_recusado_sem_chamar_o_whisper(entrevista):
    grande = base64.b64encode(b"x" * (main_module.MAX_AUDIO_BYTES + 1)).decode("ascii")
    with client.websocket_connect(f"/interview?token={_mint()}") as ws:
        ws.send_json(START)
        ws.receive_json()
        ws.send_json({**AUDIO, "audioBase64": grande})
        erro = ws.receive_json()
        ws.send_json(AUDIO)
        proxima = ws.receive_json()
    assert erro["codigo"] == "AUDIO_LONGO"
    assert entrevista.transcricoes == 1
    assert proxima["numeroPergunta"] == 2


def test_token_com_fim_da_sessao_e_lido_e_token_antigo_continua_valido():
    agora = int(time.time())
    novo = verify_voice_token_claims(_mint(fim=agora + 600), main_module.settings.voice_token_secret, agora)
    assert novo is not None and novo.fim_sessao_epoch_seconds == agora + 600

    payload = f"{uuid4()}:{uuid4()}:{agora + 120}"
    secret = main_module.settings.voice_token_secret
    antigo = f"{payload}:{hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()}"
    claims = verify_voice_token_claims(antigo, secret, agora)
    assert claims is not None and claims.fim_sessao_epoch_seconds is None

    partes = _mint(fim=agora + 600).split(":")
    adulterado = ":".join([*partes[:3], str(agora + 99999), partes[4]])
    assert verify_voice_token_claims(adulterado, secret, agora) is None


# --- entrevistador ---


def test_fala_em_json_e_fala_fora_do_formato():
    assert parse_fala('{"fala": "Conte um conflito.", "tipo": "aprofundamento"}', "pergunta") == FalaEntrevistador("Conte um conflito.", "aprofundamento")
    assert parse_fala("Texto solto", "pergunta") == FalaEntrevistador("Texto solto", "pergunta")
    assert parse_fala('{"fala": "Oi", "tipo": "outra"}', "pergunta").tipo == "pergunta"


def test_contexto_tem_senioridade_ou_nao_informada():
    assert "Senioridade da vaga: Pleno" in build_contexto_vaga("Dev", None, None, senioridade="pleno")
    assert "Senioridade da vaga: não informada" in build_contexto_vaga("Dev", None, None)


def test_despedida_usa_o_prompt_de_despedida_e_o_estado_vai_para_o_llm():
    capturado = {}

    class Llm:
        def invoke(self, mensagens):
            capturado["m"] = mensagens
            return SimpleNamespace(content='{"fala": "Obrigado!", "tipo": "despedida"}')

    turnos = [{"role": "assistant", "content": "p"}, {"role": "user", "content": "r"}]
    fala = interviewer.run_interviewer(Llm(), "ctx", turnos, despedida="tempo", estado_roteiro="Roteiro: x")
    conteudos = [m["content"] for m in capturado["m"]]
    assert fala == FalaEntrevistador("Obrigado!", "despedida")
    assert conteudos[-1] == interviewer.load_despedida_prompt("tempo")
    assert "Roteiro: x" in conteudos


def test_estado_diz_o_bloco_da_proxima_e_guarda_a_pergunta_do_candidato_para_a_7():
    estado = EstadoRoteiro(fim_sessao=int(time.time()) + 3600, numero_pergunta=5)
    linha = estado.descricao()
    assert "A próxima pergunta é a 6 de 7 (específica da vaga)" in linha
    assert "só acontece na pergunta 7" in linha
    estado.numero_pergunta = 6
    assert "A próxima pergunta é a 7: pergunte se a pessoa tem alguma pergunta" in estado.descricao()
    estado.numero_pergunta = 7
    assert "a última" in estado.descricao()


def test_logs_do_servico_saem_em_info():
    import logging

    assert logging.getLogger("ensaia.voz").getEffectiveLevel() == logging.INFO
    assert logging.getLogger("ensaia.avaliador").getEffectiveLevel() == logging.INFO


def test_estado_do_roteiro_vem_depois_do_historico_para_o_cache():
    """specs/fase-mvp-cache-criterios.md: o começo das mensagens só cresce de um turno para o outro."""
    capturado = []

    class Llm:
        def invoke(self, mensagens):
            capturado.append(mensagens)
            return SimpleNamespace(content='{"fala": "Próxima?", "tipo": "pergunta"}')

    t1 = [{"role": "assistant", "content": "p1"}, {"role": "user", "content": "r1"}]
    t2 = t1 + [{"role": "assistant", "content": "p2"}, {"role": "user", "content": "r2"}]
    interviewer.run_interviewer(Llm(), "ctx", t1, estado_roteiro="Roteiro: pergunta 2")
    interviewer.run_interviewer(Llm(), "ctx", t2, estado_roteiro="Roteiro: pergunta 3")
    primeira, segunda = capturado
    # Tudo da primeira chamada, menos o estado do fim, é o começo exato da segunda.
    assert primeira[-1]["content"] == "Roteiro: pergunta 2"
    assert segunda[: len(primeira) - 1] == primeira[:-1]
    assert segunda[-1]["content"] == "Roteiro: pergunta 3"
