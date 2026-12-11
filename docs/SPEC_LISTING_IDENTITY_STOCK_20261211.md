# Identificação comercial e estoque por origem — 11/12/2026

## Pedido e escopo

Implementar para todas as contas existentes e futuras a recuperação da identificação comercial conhecida e a visão de estoque Full/próprio, no tradicional, beta e consolidado. Não modificar preços, estoque ou anúncios no Mercado Livre. Não reinterpretar falta de dado como zero. Bases de revisão confirmadas: agente f4dd95e, tradicional d1c2f0dc e beta 9dd76e8.

## Contratos

- Envelope descritivo separado dos snapshots financeiros selados, por conta e MLB exatos. Reutilizar título e SKU de referência do cache de auditoria com origem/data e rótulo última identificação conhecida. Nunca copiar família/MLBU antigos como vínculo atual, nem substituir identificação já preenchida por fallback antigo.
- Leitura GET não coleta, não grava, não repara e não altera recibos, valores ou datas. Erro do enriquecimento descritivo não invalida uma prova financeira independente.
- Consulta de estoque explícita por anúncio: token central, item pertencente ao vendedor, no máximo três GETs ML por tentativa, tempo limitado, cache de observações. Uma tentativa/item/5min e espaçamento entre consultas da conta. 403 interrompe e pausa; 429 interrompe na primeira ocorrência, respeita Retry-After e pausa persistente de no mínimo6h; não há retry automático.
- Autenticação online, contas vinculadas ao usuário, CSRF no POST e resposta vinculada à mesma conta/anúncio. Não aceitar client_id/seller_id do navegador. Demo e offline não ganham caminho de escrita nem expõem observações comerciais.
- Estoque Full vendável por recibo oficial de inventário quando suportado; quantidade por localização de UP rotulada como localização. Próprio por seller_warehouse/selling_address. Quantidade ofertada do item não é inferida como saldo físico próprio. Não somar MLBs/contas ou pools compartilhados. Origem ausente, inválida, antiga ou negada: N/D, não zero. Quantidade zero explícita permanece zero.
- Disponibilidade da condição e saldo por origem são independentes. Full0 e próprio12 não significam que a oferta Full está ativa. Dados expiram após15min; último título/SKU observado pode continuar rotulado, mas vínculos e estoque expirados não são atuais.
- O novo endpoint é uma funcionalidade online autorizada nesta solicitação, não ativação nem flexibilização do piloto catalog-full (REGRESSION-094). Piloto, allowlist, segredos e orçamento próprios permanecem intactos. Não criar novo worker/cron/fila/serviço, nem varredura de contas.
- Fontes oficiais: https://developers.mercadolivre.com.br/pt_br/estoque-distribuido e https://developers.mercadolivre.com.br/pt_br/estoque-multi-origem e https://developers.mercadolivre.com.br/pt_br/envios-fulfillment.

## Interfaces de teste confirmadas

1. Envelope de identificação enviado pelo agente, com fatos financeiros preservados e leitura sem mutação.
2. Consulta HTTP autenticada por anúncio, bancos temporários, API externa simulada; isolamento, CSRF, vendedor/MLBU/inventário diferentes, 403/429, orçamento persistente e expiração.
3. Tela e JavaScript reais: Full/próprio/N/D no detalhe, linha e consolidado, sem soma indevida, com data e separação de disponibilidade. Privacidade demo/offline preservada.

## Publicação e prova

### Ajuste aprovado pelo usuário em 11/12

- A publicação desta correção tem prioridade sobre o SERP; o usuário autorizou interromper a execução atual no deploy, preservando dados e sem marcar trabalhos interrompidos como concluídos.
- Remover o expansor de datas/condições/fonte da linha de métricas. Manter datas resumidas e evidência acessível por foco/clique sem alterar a altura da linha.
- Exibir preço e estoque abaixo da identificação do anúncio, inclusive no consolidado. Não somar estoques de condições distintas.
- Pausa registrada especificamente por chamada de devolução não é prova de negativa do endpoint de estoque. Manter a pausa de devoluções intacta e o orçamento independente de estoque; pausa compartilhada sem escopo conhecido continua bloqueando. A primeira negativa real do estoque para imediatamente e persiste sua pausa.

Executar antirregressão, suite completa e CI; revisão Standards/Spec e correções antes de merge. Confirmar janela sem execução do SERP/coleta antes de publicar o agente. Validar SHA ativo, fonte autenticada e apresentação publicada; ausência de sessão de navegador continua pendência visual separada. Não declarar classeE/governança runtime sem evidência adequada.
