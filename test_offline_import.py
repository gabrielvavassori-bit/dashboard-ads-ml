"""Offline XLSX import boundaries: no invented revenue, SKU or period."""

import unittest
from unittest.mock import patch

import gerar_dashboard_ads_ml as dashboard
from offline_history import account_series


class OfflineImportTests(unittest.TestCase):
    def test_raw_sales_preserves_reported_zero_and_marks_multi_sku_mlb(self):
        headers = {
            2: "Data da venda",
            8: "Unidades",
            9: "Receita por produtos (BRL)",
            23: "SKU",
            24: "# de anúncio",
            26: "Título do anúncio",
            28: "Preço unitário de venda do anúncio (BRL)",
        }
        rows = [
            (6, headers),
            (7, {2: "1 de dezembro de 2026 09:00 hs.", 8: "1", 9: "0", 23: "SKU-A", 24: "MLB123", 26: "Produto", 28: "69.90"}),
            (8, {2: "1 de dezembro de 2026 10:00 hs.", 8: "1", 9: "29.90", 23: "SKU-B", 24: "MLB123", 26: "Produto", 28: "29.90"}),
        ]
        with patch.object(dashboard, "read_sheet", return_value=rows):
            sales = dashboard.read_raw_sales("unused")
        self.assertEqual(sales["MLB123"]["productRevenue"], 29.90)
        self.assertEqual(sales["MLB123"]["units"], 2)
        self.assertTrue(sales["MLB123"]["skuIsReference"])
        self.assertEqual(sales["MLB123"]["sourceSkuCount"], 2)

    def test_raw_sales_excludes_rows_after_ads_period_and_requires_headers(self):
        headers = {
            1: "SKU", 2: "# de anúncio", 3: "Data de venda", 4: "Unidades",
            5: "Receita por produtos (BRL)", 6: "Título do anúncio",
            7: "Preço unitário de venda do anúncio (BRL)",
        }
        rows = [
            (6, headers),
            (7, {1: "A", 2: "MLB123", 3: "1 de dezembro de 2026 09:00 hs.", 4: "1", 5: "10", 6: "Produto", 7: "10"}),
            (8, {1: "A", 2: "MLB123", 3: "2 de dezembro de 2026 09:00 hs.", 4: "1", 5: "20", 6: "Produto", 7: "20"}),
        ]
        audit = {}
        with patch.object(dashboard, "read_sheet", return_value=rows):
            sales = dashboard.read_raw_sales("unused", date_to="2026-12-01", audit=audit)
        self.assertEqual(sales["MLB123"]["productRevenue"], 10)
        self.assertEqual(audit["excludedAfterAdsPeriod"], 1)
        with patch.object(dashboard, "read_sheet", return_value=[(6, {1: "SKU"})]):
            with self.assertRaisesRegex(ValueError, "Coluna obrigatoria"):
                dashboard.read_raw_sales("unused")

    def test_raw_sales_uses_both_limits_of_ads_window(self):
        headers = {
            1: "SKU", 2: "# de anúncio", 3: "Data de venda", 4: "Unidades",
            5: "Receita por produtos (BRL)", 6: "Título do anúncio",
            7: "Preço unitário de venda do anúncio (BRL)",
        }
        rows = [
            (6, headers),
            (7, {1: "A", 2: "MLB123", 3: "31 de outubro de 2026 09:00 hs.", 4: "1", 5: "10", 6: "Produto", 7: "10"}),
            (8, {1: "A", 2: "MLB123", 3: "1 de novembro de 2026 09:00 hs.", 4: "1", 5: "20", 6: "Produto", 7: "20"}),
            (9, {1: "A", 2: "MLB123", 3: "2 de dezembro de 2026 09:00 hs.", 4: "1", 5: "30", 6: "Produto", 7: "30"}),
        ]
        audit = {}
        with patch.object(dashboard, "read_sheet", return_value=rows):
            sales = dashboard.read_raw_sales("unused", date_from="2026-11-01", date_to="2026-12-01", audit=audit)
        self.assertEqual(sales["MLB123"]["productRevenue"], 20)
        self.assertEqual(audit["excludedBeforeAdsPeriod"], 1)
        self.assertEqual(audit["excludedAfterAdsPeriod"], 1)

    def test_bundle_revenue_without_mlb_is_not_invented_for_child_listings(self):
        headers = {
            1: "SKU", 2: "# de anúncio", 3: "Data de venda", 4: "Unidades",
            5: "Receita por produtos (BRL)", 6: "Título do anúncio",
            7: "Preço unitário de venda do anúncio (BRL)",
        }
        rows = [
            (6, headers),
            (7, {3: "1 de dezembro de 2026 09:00 hs.", 5: "99.80", 6: "Pacote"}),
            (8, {1: "A", 2: "MLB1", 3: "1 de dezembro de 2026 09:00 hs.", 4: "1", 5: "", 6: "Filho A", 7: "49.90"}),
            (9, {1: "B", 2: "MLB2", 3: "1 de dezembro de 2026 09:00 hs.", 4: "1", 5: "", 6: "Filho B", 7: "49.90"}),
        ]
        audit = {}
        with patch.object(dashboard, "read_sheet", return_value=rows):
            sales = dashboard.read_raw_sales("unused", date_from="2026-12-01", date_to="2026-12-01", audit=audit)
        self.assertEqual(audit["unallocatedRevenue"], 99.80)
        self.assertEqual(audit["salesRowsWithoutRevenue"], 2)
        self.assertEqual(sum(item["productRevenue"] for item in sales.values()), 0)
        self.assertTrue(all(item["salesCoverageComplete"] is False for item in sales.values()))

    def test_matching_bundle_total_allocates_reported_item_prices_once(self):
        headers = {
            1: "N.º de venda", 2: "Data de venda", 4: "Estado",
            6: "Pacote de diversos produtos", 8: "Unidades",
            9: "Receita por produtos (BRL)", 23: "SKU", 24: "# de anúncio",
            26: "Título do anúncio", 28: "Preço unitário de venda do anúncio (BRL)",
        }
        date = "23 de novembro de 2026 16:34 hs."
        rows = [
            (6, headers),
            (50, {1: "package", 2: date, 4: "Pacote de 2 produtos", 9: "99.8"}),
            (51, {1: "item-a", 2: date, 6: "Sim", 8: "1", 9: "", 23: "A", 24: "MLB1", 26: "A", 28: "69.9"}),
            (52, {1: "item-b", 2: date, 6: "Sim", 8: "1", 9: "", 23: "B", 24: "MLB2", 26: "B", 28: "29.9"}),
        ]
        audit = {}
        with patch.object(dashboard, "read_sheet", return_value=rows):
            sales = dashboard.read_raw_sales("unused", date_from="2026-11-23", date_to="2026-11-23", audit=audit)
        self.assertAlmostEqual(sales["MLB1"]["productRevenue"], 69.9)
        self.assertAlmostEqual(sales["MLB2"]["productRevenue"], 29.9)
        self.assertEqual(audit["unallocatedRevenue"], 0)
        self.assertEqual(audit["salesRowsWithoutRevenue"], 0)
        day = account_series(sales.values())[0]
        self.assertAlmostEqual(day["revenue"], 99.8)
        self.assertEqual(day["units"], 2)
        self.assertEqual(day["orders"], 2)

    def test_bundle_total_mismatch_stays_unallocated(self):
        headers = {
            1: "N.º de venda", 2: "Data de venda", 4: "Estado",
            6: "Pacote de diversos produtos", 8: "Unidades",
            9: "Receita por produtos (BRL)", 23: "SKU", 24: "# de anúncio",
            26: "Título do anúncio", 28: "Preço unitário de venda do anúncio (BRL)",
        }
        date = "23 de novembro de 2026 16:34 hs."
        rows = [
            (6, headers),
            (50, {1: "package", 2: date, 4: "Pacote de 2 produtos", 9: "90"}),
            (51, {1: "item-a", 2: date, 6: "Sim", 8: "1", 9: "", 23: "A", 24: "MLB1", 26: "A", 28: "69.9"}),
            (52, {1: "item-b", 2: date, 6: "Sim", 8: "1", 9: "", 23: "B", 24: "MLB2", 26: "B", 28: "29.9"}),
        ]
        audit = {}
        with patch.object(dashboard, "read_sheet", return_value=rows):
            sales = dashboard.read_raw_sales("unused", date_from="2026-11-23", date_to="2026-11-23", audit=audit)
        self.assertEqual(audit["unallocatedRevenue"], 90)
        self.assertEqual(audit["salesRowsWithoutRevenue"], 2)
        self.assertTrue(all(not item["salesCoverageComplete"] for item in sales.values()))

    def test_ctr_ads_low_requires_1000_complete_impressions_and_under_three_percent(self):
        headers = {
            1: "Desde", 2: "Até", 3: "Campanha", 4: "Título do anúncio patrocinado",
            5: "Código do anúncio", 6: "Status", 7: "Impressões", 8: "Cliques",
            12: "Receita", 13: "Investimento", 18: "Vendas por publicidade",
            19: "Receita por vendas diretas", 20: "Receita por vendas indiretas",
        }
        def ads_row(code, impressions, clicks, campaign="Campanha"):
            return {
                1: "01-nov-2026", 2: "01-dez-2026", 3: campaign,
                4: "Produto", 5: code, 6: "Ativo", 7: impressions, 8: clicks,
                12: "0", 13: "1", 18: "0", 19: "0", 20: "0",
            }
        rows = [
            (2, headers),
            (3, ads_row("MLB999", "999", "0")),
            (4, ads_row("MLBLOW", "1000", "29")),
            (5, ads_row("MLBEQUAL", "1000", "30")),
            (6, ads_row("MLBMISSING", "", "0")),
            (7, ads_row("MLBMULTI", "1000", "10", "A")),
            (8, ads_row("MLBMULTI", "", "0", "B")),
        ]
        with patch.object(dashboard, "find_sheet_name", return_value="Relatório Anúncios patrocinados"), patch.object(dashboard, "detect_client_name", return_value=""), patch.object(dashboard, "has_sheet", return_value=False), patch.object(dashboard, "read_raw_sales", return_value={}), patch.object(dashboard, "read_sheet", return_value=rows):
            data = dashboard.build_data("sales", "ads")
        items = {item["code"]: item for item in data["items"]}
        self.assertEqual([item["code"] for item in data["offlineDiagnostics"]["lowCtrAds"]], ["MLBLOW"])
        self.assertFalse(items["MLBMISSING"]["adsCtrAvailable"])
        self.assertFalse(items["MLBMULTI"]["adsCtrAvailable"])
        self.assertTrue(items["MLBEQUAL"]["adsCtrAvailable"])
        self.assertEqual(data["offlineDiagnostics"]["unavailableCtrAds"], 2)

    def test_ads_periods_must_match_before_aggregating(self):
        rows = [(3, {1: "01-nov-2026", 2: "01-dez-2026", 5: "MLB1"}),
                (4, {1: "01-nov-2026", 2: "30-nov-2026", 5: "MLB2"})]
        with self.assertRaisesRegex(ValueError, "periodos diferentes"):
            dashboard.validate_ads_period_rows(rows, dashboard.detect_ads_period(rows))

    def test_ads_only_spend_is_in_account_investment(self):
        ads_rows = [
            (2, {1: "Desde", 2: "Até", 3: "Campanha", 4: "Título do anúncio patrocinado", 5: "Código do anúncio", 6: "Status", 7: "Impressões", 8: "Cliques", 12: "Receita", 13: "Investimento", 18: "Vendas por publicidade", 19: "Receita por vendas diretas", 20: "Receita por vendas indiretas"}),
            (3, {1: "01-nov-2026", 2: "01-dez-2026", 3: "Campanha", 4: "Produto", 5: "MLB123", 6: "Ativo", 7: "1000", 8: "10", 12: "0", 13: "9.37", 18: "0", 19: "0", 20: "0"}),
        ]
        with patch.object(dashboard, "find_sheet_name", return_value="Relatório Anúncios patrocinados"), patch.object(dashboard, "detect_client_name", return_value=""), patch.object(dashboard, "has_sheet", return_value=False), patch.object(dashboard, "read_raw_sales", return_value={}), patch.object(dashboard, "read_sheet", return_value=ads_rows):
            data = dashboard.build_data("sales", "ads")
        self.assertAlmostEqual(data["kpis"]["investment"], 9.37)

    def test_two_ads_campaign_rows_do_not_duplicate_one_sale(self):
        sales_rows = [
            (6, {1: "SKU", 2: "# de anúncio", 3: "Data de venda", 4: "Unidades",
                 5: "Receita por produtos (BRL)", 6: "Título do anúncio",
                 7: "Preço unitário de venda do anúncio (BRL)"}),
            (7, {1: "A", 2: "MLB123", 3: "1 de dezembro de 2026 09:00 hs.",
                 4: "1", 5: "100", 6: "Produto", 7: "100"}),
        ]
        ads_rows = [
            (2, {1: "Desde", 2: "Até", 3: "Campanha", 4: "Título do anúncio patrocinado",
                 5: "Código do anúncio", 6: "Status", 7: "Impressões", 8: "Cliques",
                 12: "Receita", 13: "Investimento", 18: "Vendas por publicidade",
                 19: "Receita por vendas diretas", 20: "Receita por vendas indiretas"}),
            (3, {1: "01-nov-2026", 2: "01-dez-2026", 3: "A", 4: "Produto", 5: "MLB123",
                 6: "Ativo", 7: "500", 8: "10", 12: "20", 13: "5", 18: "1", 19: "20", 20: "0"}),
            (4, {1: "01-nov-2026", 2: "01-dez-2026", 3: "B", 4: "Produto", 5: "MLB123",
                 6: "Ativo", 7: "500", 8: "10", 12: "30", 13: "7", 18: "1", 19: "30", 20: "0"}),
        ]
        def sheet(_file, name):
            return sales_rows if name == "Vendas BR" else ads_rows
        with patch.object(dashboard, "find_sheet_name", return_value="Relatório Anúncios patrocinados"), patch.object(dashboard, "detect_client_name", return_value=""), patch.object(dashboard, "has_sheet", return_value=False), patch.object(dashboard, "read_sheet", side_effect=sheet):
            data = dashboard.build_data("sales", "ads")
        self.assertEqual(len(data["items"]), 1)
        self.assertEqual(data["items"][0]["productRevenue"], 100)
        self.assertEqual(data["items"][0]["investment"], 12)
        self.assertEqual(data["items"][0]["impressions"], 1000)
        self.assertEqual(data["kpis"]["revenue"], 100)

    def test_ads_column_shift_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "Coluna 3"):
            dashboard.validate_ads_columns([(2, {5: "Outra coluna"})])

    def test_offline_banner_discloses_period_and_excluded_sales(self):
        data = {
            "kpis": {},
            "meta": {
                "period": {"dateFrom": "2026-11-01", "dateTo": "2026-12-01"},
                "offlineImport": {"excludedAfterAdsPeriod": 3},
            },
            "items": [],
        }
        html = dashboard.render_dashboard(data)
        self.assertIn("Vendas após o fim dessa janela ignoradas: 3", html)
        self.assertIn("não há atualização ao vivo", html)


if __name__ == "__main__":
    unittest.main()
