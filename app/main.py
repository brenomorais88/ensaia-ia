import asyncio
import base64
import binascii
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from langchain_openai import ChatOpenAI

from app.agents.evaluator import HistoricoTentativa, PerguntaRespondida, build_llms, run_evaluator
from app.agents.interviewer import MODEL as INTERVIEWER_MODEL, FalaEntrevistador, MotivoFim, Turno, build_contexto_vaga, run_interviewer
from app.backend import ContextoIndisponivel, buscar_contexto, enviar_transcricao, enviar_uso
from app.auth import VEREDITO_SERVICE_TOKEN_HEADER, verify_veredito_service_token, verify_voice_token_claims
from app.config import APP_VERSION, load_settings
from app.pipeline import stt, tts
from app.roteiro import TOTAL_PERGUNTAS, EstadoRoteiro
from app.sessions import ConexoesAtivas, TokensUsados
from app.uso import UsoConexao

# Sem isto os `logger.info` do serviço não aparecem no `docker logs` (o uvicorn só configura
# os loggers dele). Visto no teste de HML de 18/12: contexto, fim e tempo por nó não saíam.
_handler = logging.StreamHandler()
_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
logging.getLogger("ensaia").addHandler(_handler)
logging.getLogger("ensaia").setLevel(logging.INFO)
logging.getLogger("ensaia").propagate = False

logger = logging.getLogger("ensaia.voz")


class _SemTokenNaUrl(logging.Filter):
    """
    O token de voz vai na query string do WebSocket, e o uvicorn loga a URL de cada conexão
    ("WebSocket /interview?token=...") no `uvicorn.error` e no `uvicorn.access`. Aqui o valor
    vira `***` antes de sair (Fase MVP-7 §4: nenhum token nos logs).
    """

    _TOKEN = re.compile(r"(token=)[^\s\"&]+")

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            mensagem = record.getMessage()
        except Exception:
            return True
        if "token=" in mensagem:
            record.msg = self._TOKEN.sub(r"\1***", mensagem)
            record.args = ()
        return True


for _nome in ("uvicorn.error", "uvicorn.access"):
    logging.getLogger(_nome).addFilter(_SemTokenNaUrl())

app = FastAPI(title="Ensaia IA")
settings = load_settings()
# Fase MVP-2: o entrevistador responde em JSON ({"fala", "tipo"}).
llm = ChatOpenAI(model=INTERVIEWER_MODEL, api_key=settings.openai_api_key, model_kwargs={"response_format": {"type": "json_object"}})
evaluator_llms = build_llms(settings.openai_api_key)
openai_client = stt.build_client(settings.openai_api_key)
polly_client = tts.build_client(settings.aws_access_key_id, settings.aws_secret_access_key, settings.aws_region)
conexoes_ativas = ConexoesAtivas()
tokens_usados = TokensUsados()
# Envios de uso em andamento (Fase MVP-7): guardados para o coletor de lixo não cancelar a tarefa.
ESPERA_NOVA_TENTATIVA_USO = 2.0
# Envios ao back numa thread própria: não dependem do event loop da conexão, que pode acabar
# logo depois do fechamento (era isso que deixava o teste do uso instável).
_executor_envios = ThreadPoolExecutor(max_workers=4, thread_name_prefix="envio-back")


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "env": settings.env, "version": APP_VERSION}


