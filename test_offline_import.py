"""Offline XLSX import boundaries: no invented revenue, SKU or period."""

import unittest
from unittest.mock import patch

import gerar_dashboard_ads_ml as dashboard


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

    def test_ads_only_spend_is_in_account_investment(self):
        ads_rows = [
            (2, {1: "Desde", 2: "Até", 3: "Campanha", 4: "Título do anúncio patrocinado", 5: "Código do anúncio", 6: "Status", 7: "Impressões", 8: "Cliques", 12: "Receita", 13: "Investimento", 18: "Vendas por publicidade", 19: "Receita por vendas diretas", 20: "Receita por vendas indiretas"}),
            (3, {1: "01-nov-2026", 2: "01-dez-2026", 3: "Campanha", 4: "Produto", 5: "MLB123", 6: "Ativo", 7: "1000", 8: "10", 12: "0", 13: "9.37", 18: "0", 19: "0", 20: "0"}),
        ]
        with patch.object(dashboard, "find_sheet_name", return_value="Relatório Anúncios patrocinados"), patch.object(dashboard, "detect_client_name", return_value=""), patch.object(dashboard, "has_sheet", return_value=False), patch.object(dashboard, "read_raw_sales", return_value={}), patch.object(dashboard, "read_sheet", return_value=ads_rows):
            data = dashboard.build_data("sales", "ads")
        self.assertAlmostEqual(data["kpis"]["investment"], 9.37)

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
