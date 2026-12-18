# Fase MVP-7 · Serviço de voz: uso medido, LangSmith e logs

> Etapa 7 do plano para fechar o MVP em HML. Decisões e contrato em
> `ensaia-back › specs/fase-mvp-7-criterios.md` (§1.1, §1.7, §1.8 e §2.1 são a parte deste repo).
>
> **Status: implementado em 18/12/2026 ("execute" do Breno).** LangSmith aprovado, com retenção curta.

## 0. Ponto de partida (conferido em 18/12/2026, `develop`)

| Item | Onde |
|---|---|
| Nenhuma medição de uso na entrevista ao vivo; só o avaliador soma tokens (`usages`) | `app/main.py` (`/veredito`) |
| `stt.transcribe` devolve só o texto, sem a duração do áudio | `app/pipeline/stt.py` |
| Polly não conta caracteres | `app/pipeline/tts.py` |
| LangSmith sem variável de ambiente no `.env-ia.hml` | `.env.example` |
| Logs INFO saem desde o #15; não há conferência de dado pessoal | `app/main.py` |

## 1. Medição por conexão

`UsoConexao(conexao_id, audio_segundos, tts_caracteres, llm_tokens_entrada, llm_tokens_cache, llm_tokens_saida)`:

- **Whisper**: `response_format="verbose_json"` devolve `duration`; soma os segundos. O texto
  continua o mesmo de hoje.
- **LLM do entrevistador**: soma `usage_metadata` de cada resposta (entrada, cache e saída),
  inclusive das despedidas e das chamadas repetidas.
- **Polly**: soma `len(texto)` de cada fala sintetizada, inclusive a despedida.
- Áudio recusado (`AUDIO_LONGO`) não conta; turno que falhou depois do Whisper conta o Whisper.

## 2. Envio ao back

- `POST {BACKEND_INTERNAL_URL}/internal/tentativas/{id}/uso-voz` com `x-veredito-service-token`,
  timeout 5 s, fora do event loop.
- Quando: antes de mandar `fim` (servidor encerrou), antes de `encerrado` (pessoa encerrou) e no
  `finally` da conexão (queda), uma vez por conexão (`conexao_id` aleatório).
- Falha no envio: uma nova tentativa depois de 2 s; se falhar de novo, log `uso_voz_perdido` com a
  Tentativa e os números (sem conteúdo). Nunca atrasa nem quebra a entrevista.

## 3. LangSmith

- Ligado pelas variáveis padrão (`LANGSMITH_TRACING=true`, `LANGSMITH_API_KEY`,
  `LANGSMITH_PROJECT=ensaia-ia`). Sem elas, nada muda.
- Só o avaliador e o entrevistador; o áudio nunca vai.
- Nome de cada trace com o id da Tentativa, para achar a sessão.

## 4. Logs

- Revisão dos `logger.*`: nada de transcrição, fala do entrevistador, KB, vaga ou token.
- Teste que roda a entrevista simulada e o `/veredito` guardando os logs e falha se aparecer
  e-mail, CPF, telefone, token de voz ou trecho da transcrição de teste.

## 5. Testes (pytest, sem chamadas pagas)

1. Uma entrevista simulada completa manda um `uso-voz` com a soma certa de segundos, caracteres e tokens.
2. Queda no meio manda o uso parcial uma vez; `fim` e `encerrado` não mandam duas vezes.
3. Back fora: uma nova tentativa, depois log; a entrevista não percebe.
4. `AUDIO_LONGO` não soma áudio.
5. Teste de dado pessoal nos logs (§4).
6. Os testes das Fases MVP-1 e MVP-2 continuam passando.

## 6. Tarefas

- [x] `verbose_json` no Whisper e contagem no Polly e no LLM (`app/pipeline/stt.py`, `app/agents/interviewer.py`, `app/main.py`).
- [x] `UsoConexao` (`app/uso.py`) e envio ao back em segundo plano (`app/backend.py`, `app/main.py::_enviar_uso`).
- [x] Variáveis do LangSmith no `.env.example`; traces `entrevistador` e `avaliador` com `metadata.tentativa_id`.
- [x] Revisão dos logs e teste (`tests/test_mvp7_uso.py`).
- [x] Logs do container para o CloudWatch (`/ensaia/hml/voz`) no deploy.
- [x] Config do Nginx da voz versionada (`deploy/nginx/ensaia-ia.conf`); já tinha `proxy_read_timeout 3600s`.

## 7. Notas da implementação

- `stt.transcribe` devolve `Transcricao`, um `str` com `segundos`: quem só usa o texto não muda.
- O envio do uso nunca espera: vira uma tarefa em segundo plano antes do `fim`/`encerrado` e no
  fechamento da conexão, uma vez por conexão.
- O LangSmith já estava ligado em HML (projeto `ensaia-ia`, 43 traces em 18/12); a Etapa 7 só acrescenta o id
  da Tentativa e os nomes `entrevistador` e `avaliador`. Nenhuma chave nova foi criada.
- O avaliador recebe `tentativaId` do back (campo novo e opcional no `/veredito`) só para o trace.
