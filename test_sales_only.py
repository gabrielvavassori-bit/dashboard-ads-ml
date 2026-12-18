"""Public XLSX input and offline dashboard output contracts."""
import tempfile
import unittest
from pathlib import Path

import gerar_dashboard_ads_ml as dashboard
import test_integrations as fixtures
from sales_only import ADS_FIELDS


def sales_workbook(rows=None):
    header = (6,{1:'N.º de venda',2:'Data de venda',3:'SKU',4:'# de anúncio',5:'Unidades',
            6:'Receita por produtos (BRL)',7:'Título do anúncio',8:'Preço unitário de venda do anúncio (BRL)',
            9:'Estado',10:'Pacote de diversos produtos',11:'Venda por publicidade'})
    if rows is None:
        rows = [
        (7,{1:'ORDER-A',2:'1 de dezembro de 2026 09:00 hs.',3:'A',4:'MLB1',5:'2',6:'40',7:'Produto A',8:'20',9:'Entregue'}),
        (8,{1:'ORDER-B',2:'2 de dezembro de 2026 10:00 hs.',3:'B',4:'MLB2',5:'1',6:'10',7:'Produto B',8:'10',9:'Entregue'}),
        ]
    return fixtures.HTTPRouteTests._minimal_xlsx('Vendas BR', [header, *rows])


