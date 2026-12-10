# #217 — checagem de margem no servidor, ainda sem proposta de preço

Implementação parcial na branch isolada `codex/catalog-full-quote-217`. Não integra os deploys agente `39c5fa3` e Dash `9ac80e3`, não conclui a #217 e não altera preços.

## Complemento — avaliação financeira conjunta de duas ofertas (10/12 UTC)

O POST interno existente aceita offer_receipts com exatamente dois envelopes
assinados, distintos por MLB e vinculados à mesma conta/seller autenticados.
Não aceita misturar recibo individual com o par. Cada oferta usa seu SKU e
as entradas salvas do mesmo snapshot de perfil; tarifa/frete vêm dos próprios
recibos. A fórmula continua sendo a versão existente do painel executada na
VM limitada, sem fórmula fiscal Python ou tabela nova.

O conjunto só recebe evaluated=true se ambas as avaliações forem válidas.
margin_eligible só é true quando ambas atingem suas margens mínimas salvas.
Depois da segunda avaliação, revalida os dois SKUs no perfil atual e os dois
prazos originais. Mudança no primeiro SKU ou expiração do primeiro recibo durante
a segunda avaliação invalida o conjunto; não retorna uma metade utilizável.
O semáforo existente limita cada processo externo; não há worker ou fila novos.

RED inicial no HTTP: offer_receipts retornava official_receipt_missing.
GREEN sintético: preços 80 e110, custo40, tarifa8/frete8 e DAS informado6%:
a primeira margem é24%; a segunda é43,0909...%. Política mínima24 aprova o
conjunto no modelo;24,01 recusa a primeira e o conjunto, sem esconder o resultado
da segunda. Não há escolha automática de aumento nem sugestão arbitrária.

Quatro testes HTTP cobrem a avaliação conjunta, cardinalidade/identidade/
assinatura/expiração, alteração do primeiro custo durante o segundo processo
e vencimento do primeiro recibo durante o segundo processo. Mutação controlada
local removendo a revalidação final produziu três falhas esperadas (custo e dois
limites de expiração); proteção restaurada:2 testes OK/1,568s. A corrida usa
alteração por HTTP no banco temporário e a fronteira de subprocesso; não toca
cliente real. O teste de margem executa o modelo Node real; o de relógio testa
somente o limite temporal com saída sintética do processo externo.

Este é um par de verificações financeiras, NÃO uma proposta Catalog Full
completa ou autorização de preço. Continua strategy_without_values,
price_quotes=[], financial_quotes_verified=false e executed=false. Identidade
física/equivalência, estoque Full, promoção, subsídio, competitividade, pisos e
fontes comerciais atuais ainda precisam compor a proposta final. A regra central
de frete por endpoint candidato permanece requisito para aprovação real, não
é considerada satisfeita por esta simulação. A skill financeira carregou os
cinco registries pelo conector atual; nenhum valor histórico foi aplicado.

REGRESSION-001 local/central e o CI existente recebem os quatro testes, sem ID
ou pipeline novo. Catálogo central:2 testes OK/0,062s. Compilação/diff-check OK.
Suíte completa final:460 testes OK/97,061s. Guard final por app.py, módulo e
testes:exit0; nenhuma proteção relacionada falhou. Existem ResourceWarnings
legados de fixtures/arquivos/sockets na suíte, não uma prova de recursos sem
vazamentos. Revisão do código fef34ca e catálogo690f894:Standards0/Spec0,
contra a42445b no Dash e a86f97f no catálogo. Conferência dos vínculos:
24 testes no comando local,24 no central,24 nos metadados, sem duplicação
ou divergência de comandos. HEAD5be5e8c passou CIs48441839696/48441827755;
catálogo1cabc9f passou CI48441843427. Complementos documentais posteriores
precisam ser conferidos pelo próprio HEAD, sem atribuir a eles esses resultados.

