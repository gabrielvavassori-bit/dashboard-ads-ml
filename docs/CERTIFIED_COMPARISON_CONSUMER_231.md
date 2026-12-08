# #231 — consumo de períodos certificados no Dash Ads

## Página consolidada — valores e interação pinados

A seleção conjunta antecede a leitura de valores e é passada ao construtor, sem selecionar novamente a conta individual. Todas as projeções usam o mesmo corte servido, com datas solicitadas preservadas no metadado. O resumo comparativo é calculado com a metade anterior da mesma publicação por conta e embutido de forma compacta; não busca um segundo dashboard nem SQL financeiro corrente. Falha de qualquer metade interrompe a entrega financeira conjunta409. Visitas/cancelamentos e devoluções continuam exigindo suas fontes independentes.

O detalhe por anúncio envia o publication_id específico da conta e a duração da janela exibida. A resposta precisa corresponder a essa publicação, conta e datas; uma atualização posterior da conta não muda o detalhe aberto. O observador consulta somente metadados do conjunto autenticado e recarrega apenas quando todas as contas selecionadas compartilham um corte posterior. Tem timeout, não sobrepõe consultas e para em401/403. Sem dupla comum, o caminho operacional exato existente continua explícito; períodos customizados não consultam histórico nem recebem hold.

TDD HTTP/Node: página600 de receita/60 de investimento com anteriores150+150; detalhe300 mantido após avanço; uma conta pronta não recarrega, ambas prontas recarregam; metade divergente409 sem valores e custom sem consulta histórica. RED→GREEN nos três fluxos novos; controle negativo e módulo consolidado:34 testes OK,6.582s. Compilação sem erro. Uma colisão local de nome na renderização foi detectada pelos testes e corrigida antes desta entrega. Guard, suíte completa e revisão ainda pendentes. Não houve deploy ou chamada ML real e #231/#210 continuam abertas.

## Histórico das etapas anteriores

Os registros abaixo descrevem estados intermediários; a seção de página consolidada acima é o estado local mais recente. Base fixa `099acd2` de origin/main. Produtor em agente-ml PR236. Nenhuma etapa local, isoladamente, conclui a validação real da continuidade diária.

## Seleção conjunta de metadados do consolidado

GET `/online/consolidado/comparison-readiness` aceita somente período móvel e os IDs de vínculos ativos do usuário autenticado. Primeiro lê as seleções atuais; depois usa consultas históricas `before` para encontrar uma data de encerramento comum, sempre decrescente, em até64 passos. Ausência, conta alheia, resposta posterior ao limite ou esgotamento do orçamento nunca produz resultado misturado. Não lê valores nem aciona coleta/gravação. Datas solicitadas permanecem distintas das servidas e cada conta conserva seu publication_id.

O estado agregado usa as seleções **atuais** das contas: o estado `held` de uma consulta histórica intencional não é diagnóstico de atraso da conta. Teste HTTP: RED404→GREEN200 para duas contas com avanço fora de ordem; controle negativo comprova403 antes da consulta upstream e202 sem publicação quando o upstream ignora o limite histórico. Três casos direcionados OK,3.592s. Guard, suíte ampla e revisão desse delta ainda pendentes. A página consolidada ainda não usa essa seleção para valores, comparações, detalhes e avanço automático; não declarar #231 concluída ou ativar hold independente por conta.

Validação final local do delta981bdf3: **430 testes OK,87.020s**, compilação Python sem erro e guard amplo app.py/componente certificado **exit0**. Standards0/Spec0. O teste usa `held` na resposta histórica e conserva `processing` da conta atual no resultado agregado. Produtor mínimo7e30b05; nenhuma chamada ML real, deploy ou prova de página consolidada nessa fatia. DraftPR125 será atualizado, sem merge. Rollback desta fatia de metadados: retornar ao consumidor06b159b; não exige migração ou exclusão de dados.

GET `/online/comparison-readiness?period=7d|15d|30d` exige sessão e direito de acesso online existentes. A conta vem exclusivamente do vínculo selecionado na sessão; aliases de cliente, datas customizadas e parâmetros duplicados são recusados. O bridge usa a autenticação central existente para um GET de metadados do agente. Não inicia coleta nem grava dados.

A resposta limpa distingue solicitado/servido, duração, adjacência, datas ISO canônicas, geração e publication_id. Rejeita conta diferente, futuro, flags de prontidão incompatíveis e declaração de valores financeiros incluídos. A resposta privada válida tem `Cache-Control: no-store` e `Vary: Cookie`.

TDD HTTP real com upstream loopback/SQLite temporário/relógio fixo: inicialmente404; após a rota,200 com dupla preservada. A asserção no-store falhou antes do ajuste e passou depois. Repetição atual:1 teste OK em1.302s. Não houve rede externa, ML, e-mail ou dados reais. O teste está ligado a REGRESSION-104 no manifesto e ao CI existente; é só proteção inicial de metadados, não validação da invariante conjunta.

