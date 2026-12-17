# Fase MVP-1 · Serviço de voz: retomada, uma conexão por sessão e sem travar

> Etapa 1 do plano para fechar o MVP em HML. As decisões e o contrato entre os três serviços
> estão em `ensaia-back › specs/fase-mvp-1-criterios.md` (aprovado em 17/12/2026, §3 é a parte
> deste repo). Este arquivo detalha como o serviço de voz cumpre essa parte.
>
> **Status: APROVADO em 17/12/2026.** As perguntas da §9 foram respondidas com "sim".

## 0. Problema (conferido em 17/12/2026, `develop` em `a2192de`)

| Problema | Onde |
|---|---|
| Uma conexão nova sempre começa do zero e o entrevistador cumprimenta de novo | `app/main.py:125-129` (`turnos` vazio), `app/agents/interviewer.py:81-88` |
| Whisper, LLM e Polly são chamados de forma síncrona dentro do handler `async`: uma sessão bloqueia as outras e o `/health` | `app/main.py:81`, `:128`, `:153`, `:156` |
| O navegador recebe o texto da exceção | `app/main.py:132`, `:161` |
| O mesmo token abre quantas conexões quiser enquanto não expira | `app/main.py:102`, `app/auth.py:19-46` |
| O turno é gravado no histórico antes de a voz ser gerada; se o Polly falha, o histórico fica com uma pergunta que a pessoa nunca ouviu | `app/main.py:157-159` (grava antes de `_send_pergunta`, que chama o Polly em `:81`) |

## 1. Decisões desta fase

1. O serviço continua sem banco. Quem guarda a conversa é o navegador; na retomada o front
   reenvia os turnos anteriores na mensagem `start`.
2. Uma conexão ativa por Tentativa. A mais nova derruba a anterior.
3. Token de voz de uso único: um token só abre uma conexão. O back passa a emitir tokens de 2 min.
4. O serviço roda com **um** worker uvicorn (como hoje, `Dockerfile:11`). O registro de conexões e
   de tokens usados é em memória e vale para esse worker. Subir para mais de um worker exige
   mover esse registro (fora desta fase).
5. Limite de 25 min e encerramento pelo servidor ficam para a Etapa 2.

## 2. Contrato do WebSocket `/interview`

### 2.1 Mensagem `start` (cliente → servidor)
Campos atuais mantidos (`vagaTitulo`, `vagaDescricao`, `estiloEntrevistador`, `kbObjetivo`,
`perguntasSugeridas`, `kbUsuario`), mais um opcional:

```json
{ "tipo": "start", "...": "...",
  "turnosAnteriores": [ { "role": "assistant", "texto": "..." }, { "role": "user", "texto": "..." } ] }
```

- [ ] Ausente ou lista vazia: comportamento de hoje (cumprimenta e faz a primeira pergunta).
- [ ] Válido quando: é lista; cada item tem `role` em `user`/`assistant` e `texto` string não
      vazia; no máximo 40 itens; soma dos `texto` com no máximo 40.000 caracteres.
- [ ] Inválido: envia `erro` com código `RETOMADA_INVALIDA` e fecha com `4400`.

### 2.2 Mensagens do servidor
- `pergunta`: inalterada (`textoUsuario`, `textoAssistente`, `audioBase64`, `mimeType`).
- `erro`: passa a ter código. `{"tipo": "erro", "codigo": "...", "mensagem": "..."}`.
- `encerrado`: inalterada.

### 2.3 Códigos de erro (mensagem sempre em português, nunca texto de exceção)

| Código | Quando | Mensagem | Conexão |
|---|---|---|---|
| `TRANSCRICAO_FALHOU` | Whisper falhou | "Não consegui entender o áudio. Pode gravar sua resposta de novo?" | continua |
| `ENTREVISTADOR_FALHOU` | LLM falhou | "O entrevistador não conseguiu responder agora. Grave sua resposta de novo." | continua |
| `VOZ_FALHOU` | Polly falhou | "Não consegui gerar a voz da pergunta. Grave sua resposta de novo." | continua |
| `MENSAGEM_INVALIDA` | tipo desconhecido ou `audio` sem `audioBase64` válido | "Recebi uma mensagem que não entendi. Tente de novo." | continua |
| `RETOMADA_INVALIDA` | `turnosAnteriores` inválido | "Não consegui retomar esta entrevista." | fecha `4400` |

Erro na primeira pergunta (antes de qualquer resposta) usa os mesmos códigos; a conexão continua
e a pessoa pode tentar reconectar pelo front.

### 2.4 Códigos de fechamento

| Código | Motivo |
|---|---|
| `4401` | Token ausente, inválido, expirado **ou já usado** |
| `4400` | Primeira mensagem não é `start` válida, ou `RETOMADA_INVALIDA` |
| `4409` | Esta Tentativa foi aberta em outra conexão (a mais nova vence) |

## 3. Critérios