Ensaio controlado entre produtor4afa14b e consumidor5be5e8c:dois envelopes
emitidos pelo HTTP real do produtor, passagem por JSON.parse/stringify e
POST ao HTTP real do Dash, com Node financeiro real e bancos temporários.
As10 consultas externas foram GETs sintéticos interceptados; nenhuma chamada
ML real. O par foi avaliado, frete adulterado e conta estrangeira recusados;
nenhum preço liberado/executado. O primeiro ensaio completou as assertivas,
mas falhou na limpeza do harness ao chamar tearDownModule inexistente;
corrigido para unittest.doModuleCleanups, a repetição completa terminou exit0.
Este ensaio não comprova o percurso MCP/Hermes ou contexto Full completo.
Nenhuma chamada ML, mensagem Telegram, deploy ou escrita de preço nesta fatia.

## Estado atual — complemento de regimes detalhados

O complemento atual aceita Simples, Real e Presumido somente com entradas
explicitas do SKU. As notas historicas abaixo sobre "somente Simples"
descrevem a primeira fatia. MEI continua nao suportado por esse modelo;
nao e convertido em Simples nem em imposto zero.

Real/Presumido exigem base de custo gross/net, seis aliquotas informadas
(inclusive zero explicito), UFs validas, tipo B2B/B2C, decisao DIFAL coerente
e decisao de credito de frete. Presumido exige sua propria aliquota efetiva;
credito de frete nao e reaproveitado nesse regime. DIFAL habilitado exige
aliquota de destino abaixo de100 para nao dividir porzero. Creditos de
entrada/frete exigem evidenceStatus=document_confirmed no perfil existente.
Esse marcador e a origem DECLARADA pelo usuario, nao prova independente de
que um documento foi auditado ou de que o credito e legalmente aplicavel.
Nenhum dado global/legado ou aliquota historica preenche um campo ausente.
A VM recebe apenas esses campos validados e continua executando a formula
existente do painel, identificada pelo mesmo SHA256; sem formula fiscal Python.

Quatro testes HTTP novos salvam perfis em bancos temporarios e verificam:
Real com custo liquido sem duplicar credito do produto; Presumido sem usar
DAS do Simples;51 variantes negativas de entradas/decisoes; credito de frete
e cenarios DIFAL simples/dupla base. Os percentuais sao fixtures sinteticas,
nao orientacao tributaria ou tabela fiscal nova. Proposta permanece vazia,
financial_quotes_verified=false e executed=false em todos os casos.

RED->GREEN: Real e Presumido nao eram avaliados; ambos passaram nos limites
de margem calculados independentemente. Valores estruturados de base de
custo/UF davam causa generica; agora produzem lacuna especifica, sem executar
o modelo. Mutacoes apenas em memoria removendo DIFAL, forcando custo liquido
como bruto e omitindo imposto Presumido foram detectadas:2/1/1 falhas,
zero erros. Cada mutacao rodou em subprocesso separado; processo normal
posterior passou4 testes em12,237s. A primeira tentativa de restauracao no
mesmo processo terminou com HTTP400 e nao foi contada como prova de GREEN.
Nenhum arquivo fonte foi alterado pelas mutacoes. A investigacao posterior
abaixo corrige a afirmacao inicial de isolamento: a descoberta completa
reutilizava um banco local do checkout, embora nao acessasse producao.

REGRESSION-001 e CI existente receberam os4 testes (18 alvos HTTP).
Guard por catalog_full_finance.py passou com exit0, grupos59 e18; compilacao
e diffcheck passaram. Suite completa/revisao/CI finais desta versao devem
ser conferidos antes de publicar; provas anteriores nao os substituem.
Sem nova regra fiscal, novo ID, interface de margem minima ou classeE.
Ainda faltam cotacao das duas ofertas, prova comercial/estoque/promocao,
competitividade, integracao Hermes e validacao real; nao ativar o fluxo
automaticamente.

## Recibo vencido durante o calculo — complemento posterior

O teste HTTP com relogio controlado reproduziu2falhas antes da correcao:
um recibo valido na entrada ainda resultava evaluated=true quando o modelo
terminava exatamente no expires_at ou1segundo depois. O caso imediatamente
anterior ao vencimento (expires_at-0,001s) permaneceu valido.

O servidor reaplica a verificacao do recibo original depois do modelo e da
releitura do perfil, antes de devolver o veredicto. Nao reassina o recibo,
nao recalcula sua validade a partir da conclusao e nao consulta a API.
Assinatura, identidade, valores e prazo continuam usando o mesmo contrato.
No vencimento exato ou posterior, evaluated=false e a lacuna
official_receipt_expired_or_invalid substituem qualquer margem antiga.

