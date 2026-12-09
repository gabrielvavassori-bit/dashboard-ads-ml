# #217 — entrada HTTP protegida, implementação parcial

Esta fatia não conclui a #217, não produz cotação financeira e não está incluída na publicação de continuidade PR125. Branch isolada: codex/catalog-full-quote-217, criada de8903d76. Histórico Lonas21/11–04/12 continua pendente; nenhum dado sintético comprova esse histórico.

## Comportamento implementado

POST /internal/catalog-full/quote exige o segredo interno já existente e confere client_id/seller_id nos vínculos canônicos. A comparação do segredo usa bytesUTF8, inclusive para entradas nãoASCII. Requisições inválidas, maiores que128000bytes, sem autorização ou com identidade divergente falham explicitamente e sem cache. Não há nova fonte de credenciais, worker ou tabela.

Sem perfil cadastrado, retorna strategy_without_values com financial_profile_missing. Com perfil cadastrado, continua strategy_without_values com financial_quote_producer_pending. Flags financeiras e recibos enviados pelo chamador não certificam cotação. price_quotes permanece vazio, financial_quotes_verified=false e executed=false. Nenhum perfil financeiro é devolvido.

## Evidência e limites

Os dois testes iniciais HTTP tiveram RED404 e GREEN após a rota; entrada de segredo nãoASCII revelou erro500 e passou a401 com compare_digest em bytes. Dois testes adicionais de cobertura passaram: perfil sintético salvo mais recibo declarado não habilitam números; JSON inválido e corpo acima do limite retornam400. Não há RED novo atribuído a esses dois testes de cobertura.

Todos usam o servidor HTTP real local e SQLite temporário da suíte, seller42 e identidades example.com, sem conta real, chamadaML, preço aplicado ou e-mail. O upstream do fixture é outro servidor local503. Testes de concorrência do coletor estão na branch do agente e não nesta fatia.

Ainda faltam o produtor server-side que reutiliza o modelo financeiro existente, prova dos recibos comerciais e fiscais, pisos/margens informados, competitividade, expiração e revalidação por estoque/promoção/perfil. Proposta válida condicionada e teste HTTP→MCP/Hermes completos NÃO foram comprovados por estes quatro casos. Não publicar esta entrada como cotação funcional nem promover classeE. Nenhuma fórmula alternativa foi criada.

O conector marketplace_governance_connector.py citado pela skill financeira não foi localizado. A leitura das regras utilizou o leitor canônico core.knowledge_loader.load_knowledge_base do Governance, sem criar outra fonte de regras. Frete real por candidato prevalece sobre estimativas; parâmetros fiscais ausentes não viram zero.

## Revisão e reforço da entrada

A revisão de especificação reproduziu erro500 com JSON excessivamente aninhado, embora abaixo do limite de bytes. Novo caso HTTP de80012bytes falhou RED(500em vez de400); o handler passou a tratar RecursionError como requisição inválida, sem devolver traceback. GREEN: quatro testes passaram em1,575s noPython3.12 isolado. Não houve alteração no parser global ou nas demais rotas.

O guard financeiro selecionou REGRESSION104/096/001/005/006/007/028/089 e terminou exit0 antes desse reforço. A primeira suíte completa desta branch executou440testes/64,792s e NÃO passou: um erroWinError10053 na rota legada de autenticação promocional, com10skips por Playwright ausente. O caso legado isolado passou em1,215s. A revisão de padrões também observou reset intermitente em um teste de autorização novo noPython3.14; repetição isolada passou. Não se atribuiu causa raiz nem se alterou produção com base nessas hipóteses. Uma repetição completa será registrada separadamente, preservando esta falha como evidência.

Repetição completa no374d727:440testes em63,405s, OK(skipped=10), exit0. Os10testes de browser não executados continuam pendentes neste ambiente; não foram contados como aprovação visual. Revisões finais: Standards0violações confirmadas,2observações de manutenção (leitura ampla e repetição da autenticação); Spec0achados restantes no escopo parcial, após correção doJSONaninhado. Ambas repetiram os4testes e passaram. Isso não demonstra que o reset intermitente foi resolvido, nem substitui as lacunas da cotação completa ou validação em produção.