@app.post("/veredito")
def veredito(request: Request, payload: dict[str, Any]) -> dict:
    """
    `POST /tentativas/:id/finish` do backend Kotlin chama isto via
    `PythonVereditoLlmClient` (fase-3-criterios.md) — contrato:
    `{transcript, historicoAnterior, kbObjetivoAnterior?, perguntasAnteriores?,
    kbUsuarioAnterior?}` -> `{notaGeral, pontosFortes, pontosFracos, feedbackTexto,
    notaEscutaResposta, notaClareza, notaExemplosConcretos, notaFechamento,
    notaEstruturaResposta, notaConcisao, kbObjetivoAtualizado, perguntasAtualizadas,
    perguntasSugeridas, kbUsuarioAtualizado, inputTokensFresh, inputTokensCached,
    outputTokens, analisePerguntas, prioridades}`. Desde a Fase MVP-3 a entrada também traz
    `numeroTentativa` e `tentativasAnteriores`.
    """
    provided_token = request.headers.get(VEREDITO_SERVICE_TOKEN_HEADER)
    if not verify_veredito_service_token(provided_token, settings.veredito_service_token):
        raise HTTPException(status_code=401, detail="Token de serviço inválido.")

    historico: list[HistoricoTentativa] = payload.get("historicoAnterior", [])
    perguntas_anteriores: list[PerguntaRespondida] = payload.get("perguntasAnteriores") or []
    result = run_evaluator(
        evaluator_llms,
        payload["transcript"],
        historico,
        kb_objetivo_anterior=payload.get("kbObjetivoAnterior"),
        perguntas_anteriores=perguntas_anteriores,
        kb_usuario_anterior=payload.get("kbUsuarioAnterior"),
        numero_tentativa=payload.get("numeroTentativa"),
        tentativas_anteriores=payload.get("tentativasAnteriores"),
        tentativa_id=payload.get("tentativaId"),
    )

    tokens = {"input_tokens_fresh": 0, "input_tokens_cached": 0, "output_tokens": 0}
    for usage in result["usages"]:
        for key in tokens:
            tokens[key] += usage.get(key, 0)

    return {
        "notaGeral": result["nota_geral"],
        "pontosFortes": result["pontos_fortes"],
        "pontosFracos": result["pontos_fracos"],
        "feedbackTexto": result["feedback_texto"],
        "notaEscutaResposta": result["nota_escuta_resposta"],
        "notaClareza": result["nota_clareza"],
        "notaExemplosConcretos": result["nota_exemplos_concretos"],
        "notaFechamento": result["nota_fechamento"],
        "notaEstruturaResposta": result["nota_estrutura_resposta"],
        "notaConcisao": result["nota_concisao"],
        "kbObjetivoAtualizado": result["kb_objetivo_atualizado"],
        "perguntasAtualizadas": result["perguntas_atualizadas"],
        "perguntasSugeridas": result["perguntas_sugeridas"],
        "kbUsuarioAtualizado": result["kb_usuario_atualizado"],
        "inputTokensFresh": tokens["input_tokens_fresh"],
        "inputTokensCached": tokens["input_tokens_cached"],
        "outputTokens": tokens["output_tokens"],
        # Fase MVP-3: análise por pergunta e prioridades (null se o nó não produziu).
        "analisePerguntas": result.get("analise_perguntas"),
        "prioridades": result.get("prioridades"),
    }


# --- Entrevista ao vivo (fase-2-criterios.md; retomada e erros: specs/fase-mvp-1-criterios.md;
# roteiro, contexto e fim: specs/fase-mvp-2-criterios.md) ---

MAX_TURNOS_ANTERIORES = 40
MAX_CARACTERES_ANTERIORES = 40_000
MAX_AUDIO_BYTES = 4 * 1024 * 1024  # cerca de 3 min de fala gravada pelo navegador
DURACAO_PADRAO_SEGUNDOS = 25 * 60  # token sem `fimSessao` (back antigo)
# Auditoria de segurança M3 (specs/fase-seguranca-prod-criterios.md §2): uma pessoa não fala mais
# do que o tempo que passou. Folga para a primeira resposta e para regravações curtas.
FOLGA_AUDIO_SEGUNDOS = 180

CLOSE_TOKEN_INVALIDO = 4401
CLOSE_MENSAGEM_INVALIDA = 4400
CLOSE_OUTRA_CONEXAO = 4409
CLOSE_CONTEXTO_FALHOU = 4503
CLOSE_AUDIO_EXCESSIVO = 4429

