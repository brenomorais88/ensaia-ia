import importlib

import app.models as models


def test_modelo_padrao_e_o_substituto_do_gpt_5_nano(monkeypatch):
    monkeypatch.delenv("OPENAI_CHAT_MODEL", raising=False)
    assert importlib.reload(models).CHAT_MODEL == "gpt-6-luna"


def test_modelo_vem_da_variavel_de_ambiente(monkeypatch):
    monkeypatch.setenv("OPENAI_CHAT_MODEL", "outro-modelo")
    assert importlib.reload(models).CHAT_MODEL == "outro-modelo"
    monkeypatch.delenv("OPENAI_CHAT_MODEL")
    importlib.reload(models)


def test_entrevistador_e_avaliador_nao_usam_mais_o_gpt_5_nano():
    from pathlib import Path

    codigo = "".join(p.read_text(encoding="utf-8") for p in Path("app/agents").rglob("*.py"))
    assert "gpt-5-nano" not in codigo
