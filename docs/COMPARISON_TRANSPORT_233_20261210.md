# Comparacao: transporte nao e certificado invalido — #233

## Causa comprovada

O transporte ja retorna agent_timeout/HTTP504 apos 18s. Os leitores de selecao
e das metades seladas ignoravam essa classificacao: timeout virava selecao
invalida, ausencia de cache ou HTTP409 de certificado divergente. No consolidado
o erro de uma metade tambem era sempre409. Nao ha nesta correcao prova de causa
da lentidao do produtor nem de que aumentar timeout resolveria sua disponibilidade.

## Correcao e invariante REGRESSION-104

Resposta de transporte indisponivel recebe mensagem fixa sanitizada e HTTP503.
Nao invalida recibo, nao publica parcial, nao inventa zero, nao muda timeout,
nao faz retry automatico nem cai para SQL corrente depois de perder uma metade.
Identidade/geracao/periodo divergente continua409 e sem valores.
Observador de metadados e consolidado distinguem indisponibilidade de preparo.

TDD HTTP: quatro falhas iniciais e uma adicional no primario consolidado.
GREEN dirigido inclui timeout real sintetico em app.urlopen, selecao/primario/
comparativo, observador e consolidado; certificado de outra publicacao continua
bloqueado409. Dois testes legados de consolidado passaram a isolar explicitamente
suas leituras auxiliares: antes dependiam de conexao upstream mesmo com os valores
mockados. Testes novos usam servidor HTTP sintetico e bancos temporarios.
Suite completa:473 testes114.675s OK. Guard por app.py/componente comparacao
com --run:exit0. CI/publicacao/runtime devem ser registrados separadamente.

### Integracao com correcao paralela

Durante a revisao, origin/main avancou de24682e4 para c273d49 (PR130), aumentando
o timeout de comparacao de18 para45s. Incorporado por merge normal, preservando
essa mudanca e seu teste. Esta fatia nao volta o prazo para18s e continua sem
retries automaticos. Suite combinada:474 testes106.354s OK; guard relacionado
app.py/comparacao --run exit0. CI do HEAD combinado ainda exige confirmacao.

## Auditoria somente leitura das 13 contas

Em10/12/2026, revisao agente a45e707, janelas10/11–09/12 e11/10–09/11:
12 selecoes informaram ready/served_certified. Art Paper respondeu failure,
blocker comparison_publication_failed, motivo daily_snapshots_incomplete.
Sua rota period-readiness confirmou ambas as janelas e raiz certificadas; isso
NAO prova que a projecao diaria usada para selar a dupla esteja integra.
Investigar essa divergencia no produtor, sem reemitir recibo por conveniencia.

Devolucoes atuais: 1 completa (Altatec), 11 returns_snapshot_pending e 1 leitura
com timeout (Empadao, limite12s do diagnostico). Comparativo: 10 completos,
2 incompletos (Conquista/Variety) e1 leitura com timeout (Nickvermelho).
Timeout de diagnostico nao equivale a erro/ausencia persistida do recibo.

SQL RO mostrou recibos de varias contas parados em datas anteriores; coletas que
recebem429 preservam esses recibos e gravam cooldown, por desenho seguro.
Charme:429 observado14:42:57UTC, pausa ate20:42:57UTC;11 requests instrumentados
em9.932s. Conquista:429 observado15:04:17UTC, pausa ate21:04:17UTC;24 requests
instrumentados em22.993s. Sem Retry-After nessas evidencias. Esses contadores
NAO medem cota global e NAO comprovam que a velocidade local causou a negativa.
Nao houve reset de pausa, chamada ML manual, coleta, alteracao SQL ou restart.

## Proximo teste de devolucoes

Usar endpoint existente returns-denial-probe, em etapas e sob seus gates/locks,
somente apos cooldown e com alvo de403 anterior comprovado da mesma conta.
Preflight semML; target com orcamento curto; compare somente com controle elegivel.
Preservar recibos e baseline. Nenhuma ampliacao de piloto Lonas e nenhuma
certificacao de devolucoes antes de resultado completo da janela exata.