MENSAGENS_ERRO: dict[str, str] = {
    "TRANSCRICAO_FALHOU": "Não consegui entender o áudio. Pode gravar sua resposta de novo?",
    "ENTREVISTADOR_FALHOU": "O entrevistador não conseguiu responder agora. Grave sua resposta de novo.",
    "VOZ_FALHOU": "Não consegui gerar a voz da pergunta. Grave sua resposta de novo.",
    "MENSAGEM_INVALIDA": "Recebi uma mensagem que não entendi. Tente de novo.",
    "RETOMADA_INVALIDA": "Não consegui retomar esta entrevista.",
    "CONTEXTO_FALHOU": "Não consegui carregar os dados desta entrevista. Tente de novo.",
    "AUDIO_LONGO": "Sua resposta passou de 3 minutos. Grave de novo, um pouco mais curta.",
    "AUDIO_EXCESSIVO": "Recebi mais áudio do que o tempo da conversa permite. Recarregue a página para continuar.",
}


def audio_excede_tempo(audio_segundos: float, decorrido_segundos: float) -> bool:
    """Áudio transcrito na conexão passou do tempo decorrido mais a folga (M3, consumo sem limite)."""
    return audio_segundos > decorrido_segundos + FOLGA_AUDIO_SEGUNDOS

DESPEDIDA_RESERVA = "Obrigado pela conversa. Vamos encerrar por aqui; seu retorno já vai ficar pronto."
INSTRUCAO_NAO_E_O_FIM = "Ainda não é o fim da entrevista. Não se despeça: faça a próxima pergunta do roteiro."


class FalhaTurno(Exception):
    def __init__(self, codigo: str) -> None:
        super().__init__(codigo)
        self.codigo = codigo


def validar_turnos_anteriores(valor: Any) -> list[dict[str, Any]] | None:
    """
    `None` = inválido. Ausente vira lista vazia (entrevista nova). Cada turno volta com
    `role`, `texto` e, nos do entrevistador salvos depois da Fase MVP-2, `numeroPergunta` e
    `tipoFala` (valores estranhos nesses dois são ignorados, não recusados).
    """
    if valor is None:
        return []
    if not isinstance(valor, list) or len(valor) > MAX_TURNOS_ANTERIORES:
        return None
    turnos: list[dict[str, Any]] = []
    total = 0
    for item in valor:
        if not isinstance(item, dict):
            return None
        role, texto = item.get("role"), item.get("texto")
        if role not in ("user", "assistant") or not isinstance(texto, str) or not texto.strip():
            return None
        total += len(texto)
        turno: dict[str, Any] = {"role": role, "texto": texto}
        numero, tipo = item.get("numeroPergunta"), item.get("tipoFala")
        if role == "assistant" and isinstance(numero, int) and not isinstance(numero, bool):
            turno["numeroPergunta"] = numero
        if role == "assistant" and tipo in ("pergunta", "aprofundamento", "despedida"):
            turno["tipoFala"] = tipo
        turnos.append(turno)
    if total > MAX_CARACTERES_ANTERIORES:
        return None
    return turnos


async def _enviar_erro(websocket: WebSocket, codigo: str) -> None:
    await websocket.send_json({"tipo": "erro", "codigo": codigo, "mensagem": MENSAGENS_ERRO[codigo]})


async def _etapa(codigo: str, tentativa_id: UUID, funcao, /, *args, **kwargs):
    """Roda uma chamada bloqueante (Whisper, LLM, Polly) fora do event loop; falha vira `FalhaTurno`."""
    try:
        return await asyncio.to_thread(funcao, *args, **kwargs)
    except Exception:
        # Exceção completa só no log; nunca a transcrição, o áudio ou o token.
        logger.exception("Falha no turno da entrevista (tentativa_id=%s, codigo=%s)", tentativa_id, codigo)
        raise FalhaTurno(codigo) from None


