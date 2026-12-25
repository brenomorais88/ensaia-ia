# M2 — a conversa que vale é a do servidor (serviço de voz)

Critérios completos em `ensaia-back › specs/fase-seguranca-m2-b3-criterios.md` (seção M2). Aqui, a parte
do serviço de voz:

1. A cada fala do entrevistador, a conversa inteira (formato de `turnosAnteriores`: `role`, `texto` e,
   nas falas do entrevistador, `numeroPergunta` e `tipoFala`) vai ao back em
   `POST /internal/tentativas/{id}/transcricao`, em segundo plano, com uma nova tentativa depois de 2 s.
   Falha nas duas vira só o log `transcricao_nao_guardada`, sem o conteúdo.
2. Na retomada, se o `contexto-entrevista` trouxer `turnos` (mesmo vazio), eles mandam e os
   `turnosAnteriores` do navegador são ignorados (log `WARN` quando os dois diferem).
3. Se o back não trouxer o campo (versão antiga), a retomada pelo navegador continua como antes.

Testes: `tests/test_m2_transcricao.py`.