GREEN inicial:3testesHTTP em2,600s, incluindo esse limite, rejeicoes antigas
e edicao concorrente do perfil. Apenas tempo/processo externo sao controlados;
HTTP e SQLite temporario sao reais. REGRESSION-001/CI/manifestos recebem o
novo alvo (20alvos financeiros), sem novoID. A #217 ainda nao produz duas
ofertas numericas nem libera preco; revalidacao de proposta futura, estoque,
promocao e Hermes continuam pendentes. Nao confundir prazo valido no instante
da resposta com autorizacao duradoura para executar uma oferta.

Suite completa posterior no codigo f4be0c6:456testes em114,944s, OK.
Guard por catalog_full_finance.py/test_integrations.py terminou exit0,
incluindo20alvos financeiros. Compilacao e diffcheck passaram. Catalogo
central:2testes em0,077s,20alvos unicos e comandos iguais ao manifesto.
Revisao e CI do HEAD final permanecem etapas independentes desta prova local.

## Revalidacao do perfil durante a avaliacao — complemento posterior

Um teste HTTP concorrente reproduziu RED: custo40 foi alterado para41 pelo
endpoint de cadastro enquanto o processo externo do modelo estava pausado,
mas a resposta ainda devolvia evaluated=true/margin_eligible=true da entrada
antiga. O processo externo foi substituido apenas na fronteira subprocess.run;
rotas, autenticacao e SQLite temporario continuaram reais. Nao houve chamadaML.

O servidor agora identifica por SHA256 o custo e o perfil fiscal do SKU
selecionado e faz nova leitura canonica apos o calculo, sem carregar saleCosts.
Se as entradas mudaram, devolve evaluated=false e a lacuna
financial_inputs_changed_during_evaluation, sem margin_eligible antigo.
Em sucesso, financial_input_revision identifica os valores lidos, nao conta,
identidade, certificacao fiscal independente ou autorizacao para publicar.
Nao usa updatedAt com resolucao de segundos para deduzir igualdade.

GREEN: testeHTTP passou em2,182s com tres intercalacoes controladas: mudar
custo bloqueia; mudar aliquota bloqueia; editar outroSKU da mesma conta nao
invalida a leitura selecionada. O veredicto vale apenas para o snapshot
revalidado naquele instante. Nao garante que o perfil nao mude apos a resposta
nem substitui revalidacao de proposta futura, estoque, promocao ou expiracao.
A #217 permanece parcial, strategy_without_values, sem preco aplicado.

REGRESSION-001, manifesto e CI existentes recebem esse teste (19alvosHTTP),
sem novoID ou mudanca na identidade da regra. Suite completa, guard e revisao
deste complemento devem ter evidencias proprias; resultados anteriores nao
certificam esta alteracao. Nao foi publicado em producao.

Prova local posterior no codigo432ab6f: suite completa455testes em126,325s
OK; guard por app.py/catalog_full_finance.py exit0; pycompile/diffcheckOK.
Mutacao apenas em memoria tornando a revisao do perfil constante provocou
as duas falhas esperadas (custo/imposto), zero erros; outroSKU permaneceu
aceito. Processo normal novo passou o teste com3subcasos em2,682s.
Catalogo central passou2testes em0,100s;19alvos unicos e comandos iguais
ao manifesto local. CI e revisao final devem ser conferidos pelo HEAD.

## Isolamento da suite — causa do HTTP 400 e prova posterior

A descoberta completa importava db antes de configurar DATA_DIR neste
modulo. A leitura confirmou db.DB_PATH=data/app.db enquanto TEST_DIR e a
variavel DATA_DIR apontavam para outra pasta temporaria. Perfis sinteticos
de execucoes anteriores permaneciam no banco local do checkout. O HTTP400
era a recusa correta de concorrencia otimista, com a mensagem "Cadastro
alterado em outra aba"; nao foi comprovada mistura de contas em producao.
O banco local preexistente nao foi apagado, restaurado ou usado como fixture
na validacao corrigida. Nenhum banco de producao foi alterado nestes testes.