class Sessao:
    """Uma conexão de entrevista: histórico, roteiro e envio."""

    def __init__(
        self, websocket: WebSocket, tentativa_id: UUID, contexto_vaga: str, turnos: list[Turno], estado: EstadoRoteiro,
        vaga_titulo: str | None = None,
        transcricao: list[dict[str, Any]] | None = None,
    ):
        self.websocket = websocket
        self.vaga_titulo = vaga_titulo
        self.tentativa_id = tentativa_id
        self.contexto_vaga = contexto_vaga
        self.turnos = turnos
        self.estado = estado
        self.uso = UsoConexao()
        # M2: a conversa no formato de `turnosAnteriores`, mandada ao back a cada fala.
        self.transcricao: list[dict[str, Any]] = list(transcricao or [])

    async def _falar(self, texto: str) -> bytes:
        audio = await _etapa("VOZ_FALHOU", self.tentativa_id, tts.synthesize, polly_client, texto)
        self.uso.tts_caracteres += len(texto)
        return audio

    async def _entrevistador(self, historico: list[Turno], **kwargs) -> FalaEntrevistador:
        fala: FalaEntrevistador = await _etapa(
            "ENTREVISTADOR_FALHOU", self.tentativa_id, run_interviewer, llm, self.contexto_vaga, historico,
            tentativa_id=str(self.tentativa_id), **kwargs,
        )
        self.uso.somar_llm(fala.uso)
        return fala

    def reportar_uso(self) -> None:
        """
        Manda o uso desta conexão ao back, uma vez, em segundo plano: nunca atrasa nem quebra a
        entrevista (Fase MVP-7 §2).
        """
        if self.uso.enviado or self.uso.vazio():
            return
        self.uso.enviado = True
        _executor_envios.submit(_enviar_uso_sync, self.tentativa_id, self.uso.corpo())

    async def _enviar_fala(self, texto_usuario: str | None, texto: str, tipo: str, audio: bytes) -> None:
        await self.websocket.send_json(
            {
                "tipo": "pergunta",
                "textoUsuario": texto_usuario,
                "textoAssistente": texto,
                "audioBase64": base64.b64encode(audio).decode("ascii"),
                "mimeType": tts.MIME_TYPE,
                "numeroPergunta": max(self.estado.numero_pergunta, 1),
                "totalPerguntas": TOTAL_PERGUNTAS,
                "tipoFala": tipo,
            },
        )

    def _gravar(self, texto_usuario: str | None, texto: str, tipo: str) -> None:
        if texto_usuario is not None:
            self.turnos.append({"role": "user", "content": texto_usuario})
            self.transcricao.append({"role": "user", "texto": texto_usuario})
        self.turnos.append({"role": "assistant", "content": texto})
        self.transcricao.append(
            {"role": "assistant", "texto": texto, "numeroPergunta": max(self.estado.numero_pergunta, 1), "tipoFala": tipo},
        )
        self._guardar_transcricao()

    def _guardar_transcricao(self) -> None:
        """M2: manda a conversa inteira ao back em segundo plano; nunca atrasa nem quebra a entrevista."""
        _executor_envios.submit(_enviar_transcricao_sync, self.tentativa_id, list(self.transcricao))

    async def proxima(self, texto_usuario: str | None, retomada: bool = False) -> None:
        """Gera a próxima pergunta ou aprofundamento, a voz e envia. Só grava no histórico depois do envio."""
        historico = [*self.turnos, {"role": "user", "content": texto_usuario}] if texto_usuario is not None else list(self.turnos)
        refazendo = retomada and bool(self.turnos) and self.turnos[-1]["role"] == "assistant"
        fala = await self._entrevistador(historico, retomada=retomada, estado_roteiro=self.estado.descricao())
        if fala.tipo == "despedida":
            # Despedida antes do fim do roteiro: pede de novo uma vez (§3 regra 3).
            fala = await self._entrevistador(
                [*historico, {"role": "user", "content": INSTRUCAO_NAO_E_O_FIM}], estado_roteiro=self.estado.descricao(),
            )
            if fala.tipo == "despedida":
                logger.warning("Entrevistador insistiu em se despedir cedo (tentativa_id=%s)", self.tentativa_id)
                raise FalhaTurno("ENTREVISTADOR_FALHOU")
        audio = await self._falar(fala.texto)
        tipo = self.estado.aplicar(fala, refazendo=refazendo)
        await self._enviar_fala(texto_usuario, fala.texto, tipo, audio)
        self._gravar(texto_usuario, fala.texto, tipo)

    async def despedir(self, motivo: MotivoFim, texto_usuario: str | None) -> None:
        """Fala final, `fim` e fechamento `1000`. Falha do LLM ou da voz não impede o fim."""
        historico = [*self.turnos, {"role": "user", "content": texto_usuario}] if texto_usuario is not None else list(self.turnos)
        try:
            fala = await self._entrevistador(historico, despedida=motivo)
            texto = fala.texto
        except FalhaTurno:
            texto = DESPEDIDA_RESERVA
        try:
            audio = await self._falar(texto)
            await self._enviar_fala(texto_usuario, texto, "despedida", audio)
            self._gravar(texto_usuario, texto, "despedida")
        except FalhaTurno:
            pass
        logger.info("Entrevista encerrada pelo servidor (tentativa_id=%s, motivo=%s)", self.tentativa_id, motivo)
        self.reportar_uso()
        await self.websocket.send_json({"tipo": "fim", "motivo": motivo})
        await self.websocket.close(code=1000)