### 3.1 Retomada
- [ ] Com `turnosAnteriores`, o histórico da conexão começa com eles (`texto` → `content`).
- [ ] O entrevistador **não** recebe a instrução de cumprimento. Recebe a instrução de retomada,
      em `app/prompts/interviewer_retomada.md`:
      - se o último turno é do entrevistador (pergunta sem resposta, o caso normal, porque o
        front só salva turnos completos), diz uma frase curta de retomada e refaz essa pergunta
        com outras palavras;
      - se o último turno é do usuário, reage ao que ele disse e segue com a próxima pergunta.
- [ ] A resposta de retomada chega como `pergunta` com `textoUsuario: null` e entra no histórico
      como turno do entrevistador.

### 3.2 Uma conexão por sessão
- [ ] Registro em memória `tentativaId → conexão ativa`.
- [ ] Conexão nova e válida para uma Tentativa que já tem conexão ativa: a antiga é fechada com
      `4409` antes de a nova receber a primeira pergunta.
- [ ] Ao fechar (qualquer motivo), a conexão sai do registro, sem remover uma mais nova que já
      tenha tomado o lugar.

### 3.3 Token de uso único
- [ ] Ao aceitar um token, guarda a assinatura dele com a validade. Mesmo token de novo: `4401`.
- [ ] Assinaturas vencidas são descartadas do registro (sem crescer para sempre).
- [ ] `verify_voice_token` continua compatível com `VoiceToken.kt` do back.

### 3.4 Sem travar
- [ ] `stt.transcribe`, `run_interviewer` e `tts.synthesize` rodam fora do event loop
      (`asyncio.to_thread`).
- [ ] O turno só entra no histórico depois de a `pergunta` ser enviada com sucesso (corrige o
      caso do Polly).

### 3.5 Logs
- [ ] Toda falha de turno vai para o log com `tentativaId`, código e a exceção completa.
- [ ] O log nunca contém o texto da transcrição, o áudio nem o token.

## 4. Testes (pytest, sem chamadas pagas: STT, LLM e Polly simulados)
- [ ] `start` sem `turnosAnteriores`: o LLM recebe a instrução de cumprimento (como hoje).
- [ ] `start` com turnos terminando no entrevistador: o LLM recebe os turnos e a instrução de
      retomada, e não recebe a de cumprimento.
- [ ] `turnosAnteriores` com 41 itens, com 40.001 caracteres, com `role` inválido e com `texto`
      vazio: `erro` `RETOMADA_INVALIDA` e fechamento `4400`.
- [ ] Segunda conexão para a mesma Tentativa: a primeira recebe fechamento `4409`; a segunda segue.
- [ ] Mesmo token usado duas vezes: a segunda recebe `4401`.
- [ ] Duas conexões de Tentativas diferentes, com STT simulado de 1 s cada: as duas respostas
      chegam em menos de 1,6 s contadas do envio (não em ~2 s).
- [ ] `/health` responde em menos de 200 ms durante um turno com STT simulado de 1 s.
- [ ] Falha simulada em cada etapa (STT, LLM, Polly): `erro` com o código certo, mensagem da
      tabela, nenhum texto de exceção; a conexão aceita um novo `audio` em seguida.
- [ ] Polly falhando: o turno não entra no histórico (a próxima chamada ao LLM não tem a pergunta perdida).
- [ ] Os testes atuais (`tests/`) continuam passando.

## 5. Tarefas
- [ ] Validação de `turnosAnteriores` e montagem do histórico (§2.1, §3.1)
- [ ] `app/prompts/interviewer_retomada.md` e escolha da instrução em `interviewer.py` (§3.1)
- [ ] Registro de conexões ativas e fechamento `4409` (§3.2)
- [ ] Registro de tokens usados (§3.3)
- [ ] `asyncio.to_thread` nas três chamadas e ordem de gravação do turno (§3.4)
- [ ] Erros com código e logs (§2.3, §3.5)
- [ ] Testes da §4

## 6. Fora do escopo
Roteiro, limite de 25 min, limite de turnos e de tamanho de áudio (Etapa 2); transcrição guardada
no servidor e custo por sessão (Etapa 7); mais de um worker.

## 7. Riscos
- Os `turnosAnteriores` vêm do navegador: quem quiser pode inventar turnos. O efeito fica na
  própria entrevista; o limite de 40 turnos e 40 mil caracteres segura o custo.
- Reinício do container zera os registros em memória: um token emitido antes do reinício pode ser
  usado uma vez a mais dentro dos 2 min de validade. Aceitável.

## 8. Deploy
Depois do back da MVP-1 em HML, antes do front. O front antigo continua funcionando: não manda
`turnosAnteriores` e não reaproveita token.

## 9. Perguntas da revisão (respondidas em 17/12/2026: sim para as duas)
1. Na retomada, refazer a última pergunta com outras palavras (em vez de pular para a próxima) está bom?
2. Ok fechar a conexão com `RETOMADA_INVALIDA` (em vez de começar do zero) quando os turnos vierem inválidos?