setUpModule agora vincula explicitamente db.DB_PATH a um banco temporario
novo e restaura o caminho anterior pelo cleanup de unittest. A protecao
de concorrencia da aplicacao continua intacta. Retirando esse isolamento
somente em memoria, num banco temporario, a primeira execucao HTTP passou
e a segunda reproduziu exatamente um erro400 (RED). Com o isolamento ativo,
quatro cenarios HTTP passaram duas vezes no mesmo processo (5,149s/5,191s),
com restauracao do caminho do banco depois de cada execucao. A suite completa
posterior passou454 testes em110,864s; o guard por test_integrations.py e
catalog_full_finance.py terminou com exit0. Revisao e CI deste complemento
continuam separados dessa prova local; publicacao ainda nao ocorreu.

O conector requerido pela skill foi agora localizado em Documentos/Skills
e carregou os5 registries pelo MarketplaceGovernanceConnector, com trace
local privado fora doGit. Foram consultadas as regras de identidade do
produto-base e frete oficial antes da margem. A leitura anterior pelo
loader canonico de8arquivos permanece registrada como fato historico.

## Modelo reaproveitado

`catalog_full_finance.py` executa as funções financeiras existentes de `gerar_dashboard_ads_ml.py`, sem reproduzir as fórmulas em Python nem copiar tabelas de tarifa ou imposto. Os trechos confiáveis são selecionados por âncoras únicas, convertendo somente o escape de chaves do template, e identificados por SHA256. Alteração incompatível da interface, ausência do Node ou erro de execução mantém a saída bloqueada.

O processo Node usa VM sem geração dinâmica de código por strings/Wasm, limite de heap de 32 MiB, prazo da VM de 300 ms e prazo externo de 3 segundos. Dados entram como JSON, não como código. A mesma vaga de renderização online é mantida até a conclusão; não foi criado worker, serviço ou nova fonte de autenticação. O perfil enviado à VM contém somente o SKU correspondente, não os custos de outras vendas. O leitor canônico recebeu opção explícita para não carregar o histórico de custos quando só o perfil é necessário.

## Prova de entrada e limites

O envelope interno `catalog-full-receipt/v1` vincula conta, seller, moeda, MLB, SKU, valores do recibo, origem e validade de até 10 minutos, com tolerância de relógio de 120 segundos. Assinatura usa domínio separado e o segredo interno existente. Ela protege o vínculo e a integridade do transporte; **não é, isoladamente, prova de que houve uma consulta real ao Mercado Livre**. O emissor real e a comprovação dos recibos na origem ainda precisam ser integrados. Os testes assinam somente dados sintéticos.

Recibo vencido, alterado, de outra conta, com moeda ou versão incompatível e componentes incoerentes não é avaliado. Nenhum valor ausente é preenchido como zero. Nesta fatia o regime aceito é Simples, com custo, alíquota específica do SKU, origem do dado, decisão sobre tributos de compra e margem mínima explicitamente cadastrados. Outros regimes ficam com lacuna explícita, não usam um cálculo alternativo. A margem mínima não é aceita de um campo solto enviado pelo chamador. A interface de cadastro dessa política ainda não foi implementada nesta fatia.

Mesmo quando o modelo calcula a margem, a resposta continua `strategy_without_values`, `price_quotes=[]`, `financial_quotes_verified=false` e `executed=false`. Retorna apenas o veredito de margem e a revisão do modelo, sem preços, custos, impostos ou lucro. `user_informed` continua cenário informado, não auditoria fiscal. Faltam as provas comerciais, promoção/subsídio, estoque, competitividade, pisos, duas ofertas e revalidação completa antes de liberar uma proposta numérica.

## Testes controlados

