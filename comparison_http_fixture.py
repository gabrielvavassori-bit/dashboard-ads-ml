"""Synthetic upstream HTTP service for certified-comparison integration tests."""
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse
from unittest.mock import patch

import app
from test_online_periods import complete_integrity_contract


def add_certified_account(agent, client, publication):
    """Clone synthetic wire data for a second independently scoped account."""
    def clone(value):
        return json.loads(json.dumps(value).replace(agent.client, client).replace("1" * 24, publication))
    selection = clone(agent.selection)
    agent.selections[(client, "")] = selection
    for key, payload in list(agent.responses.items()):
        if isinstance(key, str) and key.startswith("/internal/dash-ads/certified-comparison/"):
            agent.responses[(client, key.replace("1" * 24, publication))] = clone(payload)
    return selection


@contextmanager
def certified_agent(*, returns_available=False, visits_available=False):
    client = "cliente-continuity"
    seen = []
    selection = {
        "ok": True, "read_only": True, "client_id": client, "served_certified": True,
        "requested_ready": False, "state": "processing", "financial_values_included": False,
        "requested": {"primary": {"date_from": "2026-11-08", "date_to": "2026-12-07"},
                      "comparison": {"date_from": "2026-10-09", "date_to": "2026-11-07"}},
        "served": {"publication_id": "1" * 24,
                   "primary": {"date_from": "2026-11-07", "date_to": "2026-12-06", "generation": "old-primary"},
                   "comparison": {"date_from": "2026-10-08", "date_to": "2026-11-06", "generation": "old-comparison"}},
        "warning": "Dados de 07/12 em processamento. Exibindo dados certificados até 06/12.",
    }
    responses = {}
    selections = {(client, ""): selection}
    for role, revenue, investment in (("primary", 300, 30), ("comparison", 150, 15)):
        part = selection["served"][role]
        identity = dict(client_id=client, date_from=part["date_from"], date_to=part["date_to"],
                        cache_generation=part["generation"])
        payload = complete_integrity_contract(client, "123", part["date_from"], part["date_to"])
        payload.update(ok=True, read_only=True, client_id=client,
                       comparison_publication_id="1" * 24, comparison_role=role,
                       financial_daily_generation="1" * 24,
                       latest={**identity, "sales": {"complete": True}},
                       ads={**identity, "items": [{"item_id": "MLB1", "sku": "SYNTHETIC", "title": "Produto teste",
                                                  "cost": investment, "total_amount": 90, "direct_amount": 90,
                                                  "prints": 1000, "clicks": 100, "units_quantity": 3}]},
                       sales={**identity, "items": {"MLB1": {"revenue_total": revenue, "orders_count": 30, "units_total": 30}}},
                       campaigns={}, campaign_financial_available=False, status={**identity},
                       account_daily_series=[{
                           "date": (date.fromisoformat(part["date_from"]) + timedelta(days=n)).isoformat(),
                           "partial": False, "salesPresent": True, "adsPresent": True,
                           "orders": 1, "units": 1, "revenue": revenue / 30, "investment": investment / 30,
                           "adsRevenue": 3, "adsDirectRevenue": 3, "adsIndirectRevenue": 0,
                           "tacosBaseRevenue": revenue / 30, "price": revenue / 30,
                           "roas": 90 / investment, "tacos": investment / revenue,
                       } for n in range(30)])
        responses[f"/internal/dash-ads/certified-comparison/{'1' * 24}/{role}"] = payload
        if returns_available:
            responses[("/internal/dash-ads/returns-summary", part["date_from"], part["date_to"])] = {
                "ok": True, "read_only": True, "complete": True, "client_id": client,
                "date_from": part["date_from"], "date_to": part["date_to"],
                "amount": 10 if role == "primary" else 5, "returned_orders_count": 1,
                "returns_count": 1, "source": "mercado_livre_claims_returns_v2",
            }
        if visits_available:
            responses[("/internal/dash-ads/visits-daily", part["date_from"], part["date_to"])] = {
                "ok": True, "read_only": True, "client_id": client,
                "date_from": part["date_from"], "date_to": part["date_to"],
                "coverage_by_item": {"MLB1": {"complete": True}},
                "rows": [{"item_id": "MLB1", "snapshot_date": row["date"], "visits_total": 2 if role == "primary" else 1}
                         for row in payload["account_daily_series"]],
            }
        for kind in ("sales", "ads"):
            rows = []
            for daily in payload["account_daily_series"]:
                row = {"item_id": "MLB1", "snapshot_date": daily["date"], "verification": "observed"}
                row.update({"orders_count": 1, "units_total": 1, "revenue_total": revenue / 30} if kind == "sales" else {
                    "cost": investment / 30, "total_amount": 3, "direct_amount": 3, "indirect_amount": 0,
                    "prints": 1000 / 30, "clicks": 100 / 30, "units_quantity": 0.1,
                })
                rows.append(row)
            responses[f"/internal/dash-ads/certified-comparison/{'1' * 24}/{role}/daily/{kind}"] = {
                "ok": True, "read_only": True, "client_id": client, "date_from": part["date_from"], "date_to": part["date_to"],
                "comparison_publication_id": "1" * 24, "comparison_role": role,
                "rows": rows, "not_applicable_item_ids": [],
            }
    responses["/internal/dash-ads/governance-rule"] = {
        "ok": True, "bundle_sha256": "a" * 64,
        "registry": {"rules": [{"id": app.DASH_ADS_SNAPSHOT_COMPLETENESS_RULE_ID,
                                 "classification": "COMPARTILHADA", "active": True, "changes_behavior": True,
                                 "status": "D", "implementation_status": "NAO_IMPLEMENTADO"}]},
    }

    class Agent(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlparse(self.path)
            seen.append((url.path, parse_qs(url.query)))
            query = parse_qs(url.query)
            scoped = (url.path, query.get("date_from", [""])[0], query.get("date_to", [""])[0])
            payload = (selections.get((query.get("client_id", [""])[0], query.get("before", [""])[0]), {"ok": False})
                       if url.path == "/internal/dash-ads/certified-comparison"
                       else responses.get((query.get("client_id", [""])[0], url.path),
                                          responses.get(scoped, responses.get(url.path, {"ok": False}))))
            raw = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *_args):
            pass

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            value = datetime(2026, 12, 8, 12, tzinfo=app.ONLINE_TZ)
            return value.astimezone(tz) if tz else value.replace(tzinfo=None)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Agent)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        with patch.object(app, "AGENTE_ML_BASE_URL", f"http://127.0.0.1:{server.server_port}"), patch.object(app, "datetime", Clock):
            yield SimpleNamespace(client=client, selection=selection, selections=selections, responses=responses, seen=seen)
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=3)
