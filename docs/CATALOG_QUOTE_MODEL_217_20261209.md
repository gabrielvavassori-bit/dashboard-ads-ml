# #217 — checagem de margem no servidor, ainda sem proposta de preço

Implementação parcial na branch isolada `codex/catalog-full-quote-217`. Não integra os deploys agente `39c5fa3` e Dash `9ac80e3`, não conclui a #217 e não altera preços.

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
- Oito cenários HTTP vinculados à REGRESSION-001 no manifesto local e na pipeline crítica existente. Não foi criado outro ID ou CI. A regra financeira e os contratos operacionais existentes permanecem inalterados.

Consulta da skill financeira utilizou os oito registros do leitor canônico `core.knowledge_loader.load_knowledge_base`; o conector nomeado na skill continua indisponível, como já registrado. A regra central exige frete oficial do candidato antes de aprovar margem; nenhum parâmetro histórico foi aplicado automaticamente.

Não houve chamada ML, e-mail, Telegram, escrita em banco real ou novo deploy nesta fatia. Histórico Lonas e validação real da cotação continuam pendentes. Sem classe E.