- RED: a interface HTTP não executava o modelo; os dois limites de margem falharam por falta de avaliação. GREEN: com venda sintética 80, tarifa 8, frete 8, custo 40 e imposto informado de 6%, o lucro esperado é 19,20 e a margem é 24%. O HTTP aceita mínimo de 24% e recusa 24,01%, sem devolver proposta de preço.
- Mutação apenas em memória removeu o custo da fórmula no processo de teste: o mesmo cenário falhou exatamente no limite de 24,01% (uma falha, zero erros, 1,620 s). Nenhum arquivo fonte ou banco real foi alterado pela experiência.
- Falta de margem mínima: RED recebia uma causa numérica genérica; GREEN informa `minimum_margin_missing_or_invalid`, ignorando a margem declarada no corpo do pedido.
- Cobertura adicional: recibos vencido, adulterado e de outra conta são recusados antes do modelo. Dois HTTPs concorrentes compartilham a capacidade: o segundo informa `financial_model_busy`; o primeiro termina com o modelo real após liberar a barreira sintética no limite do subprocesso. A thread termina antes de restaurar os fixtures.
- Dez cenários HTTP vinculados à REGRESSION-001 no manifesto local e na pipeline crítica existente. Não foi criado outro ID ou CI. A regra financeira e os contratos operacionais existentes permanecem inalterados.

Na primeira fatia, a consulta da skill financeira utilizou os oito registros do leitor canônico `core.knowledge_loader.load_knowledge_base`; o conector nomeado não havia sido localizado nos caminhos consultados. Sua localização e carga posteriores estão descritas no estado atual acima. A regra central exige frete oficial do candidato antes de aprovar margem; nenhum parâmetro histórico foi aplicado automaticamente.

Não houve chamada ML, e-mail, Telegram, escrita em banco real ou novo deploy nesta fatia. Histórico Lonas e validação real da cotação continuam pendentes. Sem classe E.

## Revisão final e novas proteções

A revisão de especificação encontrou um inteiro JSON válido, `10**400`, causando `OverflowError` antes da checagem de faixa. O teste HTTP reproduziu RED/500; a validação agora confere o limite antes de converter para ponto flutuante. GREEN cobre tanto custo salvo quanto preço de recibo assinado, mantendo estratégia sem valores e sem traceback.

Um teste de transporte controlado também demonstrou a rejeição da conexão enquanto o cliente ainda enviava um corpo pequeno: RED nos casos 401 e 400. A recusa agora consome no máximo 128.001 bytes, em blocos de 16.384, com prazo total de dois segundos por relógio monotônico. Restaura o timeout e fecha a conexão; comprimentos malformados ou maiores não provocam leitura ilimitada. GREEN nos casos de transporte, autorização e corpo acima do limite. Isso demonstra a correção desse comportamento controlado, não uma causa universal para todo reset intermitente no Windows. Outras rotas não foram alteradas.

Revisões finais no delta `cf90745`/`ca3be66`: Standards sem violação documentada, com uma observação não bloqueante sobre autenticação repetida; Spec sem achados bloqueantes restantes. A revisão independente executou os dez testes HTTP no Python 3.14: OK em 3,662 s.

Suíte completa final no Python 3.12 isolado: **446 testes em 80,631 s, OK com 10 skips** de navegador por Playwright ausente. Guard amplo por `app.py`, `db.py` e `catalog_full_finance.py`: exit0. Compilação Python e verificação de diff passaram. Estes resultados não substituem o emissor real, o protocolo das duas ofertas, o teste completo MCP/Hermes ou uma prova de produção.

O agente principal não deve consumir essa entrada ainda não publicada como cotação disponível. A futura integração continua subordinada à fonte central OAuth, ao orçamento de chamadas e à comprovação dos fatos na origem; a assinatura de transporte não cria outra fonte de verdade.

## Interoperabilidade com o emissor do agente

Nova fatia do agente `codex/catalog-receipt-217` emite, somente por opt-in da prévia existente, estimativa de tarifa/frete vinculada sem chamada adicional. Não é a estratégia de duas ofertas e não certifica estoque. O teste controlado entre os dois processos HTTP revelou RED: serialização JavaScript normalizava `80.0` em `80`, invalidando o HMAC do JSON reserializado, apesar de preservar o valor.

O envelope v1 agora transporta também `receipt_payload`, o texto exato assinado. O consumidor valida seu tamanho e assinatura, exige que o objeto recebido corresponda ao objeto autenticado e usa a representação autenticada no modelo. Conteúdo divergente não é ignorado nem substituído silenciosamente; retorna `official_receipt_payload_mismatch`. Envelope legado sem texto continua com sua verificação anterior, sem fallback quando um texto inválido é fornecido.

