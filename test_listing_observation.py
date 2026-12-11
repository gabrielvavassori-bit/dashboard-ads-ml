import copy
import json
import subprocess
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import app
import consolidated_dashboard
from gerar_dashboard_ads_ml import render_dashboard, anonymize_dashboard_data
import test_operational_availability as operational_tests
from listing_observation import display_identity


class ListingObservationTests(unittest.TestCase):
    def test_browser_places_offer_under_listing_without_expanding_metrics_row(self):
        from playwright.sync_api import sync_playwright
        payload=operational_tests.OperationalAvailabilityTests().payload()
        with patch.object(app,'_fetch_dash_ads_json',return_value=payload):
            data,error=app._build_online_dashboard_data('demo','7','2026-09-01','2026-09-02')
        self.assertEqual(error,'')
        data['items']=data['items'][:1]
        item=data['items'][0]
        item.update(title='Lona identificação confirmada',sku='SKU-ESTOQUE',familyId='',userProductId='',
                    thumbnailUrl='https://test.example/photo.svg',listingObservation={'stock':{
                        'observed_at':datetime.now(timezone.utc).isoformat(),
                        'full':{'quantity':0,'status':'observed'},'own':{'quantity':12,'status':'observed'}}})
        with sync_playwright() as playwright:
            browser=playwright.chromium.launch(headless=True)
            try:
                page=browser.new_page(viewport={'width':1600,'height':1000})
                page.route('https://test.example/**',lambda route:route.fulfill(content_type='image/svg+xml',body='<svg xmlns="http://www.w3.org/2000/svg" width="40" height="40"><rect width="40" height="40" fill="blue"/></svg>'))
                page.set_content(render_dashboard(data))
                page.locator('#search').fill('SKU-ESTOQUE')
                offer=page.locator('.main-row td:nth-child(3) .listing-offer-under-title').first
                self.assertIn('Preço:',offer.inner_text())
                self.assertIn('Full — localização: 0',offer.inner_text())
                self.assertIn('Próprio — localização: 12',offer.inner_text())
                self.assertEqual(page.locator('.metrics-7d-scope').count(),0)
                self.assertLess(page.locator('.main-row').first.bounding_box()['height'],500)
            finally:
                browser.close()

    def test_actual_payload_recovers_last_known_sku_without_changing_sales(self):
        payload=operational_tests.OperationalAvailabilityTests().payload()
        code=payload['ads']['items'][0]['item_id']
        payload['ads']['items'][0].update(sku='',title='')
        payload['sales']['items'][code].update(sku='',title='')
        original=copy.deepcopy(payload)
        payload['listing_observations']={code:{'identity':{'title':'Lona azul','sku':'LAZ',
            'status':'last_known','observed_at':'2026-12-04','sku_is_reference':True}}}
        with patch.object(app,'_fetch_dash_ads_json',return_value=payload):
            data,error=app._build_online_dashboard_data('demo','7','2026-09-01','2026-09-02')
        self.assertEqual(error,'')
        item=data['items'][0]
        self.assertEqual(item['title'],'Lona azul')
        self.assertEqual(item['sku'],'LAZ')
        self.assertTrue(item['skuIsReference'])
        self.assertEqual(item['units'],original['sales']['items'][code]['units_total'])
        self.assertEqual(payload['sales'],original['sales'])
        html=render_dashboard(data)
        self.assertIn('Lona azul',html)
        self.assertIn('Estoque por origem',html)
        self.assertIn('listing-stock-panel',html)
        self.assertIn('listing-offer-under-title',html)
        self.assertNotIn('<summary>Datas, condições e fonte</summary>',html)

    def test_stale_group_membership_never_replaces_current_identification(self):
        raw={'title':'Atual','sku':'A','family_id':'F1','cost':10}
        result=display_identity(raw,{'identity':{'title':'Antigo','sku':'B','family_id':'F2','status':'last_known'}})
        self.assertEqual(result,raw)
        self.assertNotIn('family_id',display_identity({}, {'identity':{'family_id':'F2','status':'last_known'}}))
        self.assertNotIn('family_id',display_identity({}, {'identity':{'family_id':'F2','status':'observed'}}))
        demo=anonymize_dashboard_data({'items':[{'code':'MLB1','listingObservation':{'stock':{'pool_id':'secret-pool'}}}]})
        self.assertNotIn('secret-pool',json.dumps(demo))

    def test_deployed_stock_renderer_keeps_zero_unknown_and_old_separate(self):
        source=Path('listing_stock.js').read_text(encoding='utf-8')
        script='const window={};\n'+source+r'''
const now=Date.now();Date.now=()=>now;const o={stock:{observed_at:new Date(now).toISOString(),
full:{quantity:0,status:'observed'},own:{quantity:12,status:'observed'},availability:'out_of_stock_reported'}};
let text=window.ListingStock.describe(o,now).join('\n');
if(!text.includes('localização: 0')||!text.includes('Próprio — localização: 12')||!text.includes('sem estoque informado para esta condição'))throw Error(text);
o.stock.full.quantity=null;text=window.ListingStock.describe(o,now).join('\n');
if(!text.includes('Full — localização: N/D'))throw Error(text);
text=window.ListingStock.describe(o,now+1000000).join('\n');
if(!text.includes('Próprio — localização: N/D'))throw Error(text);
if(text.includes('sem estoque informado para esta condição'))throw Error('expired availability');
o.stock.own.quantity=true;text=window.ListingStock.describe(o,now).join('\n');
if(!text.includes('Próprio — localização: N/D'))throw Error(text);
let redraws=0,scheduled=null;const originalSet=global.setTimeout,originalClear=global.clearTimeout;
global.setTimeout=(fn,delay)=>{scheduled={fn,delay};return 1};global.clearTimeout=()=>{};
window.ListingStock.watchExpiry('test',[o],()=>redraws++);
if(!scheduled||scheduled.delay<899000||scheduled.delay>900001)throw Error('missing expiry redraw');
scheduled.fn();if(redraws!==1)throw Error('expiry callback');
global.setTimeout=originalSet;global.clearTimeout=originalClear;
const row={title:'old',revenue:12};window.ListingStock.applyIdentity(row,{identity:{status:'observed',title:'new',sku:'LAZ'}});
if(row.title!=='new'||row.sku!=='LAZ'||row.revenue!==12)throw Error('identity update');
'''
        result=subprocess.run(['node','-'],input=script,text=True,capture_output=True,encoding='utf-8')
        self.assertEqual(result.returncode,0,result.stderr)

    def test_consolidated_retains_per_account_stock_without_cross_account_sum(self):
        self.assertIn('listingObservation',consolidated_dashboard.ITEM_FIELDS)
        account={'id':1,'client_id':'demo','official_store':'Demo','nickname':''}
        payload=operational_tests.OperationalAvailabilityTests().payload()
        with patch.object(app,'_fetch_dash_ads_json',return_value=payload):
            data,error=app._build_online_dashboard_data('demo','7','2026-09-01','2026-09-02')
        self.assertEqual(error,'')
        evidence={'stock':{'full':{'quantity':0,'status':'observed'},'own':{'quantity':12,'status':'observed'}}}
        data['items'][0]['listingObservation']=evidence
        projection=consolidated_dashboard.project_account(account,data)
        self.assertEqual(projection['items'][0]['listingObservation'],evidence)
