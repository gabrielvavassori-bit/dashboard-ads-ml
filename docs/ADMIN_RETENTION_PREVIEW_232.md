# #232 — consulta da prévia pelo Admin

O vínculo ML listado no Admin oferece “Prévia de armazenamento (somente leitura)”. GET `/admin/retention-preview?account_id=...` exige a sessão administrativa já existente; não aceita client_id/caminho livre, resolve o vínculo ativo no banco e consulta o endpoint interno do guardião com a autenticação central. Cliente comum é redirecionado ao login administrativo antes de qualquer consulta upstream.

A tela projeta somente metadados permitidos: caminho relativo, tamanho, motivo de proteção/candidatura, fonte preservada, SHA e identificador da proposta. Valida conta, política conhecida, flags somente leitura/sem exclusão, limites, classes, caminhos e conciliação dos totais com os itens selecionados. Conta divergente, permissão de mutação, fonte ausente, caminho fora do escopo ou soma incoerente produz503 sem tabela. Campos extras do upstream não entram no HTML. Não há botão ou rota de aplicação, coleta ou alteração de arquivos.

Inventário truncado ou com verificações pendentes aparece como parcial. Subárvores protegidas não são expandidas; tamanhos não medidos permanecem N/D. Bytes são lógicos e não prometem espaço físico recuperado. Toda remoção futura exige nova verificação e aprovação específica da política e dos alvos. A prévia não reclassifica dados financeiros, não certifica devoluções e não substitui a governança.

TDD HTTP: rota inexistente404→admin200 e cliente302 sem upstream. Proposta sintética10bytes/SQL protegido, sem campo sensível extra no HTML. Teste adicional recusou conta errada, mutação declarada, caminho inválido e totais incoerentes; candidato sem fonte preservada inicialmente passava, teste vermelho comprovou a lacuna e passou após exigir fonte. Dois testes OK,2.627s; compilação/suíte/guard/revisão ainda pendentes. Produtor mínimo00a037f com política `dash-ads-preserve-evidence-preview-v1`.

Esta é interface administrativa de prévia, não limpeza automática. Nenhum deploy, inventário real, exclusão de histórico ou ampliação de disco nesta fatia. #232 e validação real#233 permanecem abertas; sem classeE. Rollback do consumidor: a1a08bf, sem migração ou alteração de dados.
