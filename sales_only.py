"""Sales-only XLSX analysis: no advertising inference, API call or persistence."""
ADS_FIELDS = ('investment','adsRevenue','adsDirectRevenue','adsIndirectRevenue',
              'organicRevenue','indirectRevenue','roas','tacos','cpc','ctr','cvr','impressions','clicks','adsSales')


def build_sales_only_data(sales_file):
    import gerar_dashboard_ads_ml as core
    from offline_history import account_series
    rows=core.read_sheet(sales_file,core.find_sheet_name(sales_file,'Vendas BR'))
    header={}
    for number,row in rows:
        if number==6:
            for column,value in row.items():
                header.setdefault(core.text(value),column)
            break
    date_column=header.get('Data de venda') or header.get('Data da venda')
    dates=[]
    orders=[]
    order_ids_by_code={}
    missing_order_codes=set()
    product_dates=set()
    for number,row in rows:
        if number<7:
            continue
        code=core.text(row.get(header.get('# de anúncio')))
        has_product=code.startswith('MLB')
        has_revenue=core.reported_nonnegative(row.get(header.get('Receita por produtos (BRL)')))
        if not has_product and not has_revenue:
            continue
        stamp=core.parse_ml_datetime(core.text(row.get(date_column)))
        if stamp is None:
            raise ValueError(f'Data de venda não reconhecida na linha {number}.')
        dates.append(stamp.date())
        if not has_product:
            continue
        product_dates.add(stamp.date().isoformat())
        order_id=core.text(row.get(header.get('N.º de venda')))
        if order_id:
            order_ids_by_code.setdefault(code,set()).add(order_id)
        else:
            missing_order_codes.add(code)
        orders.append({'row':number,'orderId':order_id,
            'date':stamp.isoformat(),'code':code,'sku':core.text(row.get(header.get('SKU'))),
            'title':core.text(row.get(header.get('Título do anúncio'))),
            'status':core.text(row.get(header.get('Estado'))),
            'units':core.reported_nonnegative(row.get(header.get('Unidades'))),
            'revenue':core.reported_nonnegative(row.get(header.get('Receita por produtos (BRL)'))),
            'adsReported':core.text(row.get(header.get('Venda por publicidade'))).lower()=='sim'})
    if not product_dates:
        raise ValueError('O relatório não contém linhas de venda com anúncio MLB e data válida.')
    start,end=min(dates).isoformat(),max(dates).isoformat()
    del rows
    audit={}
    sales=core.read_raw_sales(sales_file,date_from=start,date_to=end,audit=audit)
    items=sorted(sales.values(),key=lambda item:(-item['productRevenue'],item['code']))
    revenue=round(sum(item['productRevenue'] for item in items),2)
    units=sum(item['units'] for item in items)
    cumulative=0
    for item in items:
        before=cumulative/revenue if revenue else 1
        item['abcCode']='A' if before<.80 else 'B' if before<.95 else 'C'
        cumulative+=item['productRevenue']
        item['revenueShare']=item['productRevenue']/revenue if revenue else 0
        item['cumulativeShare']=cumulative/revenue if revenue else 0
        if not item['salesRevenueComplete']:
            item.update(abcCode=None,revenueShare=None,cumulativeShare=None)
        item['avgSalePrice']=item['productRevenue']/item['units'] if item['units'] and item['salesRevenueComplete'] else None
        item.update({field:None for field in ADS_FIELDS})
        item.update(campaign=None,campaignStatus='Não informado',adsCtrAvailable=False,adsCvrAvailable=False)
        item['orders']=len(order_ids_by_code.get(item['code'],())) if item['code'] not in missing_order_codes else None
        item['avgOrderValue']=item['productRevenue']/item['orders'] if item['orders'] and item['salesRevenueComplete'] else None
    ids={row['orderId'] for row in orders if row['orderId']}
    kpis={'clientName':core.detect_client_name(sales_file),'products':len(items),'revenue':revenue,
          'units':units,'orders':len(ids) if all(row['orderId'] for row in orders) else None,
          'avgSalePrice':revenue/units if units and not audit['salesRowsWithoutRevenue'] else None,
          **{field:None for field in ADS_FIELDS}}
    kpis['avgOrderValue']=revenue/kpis['orders'] if kpis['orders'] and not audit['salesRowsWithoutRevenue'] and not audit['unallocatedRevenueRows'] else None
    daily=[row for row in account_series(items) if row['date'] in product_dates]
    daily_order_ids={}
    days_missing_order_id=set()
    for order in orders:
        day=order['date'][:10]
        if order['orderId']:
            daily_order_ids.setdefault(day,set()).add(order['orderId'])
        else:
            days_missing_order_id.add(day)
    for row in daily:
        row.update({field:None for field in ADS_FIELDS})
        row['orders']=None if row['date'] in days_missing_order_id else len(daily_order_ids.get(row['date'],()))
        row['availableMetrics']['orders']=row['orders'] is not None
    return {'meta':{'salesOnly':True,'adsProvided':False,'period':{'dateFrom':start,'dateTo':end,
                    'source':'observed_sales_rows'},'offlineImport':audit},
            'kpis':kpis,'items':items,'orders':orders,'accountDailySeries':daily}


