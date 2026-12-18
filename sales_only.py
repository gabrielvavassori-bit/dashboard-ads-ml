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
    ids={row['orderId'] for row in orders if row['orderId']}
    kpis={'clientName':core.detect_client_name(sales_file),'products':len(items),'revenue':revenue,
          'units':units,'orders':len(ids) if all(row['orderId'] for row in orders) else None,
          'avgSalePrice':revenue/units if units and not audit['salesRowsWithoutRevenue'] else None,
          **{field:None for field in ADS_FIELDS}}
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
    from gerar_dashboard_ads_ml import logo_data_uri
    # Ship only what this view needs; no buyer/contact fields or repeated histories.
    fields=('code','sku','title','units','orders','productRevenue','salesRevenueComplete',
            'avgSalePrice','lastPrice','abcCode','revenueShare','cumulativeShare')
    transport={**data,'items':[{key:item.get(key) for key in fields} for item in data['items']]}
    payload=json.dumps(transport,ensure_ascii=False,allow_nan=False).replace('<','\\u003c')
    name=html.escape(data['kpis'].get('clientName') or '')
    page='''<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Dashboard — Somente vendas</title><style>
*{box-sizing:border-box}body{margin:0;background:#f5f7fb;color:#102033;font:14px/1.5 Arial,sans-serif}header,main{max-width:1450px;margin:auto;padding:20px}header{display:flex;align-items:center;gap:18px;flex-wrap:wrap}header img{width:60px}h1{font-size:24px;margin:0}h2{font-size:19px}a,button{color:#102033}button,.button{padding:10px 16px;border:1px solid #d9e1ec;background:white;border-radius:8px;cursor:pointer;text-decoration:none}button.active{background:#102033;color:white}.notice,.card,section{background:white;border:1px solid #d9e1ec;border-radius:10px;padding:18px;margin-bottom:18px}.notice{background:#fff8e8}.muted{color:#667085}small{display:block}.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px}.kpis b{display:block;font-size:23px}.kpis .card{margin-bottom:12px}.tabs{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:16px}[hidden]{display:none!important}.scroll{overflow:auto;max-height:650px}table{width:100%;border-collapse:collapse;white-space:nowrap}th,td{padding:10px;border-bottom:1px solid #e4e9f0;text-align:left}th{position:sticky;top:0;background:#edf2f8;z-index:1}td.title{white-space:normal;min-width:220px;max-width:400px}.num{text-align:right}input{padding:10px;border:1px solid #cbd5e1;border-radius:8px;width:min(450px,100%);margin-bottom:12px}.badge{padding:4px 10px;border-radius:5px;background:#edf2f8;font-weight:bold}.A{background:#d9fbe6}.B{background:#fff1c4}.C{background:#e8e8ff}.bar{width:120px;height:10px;background:#eee;border-radius:5px;display:inline-block}.bar i{display:block;height:100%;background:#9273e6}.pager{display:flex;gap:12px;align-items:center;margin-top:12px;flex-wrap:wrap}.chart{overflow:auto}.chart svg{min-width:650px;width:100%;height:210px}.chart text{font:11px Arial;fill:#667085}.ads{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px}.ads div{padding:10px;background:#f5f7fb;border-radius:8px}
</style></head><body><header><img alt="Un Clic Marketplace" src="__LOGO__"><div><h1>Dashboard — Somente vendas</h1><div>__CLIENT__</div></div><a class="button" href="/">Nova análise</a><button id="download">Baixar HTML com dados</button></header><main>
<div class="notice" role="status"><b>Publicidade não enviada</b> — este painel usa somente o XLSX de vendas. Não é possível concluir que o gasto com anúncios foi zero nem que toda a receita foi orgânica.<small id="period"></small><small>Datas observadas no arquivo; não comprovam cobertura de dias sem registros. O último dia pode estar parcial. Valores brutos por produto, sem deduzir cancelamentos, reembolsos ou tarifas.</small></div>
<div class="kpis" id="kpis"></div><div class="notice" id="gaps" hidden></div>
<nav class="tabs" aria-label="Visões"><button class="active" data-tab="products">Operacional</button><button data-tab="abc">Curva ABC</button><button data-tab="orders">Pedidos</button></nav>
<section id="products"><h2>Vendas por produto / anúncio</h2><input id="productSearch" aria-label="Buscar produto" placeholder="Buscar por SKU, MLB ou título"><div class="scroll"><table><thead><tr><th>SKU</th><th>Anúncio / produto</th><th>ABC</th><th>Pedidos por anúncio</th><th>Unidades</th><th>Receita bruta</th><th>Preço médio por unidade</th></tr></thead><tbody id="productRows"></tbody></table></div><div class="pager" id="productPager"></div><small class="muted">SKU é referência quando há mais de um SKU no mesmo MLB. Pedidos por anúncio não devem ser somados como pedidos únicos da conta.</small><h2>Vendas por dia observado</h2><div class="chart" id="dailyChart"></div></section>
<section id="abc" hidden><h2>Curva ABC por faturamento</h2><p>Itens ordenados por receita bruta conhecida. Faixas de participação acumulada: A até 80%, B até 95%, C restante; o item que cruza o limite fica na faixa iniciada. Quando há receita ausente, a classificação dos valores conhecidos é provisória; produto com receita incompleta fica N/D.</p><div class="scroll"><table><thead><tr><th>Classe</th><th>SKU / MLB</th><th>Produto</th><th>Receita bruta</th><th>Participação</th><th>Acumulado</th></tr></thead><tbody id="abcRows"></tbody></table></div><div class="pager" id="abcPager"></div></section>
<section id="orders" hidden><h2>Linhas dos pedidos</h2><input id="orderSearch" aria-label="Buscar pedido" placeholder="Buscar pedido, SKU, MLB ou título"><p class="muted">Dados por linha do arquivo. Pacotes podem registrar a receita apenas na linha do pacote: valor ausente nesta linha não é zero. A receita por produto usa somente a conciliação comprovada do importador.</p><div class="scroll"><table><thead><tr><th>Pedido</th><th>Data</th><th>SKU / MLB</th><th>Produto</th><th>Estado</th><th>Unidades</th><th>Receita informada na linha</th><th>Marcada como publicidade no XLSX</th></tr></thead><tbody id="orderRows"></tbody></table></div><div class="pager" id="orderPager"></div></section>
<section><h2>Métricas de publicidade</h2><div class="ads" id="ads"></div><p class="muted">Sem recomendações de Ads, campanhas, classificação orgânica ou estimativas de publicidade. Para habilitar essas leituras, faça uma nova análise enviando também o relatório de publicidade.</p></section></main>
<script id="sales-only-data" type="application/json">__PAYLOAD__</script><script>
const DATA=JSON.parse(document.getElementById('sales-only-data').textContent);
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const money=v=>Number.isFinite(v)?v.toLocaleString('pt-BR',{style:'currency',currency:'BRL'}):'Não informado';
const num=v=>Number.isFinite(v)?v.toLocaleString('pt-BR'):'Não informado';
const pct=v=>Number.isFinite(v)?(100*v).toLocaleString('pt-BR',{maximumFractionDigits:2})+'%':'Não informado';
const date=v=>v?new Date(v.length===10?v+'T12:00:00':v).toLocaleString('pt-BR',v.length===10?{dateStyle:'short'}:{dateStyle:'short',timeStyle:'short'}):'Não informado';
document.getElementById('period').textContent='Vendas observadas: '+date(DATA.meta.period.dateFrom)+' a '+date(DATA.meta.period.dateTo)+'.';
const k=DATA.kpis,a=DATA.meta.offlineImport;
document.getElementById('kpis').innerHTML=[['Produtos',num(k.products)],['Unidades',num(k.units)],['Pedidos únicos nas linhas',num(k.orders)],['Receita bruta identificada',money(k.revenue)],['Preço médio por unidade',money(k.avgSalePrice)]].map(([label,value])=>'<div class="card">'+label+'<b>'+value+'</b></div>').join('');
if(a.unallocatedRevenueRows||a.salesRowsWithoutRevenue){const g=document.getElementById('gaps');g.hidden=false;g.textContent='Receita parcial: '+num(a.salesRowsWithoutRevenue)+' linha(s) sem receita atribuível. Receita sem atribuição a MLB: '+money(a.unallocatedRevenue)+'. Esses valores não são distribuídos arbitrariamente aos produtos.';}
document.getElementById('ads').innerHTML=['Receita Ads','Investimento Ads','ROAS','TACOS','CPC','CTR','Conversão Ads','Impressões','Cliques','Receita orgânica'].map(label=>'<div>'+label+'<b><small>Não informado</small></b></div>').join('');
const states={product:0,abc:0,order:0};
function paint(kind,rows,format){const size=100,last=Math.max(0,Math.ceil(rows.length/size)-1);states[kind]=Math.min(states[kind],last);document.getElementById(kind+'Rows').innerHTML=rows.slice(states[kind]*size,(states[kind]+1)*size).map(format).join('')||'<tr><td colspan="8">Nenhum registro neste filtro.</td></tr>';const pager=document.getElementById(kind+'Pager');pager.replaceChildren();for(const [label,step] of [['Anterior',-1],['Próxima',1]]){const b=document.createElement('button');b.textContent=label;b.disabled=step<0?states[kind]===0:states[kind]===last;b.onclick=()=>{states[kind]+=step;draw()};pager.appendChild(b)}const count=document.createElement('span');count.textContent=rows.length+' registros · página '+(states[kind]+1)+' de '+(last+1);pager.appendChild(count);}
const revenueCell=row=>row.salesRevenueComplete===false
    ? (row.productRevenue>0?money(row.productRevenue)+' · parcial':'Não informado')
    : money(row.productRevenue);
const abcBadge=row=>'<span class="badge '+(row.abcCode||'')+'">'+(row.abcCode||'N/D')+'</span>';
function draw(){
    const productQuery=document.getElementById('productSearch').value.toLocaleLowerCase('pt-BR');
    const orderQuery=document.getElementById('orderSearch').value.toLocaleLowerCase('pt-BR');
    const items=DATA.items.filter(row=>[row.code,row.sku,row.title].join(' ').toLocaleLowerCase('pt-BR').includes(productQuery));
    paint('product',items,row=>'<tr><td>'+esc(row.sku||'(sem SKU)')+'</td><td class="title">'+esc(row.code)+'<small>'+esc(row.title)+'</small></td><td>'+abcBadge(row)+'</td><td class="num">'+num(row.orders)+'</td><td class="num">'+num(row.units)+'</td><td class="num">'+revenueCell(row)+'</td><td class="num">'+money(row.avgSalePrice)+'</td></tr>');
    paint('abc',DATA.items,row=>'<tr><td>'+abcBadge(row)+'</td><td>'+esc(row.sku)+'<small>'+esc(row.code)+'</small></td><td class="title">'+esc(row.title)+'</td><td class="num">'+revenueCell(row)+'</td><td>'+pct(row.revenueShare)+'</td><td>'+pct(row.cumulativeShare)+(Number.isFinite(row.cumulativeShare)?' <span class="bar"><i style="width:'+Math.min(100,100*row.cumulativeShare)+'%"></i></span>':'')+'</td></tr>');
    const orders=DATA.orders.filter(row=>[row.orderId,row.code,row.sku,row.title].join(' ').toLocaleLowerCase('pt-BR').includes(orderQuery));
    paint('order',orders,row=>'<tr><td>'+esc(row.orderId||'Não informado')+'</td><td>'+date(row.date)+'</td><td>'+esc(row.sku)+'<small>'+esc(row.code)+'</small></td><td class="title">'+esc(row.title)+'</td><td>'+esc(row.status)+'</td><td class="num">'+num(row.units)+'</td><td class="num">'+money(row.revenue)+'</td><td>'+(row.adsReported?'Sim, conforme arquivo':'Não informado')+'</td></tr>');
}
for(const id of ['productSearch','orderSearch'])document.getElementById(id).addEventListener('input',()=>{states.product=states.order=0;draw()});
document.querySelectorAll('[data-tab]').forEach(button=>button.onclick=()=>{document.querySelectorAll('[data-tab]').forEach(b=>b.classList.toggle('active',b===button));for(const id of ['products','abc','orders'])document.getElementById(id).hidden=id!==button.dataset.tab;});
const series=DATA.accountDailySeries,max=Math.max(1,...series.map(r=>r.revenue||0));document.getElementById('dailyChart').innerHTML='<svg viewBox="0 0 1100 210" role="img" aria-label="Receita por dia observado">'+series.map((r,i)=>{const x=40+i*1040/series.length,h=Number.isFinite(r.revenue)?140*r.revenue/max:0;return '<rect x="'+x+'" y="'+(160-h)+'" width="'+Math.max(1,900/series.length)+'" height="'+Math.max(1,h)+'" fill="'+(Number.isFinite(r.revenue)?'#b7a1e7':'#d9e1ec')+'"><title>'+esc(r.date)+': '+money(r.revenue)+'</title></rect>'+(i%Math.max(1,Math.floor(series.length/7))===0?'<text x="'+x+'" y="190">'+esc(r.date.slice(8)+'/'+r.date.slice(5,7))+'</text>':'');}).join('')+'</svg><small class="muted">Somente datas com linhas no arquivo. Ausência de registros não comprova venda zero.</small>';
document.getElementById('download').onclick=()=>{const blob=new Blob(['<!doctype html>'+document.documentElement.outerHTML],{type:'text/html;charset=utf-8'}),url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download='dashboard-somente-vendas.html';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);};draw();
</script></body></html>'''
    return page.replace('__CLIENT__',name).replace('__LOGO__',logo_data_uri()).replace('__PAYLOAD__',payload)
