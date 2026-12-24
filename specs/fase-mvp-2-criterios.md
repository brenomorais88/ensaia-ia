# Fase MVP-2 · Serviço de voz: roteiro, contagem e fim da entrevista

> Etapa 2 do plano para fechar o MVP em HML. As decisões e o contrato entre os três serviços
> estão em `ensaia-back › specs/fase-mvp-2-criterios.md` (§1 e §3 são a parte deste repo). Este
> é o repo principal da etapa; aqui está como o serviço de voz cumpre essa parte.
>
> **Status: APROVADO em 18/12/2026.** O Breno mandou executar; as perguntas da revisão ficaram com a resposta proposta.

## 0. Problema (conferido em 18/12/2026, `develop` em `27ffae1`)

| Problema | Onde |
|---|---|
| O prompt pede para "variar o tipo de pergunta", sem roteiro, sem número de perguntas e sem fim | `app/prompts/interviewer_system.md` |
| O laço da conversa só termina com `end` do cliente ou queda | `app/main.py` (`_conduzir`) |
| O token não traz o prazo da sessão | `app/auth.py:20-23` |
| O contexto (vaga, estilo, KBs) vem do `start`, montado pelo navegador | `app/main.py` (`_conduzir` → `build_contexto_vaga`) |
| Nenhum limite de tamanho do áudio | `app/main.py` (mensagem `audio`) |
| A transcrição não pede fidelidade ao que foi dito | `app/pipeline/stt.py` |

## 1. Roteiro

| Nº | Bloco | O que o entrevistador faz |
|---|---|---|
| 1 | Abertura | Cumprimenta em 1 frase e pede uma apresentação curta |
| 2 | Experiência | Pergunta sobre a experiência mais relevante para a vaga |
| 3 a 5 | Comportamentais | Uma situação real do passado por pergunta (conflito, falha, pressão, liderança, prioridade), escolhida pela vaga, pela senioridade e pelo que `perguntasSugeridas` pede para explorar |
| 6 | Específica da vaga | Conhecimento ou caso prático da vaga, na profundidade da senioridade |
| 7 | Perguntas do candidato | "Tem alguma pergunta para nós?" |
| fim | Despedida | Responde à pergunta da pessoa em 1 ou 2 frases, sem inventar fatos da empresa (salário, benefícios, nomes), agradece e encerra |

- Estilo muda tom e tipo de pergunta (como hoje, `_DESCRICAO_POR_ESTILO`), nunca o número.
- Senioridade entra no contexto: "Senioridade da vaga: Pleno" (ou "não informada").
- Prompt novo em `app/prompts/interviewer_system.md` (substitui o atual) com o roteiro, e
  `app/prompts/interviewer_despedida.md` para a fala final forçada.

## 2. Saída estruturada do entrevistador

`run_interviewer` passa a devolver `FalaEntrevistador(texto: str, tipo: "pergunta" | "aprofundamento" | "despedida")`
via `with_structured_output`. O servidor recebe, junto do histórico, uma linha de estado:
"Você está na pergunta 4 de 7 (comportamental). Já houve 1 aprofundamento nesta pergunta."

## 3. Estado da sessão (em memória, por conexão)

`EstadoRoteiro(numero_pergunta: int, aprofundamentos_na_pergunta: int, respostas: int, fim_sessao: int)`

Regras, aplicadas pelo servidor depois de cada resposta do LLM:

1. `tipo == "pergunta"` → `numero_pergunta += 1`, zera aprofundamentos.
2. `tipo == "aprofundamento"` com 1 aprofundamento já feito nesta pergunta → tratado como
   `pergunta` (avança). Isso só muda a contagem; o texto não é regerado.
3. `tipo == "despedida"` antes da 7ª pergunta respondida → descartado; o LLM é chamado de novo com
   "Ainda não é o fim; faça a pergunta N". Segunda falha → `ENTREVISTADOR_FALHOU`.
4. Depois da resposta à pergunta 7 → a próxima fala é sempre a despedida
   (`interviewer_despedida.md`), qualquer que seja o tipo devolvido.
