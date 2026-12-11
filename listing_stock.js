(function () {
  'use strict';
  const cached = new Map();
  function describe(observation, now = Date.now()) {
    const stock = observation && observation.stock || {};
    const at = Date.parse(stock.observed_at || '');
    const fresh = Number.isFinite(at) && now >= at && now - at <= 900000;
    const quantity = origin => {
      const part = stock[origin];
      return fresh && part && part.status === 'observed' && Number.isInteger(part.quantity) && part.quantity >= 0
        ? String(part.quantity) : 'N/D';
    };
    const reasons = {rate_limited:'Limite de consultas; nova tentativa após a pausa.',
      access_denied:'A fonte negou acesso ao estoque.',stale:'Observação desatualizada.',
      origin_not_reported:'Uma origem de estoque não foi informada pela fonte.',
      invalid_or_unavailable_source:'A fonte não comprovou o estoque.'};
    return [
      'Full' + (stock.full && stock.full.scope === 'sellable_full' ? ' vendável' : ' — localização') + ': ' + quantity('full'),
      'Próprio — localização: ' + quantity('own'),
      'Disponibilidade da oferta: ' + ({active_reported:'anúncio ativo (não garante checkout)',
        out_of_stock_reported:'sem estoque informado para esta condição',not_active_reported:'anúncio não ativo'}[stock.availability] || 'N/D'),
      'Consulta: ' + (Number.isFinite(at) ? new Date(at).toLocaleString('pt-BR') : 'ainda não realizada'),
      reasons[stock.reason] || (!fresh ? 'Sem quantidade atual comprovada; N/D não significa zero.' : ''),
      'Full e próprio são origens independentes. Não somamos anúncios que compartilham o mesmo estoque.'
    ].filter(Boolean);
  }
  function render(container, targets, csrfToken) {
    if (!container) return;
    container.replaceChildren();
    const heading = document.createElement('h3');
    heading.textContent = 'Estoque por origem — consulta atual';
    container.appendChild(heading);
    const unique = new Map();
    targets.forEach(target => { if (/^MLB[0-9]+$/.test(target.code || '')) unique.set((target.accountId || '')+':'+target.code, target); });
    [...unique.entries()].slice(0,20).forEach(([key, target]) => {
      const section = document.createElement('section');
      section.style.cssText = 'padding:12px;margin:8px 0;border:1px solid #d9e1ec;border-radius:8px;background:#fff;overflow-wrap:anywhere';
      container.appendChild(section);
      let observation = cached.get(key) || target.observation || {};
      function draw() {
        section.replaceChildren();
        const title = document.createElement('strong');
        title.textContent = target.code + (observation.identity && observation.identity.sku ? ' · '+observation.identity.sku : '');
        section.appendChild(title);
        describe(observation).forEach(text => {const p=document.createElement('div');p.textContent=text;section.appendChild(p);});
        const identity = observation.identity || {};
        if (identity.observed_at) {const note=document.createElement('small');note.textContent='Identificação '+(identity.status === 'last_known'?'última conhecida':'observada')+': '+identity.observed_at;section.appendChild(note);}
        if (csrfToken) {
          const button=document.createElement('button');button.type='button';button.textContent='Consultar estoque deste anúncio';
          button.style.cssText='display:block;width:auto;margin-top:8px';section.appendChild(button);
          button.onclick=async function(){
            button.disabled=true;button.textContent='Consultando…';
            const controller = new AbortController(), timer=setTimeout(()=>controller.abort(),40000);
            try {
              const body={item_id:target.code};if(target.accountId)body.account_id=target.accountId;
              const response=await fetch('/online/listing-observation',{method:'POST',credentials:'same-origin',
                headers:{'Content-Type':'application/json','X-Promotion-CSRF':csrfToken},body:JSON.stringify(body),signal:controller.signal});
              const data=await response.json();
              if(!response.ok || data.ok!==true || data.item_id!==target.code || !data.observation) {
                const note=document.createElement('div');note.textContent='Consulta indisponível: '+(data.error || 'fonte não comprovada')+(data.retry_after?' · aguarde '+data.retry_after+' segundos':'');section.appendChild(note);
              } else {
                observation=data.observation;cached.set(key,observation);draw();
                document.dispatchEvent(new CustomEvent('listing-observation-updated',{detail:{code:target.code,accountId:target.accountId,observation}}));
              }
            } catch(error) {const note=document.createElement('div');note.textContent='Não foi possível atualizar o estoque. Nenhum zero foi presumido.';section.appendChild(note);}
            finally {clearTimeout(timer);button.disabled=false;button.textContent='Consultar estoque deste anúncio';}
          };
        }
      }
      draw();
    });
    if(unique.size>20){const p=document.createElement('p');p.textContent='Mostrando 20 anúncios. Abra uma variação ou MLB para consultar os demais.';container.appendChild(p);}
  }
  window.ListingStock={describe,render};
})();
