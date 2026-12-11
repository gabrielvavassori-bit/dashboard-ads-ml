"""Cross-checkout contract proof; synthetic SQLite only, no app import/network.

Run with AGENTE_ML_SOURCE pointing to the producer checkout.
CI in each repository independently protects its side of this contract.
"""
import importlib.util
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from datetime import date, timedelta

from test_listing_performance_units import ListingUnitsTests


class PersistedListingContractTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get('AGENTE_ML_SOURCE'), 'cross-checkout source not configured')
    def test_persisted_daily_facts_group_and_render_then_late_update(self):
        source = Path(os.environ['AGENTE_ML_SOURCE']) / 'dash_ads_operational.py'
        spec = importlib.util.spec_from_file_location('producer_operational', source)
        producer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(producer)
        renderer = ListingUnitsTests()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'facts.db'
            db = sqlite3.connect(path)
            try:
                db.execute('CREATE TABLE dash_ads_sales_daily(client_id,item_id,snapshot_date,orders_count,units_total,verification,observed_at)')
                for n in range(14):
                    day = (date(2026, 11, 27) + timedelta(days=n)).isoformat()
                    for code in ('MLB1', 'MLB2'):
                        db.execute('INSERT INTO dash_ads_sales_daily VALUES(?,?,?,?,?,?,?)',
                                   ('demo', code, day, 2, 3 if n < 7 else 1, 'observed', '2026-12-11T09:00:00Z'))
                db.commit()
                before = path.read_bytes()
                def render():
                    data = producer.read_performance_7d(path, 'demo', date(2026, 12, 11))
                    rows = [{'code': code, 'sku': 'same-sku', 'userProductId': 'MLBU1',
                             'performance7d': {**{k:v for k,v in data.items() if k != 'items'}, **value}}
                            for code, value in data['items'].items()]
                    return renderer.render_metrics({'children': rows + [rows[0]]})
                html = render()
                self.assertIn('Pedidos 7d: <b>28</b>', html)
                self.assertIn('Peças 7d: <b>14</b>', html)
                self.assertIn('▼ 66,7%', html)
                self.assertIn('<td>10/12/2026</td><td>4</td><td>2</td>', html)
                self.assertIn('2 condição(ões)', html)
                self.assertEqual(path.read_bytes(), before)
                # A collector may revise a persisted day after a cancellation;
                # the read contract does not reinterpret that sale status.
                db.execute("UPDATE dash_ads_sales_daily SET orders_count=0,units_total=0 WHERE item_id='MLB1' AND snapshot_date='2026-12-10'")
                db.commit()
                html = render()
                self.assertIn('Pedidos 7d: <b>26</b>', html)
                self.assertIn('Peças 7d: <b>13</b>', html)
                self.assertIn('critérios de cancelamento/devolução', html)
                db.execute("UPDATE dash_ads_sales_daily SET units_total=NULL WHERE item_id='MLB1' AND snapshot_date='2026-12-10'")
                db.commit()
                html = render()
                self.assertIn('Pedidos 7d: <b>26</b>', html)
                self.assertIn('Peças 7d: <b>N/D</b>', html)
                self.assertIn('<td>10/12/2026</td><td>2</td><td>N/D</td>', html)
            finally:
                db.close()
