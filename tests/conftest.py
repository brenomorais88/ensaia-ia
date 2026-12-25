"""Env vars fake pra teste — setadas antes de qualquer import de `app.main` (que carrega
`Settings` no import do módulo). Nunca chamam a OpenAI de verdade nos testes."""

import os

os.environ.setdefault("OPENAI_API_KEY", "test-openai-key-nao-usar-fora-de-teste")
os.environ.setdefault("VEREDITO_SERVICE_TOKEN", "test-veredito-service-token-nao-usar-fora-de-teste")
os.environ.setdefault("VOICE_TOKEN_SECRET", "test-voice-token-secret-nao-usar-fora-de-teste")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test-aws-access-key-nao-usar-fora-de-teste")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test-aws-secret-key-nao-usar-fora-de-teste")
os.environ.setdefault("BACKEND_INTERNAL_URL", "http://backend.test")
os.environ.setdefault("ENV", "test")


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def contexto_do_backend(monkeypatch):
    """Fase MVP-2: o serviço de voz busca o contexto no backend; nos testes, um backend falso."""
    import app.main as main_module
    from app.backend import ContextoEntrevista

    contexto = ContextoEntrevista("Engenheiro", None, None, None, None, None, None)
    chamadas: list = []

    def buscar(base_url, token, tentativa_id):
        chamadas.append(tentativa_id)
        return contexto

    monkeypatch.setattr(main_module, "buscar_contexto", buscar)
    return chamadas


@pytest.fixture(autouse=True)
def uso_enviado(monkeypatch):
    """Fase MVP-7: o uso de cada conexão vai ao backend; nos testes, um backend falso que registra os envios."""
    import app.main as main_module

    envios: list = []

    def enviar(base_url, token, tentativa_id, corpo):
        envios.append((tentativa_id, corpo))
        return True

    monkeypatch.setattr(main_module, "enviar_uso", enviar)
    monkeypatch.setattr(main_module, "ESPERA_NOVA_TENTATIVA_USO", 0.01)
    return envios


@pytest.fixture(autouse=True)
def transcricao_enviada(monkeypatch):
    """M2: a conversa vai ao backend a cada fala; nos testes, um backend falso que registra os envios."""
    import app.main as main_module

    envios: list = []

    def enviar(base_url, token, tentativa_id, turnos):
        envios.append((tentativa_id, turnos))
        return True

    monkeypatch.setattr(main_module, "enviar_transcricao", enviar)
    return envios
