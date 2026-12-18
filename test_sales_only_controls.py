"""User-visible offline controls; actual XLSX import and browser output."""
import tempfile
import unittest
from pathlib import Path

import gerar_dashboard_ads_ml as dashboard
from test_sales_only import sales_workbook


class SalesOnlyControlsTests(unittest.TestCase):
    def setUp(self):
        from playwright.sync_api import sync_playwright
        self.runtime = sync_playwright().start()
        self.browser = self.runtime.chromium.launch(headless=True)
        self.page = self.browser.new_page()
        self.page.set_default_timeout(2000)
        self.errors = []
        self.page.on('pageerror', lambda error: self.errors.append(str(error)))

    def tearDown(self):
        self.browser.close()
        self.runtime.stop()

    def open_rows(self, rows=None):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'sales.xlsx'
            path.write_bytes(sales_workbook(rows))
            data = dashboard.build_data(path, None)
        self.page.set_content(dashboard.render_dashboard(data))

    def test_sort_any_product_column_and_filter_abc_without_reclassification(self):
        self.open_rows()
        header = self.page.get_by_role('button', name='Ordenar por Unidades', exact=True)
        header.click()
        self.assertIn('MLB1', self.page.locator('#productRows tr').first.inner_text())
        header.click()
        self.assertIn('MLB2', self.page.locator('#productRows tr').first.inner_text())
        self.page.get_by_label('Classe ABC').select_option('A')
        self.assertEqual(self.page.locator('#productRows tr').count(), 1)
        self.assertIn('MLB1', self.page.locator('#productRows').inner_text())
        self.page.get_by_role('button', name='Curva ABC', exact=True).click()
        self.assertEqual(self.page.locator('#abcRows tr').count(), 1)
        self.assertIn('MLB1', self.page.locator('#abcRows').inner_text())
        self.page.get_by_label('Classe ABC').select_option('C')
        self.assertIn('Nenhum registro', self.page.locator('#abcRows').inner_text())
        self.assertEqual(self.errors, [])

    def test_pagination_explains_single_page_and_changes_real_pages(self):
        stamp = '1 de dezembro de 2026 09:00 hs.'
        rows = [(index+7,{1:'O'+str(index),2:stamp,3:'S'+str(index),4:'MLB'+str(index),
                         5:'1',6:str(index+1),7:'Product '+str(index),8:str(index+1)}) for index in range(96)]
        self.open_rows(rows)
        self.assertEqual(self.page.locator('#productRows tr').count(), 50)
        self.page.locator('#productPager').get_by_role('button', name='Próxima').click()
        self.assertEqual(self.page.locator('#productRows tr').count(), 46)
        self.assertIn('51–96 de 96', self.page.locator('#productPager').inner_text())
        self.page.get_by_label('Registros por página').select_option('all')
        self.assertEqual(self.page.locator('#productRows tr').count(), 96)
        self.assertEqual(self.page.locator('#productPager button').count(), 0)
        self.page.get_by_label('Buscar produto').fill('does not exist')
        self.assertIn('0 registros', self.page.locator('#productPager').inner_text())

    def test_chart_metrics_tooltips_mean_and_product_filter(self):
        self.open_rows()
        self.page.get_by_label('Métrica do gráfico').select_option('units')
        self.assertIn('1,5', self.page.locator('#chartSummary').inner_text())
        self.page.locator('#dailyChart .day-bar').first.hover()
        self.assertIn('Unidades: 2', self.page.locator('#chartTooltip').inner_text())
        self.assertEqual(self.page.locator('#dailyChart .period-mean').count(), 1)
        self.page.get_by_label('Classe ABC').select_option('A')
        self.assertIn('1 anúncio', self.page.locator('#chartSummary').inner_text())
        self.assertEqual(self.page.locator('#dailyChart .day-bar').count(), 1)
        self.page.get_by_label('Métrica do gráfico').select_option('ticket')
        self.assertIn('40,00', self.page.locator('#chartSummary').inner_text())
        self.assertEqual(self.errors, [])

    def test_seven_day_mean_respects_gaps_and_weighted_ticket(self):
        rows = [(index+7,{1:'O'+str(index),2:str(index+1)+' de dezembro de 2026 09:00 hs.',
                         3:'A',4:'MLB1',5:'1',6:str((index+1)*10),7:'A',8:str((index+1)*10)}) for index in range(8)]
        self.open_rows(rows)
        self.assertEqual(self.page.locator('#dailyChart .rolling-point').count(), 2)
        self.page.locator('#dailyChart .day-bar').last.focus()
        self.assertIn('50,00', self.page.locator('#chartTooltip').inner_text())
        self.page.get_by_label('Gráfico de', exact=True).fill('2026-12-02')
        self.page.get_by_label('Gráfico de', exact=True).dispatch_event('change')
        self.assertIn('50,00', self.page.locator('#chartSummary').inner_text())
        self.assertEqual(self.page.locator('#dailyChart .rolling-point').count(), 1)
        self.open_rows(rows[:3] + rows[4:])
        self.assertEqual(self.page.locator('#dailyChart .rolling-point').count(), 0)
        self.assertEqual(self.page.locator('#dailyChart .day-gap').count(), 1)
        # One two-unit order: unit price 20, ticket 40; neither may be confused.
        self.open_rows()
        self.page.get_by_label('Classe ABC').select_option('A')
        self.page.get_by_label('Métrica do gráfico').select_option('price')
        self.assertIn('20,00', self.page.locator('#chartSummary').inner_text())
        self.page.get_by_label('Métrica do gráfico').select_option('ticket')
        self.assertIn('40,00', self.page.locator('#chartSummary').inner_text())

    def test_exported_html_reopens_with_single_controls_and_sorting(self):
        self.open_rows()
        with self.page.expect_download() as download:
            self.page.get_by_role('button', name='Baixar HTML com dados').click()
        exported = Path(download.value.path()).read_text(encoding='utf-8')
        self.page.set_content(exported)
        self.assertEqual(self.page.locator('#chartControlsScope').count(), 1)
        self.assertEqual(self.page.locator('#chartMetric').count(), 1)
        self.page.get_by_role('button', name='Ordenar por Ticket médio por pedido', exact=True).click()
        self.assertIn('MLB1', self.page.locator('#productRows tr').first.inner_text())
        self.assertEqual(self.errors, [])

    def test_unknown_ad_flag_stays_last_in_both_sort_directions(self):
        rows = [(7,{1:'KNOWN',2:'1 de dezembro de 2026 09:00 hs.',3:'A',4:'MLB1',5:'1',6:'10',7:'A',8:'10',11:'Sim'}),
                (8,{1:'UNKNOWN',2:'2 de dezembro de 2026 09:00 hs.',3:'B',4:'MLB2',5:'1',6:'10',7:'B',8:'10'})]
        self.open_rows(rows)
        self.page.get_by_role('button', name='Pedidos', exact=True).click()
        control = self.page.get_by_role('button', name='Ordenar por Marcada como publicidade no XLSX', exact=True)
        for _ in range(2):
            control.click()
            self.assertEqual(self.page.locator('#orderRows tr').first.locator('td').first.inner_text(), 'KNOWN')