def render_sales_only_dashboard(data):
    import html
    import json
    from pathlib import Path
    from gerar_dashboard_ads_ml import logo_data_uri
    # Ship only what this view needs; no buyer/contact fields or repeated histories.
    fields=('code','sku','title','units','orders','productRevenue','salesRevenueComplete',
            'avgSalePrice','avgOrderValue','lastPrice','abcCode','revenueShare','cumulativeShare')
    transport={**data,'items':[{key:item.get(key) for key in fields} for item in data['items']]}
    observed_pairs={(row['code'],row['date'][:10]) for row in data['orders']}
    transport['productDaily']=[{'code':item['code'],**{key:day[key] for key in ('date','revenue','units')}}
        for item in data['items'] for day in item.get('dailySeries',[])
        if (item['code'],day['date']) in observed_pairs]
    payload=json.dumps(transport,ensure_ascii=False,allow_nan=False).replace('<','\\u003c')
    name=html.escape(data['kpis'].get('clientName') or '')
    page='''<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Dashboard — Somente vendas</title><style>
*{box-sizing:border-box}body{margin:0;background:#f5f7fb;color:#102033;font:14px/1.5 Arial,sans-serif}header,main{max-width:1450px;margin:auto;padding:20px}header{display:flex;align-items:center;gap:18px;flex-wrap:wrap}header img{width:60px}h1{font-size:24px;margin:0}h2{font-size:19px}a,button{color:#102033}button,.button{padding:10px 16px;border:1px solid #d9e1ec;background:white;border-radius:8px;cursor:pointer;text-decoration:none}button.active{background:#102033;color:white}.notice,.card,section{background:white;border:1px solid #d9e1ec;border-radius:10px;padding:18px;margin-bottom:18px}.notice{background:#fff8e8}.muted{color:#667085}small{display:block}.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px}.kpis b{display:block;font-size:23px}.kpis .card{margin-bottom:12px}.tabs{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:16px}[hidden]{display:none!important}.scroll{overflow:auto;max-height:650px}table{width:100%;border-collapse:collapse;white-space:nowrap}th,td{padding:10px;border-bottom:1px solid #e4e9f0;text-align:left}th{position:sticky;top:0;background:#edf2f8;z-index:1}td.title{white-space:normal;min-width:220px;max-width:400px}.num{text-align:right}input{padding:10px;border:1px solid #cbd5e1;border-radius:8px;width:min(450px,100%);margin-bottom:12px}.badge{padding:4px 10px;border-radius:5px;background:#edf2f8;font-weight:bold}.A{background:#d9fbe6}.B{background:#fff1c4}.C{background:#e8e8ff}.bar{width:120px;height:10px;background:#eee;border-radius:5px;display:inline-block}.bar i{display:block;height:100%;background:#9273e6}.pager{display:flex;gap:12px;align-items:center;margin-top:12px;flex-wrap:wrap}.chart{overflow:auto}.chart svg{min-width:650px;width:100%;height:210px}.chart text{font:11px Arial;fill:#667085}.ads{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px}.ads div{padding:10px;background:#f5f7fb;border-radius:8px}
.toolbar{display:flex;align-items:end;gap:16px;flex-wrap:wrap;margin:16px 0;padding:16px;border:1px solid #d9e1ec;border-radius:10px;background:white}.toolbar label{display:flex;flex-direction:column;gap:6px;font-weight:bold}.toolbar input{margin:0}.toolbar small{width:100%;color:#667085;font-weight:normal}select{padding:10px;border:1px solid #cbd5e1;border-radius:8px;background:white;color:#102033}.sort{padding:3px;border:0;background:transparent;border-radius:2px;font-weight:bold;text-align:left}.sort:focus-visible{outline:2px solid #7856d8}button:disabled{opacity:.4;cursor:not-allowed}
</style></head><body><header><img alt="Un Clic Marketplace" src="__LOGO__"><div><h1>Dashboard — Somente vendas</h1><div>__CLIENT__</div></div><a class="button" href="/">Nova análise</a><button id="download">Baixar HTML com dados</button></header><main>
<div class="notice" role="status"><b>Publicidade não enviada</b> — este painel usa somente o XLSX de vendas. Não é possível concluir que o gasto com anúncios foi zero nem que toda a receita foi orgânica.<small id="period"></small><small>Datas observadas no arquivo; não comprovam cobertura de dias sem registros. O último dia pode estar parcial. Valores brutos por produto, sem deduzir cancelamentos, reembolsos ou tarifas.</small></div>
<div class="kpis" id="kpis"></div><div class="notice" id="gaps" hidden></div>
<div class="toolbar"><label>Buscar produto<input id="productSearch" aria-label="Buscar produto" placeholder="SKU, MLB ou título"></label><label>Classe ABC<select id="abcClass" aria-label="Classe ABC"><option value="">Todas as classes</option><option>A</option><option>B</option><option>C</option><option value="ND">N/D</option></select></label><label>Registros por página<select id="pageSize" aria-label="Registros por página"><option>25</option><option selected>50</option><option>100</option><option value="all">Todos</option></select></label><small>Busca e classe filtram tabelas e gráfico. ABC e totais do arquivo não são recalculados pelo filtro.</small></div>
<nav class="tabs" aria-label="Visões"><button class="active" data-tab="products">Operacional</button><button data-tab="abc">Curva ABC</button><button data-tab="orders">Pedidos</button></nav>
<section id="products"><h2>Vendas por produto / anúncio</h2><div class="scroll"><table><thead><tr><th>SKU</th><th>Anúncio / produto</th><th>ABC</th><th>Pedidos por anúncio</th><th>Unidades</th><th>Receita bruta</th><th>Preço médio por unidade</th></tr></thead><tbody id="productRows"></tbody></table></div><div class="pager" id="productPager"></div><small class="muted">SKU é referência quando há mais de um SKU no mesmo MLB. Pedidos por anúncio não devem ser somados como pedidos únicos da conta.</small><h2>Vendas por dia observado</h2><div class="chart" id="dailyChart"></div></section>
<section id="abc" hidden><h2>Curva ABC por faturamento</h2><p>Itens ordenados por receita bruta conhecida. Faixas de participação acumulada: A até 80%, B até 95%, C restante; o item que cruza o limite fica na faixa iniciada. Quando há receita ausente, a classificação dos valores conhecidos é provisória; produto com receita incompleta fica N/D.</p><div class="scroll"><table><thead><tr><th>Classe</th><th>SKU / MLB</th><th>Produto</th><th>Receita bruta</th><th>Participação</th><th>Acumulado</th></tr></thead><tbody id="abcRows"></tbody></table></div><div class="pager" id="abcPager"></div></section>
<section id="orders" hidden><h2>Linhas dos pedidos</h2><input id="orderSearch" aria-label="Buscar pedido" placeholder="Buscar pedido, SKU, MLB ou título"><p class="muted">Dados por linha do arquivo. Pacotes podem registrar a receita apenas na linha do pacote: valor ausente nesta linha não é zero. A receita por produto usa somente a conciliação comprovada do importador.</p><div class="scroll"><table><thead><tr><th>Pedido</th><th>Data</th><th>SKU / MLB</th><th>Produto</th><th>Estado</th><th>Unidades</th><th>Receita informada na linha</th><th>Marcada como publicidade no XLSX</th></tr></thead><tbody id="orderRows"></tbody></table></div><div class="pager" id="orderPager"></div></section>
<section><h2>Métricas de publicidade</h2><div class="ads" id="ads"></div><p class="muted">Sem recomendações de Ads, campanhas, classificação orgânica ou estimativas de publicidade. Para habilitar essas leituras, faça uma nova análise enviando também o relatório de publicidade.</p></section></main>
<script id="sales-only-data" type="application/json">__PAYLOAD__</script><script>
__SCRIPT__
</script></body></html>'''
    script=Path(__file__).with_name('sales_only_ui.js').read_text(encoding='utf-8')
    styles=Path(__file__).with_name('sales_only_ui.css').read_text(encoding='utf-8')
    page=page.replace('</style>',styles+'</style>',1)
    return page.replace('__SCRIPT__',script).replace('__CLIENT__',name).replace('__LOGO__',logo_data_uri()).replace('__PAYLOAD__',payload)