5. `respostas >= 20` → despedida, motivo `turnos`.
6. Tempo: antes de cada chamada ao LLM, se `agora >= fim_sessao - 60` → despedida, motivo `tempo`.
   Um temporizador da conexão faz o mesmo se a pessoa ficar parada até `fim_sessao - 60`.
7. Depois de enviar a `pergunta` de despedida: envia `{"tipo":"fim","motivo":...}` e fecha com `1000`.
8. Retomada: o estado é reconstruído de `turnosAnteriores` (`numeroPergunta` e `tipoFala` de cada
   fala do entrevistador; sem eles, cada fala conta como pergunta, limitado a 7).

## 4. Token e contexto

- `VoiceTokenClaims` ganha `fim_sessao: int | None` (claim `fimSessao`). Ausente → agora + 25 min.
- Novo `app/backend.py`: `buscar_contexto(tentativa_id) -> ContextoEntrevista`, `GET
  {BACKEND_INTERNAL_URL}/internal/tentativas/{id}/contexto-entrevista` com o header
  `x-veredito-service-token`, timeout 5 s, rodando fora do event loop.
- Falha (rede, timeout, status diferente de 200) → `{"tipo":"erro","codigo":"CONTEXTO_FALHOU"}` e
  fecha com `4503`, antes de qualquer chamada ao LLM.
- `build_contexto_vaga` passa a receber `senioridade`. Os campos de vaga e KB do `start` são ignorados.
- `config.py`: `BACKEND_INTERNAL_URL` obrigatória.

## 5. Áudio e transcrição

- `audio` com mais de 4 MB depois de decodificado → erro `AUDIO_LONGO`, sem chamar o Whisper.
- `stt.transcribe` passa `prompt` fixo em português com hesitações ("Hã, então, é... tipo, eu
  acho que..."), além de `language="pt"` (já feito em #12). O texto não é corrigido depois.

## 6. Contrato de mensagens (resumo; completo no back §3)

- `pergunta`: `textoUsuario`, `textoAssistente`, `audioBase64`, `mimeType`, **`numeroPergunta`**,
  **`totalPerguntas`**, **`tipoFala`**.
- **`fim`**: `motivo` = `roteiro` | `tempo` | `turnos`.
- Erros novos: `CONTEXTO_FALHOU` (fecha `4503`), `AUDIO_LONGO` (continua).

## 7. Testes (pytest, sem chamadas pagas: LLM, Whisper, Polly e back simulados)

1. Entrevista simulada de ponta a ponta: 7 perguntas, despedida, `fim` com `roteiro`, fechamento `1000`.
2. Aprofundamento não avança o número; o segundo aprofundamento seguido avança.
3. Despedida antecipada do LLM é descartada e a pergunta certa é pedida.
4. 20 respostas → despedida com `turnos`.
5. `fim_sessao` já próximo → despedida com `tempo`; temporizador dispara com a pessoa parada.
6. Retomada com `turnosAnteriores` (com e sem `numeroPergunta`) continua no número certo.
7. Contexto: o `start` com vaga diferente é ignorado; o que vale é o do back; back fora → `CONTEXTO_FALHOU` e `4503`.
8. Áudio de 4 MB + 1 byte → `AUDIO_LONGO`, Whisper não é chamado, conexão continua.
9. `stt.transcribe` manda `language` e `prompt`.
10. Os testes da Fase MVP-1 continuam passando.

## 8. Tarefas

1. Prompts novos (`interviewer_system.md`, `interviewer_despedida.md`).
2. Saída estruturada e `EstadoRoteiro`.
3. `fimSessao` no token e temporizador.
4. `app/backend.py` e `BACKEND_INTERNAL_URL`.
5. Limite de áudio e `prompt` do Whisper.
6. Testes da §7.
7. `.env.example` e `.env-ia.hml` na EC2 (`BACKEND_INTERNAL_URL`).

## 9. Fora do escopo

Relatório por pergunta (Etapa 3); mais de um worker; trocar o `whisper-1`.