class SalesOnlyTests(unittest.TestCase):
    def build(self, content):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'sales.xlsx'
            path.write_bytes(content)
            return dashboard.build_data(path, None)

    def test_unallocated_revenue_outside_product_dates_is_disclosed(self):
        content = sales_workbook()
        # Extend the source worksheet without replacing the actual XLSX reader.
        import io
        import zipfile
        source = io.BytesIO(content)
        target = io.BytesIO()
        with zipfile.ZipFile(source) as original, zipfile.ZipFile(target, 'w') as result:
            for name in original.namelist():
                raw = original.read(name)
                if name == 'xl/worksheets/sheet1.xml':
                    row = '<row r="9"><c r="B9" t="inlineStr"><is><t>30 de novembro de 2026 08:00 hs.</t></is></c><c r="F9"><v>99</v></c></row>'
                    raw = raw.replace(b'</sheetData>', row.encode() + b'</sheetData>')
                result.writestr(name, raw)
        data = self.build(target.getvalue())
        self.assertEqual(data['meta']['period']['dateFrom'], '2026-11-30')
        self.assertEqual(data['meta']['offlineImport']['unallocatedRevenue'], 99)
        self.assertEqual(data['kpis']['revenue'], 50)
        self.assertEqual([day['date'] for day in data['accountDailySeries']], ['2026-12-01', '2026-12-02'])

    def test_unknown_ads_are_null_in_every_output_level(self):
        data = self.build(sales_workbook())
        for row in [data['kpis'], *data['items'], *data['accountDailySeries']]:
            for field in ADS_FIELDS:
                self.assertIsNone(row[field], field)

    def test_bundles_use_only_proven_allocation_and_retain_unknown_lines(self):
        stamp = '1 de dezembro de 2026 09:00 hs.'
        rows = [
            (7,{1:'BUNDLE',2:stamp,6:'50',9:'Pacote de 2 produtos'}),
            (8,{1:'CHILD-A',2:stamp,3:'A',4:'MLB1',5:'2',7:'A',8:'20',10:'Sim'}),
            (9,{1:'CHILD-B',2:stamp,3:'B',4:'MLB2',5:'1',7:'B',8:'10',10:'Sim'}),
        ]
        data = self.build(sales_workbook(rows))
        self.assertEqual(data['kpis']['revenue'], 50)
        self.assertEqual(data['meta']['offlineImport']['reconciledBundleRows'], 1)
        self.assertTrue(all(row['revenue'] is None for row in data['orders']))
        rows[0][1][6] = '49'
        data = self.build(sales_workbook(rows))
        self.assertEqual(data['meta']['offlineImport']['unallocatedRevenue'], 49)
        self.assertEqual(data['meta']['offlineImport']['salesRowsWithoutRevenue'], 2)
        self.assertIsNone(data['kpis']['avgSalePrice'])
        self.assertIsNone(data['accountDailySeries'][0]['revenue'])
        self.assertTrue(all(row['salesRevenueComplete'] is False for row in data['items']))

    def test_duplicate_order_lines_count_unique_orders_not_units(self):
        stamp = '1 de dezembro de 2026 09:00 hs.'
        rows = [(7,{1:'ORDER',2:stamp,3:'A',4:'MLB1',5:'2',6:'0',7:'A',8:'0'}),
                (8,{1:'ORDER',2:stamp,3:'B',4:'MLB1',5:'1',6:'10',7:'B',8:'10'})]
        data = self.build(sales_workbook(rows))
        self.assertEqual(data['kpis']['orders'], 1)
        self.assertEqual(data['items'][0]['orders'], 1)
        self.assertEqual(data['kpis']['units'], 3)
        self.assertEqual(data['kpis']['revenue'], 10)
        self.assertTrue(data['items'][0]['skuIsReference'])
        self.assertEqual(data['items'][0]['abcCode'], 'A')
        self.assertEqual(data['orders'][0]['revenue'], 0)

    def test_account_daily_orders_deduplicate_across_products(self):
        stamp = '1 de dezembro de 2026 09:00 hs.'
        rows = [(7,{1:'ORDER',2:stamp,3:'A',4:'MLB1',5:'2',6:'40',7:'A',8:'20'}),
                (8,{1:'ORDER',2:stamp,3:'B',4:'MLB2',5:'1',6:'10',7:'B',8:'10'})]
        data = self.build(sales_workbook(rows))
        self.assertEqual(data['kpis']['orders'], 1)
        self.assertEqual(data['accountDailySeries'][0]['orders'], 1)

    def test_abc_does_not_classify_missing_revenue_as_zero_contribution(self):
        stamp = '1 de dezembro de 2026 09:00 hs.'
        rows = [(7,{1:'ONE',2:stamp,3:'A',4:'MLB1',5:'1',6:'10',7:'A',8:'10'}),
                (8,{1:'TWO',2:stamp,3:'B',4:'MLB2',5:'1',7:'B',8:'10'})]
        data = self.build(sales_workbook(rows))
        missing = next(item for item in data['items'] if item['code'] == 'MLB2')
        for field in ('abcCode', 'revenueShare', 'cumulativeShare'):
            self.assertIsNone(missing[field], field)

    def test_invalid_supplied_ads_never_silently_becomes_sales_only(self):
        with tempfile.TemporaryDirectory() as folder:
            sales = Path(folder) / 'sales.xlsx'
            ads = Path(folder) / 'ads.xlsx'
            sales.write_bytes(sales_workbook())
            ads.write_bytes(b'not an XLSX')
            with self.assertRaises(Exception):
                dashboard.build_data(sales, ads)

    def test_browser_abc_orders_unknown_ads_and_download(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest('Playwright is not installed')
        data = self.build(sales_workbook())
        data['orders'][0]['title'] = '</script><img src=x onerror="window.injected=true">'
        with sync_playwright() as runtime:
            browser = runtime.chromium.launch(headless=True)
            try:
                page = browser.new_page(accept_downloads=True)
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.set_content(dashboard.render_dashboard(data))
                self.assertEqual(page.locator('#productRows tr').count(), 2)
                self.assertEqual(page.locator('#ads').inner_text().count('Não informado'), 10)
                self.assertEqual(page.locator('#dailyChart rect').count(), 2)
                page.get_by_role('button', name='Curva ABC', exact=True).click()
                self.assertTrue(page.locator('#abc').is_visible())
                self.assertIn('MLB1', page.locator('#abcRows tr').first.inner_text())
                page.get_by_role('button', name='Pedidos', exact=True).click()
                page.locator('#orderSearch').fill('ORDER-A')
                self.assertEqual(page.locator('#orderRows tr').count(), 1)
                self.assertIn('</script><img', page.locator('#orderRows').inner_text())
                self.assertIsNone(page.evaluate('window.injected'))
                self.assertEqual(page.locator('#orders img').count(), 0)
                with page.expect_download() as download:
                    page.get_by_role('button', name='Baixar HTML com dados').click()
                self.assertEqual(download.value.suggested_filename, 'dashboard-somente-vendas.html')
                self.assertEqual(errors, [])
            finally:
                browser.close()

    def test_sales_only_renderer_exposes_abc_orders_and_unknown_ads(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'sales.xlsx';path.write_bytes(sales_workbook())
            data=dashboard.build_data(path,None)
        html=dashboard.render_dashboard(data)
        self.assertIn('Somente vendas',html)
        self.assertIn('Publicidade não enviada',html)
        self.assertIn('Curva ABC',html)
        self.assertIn('ORDER-A',html)
        self.assertIn('Não informado',html)
        self.assertNotIn('Conhecer modo online',html)
        self.assertNotIn('Oportunidade para anunciar',html)

    def test_sales_file_alone_keeps_sales_and_ads_unknown(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'sales.xlsx';path.write_bytes(sales_workbook())
            data=dashboard.build_data(path,None)
        self.assertTrue(data['meta']['salesOnly'])
        self.assertFalse(data['meta']['adsProvided'])
        self.assertEqual(data['kpis']['revenue'],50)
        self.assertEqual(data['kpis']['units'],3)
        self.assertEqual(data['kpis']['orders'],2)
        for field in ('investment','adsRevenue','organicRevenue','roas','tacos','cpc','ctr','cvr'):
            self.assertIsNone(data['kpis'][field],field)
            self.assertTrue(all(row[field] is None for row in data['items']),field)
        self.assertEqual(data['meta']['period']['dateFrom'],'2026-12-01')
        self.assertEqual(data['meta']['period']['dateTo'],'2026-12-02')

