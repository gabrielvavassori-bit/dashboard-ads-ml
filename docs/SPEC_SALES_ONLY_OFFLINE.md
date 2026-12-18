# Offline somente vendas — Issue #139

## Escopo aprovado

Publicidade opcional em `/gerar`, preservando autenticacao, controle de acesso,
limite de arquivo, diretorio temporario, serializacao de memoria e contagem de uso.
Sem Ads, nao consultar agente ou Mercado Livre, mesmo para usuario pago vinculado.
Nenhum arquivo de cliente e versionado ou mantido apos a requisicao.

## Contrato

- Um XLSX bruto `Vendas BR`: produtos por MLB, unidades, pedidos unicos identificados,
  receita bruta conhecida, media ponderada, Curva ABC e linhas de pedidos.
- Datas sao o intervalo observado no arquivo, nao a data atual do servidor.
  Sem Ads nao aplicar corte de periodo publicitario. Dias sem linhas nao certificam zero.
- Reusar validacao de cabecalho e conciliacao de pacotes do importador existente;
  receita ausente continua lacuna e receita sem MLB nao e distribuida arbitrariamente.
  ABC de produto com receita incompleta fica N/D; classificacoes conhecidas sao
  provisorias enquanto houver lacunas. Pedidos diarios sao unicos na conta/data,
  nao a soma das contagens por produto.
- Ads ausentes: valores `null` no contrato e `Nao informado` na interface.
  Nao inferir gasto zero, receita organica, campanha inativa ou recomendacao publicitaria.
- Dois arquivos: manter o caminho existente e corte exato do periodo Ads.
  Publicidade enviada invalida deve falhar, nunca cair silenciosamente em somente vendas.
- Leitura somente indicativa, bruta, sem certificacao de cobertura diaria, deducao de
  cancelamentos, tarifas ou reembolsos. Ultimo dia observado pode ser parcial.
- O novo painel tem Operacional, Curva ABC e Pedidos; nao replica controles online
  que dependem de API, estoque, fotos ou relatorio publicitario.

## Verificacao

Base do painel tradicional: `3e5d8d63f7c6b5f3d774ec1bed2da082fcd9e8fe`.
Interfaces aprovadas: upload HTTP; painel/ABC com XLSX real; fluxo com dois arquivos.
Testes deterministas em `test_sales_only.py` e teste HTTP em `test_integrations.py`.
Regra ampliada: REGRESSION-089, CI existente e catalogo central.

Validacao local do arquivo fornecido: upload autenticado HTTP 200, todas as linhas
de pedidos acessiveis por paginacao, ABC no navegador, ausencia de erros JS,
dados de Ads nao informados e SHA-256 da origem inalterado. Comparacao diferencial
com a base: payload de dois arquivos identico usando os XLSX fornecidos.
Esta prova local nao substitui verificacao da revisao publicada no Render.
Suite geral: 495 testes passaram. Protecoes relacionadas: guard exit 0.
Revisao em dois eixos: nenhum desvio normativo confirmado; dois problemas de
especificacao reproduzidos (ABC sem receita e duplicacao diaria de pedido), corrigidos
com testes vermelho/verde. Os 10 testes do novo modo passaram apos essas correcoes.
Mutacao isolada que trocou null por zero foi rejeitada e restauracao passou.

## Publicacao e reversao

Sem migracao de banco, novo worker, cron ou coleta. Publicar somente apos suite,
regression_guard e revisao. Reversao por commit anterior do consumidor; arquivos
e bancos reais nao sao alterados pelo teste. Nenhuma dependencia de conclusao SERP.
