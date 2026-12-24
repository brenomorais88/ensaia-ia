# Fase segurança para PROD: critérios (ensaia-ia)

Origem: auditoria de segurança de 24/12/2026. Critérios e implementação no mesmo PR.

## 1. Deploy sem SSH (A1)
- `develop` publica em HML e `main` publica em PROD por **SSM**, com credencial AWS por OIDC
  (papel `ensaia-github-deploy`), sem chave fixa e sem a porta 22.
- O servidor roda `ops/deploy.sh` (cópia em `/opt/ensaia/deploy.sh`): porta só em
  `127.0.0.1`, health check, e `docker logout` depois do pull.
- Prova: o job de deploy passa com a porta 22 fechada no grupo de segurança.

## 2. Consumo de áudio limitado ao tempo da conversa (M3)
- Uma conexão não transcreve mais áudio do que o tempo decorrido + 180 s de folga.
  Passou disso: erro `AUDIO_EXCESSIVO`, uso reportado e conexão fechada com 4429.
- Prova: `tests/test_seguranca_prod.py`.

## 3. Entrevistador recusa pedidos fora da entrevista (M3, LLM01)
- Regra nova no `app/prompts/interviewer_system.md`.

## 4. Polly pelo papel da EC2 (M6)
- `AWS_ACCESS_KEY_ID` e `AWS_SECRET_ACCESS_KEY` viram opcionais; sem elas, o boto3 usa a
  cadeia padrão (papel da EC2 pelo IMDSv2). PROD não recebe chave fixa.

## 5. Dependência `orjson` (M4)
- 3.13.0 tem alertas e não há versão corrigida publicada em 24/12/2026. Vem via `langsmith`.
  Em PROD o LangSmith fica desligado, então o caminho afetado (serializar traces) não roda.
  Reavaliar quando sair versão nova.
