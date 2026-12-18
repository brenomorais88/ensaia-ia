"""Modelo de chat da OpenAI usado pelo entrevistador e pelo avaliador.

Configurável por `OPENAI_CHAT_MODEL` para que um modelo descontinuado pela OpenAI não
derrube o serviço até um novo deploy de código: basta trocar a variável no `.env` e
reiniciar o container. Padrão: `gpt-6-luna`, o substituto indicado pela OpenAI para o
`gpt-5-nano` (descontinuado em 11/12/2026, devolvendo 404 `model_not_found`).
"""

import os

DEFAULT_CHAT_MODEL = "gpt-6-luna"

CHAT_MODEL = os.environ.get("OPENAI_CHAT_MODEL", "").strip() or DEFAULT_CHAT_MODEL

# Fase MVP-3: o nó da análise por pergunta pode usar outro modelo, se a calibração pedir.
ANALISE_MODEL = os.environ.get("OPENAI_ANALISE_MODEL", "").strip() or CHAT_MODEL
