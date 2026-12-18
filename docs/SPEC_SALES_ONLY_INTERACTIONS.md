# Interacao do painel somente vendas — #141

Base publicada: `98ff8b86f75c7c6184849be4798d8b8ac77fd4fc`.

## Requisitos

- Setas e ordenacao ascendente/descendente em todas as colunas de produtos, ABC e
  pedidos. Numeros usam ordenacao numerica; texto/IDs nao perdem precisao. Ausencias
  ficam no fim nos dois sentidos, sem virar zero.
- Busca e filtro ABC compartilhados por produtos, ABC, linhas dos pedidos e grafico.
  Classificacao, participacao e acumulado ABC continuam relativos ao arquivo completo,
  nao recalculados para fazer parecer que classe C virou A depois de filtrar.
- Paginacao com 25/50/100/todos; padrao 50, intervalo visivel e total. Navegacao
  aparece somente se houver mais de uma pagina; filtros reiniciam a pagina.
- Preco medio por unidade = receita/unidades. Ticket medio = receita/pedidos unicos
  identificados. Por anuncio e pedido daquele anuncio; na conta e ID unico na conta.
  Receita incompleta ou denominador ausente preserva N/D, nao preco estimado.
- Grafico com receita, unidades, pedidos unicos, preco medio e ticket; detalhes por
  mouse/foco/teclado; eixos, legenda, media do periodo e media movel de sete dias.
- Media do periodo usa somente dias informados, explicitando quantos. Preco/ticket
  sao ponderados pelos denominadores. Media movel exige sete dias consecutivos
  informados da metrica; nao conecta atraves de lacuna nem transforma ausencia em zero.
- Datas do grafico limitadas ao intervalo observado. Alteram so o grafico; tabelas
  e totais do arquivo mantem periodo completo com aviso explicito.
- Filtros nao alteram fatos importados. Preservar conciliacao de pacotes, receita
  ausente, Ads N/D e fluxo de dois arquivos. Nada de API, estoque ou visitas inventados.
- Exportacao HTML continua autonoma, com controles funcionais apos reabrir.

## Interfaces de teste

Mantem as interfaces ja aprovadas: XLSX -> painel real no navegador; upload HTTP;
compatibilidade do fluxo de dois arquivos. `test_sales_only_controls.py` verifica
ordenacao, ABC, paginacao com 96 itens, tooltip, media 7d com lacuna, ticket versus
preco unitario e reabertura da exportacao. O arquivo real do usuario nao entra no Git.

## Release

Sem migracao, coleta, alteracao do agente ou dependencia de SERP. Assets JS/CSS sao
embutidos no HTML para funcionar sem requisicoes de rede adicionais. Publicacao no
painel tradicional apos guard, suite, revisao e CI; registrar revisao ativa e prova
funcional separadamente de healthcheck.