@app.websocket("/interview")
async def interview(websocket: WebSocket) -> None:
    """
    Entrevista ao vivo, turno a turno. O token (emitido pelo Kotlin em
    `POST /tentativas/:id/voice-token`, validade de 2 min) vem na query string e é validado
    ANTES de aceitar a conexão; cada token abre uma conexão só. Uma conexão nova da mesma
    Tentativa derruba a anterior com `4409`. Com `turnosAnteriores` no `start`, a entrevista
    continua de onde parou em vez de começar do zero. A vaga e o que o avaliador aprendeu vêm
    do backend (Fase MVP-2), não do `start`.
    """
    agora = int(time.time())
    claims = verify_voice_token_claims(websocket.query_params.get("token"), settings.voice_token_secret, agora)
    if claims is None or not tokens_usados.consumir(claims.assinatura, claims.exp_epoch_seconds):
        await websocket.close(code=CLOSE_TOKEN_INVALIDO)
        return

    await websocket.accept()
    tentativa_id = claims.tentativa_id
    fim_sessao = claims.fim_sessao_epoch_seconds or agora + DURACAO_PADRAO_SEGUNDOS

    try:
        start = await websocket.receive_json()
    except WebSocketDisconnect:
        return
    except ValueError:  # não era JSON
        await websocket.close(code=CLOSE_MENSAGEM_INVALIDA)
        return

    if not isinstance(start, dict) or start.get("tipo") != "start":
        await websocket.close(code=CLOSE_MENSAGEM_INVALIDA)
        return

    turnos_brutos = validar_turnos_anteriores(start.get("turnosAnteriores"))
    if turnos_brutos is None:
        await _enviar_erro(websocket, "RETOMADA_INVALIDA")
        await websocket.close(code=CLOSE_MENSAGEM_INVALIDA)
        return

    sessao: Sessao | None = None
    anterior = conexoes_ativas.registrar(tentativa_id, websocket)
    if anterior is not None:
        try:
            await anterior.close(code=CLOSE_OUTRA_CONEXAO)
        except Exception:  # a anterior já pode ter caído sozinha
            pass

    try:
        try:
            contexto = await asyncio.to_thread(buscar_contexto, settings.backend_internal_url, settings.veredito_service_token, tentativa_id)
        except ContextoIndisponivel as erro:
            logger.warning("Contexto da entrevista indisponível (tentativa_id=%s, motivo=%s)", tentativa_id, erro)
            await _enviar_erro(websocket, "CONTEXTO_FALHOU")
            await websocket.close(code=CLOSE_CONTEXTO_FALHOU)
            return

        contexto_vaga = build_contexto_vaga(
            contexto.vaga_titulo,
            contexto.vaga_descricao,
            contexto.estilo_entrevistador,
            kb_objetivo=contexto.kb_objetivo,
            perguntas_sugeridas=contexto.perguntas_sugeridas,
            kb_usuario=contexto.kb_usuario,
            senioridade=contexto.senioridade,
        )
        logger.info(
            "Contexto carregado (tentativa_id=%s, kb_objetivo=%s, perguntas_sugeridas=%s, kb_usuario=%s)",
            tentativa_id, bool(contexto.kb_objetivo), bool(contexto.perguntas_sugeridas), bool(contexto.kb_usuario),
        )
        # M2: com o back novo, a conversa guardada no servidor manda; a do navegador é ignorada.
        if contexto.turnos is not None:
            do_servidor = validar_turnos_anteriores(contexto.turnos)
            if do_servidor is None:
                logger.warning("Conversa guardada no back fora do formato; recomeçando (tentativa_id=%s)", tentativa_id)
                do_servidor = []
            if turnos_brutos and len(turnos_brutos) != len(do_servidor):
                logger.warning(
                    "Turnos do navegador ignorados na retomada (tentativa_id=%s, navegador=%s, servidor=%s)",
                    tentativa_id, len(turnos_brutos), len(do_servidor),
                )
            turnos_brutos = do_servidor
        turnos: list[Turno] = [{"role": t["role"], "content": t["texto"]} for t in turnos_brutos]
        sessao = Sessao(
            websocket, tentativa_id, contexto_vaga, turnos, EstadoRoteiro.de_turnos(turnos_brutos, fim_sessao),
            vaga_titulo=contexto.vaga_titulo,
            transcricao=turnos_brutos,
        )
        await _conduzir(sessao)
    except WebSocketDisconnect:
        pass
    except RuntimeError:
        # Envio depois do fechamento (a conexão foi substituída por outra no meio do turno).
        if conexoes_ativas.ativa(tentativa_id, websocket):
            raise
    finally:
        conexoes_ativas.remover(tentativa_id, websocket)
        # Queda, troca de conexão ou erro: o uso já gasto vai ao back mesmo assim.
        if sessao is not None:
            sessao.reportar_uso()


