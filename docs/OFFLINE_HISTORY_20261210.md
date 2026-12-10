# Historico offline observado — 10/12/2026

## Causa comprovada e decisao

O leitor Vendas BR consolidava o periodo por MLB e descartava a granularidade
diaria. O renderer recebia performance7d e dailySeries somente do contrato online.
Por isso Vendas 7d permanecia N/D mesmo havendo datas e numeros de venda no XLSX.

O leitor agora preserva observacoes por data/MLB e conta identificadores distintos
de venda por anuncio em cada semana. Os identificadores sao usados somente em
memoria durante o parse; nao entram no HTML, nos logs nem no banco.
Pedidos de anuncios diferentes podem pertencer ao mesmo pedido da conta: nao
apresentar a soma como pedidos unicos da conta. Unidades nao sao pedidos.

## Invariante REGRESSION-089

- Corte fixo no fim da janela Ads aplicada ao upload, nunca no dia de reabertura
  do HTML. Atual = corte-6 ate corte; anterior = corte-13 ate corte-7.
- Menos de 14 dias ou IDs de venda ausentes: comparacao de pedidos N/D.
- Dias sem linhas sao zero **observado no arquivo**, nao ausencia comprovada na
  API. Os estados das linhas sao os exportados, nao status consultados ao vivo.
- Receita ausente fica desconhecida por metrica e dia, inclusive nos grupos.
- Receita de pacote sem MLB nao se distribui aos filhos nem ao grafico dos MLBs.
- Ads agregado nao se distribui pelos dias. Visitas, conversao e Ads diarios
  sem fonte permanecem N/D; controles sem fonte diaria ficam indisponiveis.
- Planilha tratada sem datas conserva a leitura anterior, sem historia inventada.
- Nenhuma chamada ML, coleta, persistencia de upload ou mudanca no gate online.

## Evidencia

Tres testes novos falharam antes da implementacao por ausencia dos contratos.
Testes apos implementacao cobrem limites, IDs repetidos, receita ausente,
janela curta, agregacao e JavaScript real do agrupamento/modal.
Suite completa: 470 testes em 143.146s OK; regression_guard com arquivos do
renderer/historico e componente offline_import --run: exit0. Browser local
usou os dois XLSX originais: grafico da conta e modal do produto renderizados,
comparacao 7d preenchida, visitas/conversao N/D, Ads diario indisponivel.
CI e validacao de publicacao devem ser registrados separadamente.
Nao promove classe E nem afirma validacao em producao por teste local.

## Publicacao independente

Em 10/12 o usuario revogou explicitamente a espera pela otimizacao SERP para
correcoes do Dash. Deploy deste repositorio nao reinicia o agente nem altera seu
gate, fila ou tentativa diaria. Otimizacao SERP nao bloqueia esta entrega.
