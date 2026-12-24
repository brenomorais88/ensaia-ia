# Cache do entrevistador (critérios de aceite)

> Bug de prioridade baixa de 24/12/2026. Repo: voz. Critérios e implementação no mesmo PR, a pedido do
> Breno ("pode executar"): a aprovação do PR é a validação.

## 0. Ponto de partida
- `uso_voz.llm_tokens_cache` ficou 0 em todas as sessões de 24/12 (69.587 tokens de entrada no entrevistador, nenhum em cache).
- O cache de prompt da OpenAI só reaproveita o começo das mensagens que se repete, com pelo menos 1.024 tokens.
- Em `app/agents/interviewer.py` (`_generate_node`), o estado do roteiro (muda a cada turno) entrava logo depois do contexto da vaga, antes do histórico. O começo igual entre duas chamadas parava ali, abaixo de 1.024 tokens.

## 1. Critérios
1. Com conversa em andamento, a ordem passa a ser: instruções, contexto da vaga, histórico, **estado do roteiro**, e por último o pedido de despedida ou de retomada, se houver.
2. Na primeira fala (sem histórico), o estado vem antes da instrução de cumprimento, como hoje.
3. O conteúdo das mensagens não muda, só a ordem.
4. Conferência em HML depois do merge: numa entrevista com 4 ou mais respostas, `llm_tokens_cache` maior que zero.

## 2. Testes que provam
- `test_estado_do_roteiro_vem_depois_do_historico_para_o_cache`: tudo da chamada do turno 2, menos o estado, é o começo exato da chamada do turno 3.
- Suíte completa (`pytest`).
