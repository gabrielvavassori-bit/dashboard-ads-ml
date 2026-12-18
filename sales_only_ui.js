/* Standalone offline controls; no network access or inferred advertising data. */
(() => {
'use strict';
const DATA = JSON.parse(document.getElementById('sales-only-data').textContent);
const esc = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const money = value => Number.isFinite(value) ? value.toLocaleString('pt-BR', {style:'currency',currency:'BRL'}) : 'Não informado';
const num = value => Number.isFinite(value) ? value.toLocaleString('pt-BR', {maximumFractionDigits:2}) : 'Não informado';
const pct = value => Number.isFinite(value) ? (100 * value).toLocaleString('pt-BR', {maximumFractionDigits:2}) + '%' : 'Não informado';
const date = value => value ? new Date(value.length === 10 ? value + 'T12:00:00' : value).toLocaleString('pt-BR', value.length === 10 ? {dateStyle:'short'} : {dateStyle:'short',timeStyle:'short'}) : 'Não informado';
const revenueCell = row => row.salesRevenueComplete === false ? (row.productRevenue > 0 ? money(row.productRevenue) + ' · parcial' : 'Não informado') : money(row.productRevenue);
const abcBadge = row => '<span class="badge ' + (row.abcCode || '') + '">' + (row.abcCode || 'N/D') + '</span>';
const states = {product:0, abc:0, order:0};
const sorts = {product:{key:'productRevenue',direction:-1}, abc:{key:'productRevenue',direction:-1}, order:{key:'date',direction:-1}};
const columns = {
    product:[['SKU','sku'],['Anúncio / produto','title'],['ABC','abcCode'],['Pedidos por anúncio','orders'],['Unidades','units'],['Receita bruta','productRevenue'],['Preço médio por unidade','avgSalePrice'],['Ticket médio por pedido','avgOrderValue']],
    abc:[['Classe','abcCode'],['SKU / MLB','sku'],['Produto','title'],['Receita bruta','productRevenue'],['Participação','revenueShare'],['Acumulado','cumulativeShare']],
    order:[['Pedido','orderId'],['Data','date'],['SKU / MLB','sku'],['Produto','title'],['Estado','status'],['Unidades','units'],['Receita informada na linha','revenue'],['Marcada como publicidade no XLSX','adsReported']]
};

function sortValue(row, key) {
    if (key === 'productRevenue' && row.salesRevenueComplete === false) return null;
    if (key === 'adsReported' && row.adsReported !== true) return null;
    const value = row[key];
    return value === '' || value === undefined ? null : value;
}

function sortedRows(kind, rows) {
    const {key, direction} = sorts[kind];
    return rows.slice().sort((left, right) => {
        const a = sortValue(left, key), b = sortValue(right, key);
        if (a === null || b === null) return a === b ? 0 : a === null ? 1 : -1;
        const comparison = typeof a === 'number' && typeof b === 'number' ? a - b : String(a).localeCompare(String(b), 'pt-BR', {numeric:true});
        return direction * comparison;
    });
}

function installHeaders() {
    for (const [kind, definitions] of Object.entries(columns)) {
        const head = document.getElementById(kind + 'Rows').closest('table').querySelector('thead tr');
        head.replaceChildren();
        for (const [label, key] of definitions) {
            const cell = document.createElement('th'), button = document.createElement('button');
            button.type = 'button'; button.className = 'sort'; button.dataset.key = key;
            button.setAttribute('aria-label', 'Ordenar por ' + label); button.dataset.label = label;
            button.onclick = () => {
                const prior = sorts[kind];
                sorts[kind] = {key, direction:prior.key === key ? -prior.direction : -1};
                states[kind] = 0; draw();
            };
            cell.appendChild(button); head.appendChild(cell);
        }
    }
}

function paint(kind, rows, format) {
    const chosen = document.getElementById('pageSize').value;
    const size = chosen === 'all' ? Math.max(1, rows.length) : Number(chosen);
    const last = Math.max(0, Math.ceil(rows.length / size) - 1);
    states[kind] = Math.min(states[kind], last);
    const first = states[kind] * size, body = document.getElementById(kind + 'Rows');
    body.innerHTML = sortedRows(kind, rows).slice(first, first + size).map(format).join('') || '<tr><td colspan="' + columns[kind].length + '">Nenhum registro neste filtro.</td></tr>';
    for (const button of body.closest('table').querySelectorAll('th button.sort')) {
        const active = sorts[kind].key === button.dataset.key;
        button.textContent = button.dataset.label + (active ? (sorts[kind].direction === -1 ? ' ▼' : ' ▲') : ' ⇅');
        button.parentElement.setAttribute('aria-sort', active ? (sorts[kind].direction === -1 ? 'descending' : 'ascending') : 'none');
    }
    const pager = document.getElementById(kind + 'Pager'); pager.replaceChildren();
    const count = document.createElement('span');
    count.textContent = rows.length ? 'Exibindo ' + (first + 1) + '–' + Math.min(first + size, rows.length) + ' de ' + rows.length + ' registros · página ' + (states[kind] + 1) + ' de ' + (last + 1) : '0 registros';
    pager.appendChild(count);
    if (last > 0) {
        for (const [label, step] of [['Anterior', -1], ['Próxima', 1]]) {
            const button = document.createElement('button'); button.textContent = label;
            button.disabled = step < 0 ? states[kind] === 0 : states[kind] === last;
            button.onclick = () => { states[kind] += step; draw(); body.closest('.scroll').scrollTop = 0; };
            pager.appendChild(button);
        }
    }
}

function selectedProducts() {
    const query = document.getElementById('productSearch').value.toLocaleLowerCase('pt-BR');
    const classification = document.getElementById('abcClass').value;
    return DATA.items.filter(row => [row.code,row.sku,row.title].join(' ').toLocaleLowerCase('pt-BR').includes(query)
        && (!classification || (row.abcCode || 'ND') === classification));
}

function draw() {
    const items = selectedProducts(), codes = new Set(items.map(row => row.code));
    paint('product', items, row => '<tr><td>' + esc(row.sku || '(sem SKU)') + '</td><td class="title">' + esc(row.code) + '<small>' + esc(row.title) + '</small></td><td>' + abcBadge(row) + '</td><td class="num">' + num(row.orders) + '</td><td class="num">' + num(row.units) + '</td><td class="num">' + revenueCell(row) + '</td><td class="num">' + money(row.avgSalePrice) + '</td><td class="num">' + money(row.avgOrderValue) + '</td></tr>');
    paint('abc', items, row => '<tr><td>' + abcBadge(row) + '</td><td>' + esc(row.sku) + '<small>' + esc(row.code) + '</small></td><td class="title">' + esc(row.title) + '</td><td class="num">' + revenueCell(row) + '</td><td>' + pct(row.revenueShare) + '</td><td>' + pct(row.cumulativeShare) + '</td></tr>');
    const query = document.getElementById('orderSearch').value.toLocaleLowerCase('pt-BR');
    const orders = DATA.orders.filter(row => codes.has(row.code) && [row.orderId,row.code,row.sku,row.title].join(' ').toLocaleLowerCase('pt-BR').includes(query));
    paint('order', orders, row => '<tr><td>' + esc(row.orderId || 'Não informado') + '</td><td>' + date(row.date) + '</td><td>' + esc(row.sku) + '<small>' + esc(row.code) + '</small></td><td class="title">' + esc(row.title) + '</td><td>' + esc(row.status) + '</td><td class="num">' + num(row.units) + '</td><td class="num">' + money(row.revenue) + '</td><td>' + (row.adsReported ? 'Sim, conforme arquivo' : 'Não informado') + '</td></tr>');
    drawChart(items);
}

const chartMetrics = {
    revenue:{label:'Receita bruta',format:money}, units:{label:'Unidades',format:num},
    orders:{label:'Pedidos únicos',format:num}, price:{label:'Preço médio por unidade',format:money},
    ticket:{label:'Ticket médio por pedido',format:money}
};

function dailySelection(items) {
    const codes = new Set(items.map(row => row.code)), days = new Map();
    for (const row of DATA.productDaily) {
        if (!codes.has(row.code)) continue;
        if (!days.has(row.date)) days.set(row.date,{date:row.date,revenue:0,units:0,orders:0,revenueKnown:true,orderIds:new Set(),ordersKnown:true});
        const day = days.get(row.date);
        day.revenueKnown = day.revenueKnown && Number.isFinite(row.revenue);
        day.revenue += row.revenue || 0; day.units += row.units;
    }
    for (const row of DATA.orders) {
        if (!codes.has(row.code)) continue;
        const day = days.get(row.date.slice(0,10));
        if (!day) continue;
        if (row.orderId) day.orderIds.add(row.orderId); else day.ordersKnown = false;
    }
    for (const day of days.values()) {
        day.revenue = day.revenueKnown ? day.revenue : null;
        day.orders = day.ordersKnown ? day.orderIds.size : null;
        day.price = Number.isFinite(day.revenue) && day.units > 0 ? day.revenue / day.units : null;
        day.ticket = Number.isFinite(day.revenue) && day.orders > 0 ? day.revenue / day.orders : null;
    }
    const period = DATA.meta.period;
    const from = document.getElementById('chartFrom').value || period.dateFrom;
    const to = document.getElementById('chartTo').value || period.dateTo;
    const start = Math.max(Date.parse(from+'T00:00:00Z'),Date.parse(period.dateFrom+'T00:00:00Z'));
    const end = Math.min(Date.parse(to+'T00:00:00Z'),Date.parse(period.dateTo+'T00:00:00Z'));
    const series = [];
    for (let stamp=start;stamp<=end;stamp+=86400000) {
        const day = new Date(stamp).toISOString().slice(0,10);
        series.push(days.get(day) || {date:day,revenue:null,units:null,orders:null,price:null,ticket:null});
    }
    return series;
}

function periodMean(series, metric) {
    const valid = series.filter(day => Number.isFinite(day[metric]));
    if (!valid.length) return null;
    if (metric === 'price' || metric === 'ticket') {
        const denominator = metric === 'price' ? 'units' : 'orders';
        return valid.reduce((sum,day) => sum+day.revenue,0) / valid.reduce((sum,day) => sum+day[denominator],0);
    }
    return valid.reduce((sum,day) => sum+day[metric],0) / valid.length;
}

function drawChart(items) {
    const series = dailySelection(items), metric = document.getElementById('chartMetric').value;
    const definition = chartMetrics[metric], mean = periodMean(series,metric);
    const rolling = series.map((day,index) => {
        const window = series.slice(Math.max(0,index-6),index+1);
        return window.length === 7 && window.every(value => Number.isFinite(value[metric])) ? periodMean(window,metric) : null;
    });
    const valid = series.filter(day => Number.isFinite(day[metric]));
    document.getElementById('chartSummary').textContent = items.length + ' anúncio(s) filtrado(s) · ' + definition.label +
        ' · média ' + definition.format(mean) + (['price','ticket'].includes(metric)?' (ponderada)':' por dia informado') +
        ' · ' + valid.length + ' de ' + series.length + ' dias informados. Tabelas usam o período completo do arquivo.';
    const chart = document.getElementById('dailyChart');
    if (!series.length || !items.length) { chart.innerHTML = '<p>Nenhum dado neste filtro ou intervalo de datas.</p>'; return; }
    const maximum = Math.max(1,...valid.map(day => day[metric]));
    const left=100, top=25, width=970, height=220, bottom=top+height;
    const x = index => left+(index+.5)*width/series.length;
    const y = value => bottom-height*value/maximum;
    let svg = '<svg viewBox="0 0 1100 315" role="img" aria-label="'+definition.label+' por dia, média do período e média móvel de sete dias">';
    for (let tick=0;tick<=4;tick++) {
        const value=maximum*tick/4, at=y(value);
        svg += '<line x1="'+left+'" x2="'+(left+width)+'" y1="'+at+'" y2="'+at+'" stroke="#dde4f0" stroke-dasharray="4 4"/><text x="'+(left-10)+'" y="'+(at+4)+'" text-anchor="end">'+esc(definition.format(value))+'</text>';
    }
    series.forEach((day,index) => {
        const value=day[metric], known=Number.isFinite(value), label=date(day.date)+': '+definition.label+': '+definition.format(value);
        if (known) {
            const barWidth=Math.max(1,.68*width/series.length);
            svg += '<rect class="day-bar" data-index="'+index+'" tabindex="0" role="graphics-symbol" aria-label="'+esc(label)+'" x="'+(x(index)-barWidth/2)+'" y="'+y(value)+'" width="'+barWidth+'" height="'+Math.max(2,bottom-y(value))+'" rx="3" fill="#b7a1e7"><title>'+esc(label)+'</title></rect>';
        } else {
            svg += '<g class="day-gap" data-index="'+index+'" tabindex="0" role="graphics-symbol" aria-label="'+esc(label)+'"><text x="'+x(index)+'" y="'+(bottom-6)+'" text-anchor="middle">N/D</text></g>';
        }
        if (index % Math.max(1,Math.ceil(series.length/8)) === 0 || index === series.length-1)
            svg += '<text x="'+x(index)+'" y="'+(bottom+28)+'" text-anchor="middle">'+esc(day.date.slice(8)+'/'+day.date.slice(5,7))+'</text>';
    });
    if (document.getElementById('showMean').checked && Number.isFinite(mean))
        svg += '<line class="period-mean" x1="'+left+'" x2="'+(left+width)+'" y1="'+y(mean)+'" y2="'+y(mean)+'" stroke="#eb8c23" stroke-width="2" stroke-dasharray="7 5"/>';
    if (document.getElementById('showRolling').checked) {
        let path='', connected=false;
        rolling.forEach((value,index) => {
            if (!Number.isFinite(value)) {connected=false;return;}
            path += (connected?' L':' M')+x(index)+' '+y(value); connected=true;
            svg += '<circle class="rolling-point" cx="'+x(index)+'" cy="'+y(value)+'" r="2.5" fill="#7952d9"/>';
        });
        if (path) svg += '<path class="rolling-mean" d="'+path+'" fill="none" stroke="#7952d9" stroke-width="3" pointer-events="none"/>';
    }
    svg += '</svg>';
    chart.innerHTML = '<div class="chart-wrap">'+svg+'<div id="chartTooltip" role="status" hidden></div></div>';
    const tooltip = document.getElementById('chartTooltip');
    function showPoint(target) {
        const index=Number(target.dataset.index), day=series[index];
        tooltip.innerHTML = '<b>'+esc(date(day.date))+'</b><br>'+Object.entries(chartMetrics).map(([key,description]) => esc(description.label)+': <b>'+esc(description.format(day[key]))+'</b>').join('<br>')+'<br>Média móvel 7d: '+esc(definition.format(rolling[index]));
        tooltip.hidden=false;
        const wrap=chart.querySelector('.chart-wrap').getBoundingClientRect(), point=target.getBoundingClientRect();
        tooltip.style.left = Math.max(0,Math.min(point.left-wrap.left,wrap.width-250))+'px';
    }
    chart.querySelectorAll('[data-index]').forEach(target => {
        target.onmouseenter=() => showPoint(target); target.onfocus=() => showPoint(target);
        target.onkeydown=event => {
            if (event.key === 'Escape') tooltip.hidden=true;
            if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
                event.preventDefault();
                const next=Math.max(0,Math.min(series.length-1,Number(target.dataset.index)+(event.key==='ArrowRight'?1:-1)));
                chart.querySelector('[data-index="'+next+'"]').focus();
            }
        };
    });
    chart.querySelector('.chart-wrap').onmouseleave=() => {tooltip.hidden=true;};
}

const totals = DATA.kpis, audit = DATA.meta.offlineImport;
document.getElementById('period').textContent = 'Vendas observadas: ' + date(DATA.meta.period.dateFrom) + ' a ' + date(DATA.meta.period.dateTo) + '.';
document.getElementById('kpis').innerHTML = [['Produtos',num(totals.products)],['Unidades',num(totals.units)],['Pedidos únicos nas linhas',num(totals.orders)],['Receita bruta identificada',money(totals.revenue)],['Preço médio por unidade',money(totals.avgSalePrice)],['Ticket médio por pedido',money(totals.avgOrderValue)]].map(([label,value]) => '<div class="card">' + label + '<b>' + value + '</b></div>').join('');
if (audit.unallocatedRevenueRows || audit.salesRowsWithoutRevenue) {
    const gap = document.getElementById('gaps'); gap.hidden = false;
    gap.textContent = 'Receita parcial: ' + num(audit.salesRowsWithoutRevenue) + ' linha(s) sem receita atribuível. Receita sem atribuição a MLB: ' + money(audit.unallocatedRevenue) + '. Esses valores não são distribuídos arbitrariamente aos produtos.';
}
document.getElementById('ads').innerHTML = ['Receita Ads','Investimento Ads','ROAS','TACOS','CPC','CTR','Conversão Ads','Impressões','Cliques','Receita orgânica'].map(label => '<div>' + label + '<b><small>Não informado</small></b></div>').join('');
for (const id of ['productSearch','orderSearch','abcClass','pageSize']) {
    document.getElementById(id).addEventListener(id.includes('Search') ? 'input' : 'change', () => { states.product = states.abc = states.order = 0; draw(); });
}
document.querySelectorAll('[data-tab]').forEach(button => button.onclick = () => {
    document.querySelectorAll('[data-tab]').forEach(other => other.classList.toggle('active',other === button));
    for (const id of ['products','abc','orders']) document.getElementById(id).hidden = id !== button.dataset.tab;
});
document.getElementById('download').onclick = () => {
    const blob = new Blob(['<!doctype html>' + document.documentElement.outerHTML],{type:'text/html;charset=utf-8'}), url = URL.createObjectURL(blob), link = document.createElement('a');
    link.href = url; link.download = 'dashboard-somente-vendas.html'; link.click(); setTimeout(() => URL.revokeObjectURL(url),1000);
};
document.getElementById('chartControlsScope')?.remove();
document.getElementById('dailyChart').insertAdjacentHTML('beforebegin', '<div id="chartControlsScope"><div class="chart-controls"><label>Métrica do gráfico<select id="chartMetric" aria-label="Métrica do gráfico">'+Object.entries(chartMetrics).map(([value,definition])=>'<option value="'+value+'">'+definition.label+'</option>').join('')+'</select></label><label>De<input id="chartFrom" aria-label="Gráfico de" type="date"></label><label>Até<input id="chartTo" aria-label="Gráfico até" type="date"></label><label class="check"><input id="showMean" type="checkbox" checked>Média do período</label><label class="check"><input id="showRolling" type="checkbox" checked>Média móvel 7 dias</label></div><p id="chartSummary" aria-live="polite"></p><div class="chart-legend"><span>▇ Valor do dia</span><span style="color:#c27419">┄ Média do período</span><span style="color:#7952d9">━ Média móvel 7 dias</span></div><small class="muted">Passe o mouse ou use Tab e as setas para ver os valores. Dias sem informação ficam N/D, não zero. Média móvel exige sete dias consecutivos informados; preço e ticket usam médias ponderadas. Datas abaixo alteram somente o gráfico.</small></div>');
for (const [id,value] of [['chartFrom',DATA.meta.period.dateFrom],['chartTo',DATA.meta.period.dateTo]]) {
    const input=document.getElementById(id); input.value=value;
    input.min=DATA.meta.period.dateFrom; input.max=DATA.meta.period.dateTo;
}
for (const id of ['chartMetric','chartFrom','chartTo','showMean','showRolling']) document.getElementById(id).onchange=() => drawChart(selectedProducts());
installHeaders(); draw();
})();
