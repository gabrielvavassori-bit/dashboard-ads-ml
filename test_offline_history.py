"""Offline history is a dated observation of the upload, never API coverage."""
import unittest
import json
import subprocess
from unittest.mock import patch

import gerar_dashboard_ads_ml as dashboard
from offline_history import account_series


class OfflineHistoryTests(unittest.TestCase):
    def read(self, rows, start="2026-11-01", end="2026-12-01"):
        header = {1: "N.º de venda", 2: "Data de venda", 3: "SKU",
                  4: "# de anúncio", 5: "Unidades", 6: "Receita por produtos (BRL)",
                  7: "Título do anúncio", 8: "Preço unitário de venda do anúncio (BRL)"}
        with patch.object(dashboard, "read_sheet", return_value=[(6, header)] + [
                (n, {1: order, 2: date, 3: "SKU", 4: "MLB1", 5: units,
                     6: revenue, 7: "Produto", 8: "10"})
                for n, (order, date, units, revenue) in enumerate(rows, 7)]):
            return dashboard.read_raw_sales("unused", date_from=start, date_to=end)["MLB1"]

    def test_weekly_window_uses_file_cutoff_and_unique_orders_per_listing(self):
        item = self.read([
            ("a", "18 de novembro de 2026 09:00 hs.", "1", "10"),
            ("b", "25 de novembro de 2026 09:00 hs.", "2", "20"),
            ("b", "25 de novembro de 2026 10:00 hs.", "1", "10"),
            ("c", "2 de dezembro de 2026 09:00 hs.", "8", "80"),
        ])
        perf = item["performance7d"]
        self.assertEqual((perf["date_from"], perf["previous_to"], perf["current_from"], perf["date_to"]),
                         ("2026-11-18", "2026-11-24", "2026-11-25", "2026-12-01"))
        self.assertEqual(perf["sales"]["current"], 1)
        self.assertEqual(perf["sales"]["previous"], 1)
        self.assertFalse(perf["visits"]["complete"])
        self.assertNotIn("orderIds", item)
        self.assertEqual(len(item["dailySeries"]), 31)

    def test_missing_revenue_does_not_become_a_daily_zero(self):
        item = self.read([("a", "25 de novembro de 2026 09:00 hs.", "2", "")])
        day = next(d for d in item["dailySeries"] if d["date"] == "2026-11-25")
        self.assertFalse(day["availableMetrics"]["revenue"])
        self.assertTrue(day["availableMetrics"]["units"])
        self.assertFalse(day["availableMetrics"]["investment"])
        self.assertFalse(day["availableMetrics"]["visits"])
        self.assertTrue(day["partial"])

    def test_short_window_or_missing_order_ids_cannot_claim_a_weekly_order_comparison(self):
        for start, order in [("2026-11-28", "a"), ("2026-11-01", "")]:
            with self.subTest(start=start, order=order):
                item = self.read([(order, "29 de novembro de 2026 09:00 hs.", "1", "10")], start=start)
                self.assertFalse(item["performance7d"]["sales"]["complete"])

    def test_account_keeps_missing_revenue_unknown_without_hiding_units(self):
        a = self.read([("a", "25 de novembro de 2026 09:00 hs.", "2", "")])
        b = self.read([("b", "25 de novembro de 2026 09:00 hs.", "1", "10")])
        row = next(r for r in account_series([a, b]) if r["date"] == "2026-11-25")
        self.assertIsNone(row["revenue"])
        self.assertFalse(row["availableMetrics"]["revenue"])
        self.assertEqual(row["units"], 3)
        self.assertFalse(row["availableMetrics"]["price"])

    def test_real_rendered_javascript_keeps_group_deduplication_and_offline_chart(self):
        item = self.read([("a", "25 de novembro de 2026 09:00 hs.", "2", "20")])
        page = dashboard.render_dashboard({"kpis": {}, "items": [item],
            "meta": {"period": {"dateFrom": "2026-11-01", "dateTo": "2026-12-01"}},
            "accountDailySeries": account_series([item])})
        self.assertIn('data-account-daily-chart', page)
        self.assertIn('Dias sem linhas', page)
        def function(start, end):
            return page[page.index('    function ' + start):page.index('    function ' + end)]
        script = 'const DATA=' + json.dumps({"meta": {"period": {"dateFrom": "2026-11-01", "dateTo": "2026-12-01"}}}) + ';\n'
        script += function('dailySeriesFor', 'chartDateLabel')
        script += function('chartMetricAvailable', 'renderDailyMetric')
        script += function('dailyChartBlock', 'shippingBadgeText')
        script += function('performance7dInline', 'hideMetricsFloat')
        script += '\nconst safe=String, detailKey=()=>"x", itemDailyPending=()=>false;'
        script += '\nconst item=' + json.dumps(item) + ';const group={children:[item,item]};'
        script += '''
const rows=dailySeriesFor(group), day=rows.find(r=>r.date==='2026-11-25');
if(day.units!==2 || day.orders!==1 || chartMetricAvailable(day,'investment')) throw Error('aggregation');
const weekly=performance7dInline(group);
if(!weekly.includes('Vendas 7d (XLSX): <b>1</b>') || !weekly.includes('Visitas: <b>N/D</b>') || !weekly.includes('Conversão: <b>N/D</b>')) throw Error('weekly');
const modal=dailyChartBlock(group);
if(!modal.includes('Desempenho diario do produto — XLSX') || modal.includes('data-chart-metric="investment"')) throw Error('modal');
'''
        subprocess.run(['node', '-e', script], check=True, capture_output=True, text=True, encoding='utf-8')


if __name__ == "__main__":
    unittest.main()
