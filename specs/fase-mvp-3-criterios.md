# Fase MVP-3 · Avaliador: análise por pergunta e prioridades

> Etapa 3 do plano para fechar o MVP em HML. Decisões, armazenamento e contrato em
> `ensaia-back › specs/fase-mvp-3-criterios.md` (§1 e §2.2 são a parte deste repo).
>
> **Status: APROVADO em 18/12/2026.** O Breno mandou executar; as perguntas da revisão ficaram com a resposta proposta.

## 0. Problema (conferido em 18/12/2026, `develop` em `27ffae1`)

| Problema | Onde |
|---|---|
| O grafo tem 6 pilares em paralelo e a cadeia `texto_feedback → objetivo_kb → planejador_perguntas`; nenhum nó analisa cada resposta para a pessoa | `app/agents/evaluator.py:275-301` |
| `TextoFeedbackOutput.perguntas` (pergunta, resumo, qualidade) só alimenta o KB | `app/agents/evaluator.py:86-92` |
| O prompt fala de evolução sem saber se há histórico, e já disse "primeira tentativa" na tentativa 2 | `app/prompts/evaluator_system.md` |
| Não há medição de tempo por nó | `app/main.py` (`/veredito`) |

## 1. Nó `analise_perguntas`

- Roda em paralelo com os pilares e o `texto_feedback`, a partir do início do grafo.
- Entrada: transcript com `numeroPergunta` e `tipoFala` quando houver, vaga, senioridade (se o back
  mandar), número da tentativa.
- Saída estruturada (`AnalisePerguntasOutput`): `perguntas: list[AnalisePergunta]` e
  `prioridades: list[Prioridade]` (exatamente 3).
- `AnalisePergunta`: `numero` (1 a 7), `pergunta`, `trecho` (frase literal da pessoa, até 200
  caracteres, ou vazio), `nota` (0 a 10), `faltou`, `exemplo_melhor`.
- Prompt `app/prompts/analise_perguntas.md`:
  - agrupa aprofundamentos na pergunta principal;
  - cita só o que está na transcrição;
  - o exemplo de resposta usa só fatos que a pessoa disse e deixa lacunas entre colchetes
    ("[quanto o prazo diminuiu]") onde faltar dado;
  - prioridades concretas e treináveis na próxima sessão, sem repetir o mesmo ponto.
- Modelo: `OPENAI_ANALISE_MODEL` ou, vazio, `CHAT_MODEL` (em `app/models.py`).

## 2. Conferência dos trechos

`conferir_trechos(analise, transcript)`: normaliza (minúsculas, sem acento, sem pontuação, espaços
únicos) e confere se o trecho é substring de alguma fala da pessoa. Não é → `trecho = None` e log
`trecho_removido` com a Tentativa e o número da pergunta (sem o texto).

## 3. Evolução

- `POST /veredito` lê `numeroTentativa` e `tentativasAnteriores`.
- `evaluator_system.md`: sem histórico de tentativas concluídas, não comenta evolução e não chama
  a sessão de "primeira". Com histórico, compara como hoje.

## 4. Saída do `/veredito`

Acrescenta `analisePerguntas` (camelCase: `numero`, `pergunta`, `trecho`, `nota`, `faltou`,
`exemploMelhor`) e `prioridades` (`titulo`, `comoTreinar`). Os tokens do nó novo entram na soma de
`inputTokensFresh`, `inputTokensCached` e `outputTokens`.

## 5. Tempo

Log por nó (`no=analise_perguntas duracao_ms=...`) e do grafo inteiro, sem conteúdo.

## 6. Testes (pytest, LLM simulado)

1. O grafo devolve `analisePerguntas` e `prioridades` no formato do contrato.
2. Trecho que não está na transcrição vira `null`; trecho com acento ou maiúscula diferente é aceito.
3. Prioridades diferentes de 3 → `prioridades` nulo (o relatório cai no formato antigo; o resto do veredito sai). Nota fora de 0 a 10 é ajustada para a escala; pergunta fora de 1 a 7 é descartada.
4. `OPENAI_ANALISE_MODEL` muda só o modelo desse nó.
5. Sem histórico, o prompt recebe a instrução de não falar de evolução.
6. O nó novo roda em paralelo (não depende de `texto_feedback`).
7. Testes atuais do avaliador continuam passando.

## 7. Tarefas

1. Prompt, schemas e nó `analise_perguntas`.
2. `conferir_trechos`.
3. Campos novos de entrada e saída do `/veredito`.
4. Ajuste do `evaluator_system.md`.
5. Log de tempo.
6. Testes.