Pendentes: renderizar a dupla selada com os valores e séries da mesma publicação, vincular consultas por anúncio à geração, polling/avanço automático da tela, corte comum do consolidado, preservar proveniência independente de devoluções/visitas, testes completos das variantes de erro, revisão desta fatia, deploy e prova de runtime. A consulta ainda não é chamada pela página. Não marcar classe E ou encerrar #231.

Revisão inicial `ee20e76`: Standards sem violação; Spec encontrou duas respostas inválidas não rejeitadas corretamente (estado ready sem dupla e state como lista/objeto). O teste HTTP ampliado reproduziu os três casos RED; validação de tipos e flags antes do retorno antecipado produziu GREEN em1.336s. Suíte completa anterior a esse delta:423 testes OK em90.023s. Guard amplo anterior ao delta em conferência; revisão/repetição final pendentes. Nada publicado.

Fechamento local desta fatia em `53567d4`: **423 testes OK em81.541s**; guard amplo (app.py/online_cache/dash_ads_certified_comparison) **exit0**, incluindo REGRESSION-104. Compilação e diff limpos. Standards:0 achados remanescentes; Spec:os2 P2 corrigidos,0 novos no delta. Não há deploy ou teste com cliente real. As pendências da tela/consolidado acima continuam abertas; este fechamento é apenas da consulta HTTP de metadados.

## Página individual vinculada à publicação (continuação)

O fluxo HTTP normal passa a preferir a dupla certificada para7/15/30d com comparação anterior. Valida novamente conta, regra, datas, gerações, série de cada dia e conciliação dos totais. Indicadores e gráfico usam a publicação selada, não SQL financeiro corrente. A comparação usa resumo compacto, sem montar um segundo dashboard de produtos. Falha da metade comparativa bloqueia a entrega. Exibe aviso solicitado/servido e preserva o caminho operacional parcial exato quando não há dupla; não habilita esse fallback em customizados. Demo e consolidado não entram automaticamente no novo caminho: consolidado precisa primeiro de seleção com corte comum.

Detalhes por anúncio recebem publication_id/duração, validam cada linha/dia/código/métrica e usam as duas projeções congeladas. Universo completo permite distinguir produto comprovadamente fora de Ads de dado indisponível; só essa prova explícita autoriza zero patrocinado. Devoluções e visitas continuam independentes e limitadas à janela servida; vendas não certificam devoluções.

Observador no HTML consulta metadados a cada60s, sem concorrência de polls, evita requisição em guia oculta, conserva a visão em falha e só recarrega após uma dupla certificada posterior. Teste executa o script realmente renderizado em Node e faz HTTP autenticado loopback à rota de prontidão, sem duplicar a lógica da decisão.

RED→GREEN: página inicialmente503 apesar da dupla; detalhe buscava SQL corrente e retornava indisponível; metade com outra geração entregava200 em vez de409; observer ausente; limite antigo8MB recusava geração maior; campanha sem recibo bloqueava indevidamente Ads/vendas; devoluções da comparação eram descartadas mesmo com recibo próprio. Os casos direcionados finais passaram4 testes em4.634s (antes das repetições completas).

Dois testes HTTP antigos expuseram acesso externo não isolado/timeout. A classe HTTP agora usa upstream local indisponível por padrão; casos específicos fornecem seu próprio upstream. Não aumentar timeouts nem consultar produção para testar. Três casos incluindo os dois anteriores passaram em2.403s. Suite/guard/revisão desta continuação pendentes. Nenhum deploy/coleta real.

Primeira suíte final `1f34142`:427 testes OK em71.497s. Standards não encontrou violação; Spec encontrou P2 na perda de visitas independentes ao substituir a série financeira. Teste com contrato real de wire (`visits_total`), account-metrics indisponível e cobertura por item: RED0 em vez de60; após composição exclusiva de visitas com a série selada, GREEN60 com faturamento300 preservado (1.554s). O guard/CI recebeu esse caso; repetição e revisão do delta pendentes. Consolidado com corte comum continua não integrado, e não houve deploy.

Fechamento local da página individual em `f9d3bc1`: **428 testes OK,80.633s**, guard amplo final app.py/gerar_dashboard_ads_ml.py/componente certificado **exit0**, inclusive seis casos HTTP/Node da REGRESSION-104. Standards:0 violações/heurísticas remanescentes. Spec:P2 corrigido,0 novos achados no delta. Dependência do produtor: `a0e223f` (resposta explícita para item comprovadamente não patrocinado), guard10436 casos OK,244.120s; suíte integral do produtor ainda em execução. Resultados anteriores/pedidos de repetição acima ficam superados apenas para o consumidor. Não há deploy, prova em execução, corte comum do consolidado ou conclusão de #231/#210.
