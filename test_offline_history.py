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
        script += '\nconst safe=String, detailKey=()=>"x", itemDailyPending=()=>false, IS_OFFLINE=true;'
        script += '\nconst item=' + json.dumps(item) + ';const group={children:[item,item]};'
        script += '''
const rows=dailySeriesFor(group), day=rows.find(r=>r.date==='2026-11-25');
if(day.units!==2 || day.orders!==1 || chartMetricAvailable(day,'investment')) throw Error('aggregation');
const weekly=performance7dInline(group);
if(!weekly.includes('Vendas 7d: <b>1</b>') || weekly.includes('Vendas 7d (XLSX)') || weekly.includes('<span>Visitas:') || weekly.includes('<span>Conversão:')) throw Error('weekly');
const zero={...item,performance7d:{...item.performance7d,sales:{previous:0,current:0,complete:true}}};
if(performance7dInline(zero)!=='') throw Error('unremarkable zero');
const drop={...item,performance7d:{...item.performance7d,sales:{previous:1,current:0,complete:true}}};
if(!performance7dInline(drop).includes('▼ 100%')) throw Error('meaningful drop');
const modal=dailyChartBlock(group);
if(!modal.includes('Desempenho diario do produto — XLSX') || modal.includes('data-chart-metric="investment"')) throw Error('modal');
'''
        result = subprocess.run(['node', '-'], input=script, capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_missing_revenue_breaks_only_its_own_day_and_keeps_other_line_segments(self):
        missing = self.read([("a", "23 de novembro de 2026 09:00 hs.", "1", "")],
                            start="2026-11-21", end="2026-11-25")
        present = self.read([("b", "22 de novembro de 2026 09:00 hs.", "1", "10"),
                             ("c", "23 de novembro de 2026 10:00 hs.", "1", "20"),
                             ("d", "24 de novembro de 2026 09:00 hs.", "1", "30")],
                            start="2026-11-21", end="2026-11-25")
        rows = account_series([missing, present])
        day = next(row for row in rows if row["date"] == "2026-11-23")
        self.assertEqual(day["units"], 2)
        self.assertIsNone(day["revenue"])
        page = dashboard.render_dashboard({"kpis": {}, "items": [missing, present],
            "meta": {"period": {"dateFrom": "2026-11-21", "dateTo": "2026-11-25"}},
            "accountDailySeries": rows})
        def function(start, end):
            return page[page.index('    function ' + start):page.index('    function ' + end)]
        script = 'const DATA={}; const brl=String, pct=String, num=String, safe=String, periodComparisonInline=()=>"";\n'
        script += function('chartDateLabel', 'campaignConfigFor')
        script += function('smoothChartPath', 'showDailyTooltip')
        script += '\nconst rows=' + json.dumps(rows) + ';\n'
        script += '''
const summary={textContent:''}, canvas={innerHTML:''}, comparison={innerHTML:'',textContent:''};
const root={dataset:{chartSeries:encodeURIComponent(JSON.stringify(rows)),targetRoas:'',campaignBudget:''},
  querySelector:selector=>selector==='.chart-summary'?summary:selector==='.chart-canvas'?canvas:comparison,
  querySelectorAll:()=>[]};
renderDailyMetric(root,'revenue');
const line=canvas.innerHTML.match(/<path d="([^"]*)" fill="none" stroke="#7f56d9"/);
if(!line || (line[1].match(/M /g)||[]).length!==2 || !summary.textContent.includes('N/D nao e zero')) throw Error('missing day must not erase valid segments');
if(canvas.innerHTML.includes('NaN') || canvas.innerHTML.includes('chart-average-line') || canvas.innerHTML.split('>N/D</text>').length!==2 || canvas.innerHTML.includes('>*</text>')) throw Error('unknown revenue was used as zero');
'''
        result = subprocess.run(['node', '-e', script], capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_offline_price_excludes_online_snapshot_disclaimer(self):
        page = dashboard.render_dashboard({"kpis": {}, "items": [], "meta": {}})
        self.assertEqual(page.count("IS_OFFLINE ? '' : '<div class=\"muted\">preço no snapshot Ads; não é consulta da promoção ativa</div>'"), 2)
        self.assertIn("IS_OFFLINE ? '' : `<div class=\"muted\">", page)


if __name__ == "__main__":
    unittest.main()