async def _conduzir(sessao: Sessao) -> None:
    websocket, estado = sessao.websocket, sessao.estado
    inicio_conexao = time.monotonic()

    motivo = estado.motivo_fim(int(time.time())) if sessao.turnos else None
    if motivo is not None:
        await sessao.despedir(motivo, texto_usuario=None)
        return
    try:
        await sessao.proxima(texto_usuario=None, retomada=bool(sessao.turnos))
    except FalhaTurno as falha:
        await _enviar_erro(websocket, falha.codigo)

    while conexoes_ativas.ativa(sessao.tentativa_id, websocket):
        espera = estado.fim_sessao - 60 - int(time.time())
        try:
            message = await asyncio.wait_for(websocket.receive_json(), timeout=max(espera, 0) or 0.001)
        except asyncio.TimeoutError:
            # A pessoa ficou parada até o fim do tempo: o servidor encerra (§3 regra 6).
            await sessao.despedir("tempo", texto_usuario=None)
            return
        except ValueError:
            await _enviar_erro(websocket, "MENSAGEM_INVALIDA")
            continue

        tipo = message.get("tipo") if isinstance(message, dict) else None

        if tipo == "end":
            sessao.reportar_uso()
            await websocket.send_json({"tipo": "encerrado"})
            await websocket.close()
            return

        if tipo != "audio" or not isinstance(message.get("audioBase64"), str):
            await _enviar_erro(websocket, "MENSAGEM_INVALIDA")
            continue

        if len(message["audioBase64"]) > (MAX_AUDIO_BYTES * 4) // 3 + 4:
            await _enviar_erro(websocket, "AUDIO_LONGO")
            continue
        try:
            audio_bytes = base64.b64decode(message["audioBase64"], validate=True)
        except (binascii.Error, ValueError):
            await _enviar_erro(websocket, "MENSAGEM_INVALIDA")
            continue
        if len(audio_bytes) > MAX_AUDIO_BYTES:
            await _enviar_erro(websocket, "AUDIO_LONGO")
            continue
        if audio_excede_tempo(sessao.uso.audio_segundos, time.monotonic() - inicio_conexao):
            logger.warning("Áudio acima do tempo da conexão, encerrando (tentativa_id=%s)", sessao.tentativa_id)
            sessao.reportar_uso()
            await _enviar_erro(websocket, "AUDIO_EXCESSIVO")
            await websocket.close(code=CLOSE_AUDIO_EXCESSIVO)
            return

        try:
            texto_usuario = await _etapa(
                "TRANSCRICAO_FALHOU", sessao.tentativa_id, stt.transcribe, openai_client, audio_bytes,
                message.get("mimeType", "audio/webm"), modelo=settings.stt_model, vaga_titulo=sessao.vaga_titulo,
            )
        except FalhaTurno as falha:
            await _enviar_erro(websocket, falha.codigo)
            continue
        sessao.uso.audio_segundos += float(getattr(texto_usuario, "segundos", 0.0) or 0.0)
        if getattr(texto_usuario, "sem_fala", False):
            # Áudio sem resposta (silêncio, eco do contexto): não entra na conversa e o roteiro
            # não avança (specs/fase-mvp-stt-criterios.md §2.9). O minuto já foi cobrado.
            logger.info("Áudio sem fala descartado (tentativa_id=%s)", sessao.tentativa_id)
            await _enviar_erro(websocket, "TRANSCRICAO_FALHOU")
            continue
        texto_usuario = str(texto_usuario)

        antes = EstadoRoteiro(**vars(estado))
        estado.registrar_resposta()
        motivo = estado.motivo_fim(int(time.time()))
        if motivo is not None:
            await sessao.despedir(motivo, texto_usuario)
            return
        try:
            await sessao.proxima(texto_usuario)
        except FalhaTurno as falha:
            # A resposta não entrou no histórico: o roteiro volta a como estava.
            sessao.estado = estado = antes
            await _enviar_erro(websocket, falha.codigo)


