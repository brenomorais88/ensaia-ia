"""
Fase MVP-3 (specs/fase-mvp-3-criterios.md §6): nó `analise_perguntas` em paralelo, conferência
dos trechos contra a transcrição, prioridades, modelo próprio por variável, evolução honesta e
o contrato do `/veredito`. LLM sempre simulado.
"""

import importlib

from fastapi.testclient import TestClient

import app.main as main_module
import app.models as models
from app.agents import evaluator
from app.agents.evaluator import (
    AnalisePerguntaSchema,
    AnalisePerguntasOutput,
    PrioridadeSchema,
    conferir_trechos,
    formatar_transcript_numerado,
    run_evaluator,
)
from tests.test_evaluator_agent import FakeLLM, _make_llms

TRANSCRIPT = [
    {"role": "assistant", "texto": "Fale de você.", "numeroPergunta": 1, "tipoFala": "pergunta"},
    {"role": "user", "texto": "Eu liderei o time de Pix, e a gente reduziu o tempo de resposta."},
    {"role": "assistant", "texto": "Quanto reduziu?", "numeroPergunta": 1, "tipoFala": "aprofundamento"},
    {"role": "user", "texto": "Uns 40%, mais ou menos."},
    {"role": "assistant", "texto": "Conte um conflito.", "numeroPergunta": 2, "tipoFala": "pergunta"},
    {"role": "user", "texto": "Tive um conflito com o produto sobre prazo."},
]


def _prioridades(n=3):
    return [PrioridadeSchema(titulo=f"Prioridade {i}", como_treinar="Treine assim.") for i in range(n)]


def _analise(perguntas, prioridades=None):
    return AnalisePerguntasOutput(perguntas=perguntas, prioridades=prioridades if prioridades is not None else _prioridades())


def _pergunta(numero, trecho, nota=7):
    return AnalisePerguntaSchema(numero=numero, pergunta=f"P{numero}", trecho=trecho, nota=nota, faltou="Número.", exemplo_melhor="Eu fiz [x].")


def _llms_com_analise(analise, on_invoke=None):
    llms = _make_llms()
    llms["analise_perguntas"] = FakeLLM(analise, on_invoke=on_invoke)
    return llms


def test_grafo_devolve_analise_e_prioridades_no_formato_do_contrato():
    analise = _analise([_pergunta(2, "conflito com o produto"), _pergunta(1, "EU LIDEREI o time de Pix")])
    result = run_evaluator(_llms_com_analise(analise), TRANSCRIPT, [])
    assert [p["numero"] for p in result["analise_perguntas"]] == [1, 2]
    primeira = result["analise_perguntas"][0]
    assert set(primeira) == {"numero", "pergunta", "trecho", "nota", "faltou", "exemploMelhor"}
    assert primeira["trecho"] == "EU LIDEREI o time de Pix"
    assert result["prioridades"] == [{"titulo": f"Prioridade {i}", "comoTreinar": "Treine assim."} for i in range(3)]


def test_trecho_que_nao_esta_na_transcricao_vira_null():
    analise = _analise([_pergunta(1, "Eu salvei a empresa sozinho"), _pergunta(2, "")])
    result = run_evaluator(_llms_com_analise(analise), TRANSCRIPT, [])
    assert [p["trecho"] for p in result["analise_perguntas"]] == [None, None]


def test_trecho_do_entrevistador_nao_vale_como_fala_da_pessoa():
    assert conferir_trechos([{"numero": 1, "trecho": "Quanto reduziu"}], TRANSCRIPT)[0]["trecho"] is None
    assert conferir_trechos([{"numero": 1, "trecho": "uns 40 mais ou menos"}], TRANSCRIPT)[0]["trecho"] == "uns 40 mais ou menos"


def test_prioridades_diferentes_de_3_viram_null_e_nota_fora_da_escala_e_ajustada():
    analise = _analise([_pergunta(1, "", nota=14), _pergunta(9, "")], prioridades=_prioridades(2))
    result = run_evaluator(_llms_com_analise(analise), TRANSCRIPT, [])
    assert result["prioridades"] is None
    assert [(p["numero"], p["nota"]) for p in result["analise_perguntas"]] == [(1, 10)]


def test_analise_recebe_a_transcricao_numerada():
    capturado = []
    run_evaluator(_llms_com_analise(_analise([_pergunta(1, "")]), on_invoke=capturado.append), TRANSCRIPT, [])
    texto = capturado[0][-1]["content"]
    assert "[Entrevistador — pergunta 1, aprofundamento] Quanto reduziu?" in texto
    assert "[Pessoa] Uns 40%, mais ou menos." in texto
    assert formatar_transcript_numerado("texto solto") == "texto solto"


def test_analise_roda_em_paralelo_sem_depender_do_texto_feedback():
    grafo = evaluator.build_graph(_llms_com_analise(_analise([])))
    arestas = {(a.source, a.target) for a in grafo.get_graph().edges}
    assert ("__start__", "analise_perguntas") in arestas
    assert ("texto_feedback", "analise_perguntas") not in arestas


def test_sem_llm_de_analise_o_grafo_roda_como_antes():
    result = run_evaluator(_make_llms(), TRANSCRIPT, [])
    assert result["analise_perguntas"] is None and result["prioridades"] is None


def test_openai_analise_model_muda_so_o_no_de_analise(monkeypatch):
    monkeypatch.setenv("OPENAI_ANALISE_MODEL", "modelo-de-teste")
    try:
        importlib.reload(models)
        importlib.reload(evaluator)
        assert evaluator.NODE_MODELS["analise_perguntas"] == "modelo-de-teste"
        assert evaluator.NODE_MODELS["texto_feedback"] == models.CHAT_MODEL
    finally:
        monkeypatch.delenv("OPENAI_ANALISE_MODEL")
        importlib.reload(models)
        importlib.reload(evaluator)


def test_sem_historico_nao_fala_de_primeira_tentativa_quando_ha_anteriores():
    capturado = []
    llms = _make_llms()
    llms["texto_feedback"]._on_invoke = capturado.append
    run_evaluator(llms, TRANSCRIPT, [], numero_tentativa=2, tentativas_anteriores=1)
    texto = capturado[0][-1]["content"]
    assert "Não comente evolução" in texto and "esta é a primeira." not in texto

    capturado.clear()
    run_evaluator(llms, TRANSCRIPT, [], numero_tentativa=1, tentativas_anteriores=0)
    assert "esta é a primeira." in capturado[0][-1]["content"]


def test_veredito_repassa_tentativa_e_devolve_analise(monkeypatch):
    recebido = {}

    def fake(llms, transcript, historico, **kwargs):
        recebido.update(kwargs)
        from tests.test_veredito_endpoint import _FAKE_RESULT

        return {**_FAKE_RESULT, "analise_perguntas": [{"numero": 1}], "prioridades": [{"titulo": "t", "comoTreinar": "c"}] * 3}

    monkeypatch.setattr(main_module, "run_evaluator", fake)
    resposta = TestClient(main_module.app).post(
        "/veredito",
        json={"transcript": TRANSCRIPT, "historicoAnterior": [], "numeroTentativa": 3, "tentativasAnteriores": 2},
        headers={"x-veredito-service-token": main_module.settings.veredito_service_token},
    )
    assert resposta.status_code == 200
    corpo = resposta.json()
    assert corpo["analisePerguntas"] == [{"numero": 1}] and len(corpo["prioridades"]) == 3
    assert (recebido["numero_tentativa"], recebido["tentativas_anteriores"]) == (3, 2)
