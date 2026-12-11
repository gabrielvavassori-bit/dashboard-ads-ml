import json
import subprocess
import unittest
from gerar_dashboard_ads_ml import render_dashboard


class ListingUnitsTests(unittest.TestCase):
    def render_metrics(self, rows):
        html = render_dashboard({'items': [], 'meta': {}})
        fn = 'function performance7dInline(source)' + html.split('function performance7dInline(source)', 1)[1].split('let metricsFloat =', 1)[0]
        script = fn + '\nconsole.log(JSON.stringify(performance7dInline(' + json.dumps(rows) + ')));'
        return json.loads(subprocess.run(['node', '-e', script], capture_output=True, text=True, encoding='utf-8', check=True).stdout)

    def item(self, code='MLB1', current=127, previous=124, units=147, prior_units=166):
        return {'code': code, 'familyId': 'F1', 'userProductId': 'MLBU1', 'performance7d': {
            'date_from': '2026-11-27', 'previous_to': '2026-12-03', 'current_from': '2026-12-04', 'date_to': '2026-12-10',
            'sales': {'complete': True, 'current': current, 'previous': previous},
            'units': {'complete': True, 'current': units, 'previous': prior_units},
            'visits': {'complete': True, 'current': 1266, 'previous': 996}}}

    def test_orders_and_units_different_trends_scope_dates_visible_without_hover(self):
        row = self.item()
        html = self.render_metrics([row, row])
        self.assertIn('Pedidos 7d: <b>127</b>', html)
        self.assertIn('▲ 2,4%', html)
        self.assertIn('Peças 7d: <b>147</b>', html)
        self.assertIn('▼ 11,4%', html)
        self.assertNotIn('metrics-7d-scope', html)
        self.assertNotIn('<summary>Datas, condições e fonte</summary>', html)
        self.assertIn('04/12/2026 a 10/12/2026', html)
        self.assertIn('Independente do filtro geral', html)
        from urllib.parse import unquote
        self.assertIn('1 condição(ões)', unquote(html))
        self.assertIn('MLBU1', unquote(html))

    def test_four_conditions_dedupe_and_legacy_units_never_become_orders(self):
        rows = [self.item('A',78,96,78,96), self.item('B',6,2,6,2),
                self.item('C',2,0,2,0), self.item('D',3,0,3,0)]
        html = self.render_metrics({'children': rows + [rows[0]]})
        self.assertIn('Peças 7d: <b>89</b>', html)
        self.assertIn('▼ 9,2%', html)
        del rows[0]['performance7d']['units']
        html = self.render_metrics(rows)
        self.assertIn('Pedidos 7d: <b>89</b>', html)
        self.assertIn('Peças 7d: <b>N/D</b>', html)

    def test_mixed_windows_and_negative_units_are_not_accepted(self):
        rows = [self.item('A'), self.item('B')]
        rows[1]['performance7d']['previous_to'] = '2026-12-02'
        self.assertIn('Pedidos 7d: <b>N/D</b>', self.render_metrics(rows))
        row = self.item()
        row['performance7d']['units']['current'] = -1
        self.assertIn('Peças 7d: <b>N/D</b>', self.render_metrics([row]))

    def test_scope_escapes_untrusted_listing_metadata(self):
        row = self.item('<img src=x onerror=alert(1)>')
        html = self.render_metrics(row)
        self.assertNotIn('<img src=x', html)
        from urllib.parse import unquote
        self.assertIn('&lt;img', unquote(html))