async def _enviar_transcricao(tentativa_id: UUID, turnos: list[dict[str, Any]]) -> None:
    await asyncio.to_thread(_enviar_transcricao_sync, tentativa_id, turnos)


def _enviar_transcricao_sync(tentativa_id: UUID, turnos: list[dict[str, Any]]) -> None:
    """M2: uma nova tentativa depois de 2 s; se falhar de novo, só o log, sem o conteúdo."""
    for tentativa in range(2):
        if enviar_transcricao(settings.backend_internal_url, settings.veredito_service_token, tentativa_id, turnos):
            return
        if tentativa == 0:
            time.sleep(ESPERA_NOVA_TENTATIVA_USO)
    logger.warning("transcricao_nao_guardada (tentativa_id=%s, turnos=%s)", tentativa_id, len(turnos))


async def _enviar_uso(tentativa_id: UUID, corpo: dict) -> None:
    await asyncio.to_thread(_enviar_uso_sync, tentativa_id, corpo)


def _enviar_uso_sync(tentativa_id: UUID, corpo: dict) -> None:
    """Uma nova tentativa depois de 2 s; se falhar de novo, só o log, com os números e sem conteúdo."""
    for tentativa in range(2):
        if enviar_uso(settings.backend_internal_url, settings.veredito_service_token, tentativa_id, corpo):
            return
        if tentativa == 0:
            time.sleep(ESPERA_NOVA_TENTATIVA_USO)
    logger.warning(
        "uso_voz_perdido (tentativa_id=%s, audio_segundos=%s, tts_caracteres=%s, llm_tokens_entrada=%s, llm_tokens_saida=%s)",
        tentativa_id, corpo["audioSegundos"], corpo["ttsCaracteres"], corpo["llmTokensEntrada"], corpo["llmTokensSaida"],
    )