GREEN do percurso produtor HTTP sintético → normalização JSON/JavaScript → consumidor HTTP local: modelo avaliou a margem conhecida de 24%, manteve `price_quotes=[]`, `financial_quotes_verified=false` e `executed=false`; a adulteração do frete foi recusada. Dois testes HTTP novos protegem normalização e divergência, vinculados à REGRESSION-001 e ao CI existente. Este teste não passou por MCP/Hermes/Telegram e não demonstra origem ML em produção. Não houve e-mail, preço alterado ou chamada externa real. A primeira tentativa do teste negativo parou corretamente em `financial_profile_missing`; o fixture foi completado com perfil sintético para alcançar a validação do conteúdo assinado.

Fechamento local do complemento6c6172d:448 testes OK(10skips Playwright),103,839s; guard001 com grupos59 e12 OK,exit0. Compilação e diff-check passaram; revisão complementar Standards0/Spec0, mantendo todas as lacunas funcionais acima. Prova de produção e CI dos heads documentais posteriores ainda precisam de conferência; não tratar o recibo do emissor como cotação completa ou ativar chamadas automáticas.

## Decisão fiscal canônica e salvamento HTTP

O código do painel já usa `fiscalBySku[sku].icmsStDecision` para a decisão do operador sobre ICMS-ST/antecipação. O rascunho do verificador exigia um campo paralelo `purchaseTaxTreatment`, que não era preenchido pelo fluxo existente. RED HTTP: salvar custo/perfil com `icmsStDecision=included_in_cost` retornava sucesso, mas a avaliação recusava a decisão como ausente. GREEN: o consumidor lê somente `icmsStDecision`. Um PATCH HTTP posterior para `unknown` bloqueia novamente, mesmo se o alias do rascunho estiver presente. Não foi criada migração, inferência tributária, alteração de dados reais ou novo cadastro de decisão. O perfil sintético de margem24% continua retornando estratégia sem valores/execução.

Ainda falta a interface de margem mínima persistente e a visibilidade adequada da decisão no regime Simples; os campos de simulação de margem da promoção não são política autorizada. O teste desta fatia usa os HTTPs já acordados de salvamento e avaliação, não simula navegador nem substitui a confirmação de interface pendente.

O mesmo percurso revelou erro500 com custo/expectedCost `10**400`: `math.isfinite` tentava converter o inteiro antes de verificar o limite. Dois subcasos RED500 foram reproduzidos. A validação agora rejeita primeiro o número fora da faixa existente, devolvendo400; um GET posterior comprova ausência do SKU no cadastro. Não amplia a faixa nem trunca valores. GREEN dos dois testes HTTP novos:2 OK,2,163s. Compilação/diff-check passaram. Guard amplo, suíte final, revisão e CI desta continuação devem ser conferidos antes de publicar. As provas anteriores não são reclassificadas como provas deste código.

Fechamento local de `b4840ea`: suíte completa com 450 testes em 79,006 s, OK com dez skips de navegador por Playwright ausente; guard amplo por `app.py`/`catalog_full_finance.py` terminou com exit0, inclusive comparação, devoluções independentes, identidade, autenticação e acesso offline. Standards0/Spec0 na revisão contra a base aprovada, com foco na continuação. Mutação só em memória recolocou o campo paralelo no verificador: o teste HTTP detectou exatamente uma falha, sem erros. Novo processo normal passou os dois testes em 2,614 s. Não foram alterados arquivos de produção pela mutação.

A REGRESSION-001 central recebeu as duas causas e uma proteção com os 14 testes HTTP de cotação/perfil já vinculados localmente; identidade e invariante permanecem inalteradas. Esta fatia pertence ao consumidor: o produtor não deve escolher ou duplicar decisões fiscais, mas continuar emitindo apenas o recibo oficial limitado ao seu escopo. A documentação é sincronizada ao catálogo central; não exige criar outra autoridade de perfil no agente. CI do HEAD final e validação real ainda precisam de conferência, sem classe E, migração de perfil ou liberação de proposta numérica.
