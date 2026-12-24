# Transcrição: troca do whisper-1 e termos técnicos (critérios de aceite)

> Achados dos 4 testes em HML de 24/12/2026 (entrevistas respondidas pelo ChatGPT e pelo Claude).
> Repos: voz (principal) e back (só o preço no `app_config`).
>
> **Status: aguardando a sua validação.** Implementação só depois do seu "execute".

## 0. Ponto de partida (conferido em 24/12/2026, `develop` 36b7425)

| # | Achado | Onde |
|---|---|---|
| A | A transcrição usa `whisper-1`, que a OpenAI desliga em 26/02/2027. É 84% do custo de uma entrevista de 20 min | `app/pipeline/stt.py:57` |
| B | Termos técnicos saem errados: "tecniciana" (Tech Lead), "Ector" (Ktor), "Coin" (Koin), "JDM" (JVM), "repositores" | relatórios das tentativas de 24/12 |
| C | Áudio quase vazio vira resposta inventada. O prompt de estilo é "Hã, então, é... tipo, eu acho que, assim, a gente fez, né, uma parada meio que..." e foi exatamente isso que apareceu como resposta nas perguntas que tiraram 0 e 1. Em silêncio, o modelo devolve o próprio prompt ("E aí E aí" é o mesmo efeito) | `app/pipeline/stt.py:28`, relatórios das tentativas 2 e 3 |

## 1. Modelo e custo

Preços na página oficial da OpenAI (consultada em 24/12/2026):

| Modelo | US$ por minuto | Situação |
|---|---|---|
| `whisper-1` (hoje) | 0,006 | desliga em 26/02/2027 |
| `gpt-transcribe` | 0,0045 | atual, aceita contexto e dicas de palavras |
| `gpt-4o-mini-transcribe` | 0,003 | desliga na mesma data do whisper-1, não adotar |

Decisão proposta: **`gpt-transcribe`**, 25% mais barato por minuto. Na entrevista de 20 min de 24/12 o custo
cairia de US$ 0,112 para cerca de US$ 0,089 (R$ 0,59 para R$ 0,47).

Fica para depois, fora desta fase: Groq `whisper-large-v3-turbo` (cerca de US$ 0,0007 por minuto, perto de 9
vezes mais barato), que exige conta nova, chave nova e um teste de qualidade em português antes (ver
`claude/custo-por-ensaio-alternativas-2026-12-18.md` §4.1 no Project).

## 2. Critérios

### A. Troca do modelo
1. O modelo vem de configuração (`STT_MODEL`, padrão `gpt-transcribe`). Voltar para o `whisper-1` não exige
   deploy de código, só a variável.
2. O idioma continua fixo em português.
3. A duração do áudio continua indo para o custo (`audio_segundos` em `uso_voz`). Uso a duração que a API
   devolver; se o `gpt-transcribe` não devolver, meço pelo próprio arquivo de áudio, sem instalar ffmpeg no
   contêiner. Confiro na primeira chamada em HML.
4. Back: migration nova põe `preco_whisper_usd_minuto = 0.0045` (o nome da chave fica, para não mexer no
   cálculo de custo nem no e-mail diário). Com isso o custo por sessão já sai no preço novo.

### B. Termos técnicos
5. A transcrição recebe uma lista fixa de termos que a pessoa costuma falar em entrevista de tecnologia:
   cargos (Tech Lead, Staff, Engineering Manager, Product Manager, Product Owner, Scrum Master, QA, SRE,
   DevOps), linguagens e ferramentas (Java, Kotlin, Swift, JavaScript, TypeScript, Python, Go, JVM, Spring
   Boot, Ktor, Koin, Exposed, Flyway, Gradle, React, Next.js, Node.js, iOS, Android, Kafka, RabbitMQ,
   PostgreSQL, MySQL, MongoDB, Redis, Docker, Kubernetes, AWS, GCP, Azure, Terraform, Grafana, Datadog), e
   termos de trabalho (backend, frontend, API, REST, gRPC, microsserviços, deploy, rollback, pipeline, CI/CD,
   pull request, code review, feature flag, squad, stakeholder, roadmap, sprint, OKR, Pix, idempotência,
   outbox, backoff, dead letter queue, latência, throughput).
6. A lista vive num arquivo próprio (`app/prompts/stt_termos.md`), como os outros prompts: dá para revisar por
   diff e acrescentar termos sem mexer no código.
7. Também entram o cargo e a empresa da vaga da entrevista, que o serviço de voz já recebe.
8. A transcrição continua literal: hesitações ("é", "tipo", "né") ficam no texto, porque o avaliador cita
   trechos do que a pessoa disse.

### C. Silêncio não vira resposta
9. Se o texto transcrito for vazio, só hesitação, ou um pedaço do próprio prompt ou da lista de termos, a
   resposta não entra na conversa. A pessoa vê a mensagem de hoje para áudio que não deu para entender
   ("Não consegui entender o áudio. Pode gravar sua resposta de novo?"), e o roteiro não avança.
10. O mesmo vale para áudio com menos de 1 segundo.

## 3. Testes
- `pytest`:
  - o modelo vem da configuração e o idioma segue em português;
  - a lista de termos, o cargo e a empresa chegam na chamada;
  - a duração vai para o custo;
  - um texto igual ao prompt, vazio, só "é... né..." ou de áudio curto vira `TRANSCRICAO_FALHOU`, e o roteiro
    não avança;
  - uma resposta normal passa sem mudança.
- Back: o teste de custo usa o preço novo.
- Em HML, depois do merge: uma entrevista com o Claude ou o ChatGPT no modo mãos livres falando os mesmos
  termos de hoje (Tech Lead, Ktor, Koin, JVM) e um silêncio de propósito numa resposta. Conferir no relatório
  os termos certos, e no banco o custo de transcrição no preço novo.
