import gzip
import hashlib
import hmac
import importlib
import io
import json
import os
import pathlib
import re
import select
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch
from xml.sax.saxutils import escape as xml_escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen


TEST_DIR = tempfile.TemporaryDirectory()
os.environ["DATA_DIR"] = TEST_DIR.name
os.environ["EDUZZ_WEBHOOK_SECRET"] = "local-test-webhook-secret"
os.environ["EDUZZ_PRODUCT_IDS"] = "3032224"
os.environ["EDUZZ_CLIENT_ID"] = "test-client"
os.environ["EDUZZ_CLIENT_SECRET"] = "test-client-secret"
os.environ["APP_PUBLIC_URL"] = "http://127.0.0.1:4182"
os.environ["COMPETITIVE_WORKER_SECRET"] = "local-worker-secret"
os.environ["ML_LINK_ATTACH_SECRET"] = "local-ml-link-secret"
os.environ["BETA_MODE"] = "false"
os.environ["BETA_REJECT_BILLING_WEBHOOKS"] = "true"

import db
import auth
import beta_bridge
import eduzz_api
import webhook
import app
import templates
from gerar_dashboard_ads_ml import detect_ads_period

# Outros módulos de teste podem carregar app/webhook antes de estas variáveis
# serem definidas. Recarregamos somente os módulos que congelam secrets no
# import, preservando a verificação de assinatura e o segredo interno reais.
webhook = importlib.reload(webhook)
app = importlib.reload(app)


def setUpModule():
    # Discovery can import db before DATA_DIR above is set. Bind the actual
    # database path during this module's execution, not only its environment,
    # so repeated suites cannot reuse a checkout's persistent local database.
    isolated_db = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(isolated_db.cleanup)
    database_path = patch.object(db, "DB_PATH", pathlib.Path(isolated_db.name) / "app.db")
    database_path.start()
    unittest.addModuleCleanup(database_path.stop)


class DashAdsBridgeResponseTests(unittest.TestCase):
    def test_certified_comparison_uses_the_existing_long_financial_read_timeout(self):
        class Response:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def read(self, _limit):
                return b'{"ok": true}'

        with patch.object(app, "urlopen", return_value=Response()) as upstream:
            result = app._fetch_dash_ads_json("/internal/dash-ads/certified-comparison/abc/primary")
        self.assertTrue(result["ok"])
        self.assertEqual(upstream.call_args.kwargs["timeout"], 45)

    def test_decodes_plain_and_gzip_json_without_exposing_raw_response(self):
        raw = b'{"ok": true, "message": "safe"}'
        plain, plain_error = app._decode_dash_ads_response(raw, content_type="application/json")
        compressed, compressed_error = app._decode_dash_ads_response(gzip.compress(raw), content_encoding="gzip", content_type="application/json")
        self.assertEqual(plain, {"ok": True, "message": "safe"})
        self.assertIsNone(plain_error)
        self.assertEqual(compressed, plain)
        self.assertIsNone(compressed_error)

    def test_reports_non_json_contract_without_returning_upstream_body(self):
        decoded, error = app._decode_dash_ads_response(b"<html>upstream failure</html>", content_type="text/html")
        self.assertIsNone(decoded)
        self.assertIn("json_invalido", error)
        self.assertIn("content_type=text/html", error)


class PasswordResetEmailTransportTests(unittest.TestCase):
    def test_resend_request_uses_accepted_user_agent(self):
        class Response:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, *_args):
                return b'{"id":"test-email-id"}'

        def send(request, timeout):
            self.assertEqual(request.get_header("User-agent"), "curl/8.0")
            self.assertEqual(request.get_method(), "POST")
            self.assertEqual(timeout, 10)
            return Response()

        with patch.object(app, "RESEND_API_KEY", "test-key"), \
             patch.object(app, "RESET_EMAIL_FROM", "Test <test@example.com>"), \
             patch.object(app, "APP_PUBLIC_URL", "https://example.com"), \
             patch.object(app, "urlopen", side_effect=send):
            self.assertTrue(app._send_password_reset_email("recipient@example.com", "test-token"))

    def test_self_signup_email_contains_only_activation_link(self):
        class Response:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, *_args):
                return b'{"id":"test-signup-email"}'

        def send(request, timeout):
            payload = json.loads(request.data)
            self.assertEqual(request.get_header("User-agent"), "curl/8.0")
            self.assertEqual(timeout, 10)
            self.assertIn("/ativar-conta?token=signup-token", payload["html"])
            self.assertNotIn("/redefinir-senha", payload["html"])
            return Response()

        with patch.object(app, "RESEND_API_KEY", "test-key"), \
             patch.object(app, "RESET_EMAIL_FROM", "Test <test@example.com>"), \
             patch.object(app, "APP_PUBLIC_URL", "https://example.com"), \
             patch.object(app, "urlopen", side_effect=send):
            self.assertTrue(app._send_self_signup_email("recipient@example.com", "signup-token"))



def signed(payload):
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    signature = hmac.new(
        os.environ["EDUZZ_WEBHOOK_SECRET"].encode("utf-8"),
        raw,
        hashlib.sha256,
    ).hexdigest()
    return raw, signature


def payload(event_id, event_name, status="upToDate", product_id="3032224"):
    return {
        "id": event_id,
        "event": event_name,
        "data": {
            "buyer": {
                "id": "buyer-1",
                "name": "Cliente Teste",
                "email": "cliente@example.com",
                "document": "nao-deve-ser-persistido",
            },
            "contract": {
                "id": "contract-1",
                "status": status,
                "nextChargeDate": "2030-01-01T00:00:00Z",
            },
            "offer": {"name": "ADS ML"},
            "items": [{"productId": product_id}],
        },
    }


def complete_daily_coverage(date_from: str, date_to: str) -> dict:
    """Emite o recibo diário explícito exigido pelo modo online fail-closed."""
    cursor = date.fromisoformat(date_from)
    end = date.fromisoformat(date_to)
    coverage = {}
    while cursor <= end:
        coverage[cursor.isoformat()] = {"complete": True}
        cursor += timedelta(days=1)
    return coverage


def complete_online_integrity_contract(client: str, advertiser_id: str, date_from: str, date_to: str) -> dict:
    source = {
        "complete": True,
        "expected_item_days": 1,
        "persisted_item_days": 1,
        "missing_item_days": 0,
        "missing_items": [],
        "errors": [],
        "source_errors": [],
    }
    return {
        "period_cache_hit": True,
        "period_cache_complete": True,
        # Os mocks de integração retornam este mesmo payload para latest e para
        # ambos endpoints diários; por isso o recibo precisa ser explicitamente
        # completo para que o cenário represente uma janela financeira válida.
        "coverage_days": complete_daily_coverage(date_from, date_to),
        "integrity_contract": {
            "rule_id": app.DASH_ADS_SNAPSHOT_COMPLETENESS_RULE_ID,
            "state": "complete",
            "complete": True,
            "fail_closed": True,
            "governance": {
                "rule_id": app.DASH_ADS_SNAPSHOT_COMPLETENESS_RULE_ID,
                "classification": "COMPARTILHADA",
                "status": "D",
                "implementation_status": "NAO_IMPLEMENTADO",
                "active": True,
                "source": "agent_bundle",
                "source_file": "shared_rules.json",
                "consulted_files": ["knowledge/shared_rules.json"],
                "loaded_at": "2026-09-14T12:00:00-03:00",
                "bundle_sha256": "a" * 64,
            },
            "requested_period": {"date_from": date_from, "date_to": date_to, "days": 1},
            "identity": {
                "client_id": client,
                "advertiser_id": advertiser_id,
                "seller_id": "seller-test",
            },
            "universe": {
                "complete": True,
                "ads": {"complete": True, "item_ids": [], "total": 1, "error": ""},
                "sales": {"complete": True, "item_ids": [], "total": 1, "error": ""},
            },
            "ads": dict(source),
            "sales": dict(source),
            "errors": [],
        },
    }


def active_online_governance_rule() -> dict:
    return {
        "ok": True,
        "rule": {
            "id": app.DASH_ADS_SNAPSHOT_COMPLETENESS_RULE_ID,
            "classification": "COMPARTILHADA",
            "active": True,
            "changes_behavior": True,
            "status": "D",
            "implementation_status": "NAO_IMPLEMENTADO",
            "source_file": "shared_rules.json",
            "bundle_sha256": "a" * 64,
        },
        "source_file": "shared_rules.json",
        "loaded_at": "2026-09-14T12:00:00-03:00",
    }


class IntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init_db()

    def tearDown(self):
        conn = db.get_conn()
        try:
            conn.execute("DELETE FROM sessions")
            conn.execute("DELETE FROM users")
            conn.execute("DELETE FROM webhook_events")
            conn.execute("DELETE FROM oauth_states")
            conn.execute("DELETE FROM audit_log")
            conn.execute("DELETE FROM beta_handoffs")
        finally:
            conn.close()
        token_path = pathlib.Path(TEST_DIR.name) / "eduzz_oauth_token.json"
        if token_path.exists():
            token_path.unlink()

    def test_ads_period_accepts_portuguese_month_abbreviations(self):
        ads_rows = [
            (3, {1: "05-jul-2026", 2: "04-ago-2026"}),
        ]
        self.assertEqual(
            detect_ads_period(ads_rows),
            {"dateFrom": "2026-07-05", "dateTo": "2026-08-04"},
        )

    def test_paid_invoice_uses_items_product_id_and_is_idempotent(self):
        raw, signature = signed(payload(
            "event-paid",
            "myeduzz.invoice_paid",
        ))
        first = webhook.process_event(raw, signature)
        second = webhook.process_event(raw, signature)
        user = db.get_user_by_email("cliente@example.com")
        event = db.get_webhook_event("event-paid")
        self.assertEqual(first["status"], 200)
        self.assertEqual(second["message"], "Evento ja processado")
        self.assertEqual(user["status"], "active")
        self.assertEqual(event["status"], "processed")
        self.assertNotIn("cliente@example.com", event["payload"])
        self.assertNotIn("nao-deve-ser-persistido", event["payload"])

    def test_wrong_product_is_ignored(self):
        raw, signature = signed(payload(
            "event-wrong-product",
            "myeduzz.invoice_paid",
            product_id="999",
        ))
        result = webhook.process_event(raw, signature)
        event = db.get_webhook_event("event-wrong-product")
        self.assertEqual(result["status"], 200)
        self.assertIsNone(db.get_user_by_email("cliente@example.com"))
        self.assertEqual(event["status"], "ignored")

        original_product_ids = webhook.EDUZZ_PRODUCT_IDS
        try:
            webhook.EDUZZ_PRODUCT_IDS = set(original_product_ids) | {"999"}
            retry = webhook.process_event(raw, signature)
        finally:
            webhook.EDUZZ_PRODUCT_IDS = original_product_ids

        self.assertEqual(retry["status"], 200)
        self.assertEqual(retry["message"], "Acesso ativado")
        self.assertEqual(db.get_webhook_event("event-wrong-product")["status"], "processed")
        self.assertEqual(db.get_user_by_email("cliente@example.com")["status"], "active")

    def test_contract_created_requires_eligible_status(self):
        raw, signature = signed(payload(
            "event-contract-canceled",
            "myeduzz.contract_created",
            status="canceled",
        ))
        result = webhook.process_event(raw, signature)
        self.assertEqual(result["status"], 200)
        self.assertIsNone(db.get_user_by_email("cliente@example.com"))

        raw, signature = signed(payload(
            "event-contract-trial",
            "myeduzz.contract_created",
            status="trial",
        ))
        result = webhook.process_event(raw, signature)
        self.assertEqual(result["status"], 200)
        self.assertEqual(
            db.get_user_by_email("cliente@example.com")["status"],
            "active",
        )

    def test_paid_invoice_with_past_next_charge_date_falls_back_to_future_access_window(self):
        custom_payload = payload(
            "event-paid-past-due",
            "myeduzz.invoice_paid",
        )
        custom_payload["data"]["contract"]["nextChargeDate"] = "2026-06-01T00:00:00Z"
        raw, signature = signed(custom_payload)
        result = webhook.process_event(raw, signature)
        user = db.get_user_by_email("cliente@example.com")
        self.assertEqual(result["status"], 200)
        self.assertEqual(user["status"], "active")
        self.assertGreater(user["expires_at"], int(app.time.time()) + (30 * 86400))

    def test_failed_event_can_be_retried(self):
        raw, signature = signed(payload(
            "event-retry",
            "myeduzz.invoice_paid",
        ))
        original = db.upsert_user_from_webhook

        def fail_once(**kwargs):
            raise RuntimeError("temporary database failure")

        db.upsert_user_from_webhook = fail_once
        try:
            first = webhook.process_event(raw, signature)
        finally:
            db.upsert_user_from_webhook = original
        self.assertEqual(first["status"], 500)
        self.assertEqual(db.get_webhook_event("event-retry")["status"], "failed")

        second = webhook.process_event(raw, signature)
        self.assertEqual(second["status"], 200)
        self.assertEqual(db.get_webhook_event("event-retry")["status"], "processed")

    def test_manual_user_is_promoted_to_eduzz_on_paid_webhook(self):
        db.upsert_manual_user(
            email="manual2eduzz@example.com",
            name="Manual Antes",
            plan="cortesia",
            status="active",
            expires_at=int(app.time.time()) + (7 * 86400),
        )
        custom_payload = payload("event-manual-promote", "myeduzz.invoice_paid")
        custom_payload["data"]["buyer"]["email"] = "manual2eduzz@example.com"
        raw, signature = signed(custom_payload)
        result = webhook.process_event(raw, signature)
        user = db.get_user_by_email("manual2eduzz@example.com")
        self.assertEqual(result["status"], 200)
        self.assertEqual(user["status"], "active")
        self.assertEqual(user["access_origin"], "manual_promoted_eduzz")
        self.assertEqual(user["eduzz_contract_id"], "contract-1")

    def test_confirmed_self_signup_is_promoted_by_signed_paid_event_without_duplicate(self):
        email = "confirmed-offline@example.com"
        self.assertTrue(db.save_self_signup_token(email, "Cliente Offline", "confirmed-token", "test-ip"))
        self.assertTrue(db.redeem_self_signup_token("confirmed-token", auth.hash_password("SenhaSegura123!")))
        before = db.get_user_by_email(email)
        event = payload("promote-104", "myeduzz.invoice_paid")
        event["data"]["buyer"]["email"] = email
        event["sentDate"] = "2026-12-03T10:00:00Z"
        raw, signature = signed(event)
        self.assertEqual(webhook.process_event(raw, signature)["status"], 200)
        self.assertEqual(webhook.process_event(raw, signature)["message"], "Evento ja processado")
        after = db.get_user_by_email(email)
        self.assertEqual(after["id"], before["id"])
        self.assertEqual(after["password_hash"], before["password_hash"])
        self.assertEqual(after["access_origin"], "eduzz")
        self.assertEqual(after["eduzz_buyer_id"], "buyer-1")
        self.assertEqual(after["eduzz_contract_id"], "contract-1")
        self.assertEqual(after["status"], "active")
        self.assertTrue(auth.user_is_active(after))
        self.assertTrue(auth.user_can_use_offline(after))
        conn = db.get_conn()
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM users WHERE email=?", (email,)).fetchone()[0], 1)
        finally:
            conn.close()

    def test_older_revocation_cannot_downgrade_newer_paid_event(self):
        paid = payload("paid-newer-104", "myeduzz.invoice_paid")
        paid["sentDate"] = "2026-12-03T11:00:00Z"
        raw, signature = signed(paid)
        self.assertEqual(webhook.process_event(raw, signature)["status"], 200)
        old = payload("expired-older-104", "myeduzz.invoice_expired")
        old["data"]["contract"]["status"] = "expired"
        old["sentDate"] = "2026-12-03T10:00:00Z"
        raw, signature = signed(old)
        self.assertEqual(webhook.process_event(raw, signature)["status"], 200)
        self.assertEqual(db.get_user_by_email("cliente@example.com")["status"], "active")
        self.assertEqual(db.get_webhook_event("expired-older-104")["error"], "older_or_undated_event")

    def test_newer_expiration_blocks_online_without_removing_user(self):
        paid = payload("paid-first-104", "myeduzz.invoice_paid")
        paid["sentDate"] = "2026-12-03T10:00:00Z"
        raw, signature = signed(paid)
        webhook.process_event(raw, signature)
        user_id = db.get_user_by_email("cliente@example.com")["id"]
        expired = payload("expired-later-104", "myeduzz.invoice_expired")
        expired["data"]["contract"]["status"] = "expired"
        expired["sentDate"] = "2026-12-03T11:00:00Z"
        raw, signature = signed(expired)
        self.assertEqual(webhook.process_event(raw, signature)["status"], 200)
        user = db.get_user_by_email("cliente@example.com")
        self.assertEqual(user["id"], user_id)
        self.assertEqual(user["status"], "expired")
        self.assertFalse(auth.user_is_active(user))
        self.assertTrue(auth.user_can_use_offline(user))

    def test_conflicting_eduzz_identity_is_recorded_without_cross_account_changes(self):
        original = payload("identity-first-104", "myeduzz.invoice_paid")
        raw, signature = signed(original)
        webhook.process_event(raw, signature)
        conflicting = payload("identity-conflict-104", "myeduzz.invoice_paid")
        conflicting["data"]["buyer"]["id"] = "other-buyer"
        raw, signature = signed(conflicting)
        self.assertEqual(webhook.process_event(raw, signature)["status"], 200)
        user = db.get_user_by_email("cliente@example.com")
        self.assertEqual(user["eduzz_buyer_id"], "buyer-1")
        self.assertEqual(db.get_webhook_event("identity-conflict-104")["error"], "buyer_id_mismatch")
        wrong_email = payload("identity-other-email-104", "myeduzz.invoice_paid")
        wrong_email["data"]["buyer"]["email"] = "another@example.com"
        raw, signature = signed(wrong_email)
        self.assertEqual(webhook.process_event(raw, signature)["status"], 200)
        self.assertIsNone(db.get_user_by_email("another@example.com"))
        self.assertEqual(db.get_webhook_event("identity-other-email-104")["error"], "eduzz_id_owned_by_another_user")

    def test_old_contract_revocation_does_not_cancel_new_contract(self):
        first = payload("first-contract-104", "myeduzz.invoice_paid")
        first["sentDate"] = "2026-12-03T10:00:00Z"
        raw, signature = signed(first)
        webhook.process_event(raw, signature)
        renewed = payload("renewed-contract-104", "myeduzz.invoice_paid")
        renewed["data"]["contract"]["id"] = "contract-2"
        renewed["sentDate"] = "2026-12-03T11:00:00Z"
        raw, signature = signed(renewed)
        self.assertEqual(webhook.process_event(raw, signature)["status"], 200)
        old = payload("old-contract-canceled-104", "myeduzz.invoice_canceled")
        old["data"]["contract"]["status"] = "canceled"
        old["sentDate"] = "2026-12-03T12:00:00Z"
        raw, signature = signed(old)
        self.assertEqual(webhook.process_event(raw, signature)["status"], 200)
        user = db.get_user_by_email("cliente@example.com")
        self.assertEqual(user["eduzz_contract_id"], "contract-2")
        self.assertEqual(user["status"], "active")
        self.assertEqual(db.get_webhook_event("old-contract-canceled-104")["error"], "contract_id_mismatch")

    def test_revocation_cannot_block_unbound_offline_signup(self):
        email = "offline-unbound@example.com"
        self.assertTrue(db.save_self_signup_token(email, "Cliente Gratuito", "unbound-token", "test-ip"))
        self.assertTrue(db.redeem_self_signup_token("unbound-token", auth.hash_password("SenhaSegura123!")))
        before = db.get_user_by_email(email)
        event = payload("unbound-cancel-104", "myeduzz.invoice_canceled")
        event["data"]["contract"]["status"] = "canceled"
        event["data"]["buyer"]["email"] = email
        raw, signature = signed(event)
        self.assertEqual(webhook.process_event(raw, signature)["status"], 200)
        after = db.get_user_by_email(email)
        self.assertEqual(after["id"], before["id"])
        self.assertEqual(after["status"], before["status"])
        self.assertEqual(db.get_webhook_event("unbound-cancel-104")["error"], "subscription_not_bound")

    def test_invoice_expired_without_contract_loss_does_not_revoke_paid_subscription(self):
        paid = payload("invoice-current-paid-104", "myeduzz.invoice_paid")
        paid["sentDate"] = "2026-12-03T10:00:00Z"
        raw, signature = signed(paid)
        webhook.process_event(raw, signature)
        old_invoice = payload("invoice-older-expired-104", "myeduzz.invoice_expired")
        old_invoice["sentDate"] = "2026-12-03T11:00:00Z"
        raw, signature = signed(old_invoice)
        self.assertEqual(webhook.process_event(raw, signature)["status"], 200)
        self.assertEqual(db.get_user_by_email("cliente@example.com")["status"], "active")
        self.assertEqual(db.get_webhook_event("invoice-older-expired-104")["error"], "contract_status_unproven")

    def test_undated_event_cannot_switch_contract(self):
        first = payload("dated-first-104", "myeduzz.invoice_paid")
        first["sentDate"] = "2026-12-03T10:00:00Z"
        raw, signature = signed(first)
        webhook.process_event(raw, signature)
        undated = payload("undated-second-104", "myeduzz.invoice_paid")
        undated["data"]["contract"]["id"] = "contract-2"
        raw, signature = signed(undated)
        self.assertEqual(webhook.process_event(raw, signature)["status"], 200)
        self.assertEqual(db.get_user_by_email("cliente@example.com")["eduzz_contract_id"], "contract-1")
        self.assertEqual(db.get_webhook_event("undated-second-104")["error"], "undated_contract_change")

    def test_invalid_signature_is_rejected(self):
        raw, _ = signed(payload("event-signature", "myeduzz.invoice_paid"))
        result = webhook.process_event(raw, "invalid")
        self.assertEqual(result["status"], 401)
        self.assertIsNone(db.get_webhook_event("event-signature"))

    def test_existing_database_schema_is_migrated(self):
        with tempfile.TemporaryDirectory() as old_data_dir:
            old_db = pathlib.Path(old_data_dir) / "app.db"
            connection = sqlite3.connect(old_db)
            try:
                connection.execute(
                    """CREATE TABLE webhook_events (
                       event_id TEXT PRIMARY KEY,
                       event_name TEXT NOT NULL,
                       received_at INTEGER NOT NULL,
                       payload TEXT NOT NULL)"""
                )
                connection.execute(
                    """CREATE TABLE user_ml_links (
                       id INTEGER PRIMARY KEY AUTOINCREMENT,
                       user_id INTEGER NOT NULL,
                       client_id TEXT NOT NULL,
                       status TEXT NOT NULL DEFAULT 'active',
                       created_at INTEGER NOT NULL,
                       updated_at INTEGER NOT NULL,
                       UNIQUE(user_id))"""
                )
                connection.execute(
                    """CREATE TABLE ml_link_states (
                       state_hash TEXT PRIMARY KEY,
                       user_id INTEGER NOT NULL,
                       return_to TEXT NOT NULL,
                       expires_at INTEGER NOT NULL,
                       created_at INTEGER NOT NULL,
                       used_at INTEGER)"""
                )
                connection.execute(
                    "INSERT INTO webhook_events VALUES (?,?,?,?)",
                    ("old-event", "myeduzz.invoice_paid", 1, "{}"),
                )
                connection.commit()
            finally:
                connection.close()
            env = os.environ.copy()
            env["DATA_DIR"] = old_data_dir
            code = (
                "import db; db.init_db(); "
                "c=db.get_conn(); "
                "cols={r['name'] for r in c.execute("
                "'PRAGMA table_info(webhook_events)')}; "
                "ml_cols={r['name'] for r in c.execute("
                "'PRAGMA table_info(user_ml_links)')}; "
                "ml_state_cols={r['name'] for r in c.execute("
                "'PRAGMA table_info(ml_link_states)')}; "
                "session_cols={r['name'] for r in c.execute("
                "'PRAGMA table_info(sessions)')}; "
                "account_cols={r['name'] for r in c.execute("
                "'PRAGMA table_info(user_ml_accounts)')}; "
                "row=c.execute(\"SELECT status FROM webhook_events "
                "WHERE event_id='old-event'\").fetchone(); "
                "assert {'payload_hash','status','processed_at','error'} <= cols; "
                "assert {'ml_user_id','nickname','official_store','advertiser_id','seller_id','site_id','last_verified_at'} <= ml_cols; "
                "assert {'attached_at','slot_number'} <= ml_state_cols; "
                "assert {'selected_ml_account_id'} <= session_cols; "
                "assert {'slot_number','client_id','replacement_locked_until'} <= account_cols; "
                "assert row['status']=='processed'; c.close()"
            )
            result = subprocess.run(
                [sys.executable, "-c", code],
                cwd=pathlib.Path(__file__).parent,
                env=env,
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_oauth_state_is_one_time(self):
        url = eduzz_api.authorization_url()
        query = parse_qs(urlparse(url).query)
        state = query["state"][0]
        self.assertEqual(query["client_id"][0], "test-client")
        self.assertTrue(db.consume_oauth_state(state))
        self.assertFalse(db.consume_oauth_state(state))

    def test_multicontas_slots_keep_accounts_isolated_and_selected_per_session(self):
        user_id = db.upsert_manual_user(
            email="multi@example.com",
            name="Multi",
            plan="piloto-charme",
            status="active",
            expires_at=None,
        )
        db.set_user_ml_slot_limit(user_id, 3)
        first_id = db.upsert_user_ml_link(
            user_id,
            client_id="charme-1",
            seller_id="seller-1",
            slot_number=1,
            admin_granted=True,
        )
        second_id = db.upsert_user_ml_link(
            user_id,
            client_id="charme-2",
            seller_id="seller-2",
            slot_number=2,
            admin_granted=True,
        )
        links = db.list_active_ml_links_for_user(user_id)
        self.assertEqual([(row["slot_number"], row["client_id"]) for row in links], [
            (1, "charme-1"),
            (2, "charme-2"),
        ])
        self.assertIsNone(db.get_active_ml_link_for_user(user_id))
        token = "multi-session"
        db.create_session(user_id, token, "127.0.0.1", "tests")
        self.assertTrue(db.set_session_selected_ml_account(token, user_id, second_id))
        session = db.get_session(token)
        self.assertEqual(session["selected_ml_account_id"], second_id)
        self.assertEqual(
            db.get_active_ml_link_for_user(user_id, session["selected_ml_account_id"])["seller_id"],
            "seller-2",
        )
        db.mark_user_ml_link_disconnected(user_id, second_id)
        self.assertIsNone(db.get_active_ml_link_for_user(user_id, second_id))
        self.assertEqual(db.get_active_ml_link_for_user(user_id)["seller_id"], "seller-1")
        self.assertNotEqual(first_id, second_id)

    def test_multicontas_replacement_lock_starts_only_after_successful_replacement(self):
        user_id = db.upsert_manual_user(
            email="replace@example.com",
            name="Replace",
            plan="piloto-charme",
            status="active",
            expires_at=None,
        )
        db.set_user_ml_slot_limit(user_id, 2)
        account_id = db.upsert_user_ml_link(
            user_id,
            client_id="charme-original",
            slot_number=2,
        )
        original = db.get_ml_account_for_user(user_id, account_id)
        self.assertIsNone(original["replacement_locked_until"])
        db.upsert_user_ml_link(
            user_id,
            client_id="charme-substituta",
            slot_number=2,
        )
        replaced = db.get_ml_account_for_user(user_id, account_id)
        self.assertGreater(replaced["replacement_locked_until"], db.now())
        with self.assertRaisesRegex(ValueError, "30 dias"):
            db.upsert_user_ml_link(
                user_id,
                client_id="charme-terceira",
                slot_number=2,
            )
        still_bound = db.get_ml_account_for_user(user_id, account_id)
        self.assertEqual(still_bound["client_id"], "charme-substituta")

    def test_subscription_reconciliation_is_conservative(self):
        original = eduzz_api.request_json
        eduzz_api.request_json = lambda path, params=None: {
            "items": [
                {
                    "id": "contract-active",
                    "status": "upToDate",
                    "productId": "3032224",
                    "customer": {
                        "id": "buyer-api",
                        "name": "Cliente API",
                        "email": "api@example.com",
                    },
                    "nextChargeDate": "2030-01-01T00:00:00Z",
                },
                {
                    "id": "contract-unknown",
                    "status": "futureNewStatus",
                    "productId": "3032224",
                    "customer": {"email": "unknown@example.com"},
                },
            ]
        }
        try:
            result = eduzz_api.reconcile_subscriptions()
        finally:
            eduzz_api.request_json = original
        self.assertEqual(result["activated"], 1)
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(db.get_user_by_email("api@example.com")["status"], "active")
        self.assertIsNone(db.get_user_by_email("unknown@example.com"))

    def test_subscription_reconciliation_reactivates_existing_expired_eduzz_user(self):
        db.upsert_user_from_webhook(
            email="reativar@example.com",
            name="Cliente Expirado",
            buyer_id="buyer-old",
            contract_id="contract-old",
            plan="ADS ML",
            status="expired",
            expires_at=int(app.time.time()) - 86400,
        )
        original = eduzz_api.request_json
        eduzz_api.request_json = lambda path, params=None: {
            "items": [
                {
                    "id": "contract-old",
                    "status": "upToDate",
                    "productId": "3032224",
                    "customer": {
                        "id": "buyer-old",
                        "name": "Cliente Reativado",
                        "email": "reativar@example.com",
                    },
                    "nextChargeDate": "2030-01-15T00:00:00Z",
                }
            ]
        }
        try:
            result = eduzz_api.reconcile_subscriptions()
        finally:
            eduzz_api.request_json = original
        user = db.get_user_by_email("reativar@example.com")
        self.assertEqual(result["activated"], 1)
        self.assertEqual(user["status"], "active")
        self.assertGreater(user["expires_at"], int(app.time.time()))
        self.assertEqual(user["access_origin"], "eduzz")

    def test_subscription_reconciliation_active_status_never_keeps_past_due_timestamp(self):
        original = eduzz_api.request_json
        eduzz_api.request_json = lambda path, params=None: {
            "items": [
                {
                    "id": "contract-past-due-active",
                    "status": "upToDate",
                    "productId": "3032224",
                    "customer": {
                        "id": "buyer-past",
                        "name": "Cliente Passado",
                        "email": "past-due-active@example.com",
                    },
                    "nextChargeDate": "2026-06-01T00:00:00Z",
                }
            ]
        }
        try:
            result = eduzz_api.reconcile_subscriptions()
        finally:
            eduzz_api.request_json = original
        user = db.get_user_by_email("past-due-active@example.com")
        self.assertEqual(result["activated"], 1)
        self.assertEqual(user["status"], "active")
        self.assertGreater(user["expires_at"], int(app.time.time()) + (30 * 86400))


class AdminRecoveryObservabilityTests(unittest.TestCase):
    def test_admin_recovery_view_maps_all_accounts_and_keeps_non_financial_projection(self):
        users = [{
            "id": 1,
            "name": "Cliente A",
            "email": "cliente@example.com",
            "status": "active",
            "plan": "teste",
            "password_hash": "hash",
            "access_origin": "manual",
            "beta_enabled": None,
            "sales_enabled": 1,
            "expires_at": None,
            "created_at": None,
            "ml_slot_limit": 2,
            "ml_link_label": "Conta Um",
            "ml_link_detail": "conta-um",
            "ml_link_count": 2,
            "ml_links": [
                {"id": 1, "client_id": "conta-um", "nickname": "Conta Um"},
                {"id": 2, "client_id": "conta-dois", "official_store": "Conta Dois"},
            ],
        }]
        payload = {
            "ok": True,
            "read_only": True,
            "financial_values_included": False,
            "records_include_tokens": False,
            "clients": [{
                "client_id": "conta-dois",
                "records": [{
                    "date_from": "2026-08-16",
                    "date_to": "2026-09-14",
                    "status": "repair_pending",
                    "attempts": 4,
                    "coverage_missing_item_days": 42,
                    "stalled": True,
                    "reason": "integrity_repair_stalled",
                    "next_retry_at": "2026-09-16T15:00:00+00:00",
                    "revenue_total": 999999,
                    "access_token": "must-not-render",
                }],
            }],
        }
        with patch.object(app, "_fetch_dash_ads_json", return_value=payload) as fetch:
            view = app._admin_integrity_recovery_view(users)
        self.assertEqual(fetch.call_args.args[0], "/internal/dash-ads/integrity-recovery-admin")
        self.assertTrue(view["available"])
        self.assertEqual(view["rows"][0]["account"], "Conta Dois")
        self.assertEqual(view["rows"][0]["coverage_missing_item_days"], 42)
        self.assertEqual(view["artifact_pending"], 0)
        self.assertEqual(view["source_pending"], 1)
        rendered = templates.render_admin_users(users, recovery_view=view)
        self.assertIn("Recuperacao de integridade por conta", rendered)
        self.assertIn("Conta Dois", rendered)
        self.assertIn("Ultima medicao registrada nas tentativas: 42 dias-item", rendered)
        self.assertIn("<details>", rendered)
        self.assertIn("Ver detalhes de 1 janela(s)", rendered)
        self.assertIn("max-height:320px;overflow:auto", rendered)
        self.assertNotIn("42 dias-item de cobertura pendente", rendered)
        self.assertNotIn("999999", rendered)
        self.assertNotIn("must-not-render", rendered)
        self.assertNotIn("access_token", rendered)

    def test_admin_artifact_pending_is_not_reported_as_current_coverage_gap(self):
        payload = {"ok": True, "clients": [{"client_id": "cliente", "records": [{
            "date_from": "2026-09-30", "date_to": "2026-10-29",
            "coverage_missing_item_days": 5078,
            "reason": "integrity_repair_period_artifacts_unready",
        }]}]}
        with patch.object(app, "_fetch_dash_ads_json", return_value=payload):
            view = app._admin_integrity_recovery_view([])
        self.assertEqual(view["artifact_pending"], 1)
        self.assertEqual(view["source_pending"], 0)
        rendered = templates.render_admin_users([], recovery_view=view)
        self.assertIn("1 recorte(s) aguardando certificacao", rendered)
        self.assertIn("nao representa cobertura atual comprovada", rendered)

    def test_admin_recovery_view_fails_closed_when_agent_is_unavailable(self):
        with patch.object(app, "_fetch_dash_ads_json", return_value={"ok": False}):
            view = app._admin_integrity_recovery_view([])
        self.assertFalse(view["available"])
        rendered = templates.render_admin_users([], recovery_view=view)
        self.assertIn("Diagnostico de recuperacao indisponivel", rendered)
        self.assertIn("Nenhuma acao de coleta foi iniciada", rendered)


class OfflineAccessMigrationTests(unittest.TestCase):
    def test_legacy_billing_cancellation_remains_offline_and_admin_suspension_stays_blocked(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            legacy_path = pathlib.Path(temp_dir) / "legacy.db"
            legacy_schema = db.SCHEMA.replace(
                "    admin_access_blocked INTEGER NOT NULL DEFAULT 0,   -- bloqueio explicito; independe da Eduzz\n", ""
            )
            conn = sqlite3.connect(legacy_path)
            try:
                conn.executescript(legacy_schema)
                for user_id, email in ((1, "billing-legacy@example.com"), (2, "admin-legacy@example.com"),
                                       (3, "unknown-legacy@example.com"), (4, "admin-then-billing@example.com"),
                                       (5, "admin-lifted-then-billing@example.com"),
                                       (6, "admin-then-billing-reactivated@example.com")):
                    conn.execute(
                        "INSERT INTO users(id,email,access_origin,status,created_at,updated_at) VALUES(?,?,'eduzz','suspended',1,1)",
                        (user_id, email),
                    )
                conn.execute(
                    "INSERT INTO audit_log(user_id,action,detail,created_at) VALUES(1,'webhook.myeduzz.invoice_canceled','suspended',1)"
                )
                conn.execute(
                    "INSERT INTO audit_log(user_id,action,detail,created_at) VALUES(2,'admin.set_status:suspended','admin',1)"
                )
                conn.execute("INSERT INTO audit_log(user_id,action,detail,created_at) VALUES(4,'admin.set_status:suspended','admin',1)")
                conn.execute("INSERT INTO audit_log(user_id,action,detail,created_at) VALUES(4,'webhook.myeduzz.invoice_canceled','suspended',2)")
                conn.execute("INSERT INTO audit_log(user_id,action,detail,created_at) VALUES(5,'admin.set_status:suspended','admin',1)")
                conn.execute("INSERT INTO audit_log(user_id,action,detail,created_at) VALUES(5,'admin.set_status:active','admin',2)")
                conn.execute("INSERT INTO audit_log(user_id,action,detail,created_at) VALUES(5,'webhook.myeduzz.invoice_canceled','suspended',3)")
                conn.execute("UPDATE users SET status='active' WHERE id=6")
                conn.execute("INSERT INTO audit_log(user_id,action,detail,created_at) VALUES(6,'admin.set_status:suspended','admin',1)")
                conn.execute("INSERT INTO audit_log(user_id,action,detail,created_at) VALUES(6,'eduzz.reconcile_active','active',2)")
                conn.commit()
            finally:
                conn.close()
            with patch.object(db, "DB_PATH", legacy_path):
                db.init_db()
                self.assertTrue(auth.user_can_use_offline(db.get_user_by_id(1)))
                self.assertFalse(auth.user_can_use_offline(db.get_user_by_id(2)))
                self.assertFalse(auth.user_can_use_offline(db.get_user_by_id(3)))
                self.assertFalse(auth.user_can_use_offline(db.get_user_by_id(4)))
                self.assertTrue(auth.user_can_use_offline(db.get_user_by_id(5)))
                self.assertFalse(auth.user_is_active(db.get_user_by_id(6)))


class UsageCounterTests(unittest.TestCase):
    def test_utc_30_day_boundary_dedupe_and_isolation(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(db, "DB_PATH", pathlib.Path(directory) / "usage.db"):
            db.init_db()
            owner = db.upsert_manual_user("usage-owner@example.com", "Owner")
            other = db.upsert_manual_user("usage-other@example.com", "Other")
            db.create_session(owner, "owner-session", "", "")
            db.create_session(other, "other-session", "", "")
            db.set_user_ml_slot_limit(owner, 2)
            first_account = db.upsert_user_ml_link(owner, "owner-one", slot_number=1)
            second_account = db.upsert_user_ml_link(owner, "owner-two", slot_number=2)
            other_account = db.upsert_user_ml_link(other, "other-one", slot_number=1)
            as_of = int(datetime(2026, 12, 3, 12, tzinfo=timezone.utc).timestamp())
            cutoff = as_of - 30 * 86400
            self.assertTrue(db.record_user_usage(owner, "offline", "owner-session", occurred_at=cutoff - 1))
            self.assertTrue(db.record_user_usage(owner, "offline", "owner-session", occurred_at=cutoff))
            self.assertTrue(db.record_user_usage(other, "offline", "other-session", occurred_at=as_of))
            self.assertTrue(db.record_user_usage(owner, "online", "owner-session", first_account, occurred_at=as_of))
            self.assertFalse(db.record_user_usage(owner, "online", "owner-session", first_account, occurred_at=as_of))
            self.assertTrue(db.record_user_usage(owner, "online", "owner-session", second_account, occurred_at=as_of))
            self.assertFalse(db.record_user_usage(owner, "online", "owner-session", other_account, occurred_at=as_of))
            self.assertFalse(db.record_user_usage(owner, "online", "other-session", first_account, occurred_at=as_of))
            stats = db.usage_stats_for_users([owner], as_of=as_of)
            self.assertEqual(set(stats), {owner})
            self.assertEqual(stats[owner]["offline_30d"], 1)
            self.assertEqual(stats[owner]["online_30d"], 2)
            self.assertEqual(stats[owner]["last_offline_at"], cutoff)
            self.assertTrue(db.record_user_usage(owner, "online", "owner-session", first_account, occurred_at=as_of + 86400))
            self.assertEqual(db.usage_stats_for_users([owner], as_of=as_of + 86400)[owner]["online_30d"], 3)
            conn = db.get_conn()
            try:
                stored = conn.execute("SELECT session_digest FROM usage_events WHERE mode='online' LIMIT 1").fetchone()
                self.assertNotEqual(stored["session_digest"], "owner-session")
            finally:
                conn.close()
            db.create_session(owner, "admin-impersonation", "", "", replace_existing=False,
                              impersonated_by_admin="admin@example.com")
            self.assertFalse(db.record_user_usage(owner, "offline", "admin-impersonation", occurred_at=as_of))
            self.assertEqual(db.usage_stats_for_users([owner], as_of=as_of)[owner]["offline_30d"], 1)


class HTTPRouteTests(unittest.TestCase):
    def _post_json(self, path, body, headers):
        request = Request(self.base_url + path, method="POST", data=json.dumps(body).encode(),
                          headers={"Content-Type": "application/json", **headers})
        with urlopen(request, timeout=15) as response:
            return json.load(response)

    def test_catalog_quote_drains_bounded_rejected_uploads_before_closing_the_connection(self):
        port = urlparse(self.base_url).port
        for size, secret, status in ((5000, "wrong-secret", 401), (128_001, "local-worker-secret", 400)):
            with self.subTest(status=status):
                with socket.create_connection(("127.0.0.1", port), timeout=5) as connection:
                    headers = (f"POST /internal/catalog-full/quote HTTP/1.0\r\nHost: localhost\r\n"
                               f"Content-Length: {size}\r\nContent-Type: application/json\r\n"
                               f"X-COMPETITIVE-WORKER-SECRET: {secret}\r\n\r\n").encode()
                    connection.sendall(headers + b" ")
                    readable, _, _ = select.select([connection], [], [], .05)
                    self.assertFalse(readable, "server rejected while the bounded upload was still being sent")
                    connection.sendall(b" " * (size - 1))
                    with connection.makefile("rb") as response:
                        self.assertIn(f" {status} ".encode(), response.readline())

    @staticmethod
    def _catalog_receipt_signature(receipt):
        key = hmac.new(b"local-worker-secret", b"catalog-full-financial-receipt-v1", hashlib.sha256).digest()
        return hmac.new(key, json.dumps(receipt, sort_keys=True, separators=(",", ":"),
                                       ensure_ascii=True, allow_nan=False).encode(), hashlib.sha256).hexdigest()

    @staticmethod
    def _catalog_signed_receipt(client_id, *, expires_in=300, observed_before=0):
        issued = int(datetime.now(timezone.utc).timestamp()) - observed_before
        receipt = {"schema_version": "catalog-full-receipt/v1", "client_id": client_id,
                   "seller_id": "42", "currency_id": "BRL", "item_id": "MLB100",
                   "sku": "SYNTHETIC-FULL", "observed_at": issued,
                   "expires_at": issued + expires_in, "source": "mercado_livre_live_quote",
                   "receipt_quote": {"available": True, "price": 80,
                                     "receipt_before_cost_tax": 64, "sale_fee": 8,
                                     "shipping_cost": 8, "rebate": 0}}
        return {"client_id": client_id, "seller_id": "42", "receipt": receipt,
                "receipt_signature": HTTPRouteTests._catalog_receipt_signature(receipt)}

    @staticmethod
    def _catalog_signed_pair(client):
        first = HTTPRouteTests._catalog_signed_receipt(client)
        second = HTTPRouteTests._catalog_signed_receipt(client)
        second["receipt"].update(item_id="MLB200", sku="SYNTHETIC-OUTSIDE")
        second["receipt"]["receipt_quote"].update(price=110, receipt_before_cost_tax=94)
        second["receipt_signature"] = HTTPRouteTests._catalog_receipt_signature(second["receipt"])
        return {"client_id": client, "seller_id": "42", "offer_receipts": [first, second]}

    def test_catalog_quote_evaluates_two_distinct_offers_against_one_saved_profile(self):
        client = "catalog-pair-margin"
        owner, _ = self._login_cookie("catalog-pair-margin@example.com")
        db.upsert_user_ml_link(owner, client, ml_user_id="42", seller_id="42")
        payload = self._catalog_signed_pair(client)
        # Independent scenarios: first margin 19.20 / 80 = 24%; second
        # margin 47.40 / 110 > 43.09%. A pair must not hide the lower margin.
        for minimum, pair_eligible in ((24, True), (24.01, False)):
            fiscal = {"taxRegime": "simple", "simpleTaxRate": 6,
                      "minimumMarginPercent": minimum, "icmsStDecision": "included_in_cost",
                      "evidenceStatus": "user_informed"}
            db.upsert_intelligence_finance_cache(owner, client, {
                "costBySku": {"SYNTHETIC-FULL": 40, "SYNTHETIC-OUTSIDE": 40},
                "fiscalBySku": {"SYNTHETIC-FULL": fiscal, "SYNTHETIC-OUTSIDE": fiscal},
            }, [])
            result = self._post_json("/internal/catalog-full/quote", payload,
                                     {"X-COMPETITIVE-WORKER-SECRET": "local-worker-secret"})
            with self.subTest(minimum=minimum):
                check = result["model_check"]
                self.assertTrue(check["evaluated"], result)
                self.assertEqual(check["margin_eligible"], pair_eligible)
                self.assertEqual([offer["item_id"] for offer in check["offers"]], ["MLB100", "MLB200"])
                self.assertEqual([offer["margin_eligible"] for offer in check["offers"]], [pair_eligible, True])
                self.assertEqual(result["price_quotes"], [])
                self.assertFalse(result["financial_quotes_verified"])
                self.assertFalse(result["executed"])

    def test_catalog_quote_rejects_an_unbound_or_incomplete_pair_before_model_access(self):
        client = "catalog-pair-binding"
        owner, _ = self._login_cookie(client + "@example.com")
        db.upsert_user_ml_link(owner, client, ml_user_id="42", seller_id="42")
        db.upsert_intelligence_finance_cache(owner, client, {"costBySku": {"SYNTHETIC-FULL": 40}}, [])
        pair = self._catalog_signed_pair(client)
        first, second = pair["offer_receipts"]
        for label in ("none", "empty", "one", "three", "duplicate", "foreign", "tampered", "expired", "mixed"):
            with self.subTest(case=label):
                payload = json.loads(json.dumps(pair))
                if label in ("none", "empty", "one", "three", "duplicate"):
                    payload["offer_receipts"] = {"none": None, "empty": [], "one": [first],
                        "three": [first, second, first], "duplicate": [first, first]}[label]
                elif label == "mixed":
                    payload.update(first)
                else:
                    envelope = payload["offer_receipts"][1]
                    if label == "foreign":
                        envelope["client_id"] = "other-account"
                        envelope["receipt"]["client_id"] = "other-account"
                    elif label == "tampered":
                        envelope["receipt"]["receipt_quote"]["shipping_cost"] = 0
                    else:
                        envelope["receipt"]["observed_at"] -= 1000
                        envelope["receipt"]["expires_at"] -= 1000
                    if label != "tampered":
                        envelope["receipt_signature"] = self._catalog_receipt_signature(envelope["receipt"])
                with patch("catalog_full_finance.subprocess.run", side_effect=AssertionError("unbound pair reached model")):
                    result = self._post_json("/internal/catalog-full/quote", payload,
                        {"X-COMPETITIVE-WORKER-SECRET": "local-worker-secret"})
                self.assertFalse(result["model_check"]["evaluated"], result)
                self.assertNotIn("offers", result["model_check"])
                self.assertNotIn("margin_eligible", result["model_check"])
                self.assertEqual(result["price_quotes"], [])
                self.assertFalse(result["executed"])

    def test_catalog_quote_rechecks_the_first_offer_after_the_second_model_finishes(self):
        from concurrent.futures import ThreadPoolExecutor

        client = "catalog-pair-profile-race"
        owner, cookie = self._login_cookie(client + "@example.com")
        db.upsert_user_ml_link(owner, client, ml_user_id="42", seller_id="42")
        fiscal = {"taxRegime": "simple", "simpleTaxRate": 6, "minimumMarginPercent": 24,
                  "icmsStDecision": "included_in_cost", "evidenceStatus": "user_informed"}
        self._post_json("/api/finance-profile", {"skuChanges": [
            {"sku": sku, "cost": 40, "expectedCost": None, "fiscal": fiscal, "expectedFiscal": None}
            for sku in ("SYNTHETIC-FULL", "SYNTHETIC-OUTSIDE")]}, {"Cookie": cookie})
        second_started, release = threading.Event(), threading.Event()
        real_run, invocations = subprocess.run, []

        def external_model(*args, **kwargs):
            invocations.append(True)
            if len(invocations) == 2:
                second_started.set()
                if not release.wait(5):
                    raise TimeoutError("synthetic second model not released")
            return real_run(*args, **kwargs)

        with patch("catalog_full_finance.subprocess.run", side_effect=external_model):
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(self._post_json, "/internal/catalog-full/quote", self._catalog_signed_pair(client),
                                     {"X-COMPETITIVE-WORKER-SECRET": "local-worker-secret"})
                try:
                    self.assertTrue(second_started.wait(5), "pair did not reach the second external model")
                    self._post_json("/api/finance-profile", {"skuChanges": [{"sku": "SYNTHETIC-FULL",
                        "cost": 41, "expectedCost": 40, "fiscal": fiscal, "expectedFiscal": fiscal}]},
                        {"Cookie": cookie})
                finally:
                    release.set()
                result = future.result(timeout=10)
        self.assertFalse(result["model_check"]["evaluated"], result)
        self.assertIn("financial_inputs_changed_during_evaluation", result["data_gaps"])
        self.assertNotIn("offers", result["model_check"])
        self.assertEqual(result["price_quotes"], [])
        self.assertFalse(result["financial_quotes_verified"])

    def test_catalog_quote_rechecks_the_first_deadline_after_the_second_model_finishes(self):
        client = "catalog-pair-expiry-race"
        owner, _ = self._login_cookie(client + "@example.com")
        db.upsert_user_ml_link(owner, client, ml_user_id="42", seller_id="42")
        fiscal = {"taxRegime": "simple", "simpleTaxRate": 6, "minimumMarginPercent": 24,
                  "icmsStDecision": "included_in_cost", "evidenceStatus": "user_informed"}
        db.upsert_intelligence_finance_cache(owner, client, {
            "costBySku": {"SYNTHETIC-FULL": 40, "SYNTHETIC-OUTSIDE": 40},
            "fiscalBySku": {"SYNTHETIC-FULL": fiscal, "SYNTHETIC-OUTSIDE": fiscal}}, [])
        pair = self._catalog_signed_pair(client)
        first = pair["offer_receipts"][0]
        first["receipt"]["expires_at"] = first["receipt"]["observed_at"] + 30
        first["receipt_signature"] = self._catalog_receipt_signature(first["receipt"])
        for offset, evaluated in ((-.001, True), (0, False), (1, False)):
            with self.subTest(expiry_offset=offset):
                clock, invocations = [first["receipt"]["observed_at"] + 1], []

                def external_model(*args, **kwargs):
                    invocations.append(True)
                    if len(invocations) == 2:
                        clock[0] = first["receipt"]["expires_at"] + offset
                    return subprocess.CompletedProcess(args[0], 0,
                        stdout='{"available":true,"margin":99}', stderr="")

                with patch("catalog_full_finance.time.time", side_effect=lambda: clock[0]), \
                        patch("catalog_full_finance.subprocess.run", side_effect=external_model):
                    result = self._post_json("/internal/catalog-full/quote", pair,
                        {"X-COMPETITIVE-WORKER-SECRET": "local-worker-secret"})
                self.assertIs(result["model_check"]["evaluated"], evaluated, result)
                if not evaluated:
                    self.assertIn("official_receipt_expired_or_invalid", result["data_gaps"])
                    self.assertNotIn("offers", result["model_check"])
                self.assertEqual(result["price_quotes"], [])
                self.assertFalse(result["executed"])

    def test_catalog_quote_checks_saved_margin_with_the_existing_model_without_releasing_prices(self):
        client = "catalog-quote-model"
        owner, _ = self._login_cookie("catalog-quote-model@example.com")
        db.upsert_user_ml_link(owner, client, ml_user_id="42", seller_id="42")
        # Independently worked fixture: 80 - 8 - 8 - 40 - 4.80 = 19.20,
        # i.e. exactly 24% margin. No API or client data participates.
        for minimum, eligible in ((24, True), (24.01, False)):
            db.upsert_intelligence_finance_cache(owner, client, {
                "costBySku": {"SYNTHETIC-FULL": 40}, "fiscalBySku": {"SYNTHETIC-FULL": {
                    "taxRegime": "simple", "simpleTaxRate": 6,
                    "minimumMarginPercent": minimum, "icmsStDecision": "included_in_cost",
                    "evidenceStatus": "user_informed",
                }},
            }, [])
            request = Request(self.base_url + "/internal/catalog-full/quote", method="POST",
                              data=json.dumps(self._catalog_signed_receipt(client)).encode(), headers={
                                  "Content-Type": "application/json",
                                  "X-COMPETITIVE-WORKER-SECRET": "local-worker-secret",
                              })
            with urlopen(request, timeout=15) as response:
                result = json.load(response)
            with self.subTest(minimum=minimum):
                check = result.get("model_check", {})
                self.assertTrue(check.get("evaluated"))
                self.assertEqual(check["margin_eligible"], eligible)
                self.assertRegex(check["model_revision"], r"^[a-f0-9]{64}$")
                self.assertEqual(result["price_quotes"], [])
                self.assertFalse(result["financial_quotes_verified"])
                self.assertFalse(result["executed"])

    def test_catalog_quote_uses_the_purchase_tax_decision_saved_by_the_existing_http_profile(self):
        client = "catalog-quote-canonical-tax"
        owner, cookie = self._login_cookie("catalog-quote-canonical-tax@example.com")
        db.upsert_user_ml_link(owner, client, ml_user_id="42", seller_id="42")
        fiscal = {"taxRegime": "simple", "simpleTaxRate": 6, "minimumMarginPercent": 24,
                  "icmsStDecision": "included_in_cost", "evidenceStatus": "user_informed"}

        def save(change):
            request = Request(self.base_url + "/api/finance-profile", method="POST",
                              data=json.dumps({"skuChanges": [change]}).encode(),
                              headers={"Content-Type": "application/json", "Cookie": cookie})
            with urlopen(request, timeout=15) as response:
                return json.load(response)

        def evaluate():
            request = Request(self.base_url + "/internal/catalog-full/quote", method="POST",
                              data=json.dumps(self._catalog_signed_receipt(client)).encode(),
                              headers={"Content-Type": "application/json",
                                       "X-COMPETITIVE-WORKER-SECRET": "local-worker-secret"})
            with urlopen(request, timeout=15) as response:
                return json.load(response)

        saved = save({"sku": "SYNTHETIC-FULL", "cost": 40, "expectedCost": None,
                      "fiscal": fiscal, "expectedFiscal": None})
        self.assertTrue(saved["ok"])
        stored = saved["profile"]["fiscalBySku"]["SYNTHETIC-FULL"]
        self.assertEqual(stored["icmsStDecision"], "included_in_cost")
        self.assertNotIn("purchaseTaxTreatment", stored)
        result = evaluate()
        self.assertTrue(result["model_check"]["evaluated"], result)
        self.assertTrue(result["model_check"]["margin_eligible"])
        self.assertEqual(result["price_quotes"], [])
        self.assertFalse(result["executed"])

        # A draft-only alias cannot override an unknown canonical decision.
        save({"sku": "SYNTHETIC-FULL", "expectedFiscal": stored,
              "fiscalPatch": {"icmsStDecision": "unknown", "purchaseTaxTreatment": "included_in_cost"}})
        blocked = evaluate()
        self.assertFalse(blocked["model_check"]["evaluated"])
        self.assertIn("purchase_tax_treatment_missing", blocked["data_gaps"])

    def test_catalog_quote_revalidates_only_its_saved_sku_after_concurrent_profile_edits(self):
        from concurrent.futures import ThreadPoolExecutor

        fiscal = {"taxRegime": "simple", "simpleTaxRate": 6, "minimumMarginPercent": 24,
                  "icmsStDecision": "included_in_cost", "evidenceStatus": "user_informed"}
        edits = [
            ("cost", {"sku": "SYNTHETIC-FULL", "cost": 41, "expectedCost": 40,
                      "fiscal": fiscal, "expectedFiscal": fiscal}, False),
            ("tax", {"sku": "SYNTHETIC-FULL", "fiscalPatch": {"simpleTaxRate": 7},
                     "expectedFiscal": fiscal}, False),
            ("other", {"sku": "OTHER-SYNTHETIC", "cost": 99, "expectedCost": None,
                       "fiscal": fiscal, "expectedFiscal": None}, True),
        ]
        for label, edit, evaluated in edits:
            with self.subTest(edit=label):
                client = "catalog-quote-profile-race-" + label
                owner, cookie = self._login_cookie(client + "@example.com")
                db.upsert_user_ml_link(owner, client, ml_user_id="42", seller_id="42")
                self._post_json("/api/finance-profile", {"skuChanges": [{"sku": "SYNTHETIC-FULL",
                                "cost": 40, "expectedCost": None, "fiscal": fiscal, "expectedFiscal": None}]},
                                {"Cookie": cookie})
                started, release = threading.Event(), threading.Event()

                def bounded_external_model(*args, **kwargs):
                    started.set()
                    if not release.wait(5):
                        raise TimeoutError("Synthetic model not released")
                    return subprocess.CompletedProcess(args[0], 0,
                            stdout='{"available":true,"margin":99}', stderr="")

                with patch("catalog_full_finance.subprocess.run", side_effect=bounded_external_model):
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        future = pool.submit(self._post_json, "/internal/catalog-full/quote",
                                             self._catalog_signed_receipt(client),
                                             {"X-COMPETITIVE-WORKER-SECRET": "local-worker-secret"})
                        try:
                            self.assertTrue(started.wait(5), "Quote did not reach the external model")
                            self._post_json("/api/finance-profile", {"skuChanges": [edit]}, {"Cookie": cookie})
                        finally:
                            release.set()
                        result = future.result(timeout=10)
                self.assertIs(result["model_check"]["evaluated"], evaluated, result)
                if evaluated:
                    self.assertRegex(result["model_check"]["financial_input_revision"], r"^[a-f0-9]{64}$")
                    self.assertNotIn("financial_inputs_changed_during_evaluation", result["data_gaps"])
                else:
                    self.assertIn("financial_inputs_changed_during_evaluation", result["data_gaps"])
                    self.assertNotIn("margin_eligible", result["model_check"])
                self.assertEqual(result["price_quotes"], [])
                self.assertFalse(result["financial_quotes_verified"])
                self.assertFalse(result["executed"])

    def test_catalog_quote_uses_saved_real_inputs_without_crediting_net_product_cost_twice(self):
        client = "catalog-quote-real-net"
        owner, cookie = self._login_cookie("catalog-quote-real-net@example.com")
        db.upsert_user_ml_link(owner, client, ml_user_id="42", seller_id="42")
        fiscal = {"taxRegime": "real", "minimumMarginPercent": 10.785,
                  "costBasis": "net", "icmsStDecision": "included_in_cost",
                  "evidenceStatus": "document_confirmed", "originState": "SP",
                  "destinationState": "SP", "saleType": "b2c", "difalStatus": "disabled",
                  "difalEnabled": False, "freightCreditEnabled": False,
                  "ipiInputRate": 0, "icmsInputRate": 0, "pisCofinsInputRate": 9.25,
                  "ipiOutputRate": 0, "icmsOutputRate": 12, "pisCofinsOutputRate": 9.25}

        post = self._post_json

        saved = post("/api/finance-profile", {"skuChanges": [{"sku": "SYNTHETIC-FULL",
                     "cost": 40, "expectedCost": None, "fiscal": fiscal, "expectedFiscal": None}]},
                     {"Cookie": cookie})
        # Synthetic, independently worked scenario: receipt64; output ICMS9.60;
        # PIS/COFINS6.512 less commission credit0.74. Profit8.628 =10.785%.
        # Net product cost40 cannot generate another product credit3.70.
        for minimum, eligible in ((10.785, True), (10.786, False)):
            if minimum != 10.785:
                saved = post("/api/finance-profile", {"skuChanges": [{"sku": "SYNTHETIC-FULL",
                             "expectedFiscal": saved["profile"]["fiscalBySku"]["SYNTHETIC-FULL"],
                             "fiscalPatch": {"minimumMarginPercent": minimum}}]}, {"Cookie": cookie})
            result = post("/internal/catalog-full/quote", self._catalog_signed_receipt(client),
                          {"X-COMPETITIVE-WORKER-SECRET": "local-worker-secret"})
            with self.subTest(minimum=minimum):
                self.assertTrue(result["model_check"]["evaluated"], result)
                self.assertEqual(result["model_check"]["margin_eligible"], eligible)
                self.assertEqual(result["price_quotes"], [])
                self.assertFalse(result["financial_quotes_verified"])
                self.assertFalse(result["executed"])

    def test_catalog_quote_uses_explicit_presumed_rate_without_reusing_simple_or_real_defaults(self):
        client = "catalog-quote-presumed"
        owner, cookie = self._login_cookie("catalog-quote-presumed@example.com")
        db.upsert_user_ml_link(owner, client, ml_user_id="42", seller_id="42")
        fiscal = {"taxRegime": "presumed", "minimumMarginPercent": 25,
                  "costBasis": "gross", "icmsStDecision": "out_of_scope",
                  "evidenceStatus": "user_informed", "originState": "SP",
                  "destinationState": "SP", "saleType": "b2c", "difalStatus": "disabled",
                  "difalEnabled": False, "freightCreditEnabled": False,
                  "ipiInputRate": 0, "icmsInputRate": 0, "pisCofinsInputRate": 0,
                  "ipiOutputRate": 0, "icmsOutputRate": 0, "pisCofinsOutputRate": 0,
                  "presumedTaxRate": 5, "simpleTaxRate": 90}

        post = self._post_json

        saved = post("/api/finance-profile", {"skuChanges": [{"sku": "SYNTHETIC-FULL",
                     "cost": 40, "expectedCost": None, "fiscal": fiscal, "expectedFiscal": None}]},
                     {"Cookie": cookie})
        # Explicit synthetic rate5%; 64 - 40 - 4 =20, i.e.25%.
        for minimum, eligible in ((25, True), (25.01, False)):
            if minimum != 25:
                saved = post("/api/finance-profile", {"skuChanges": [{"sku": "SYNTHETIC-FULL",
                             "expectedFiscal": saved["profile"]["fiscalBySku"]["SYNTHETIC-FULL"],
                             "fiscalPatch": {"minimumMarginPercent": minimum}}]}, {"Cookie": cookie})
            result = post("/internal/catalog-full/quote", self._catalog_signed_receipt(client),
                          {"X-COMPETITIVE-WORKER-SECRET": "local-worker-secret"})
            with self.subTest(minimum=minimum):
                self.assertTrue(result["model_check"]["evaluated"], result)
                self.assertEqual(result["model_check"]["margin_eligible"], eligible)
                self.assertEqual(result["price_quotes"], [])
                self.assertFalse(result["financial_quotes_verified"])
                self.assertFalse(result["executed"])

    def test_catalog_quote_detailed_profiles_keep_unknown_rates_and_credit_decisions_blocked(self):
        client = "catalog-quote-fiscal-gaps"
        owner, cookie = self._login_cookie("catalog-quote-fiscal-gaps@example.com")
        db.upsert_user_ml_link(owner, client, ml_user_id="42", seller_id="42")
        base = {"taxRegime": "real", "minimumMarginPercent": 10.785,
                "costBasis": "net", "icmsStDecision": "included_in_cost",
                "evidenceStatus": "document_confirmed", "originState": "SP",
                "destinationState": "SP", "saleType": "b2c", "difalStatus": "disabled",
                "difalEnabled": False, "freightCreditEnabled": False,
                "ipiInputRate": 0, "icmsInputRate": 0, "pisCofinsInputRate": 9.25,
                "ipiOutputRate": 0, "icmsOutputRate": 12, "pisCofinsOutputRate": 9.25}

        post = self._post_json

        saved = post("/api/finance-profile", {"skuChanges": [{"sku": "SYNTHETIC-FULL",
                     "cost": 40, "expectedCost": None, "fiscal": base, "expectedFiscal": None}]},
                     {"Cookie": cookie})
        cases = [({"taxRegime": "mei"}, "financial_regime_not_yet_supported"),
                 ({"costBasis": None}, "cost_basis_missing_or_invalid"),
                 ({"costBasis": {"value": "net"}}, "cost_basis_missing_or_invalid"),
                 ({"originState": ["SP"]}, "fiscal_states_missing_or_invalid"),
                 ({"destinationState": "XX"}, "fiscal_states_missing_or_invalid"),
                 ({"saleType": None}, "sale_type_missing_or_invalid"),
                 ({"difalStatus": "unknown", "difalEnabled": None}, "difal_decision_missing_or_conflicting"),
                 ({"difalStatus": "enabled"}, "difal_decision_missing_or_conflicting"),
                 ({"difalStatus": "enabled", "difalEnabled": True}, "destination_icms_missing_or_invalid"),
                 ({"difalStatus": "enabled", "difalEnabled": True, "destinationIcmsRate": 100},
                  "destination_icms_missing_or_invalid"),
                 ({"freightCreditEnabled": None}, "freight_credit_decision_missing"),
                 ({"freightCreditEnabled": True}, "freight_credit_rate_missing_or_invalid"),
                 ({"evidenceStatus": "user_informed"}, "purchase_credit_documentation_missing"),
                 ({"taxRegime": "presumed"}, "presumed_tax_rate_missing_or_invalid"),
                 ({"taxRegime": "presumed", "presumedTaxRate": 5, "freightCreditEnabled": True},
                  "freight_credit_regime_incompatible")]
        for field in ("ipiInputRate", "icmsInputRate", "pisCofinsInputRate",
                      "ipiOutputRate", "icmsOutputRate", "pisCofinsOutputRate"):
            cases.extend(({field: value}, "detailed_fiscal_rate_missing_or_invalid")
                         for value in (None, True, "9.25", -1, 101, 10 ** 400))
        for changes, gap in cases:
            with self.subTest(changes=changes):
                saved = post("/api/finance-profile", {"skuChanges": [{"sku": "SYNTHETIC-FULL",
                             "expectedFiscal": saved["profile"]["fiscalBySku"]["SYNTHETIC-FULL"],
                             "fiscal": {**base, **changes}}]}, {"Cookie": cookie})
                result = post("/internal/catalog-full/quote", self._catalog_signed_receipt(client),
                              {"X-COMPETITIVE-WORKER-SECRET": "local-worker-secret"})
                self.assertFalse(result["model_check"]["evaluated"])
                self.assertIn(gap, result["data_gaps"])
                self.assertEqual(result["price_quotes"], [])
                self.assertFalse(result["executed"])

    def test_catalog_quote_keeps_saved_freight_credits_and_difal_in_the_existing_model(self):
        client = "catalog-quote-real-difal"
        owner, cookie = self._login_cookie("catalog-quote-real-difal@example.com")
        db.upsert_user_ml_link(owner, client, ml_user_id="42", seller_id="42")
        base = {"taxRegime": "real", "costBasis": "gross", "icmsStDecision": "included_in_cost",
                "evidenceStatus": "document_confirmed", "originState": "SP", "saleType": "b2c",
                "difalStatus": "enabled", "difalEnabled": True, "destinationIcmsRate": 18,
                "freightCreditEnabled": True, "freightIcmsCreditRate": 12,
                "ipiInputRate": 5, "icmsInputRate": 12, "pisCofinsInputRate": 9.25,
                "ipiOutputRate": 0, "icmsOutputRate": 12, "pisCofinsOutputRate": 9.25}
        saved_fiscal = None
        # Worked synthetic scenarios, not legal tax determinations. Gross cost40:
        # net ICMS3.84 + net PIS1.332 = tax5.172. Profit before DIFAL18.828.
        # RJ single-base DIFAL4.80 => margin17.535%; GO existing double-base
        # scenario DIFAL5.853658536585... => margin16.217926829268...%.
        for state, threshold in (("RJ", 17.535), ("GO", 16.217926)):
            for minimum, eligible in ((threshold, True), (threshold + .000001, False)):
                with self.subTest(destination=state, minimum=minimum):
                    fiscal = {**base, "destinationState": state, "minimumMarginPercent": minimum}
                    body = {"skuChanges": [{"sku": "SYNTHETIC-FULL", "cost": 40,
                            "expectedCost": None if saved_fiscal is None else 40,
                            "fiscal": fiscal, "expectedFiscal": saved_fiscal}]}
                    request = Request(self.base_url + "/api/finance-profile", method="POST",
                                      data=json.dumps(body).encode(),
                                      headers={"Content-Type": "application/json", "Cookie": cookie})
                    with urlopen(request, timeout=15) as response:
                        saved_fiscal = json.load(response)["profile"]["fiscalBySku"]["SYNTHETIC-FULL"]
                    request = Request(self.base_url + "/internal/catalog-full/quote", method="POST",
                                      data=json.dumps(self._catalog_signed_receipt(client)).encode(),
                                      headers={"Content-Type": "application/json",
                                               "X-COMPETITIVE-WORKER-SECRET": "local-worker-secret"})
                    with urlopen(request, timeout=15) as response:
                        result = json.load(response)
                    self.assertTrue(result["model_check"]["evaluated"], result)
                    self.assertEqual(result["model_check"]["margin_eligible"], eligible)
                    self.assertEqual(result["price_quotes"], [])
                    self.assertFalse(result["financial_quotes_verified"])
                    self.assertFalse(result["executed"])

    def test_finance_profile_rejects_overflowing_costs_without_saving_or_server_errors(self):
        client = "catalog-profile-cost-bounds"
        owner, cookie = self._login_cookie("catalog-profile-cost-bounds@example.com")
        db.upsert_user_ml_link(owner, client, ml_user_id="42", seller_id="42")
        for field in ("cost", "expectedCost"):
            with self.subTest(field=field):
                change = {"sku": "SYNTHETIC-FULL", "cost": 40, "expectedCost": None,
                          "fiscal": {}, "expectedFiscal": None, field: 10 ** 400}
                request = Request(self.base_url + "/api/finance-profile", method="POST",
                                  data=json.dumps({"skuChanges": [change]}).encode(),
                                  headers={"Content-Type": "application/json", "Cookie": cookie})
                with self.assertRaises(HTTPError) as raised:
                    urlopen(request, timeout=15)
                self.assertEqual(raised.exception.code, 400)
                self.assertFalse(json.load(raised.exception)["ok"])
        with urlopen(Request(self.base_url + "/api/finance-profile", headers={"Cookie": cookie}), timeout=15) as response:
            stored = json.load(response)
        self.assertNotIn("SYNTHETIC-FULL", (stored.get("profile") or {}).get("costBySku", {}))

    def test_catalog_quote_preserves_the_signed_payload_across_numeric_json_roundtrips(self):
        client = "catalog-quote-wire-numbers"
        owner, _ = self._login_cookie("catalog-quote-wire-numbers@example.com")
        db.upsert_user_ml_link(owner, client, ml_user_id="42", seller_id="42")
        db.upsert_intelligence_finance_cache(owner, client, {
            "costBySku": {"SYNTHETIC-FULL": 40}, "fiscalBySku": {"SYNTHETIC-FULL": {
                "taxRegime": "simple", "simpleTaxRate": 6, "minimumMarginPercent": 24,
                "icmsStDecision": "included_in_cost", "evidenceStatus": "user_informed",
            }},
        }, [])
        envelope = self._catalog_signed_receipt(client)
        envelope["receipt"]["receipt_quote"]["price"] = 80.0
        envelope["receipt_signature"] = self._catalog_receipt_signature(envelope["receipt"])
        envelope["receipt_payload"] = json.dumps(envelope["receipt"], sort_keys=True, separators=(",", ":"),
                                                 ensure_ascii=True, allow_nan=False)
        # An ordinary JSON/JavaScript hop preserves numeric value, not 80.0's spelling.
        envelope["receipt"]["receipt_quote"]["price"] = 80
        request = Request(self.base_url + "/internal/catalog-full/quote", method="POST",
                          data=json.dumps(envelope).encode(), headers={"Content-Type": "application/json",
                              "X-COMPETITIVE-WORKER-SECRET": "local-worker-secret"})
        with urlopen(request, timeout=15) as response:
            result = json.load(response)
        self.assertTrue(result["model_check"]["evaluated"], result)
        self.assertTrue(result["model_check"]["margin_eligible"])
        self.assertEqual(result["price_quotes"], [])
        self.assertFalse(result["executed"])

    def test_catalog_quote_rejects_a_changed_view_of_the_opaque_signed_payload(self):
        client = "catalog-quote-opaque-mismatch"
        owner, _ = self._login_cookie("catalog-quote-opaque-mismatch@example.com")
        db.upsert_user_ml_link(owner, client, ml_user_id="42", seller_id="42")
        db.upsert_intelligence_finance_cache(owner, client, {"costBySku": {"SYNTHETIC-FULL": 40}}, [])
        envelope = self._catalog_signed_receipt(client)
        envelope["receipt_payload"] = json.dumps(envelope["receipt"], sort_keys=True, separators=(",", ":"),
                                                 ensure_ascii=True, allow_nan=False)
        envelope["receipt"]["receipt_quote"]["shipping_cost"] = 0
        request = Request(self.base_url + "/internal/catalog-full/quote", method="POST",
                          data=json.dumps(envelope).encode(), headers={"Content-Type": "application/json",
                              "X-COMPETITIVE-WORKER-SECRET": "local-worker-secret"})
        with urlopen(request, timeout=15) as response:
            result = json.load(response)
        self.assertFalse(result["model_check"]["evaluated"])
        self.assertIn("official_receipt_payload_mismatch", result["data_gaps"])
        self.assertEqual(result["price_quotes"], [])
        self.assertFalse(result["executed"])

    def test_catalog_quote_rechecks_receipt_expiration_after_model_evaluation(self):
        client = "catalog-quote-expiry-race"
        owner, cookie = self._login_cookie("catalog-quote-expiry-race@example.com")
        db.upsert_user_ml_link(owner, client, ml_user_id="42", seller_id="42")
        fiscal = {"taxRegime": "simple", "simpleTaxRate": 6, "minimumMarginPercent": 24,
                  "icmsStDecision": "included_in_cost", "evidenceStatus": "user_informed"}
        self._post_json("/api/finance-profile", {"skuChanges": [{"sku": "SYNTHETIC-FULL",
                        "cost": 40, "expectedCost": None, "fiscal": fiscal, "expectedFiscal": None}]},
                        {"Cookie": cookie})
        payload = self._catalog_signed_receipt(client)
        for offset, evaluated in ((-.001, True), (0, False), (1, False)):
            with self.subTest(expiry_offset=offset):
                clock = [payload["receipt"]["observed_at"] + 1]

                def external_model(*args, **kwargs):
                    clock[0] = payload["receipt"]["expires_at"] + offset
                    return subprocess.CompletedProcess(args[0], 0,
                            stdout='{"available":true,"margin":99}', stderr="")

                with patch("catalog_full_finance.time.time", side_effect=lambda: clock[0]), \
                        patch("catalog_full_finance.subprocess.run", side_effect=external_model):
                    result = self._post_json("/internal/catalog-full/quote", payload,
                                             {"X-COMPETITIVE-WORKER-SECRET": "local-worker-secret"})
                self.assertIs(result["model_check"]["evaluated"], evaluated, result)
                if not evaluated:
                    self.assertIn("official_receipt_expired_or_invalid", result["data_gaps"])
                    self.assertNotIn("margin_eligible", result["model_check"])
                self.assertEqual(result["price_quotes"], [])
                self.assertFalse(result["financial_quotes_verified"])
                self.assertFalse(result["executed"])

    def test_catalog_quote_rejects_expired_tampered_or_foreign_receipts_before_model_evaluation(self):
        client = "catalog-quote-receipt-proof"
        owner, _ = self._login_cookie("catalog-quote-receipt-proof@example.com")
        db.upsert_user_ml_link(owner, client, ml_user_id="42", seller_id="42")
        db.upsert_intelligence_finance_cache(owner, client, {
            "costBySku": {"SYNTHETIC-FULL": 40}, "fiscalBySku": {"SYNTHETIC-FULL": {
                "taxRegime": "simple", "simpleTaxRate": 6, "minimumMarginPercent": 20,
                "icmsStDecision": "included_in_cost", "evidenceStatus": "user_informed",
            }},
        }, [])
        # A structurally valid five-minute receipt, already expired five minutes ago.
        expired = self._catalog_signed_receipt(client, observed_before=600)
        tampered = self._catalog_signed_receipt(client)
        tampered["receipt"]["receipt_quote"]["shipping_cost"] = 0
        foreign = self._catalog_signed_receipt("another-catalog-account")
        foreign["client_id"] = client
        for payload, gap in ((expired, "official_receipt_expired_or_invalid"),
                             (tampered, "official_receipt_signature_invalid"),
                             (foreign, "official_receipt_binding_invalid")):
            with self.subTest(gap=gap):
                request = Request(self.base_url + "/internal/catalog-full/quote", method="POST",
                                  data=json.dumps(payload).encode(), headers={
                                      "Content-Type": "application/json",
                                      "X-COMPETITIVE-WORKER-SECRET": "local-worker-secret",
                                  })
                with urlopen(request, timeout=15) as response:
                    result = json.load(response)
                self.assertFalse(result["model_check"]["evaluated"])
                self.assertIn(gap, result["data_gaps"])
                self.assertNotIn("margin_eligible", result["model_check"])
                self.assertEqual(result["price_quotes"], [])
                self.assertFalse(result["financial_quotes_verified"])

    def test_catalog_quote_does_not_invent_a_minimum_margin_when_the_policy_is_missing(self):
        client = "catalog-quote-no-margin-policy"
        owner, _ = self._login_cookie("catalog-quote-no-margin-policy@example.com")
        db.upsert_user_ml_link(owner, client, ml_user_id="42", seller_id="42")
        db.upsert_intelligence_finance_cache(owner, client, {
            "costBySku": {"SYNTHETIC-FULL": 40}, "fiscalBySku": {"SYNTHETIC-FULL": {
                "taxRegime": "simple", "simpleTaxRate": 6,
                "icmsStDecision": "included_in_cost", "evidenceStatus": "user_informed",
            }},
        }, [])
        payload = self._catalog_signed_receipt(client)
        payload["margin_verified"] = True
        payload["minimumMarginPercent"] = 0
        request = Request(self.base_url + "/internal/catalog-full/quote", method="POST",
                          data=json.dumps(payload).encode(), headers={
                              "Content-Type": "application/json",
                              "X-COMPETITIVE-WORKER-SECRET": "local-worker-secret",
                          })
        with urlopen(request, timeout=15) as response:
            result = json.load(response)
        self.assertFalse(result["model_check"]["evaluated"])
        self.assertIn("minimum_margin_missing_or_invalid", result["data_gaps"])
        self.assertEqual(result["price_quotes"], [])

    def test_catalog_quote_blocks_out_of_range_saved_numbers_without_a_traceback(self):
        client = "catalog-quote-extreme-number"
        owner, _ = self._login_cookie("catalog-quote-extreme-number@example.com")
        db.upsert_user_ml_link(owner, client, ml_user_id="42", seller_id="42")
        for origin in ("saved_cost", "signed_receipt"):
            with self.subTest(origin=origin):
                db.upsert_intelligence_finance_cache(owner, client, {
                    "costBySku": {"SYNTHETIC-FULL": 10 ** 400 if origin == "saved_cost" else 40},
                    "fiscalBySku": {"SYNTHETIC-FULL": {
                        "taxRegime": "simple", "simpleTaxRate": 6, "minimumMarginPercent": 20,
                        "icmsStDecision": "included_in_cost", "evidenceStatus": "user_informed",
                    }},
                }, [])
                payload = self._catalog_signed_receipt(client)
                if origin == "signed_receipt":
                    payload["receipt"]["receipt_quote"]["price"] = 10 ** 400
                    payload["receipt_signature"] = self._catalog_receipt_signature(payload["receipt"])
                request = Request(self.base_url + "/internal/catalog-full/quote", method="POST",
                                  data=json.dumps(payload).encode(), headers={
                                      "Content-Type": "application/json",
                                      "X-COMPETITIVE-WORKER-SECRET": "local-worker-secret",
                                  })
                with urlopen(request, timeout=15) as response:
                    result = json.load(response)
                self.assertFalse(result["model_check"]["evaluated"])
                self.assertIn("financial_numeric_input_missing", result["data_gaps"])
                self.assertEqual(result["price_quotes"], [])


    def test_catalog_quote_parallel_checks_share_the_render_capacity_without_overlapping(self):
        client = "catalog-quote-capacity"
        owner, _ = self._login_cookie("catalog-quote-capacity@example.com")
        db.upsert_user_ml_link(owner, client, ml_user_id="42", seller_id="42")
        db.upsert_intelligence_finance_cache(owner, client, {
            "costBySku": {"SYNTHETIC-FULL": 40}, "fiscalBySku": {"SYNTHETIC-FULL": {
                "taxRegime": "simple", "simpleTaxRate": 6, "minimumMarginPercent": 20,
                "icmsStDecision": "included_in_cost", "evidenceStatus": "user_informed",
            }},
        }, [])
        entered, release = threading.Event(), threading.Event()
        real_run = subprocess.run
        results, errors = [], []

        def delayed_external_process(*args, **kwargs):
            entered.set()
            if not release.wait(10):
                raise TimeoutError("synthetic process barrier timed out")
            return real_run(*args, **kwargs)

        def request_quote():
            request = Request(self.base_url + "/internal/catalog-full/quote", method="POST",
                              data=json.dumps(self._catalog_signed_receipt(client)).encode(), headers={
                                  "Content-Type": "application/json",
                                  "X-COMPETITIVE-WORKER-SECRET": "local-worker-secret",
                              })
            with urlopen(request, timeout=15) as response:
                return json.load(response)

        def first_request():
            try:
                results.append(request_quote())
            except Exception as exc:
                errors.append(exc)

        # Delay only the OS subprocess boundary; the model and HTTP/DB paths are real.
        with patch("catalog_full_finance.subprocess.run", side_effect=delayed_external_process):
            worker = threading.Thread(target=first_request)
            worker.start()
            try:
                self.assertTrue(entered.wait(5), "first HTTP request did not reach the Node boundary")
                second = request_quote()
                self.assertFalse(second["model_check"]["evaluated"])
                self.assertIn("financial_model_busy", second["data_gaps"])
                self.assertEqual(second["price_quotes"], [])
            finally:
                release.set()
                # HTTP and subprocess have deadlines; never restore the boundary
                # or delete shared fixtures while the owned request is alive.
                worker.join()
            self.assertFalse(worker.is_alive())
            self.assertEqual(errors, [])
            self.assertTrue(results[0]["model_check"]["evaluated"])




    def test_catalog_quote_saved_finance_does_not_certify_unproved_receipts(self):
        owner, _ = self._login_cookie("catalog-quote-saved-finance@example.com")
        db.upsert_user_ml_link(owner, "catalog-quote-saved-finance", ml_user_id="42", seller_id="42")
        db.upsert_intelligence_finance_cache(owner, "catalog-quote-saved-finance", {
            "costBySku": {"SYNTHETIC-FULL": 40},
            "fiscalBySku": {"SYNTHETIC-FULL": {"taxRegime": "simple", "simpleTaxRate": 6}},
        }, [])
        payload = {"client_id": "catalog-quote-saved-finance", "seller_id": "42",
                   "margin_verified": True, "promotion_compatibility_verified": True,
                   "competitiveness_verified": True, "receipt_quote": {
                       "available": True, "price": 80, "receipt_before_cost_tax": 64,
                       "sale_fee": 8, "shipping_cost": 8, "rebate": 0,
                   }}
        request = Request(self.base_url + "/internal/catalog-full/quote", method="POST",
                          data=json.dumps(payload).encode(), headers={
                              "Content-Type": "application/json",
                              "X-COMPETITIVE-WORKER-SECRET": "local-worker-secret",
                          })
        with urlopen(request, timeout=15) as response:
            result = json.load(response)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(result["status"], "strategy_without_values")
        self.assertEqual(result["price_quotes"], [])
        self.assertFalse(result["financial_quotes_verified"])
        self.assertIn("financial_quote_producer_pending", result["data_gaps"])
        self.assertFalse(result["executed"])
        self.assertNotIn("profile", result)

    def test_catalog_quote_rejects_invalid_and_oversized_requests_without_values(self):
        for raw in (b"null", b"[]", b"{", b"{}", b" " * 128_001,
                    b'{"nested":' + b'[' * 40_000 + b'0' + b']' * 40_000 + b'}',
                    b'{"client_id":"synthetic","seller_id":42}'):
            with self.subTest(body_length=len(raw)):
                request = Request(self.base_url + "/internal/catalog-full/quote", method="POST",
                                  data=raw, headers={"Content-Type": "application/json",
                                                    "X-COMPETITIVE-WORKER-SECRET": "local-worker-secret"})
                with self.assertRaises(HTTPError) as caught:
                    urlopen(request, timeout=15)
                response = caught.exception
                try:
                    self.assertEqual(response.code, 400)
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
                    self.assertEqual(json.load(response), {"ok": False, "error": "invalid_quote_request"})
                finally:
                    response.close()

    def test_catalog_quote_rejects_unauthorized_or_mismatched_account_requests(self):
        owner, _ = self._login_cookie("catalog-quote-isolation@example.com")
        db.upsert_user_ml_link(owner, "catalog-quote-isolation", ml_user_id="42", seller_id="42")
        for secret, client_id, seller_id, expected_status in (
            ("", "catalog-quote-isolation", "42", 401),
            ("wrong-secret", "catalog-quote-isolation", "42", 401),
            ("wrong-é", "catalog-quote-isolation", "42", 401),
            ("local-worker-secret", "unknown-catalog-account", "42", 403),
            ("local-worker-secret", "catalog-quote-isolation", "43", 403),
        ):
            with self.subTest(client=client_id, seller=seller_id, status=expected_status):
                request = Request(self.base_url + "/internal/catalog-full/quote", method="POST",
                                  data=json.dumps({"client_id": client_id, "seller_id": seller_id}).encode(),
                                  headers={"Content-Type": "application/json",
                                           "X-COMPETITIVE-WORKER-SECRET": secret})
                with self.assertRaises(HTTPError) as caught:
                    urlopen(request, timeout=15)
                response = caught.exception
                try:
                    self.assertEqual(response.code, expected_status)
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
                    result = json.load(response)
                    self.assertFalse(result["ok"])
                    self.assertNotIn("price_quotes", result)
                    self.assertNotIn("profile", result)
                finally:
                    response.close()

    def test_catalog_quote_does_not_accept_caller_margin_flags_without_saved_finance(self):
        owner, _ = self._login_cookie("catalog-quote-synthetic@example.com")
        db.upsert_user_ml_link(owner, "catalog-quote-synthetic", ml_user_id="42", seller_id="42")
        payload = {
            "client_id": "catalog-quote-synthetic", "seller_id": "42",
            "full_item_id": "MLB1", "outside_item_id": "MLB2",
            "margin_verified": True, "promotion_compatibility_verified": True,
            "competitiveness_verified": True,
        }
        request = Request(self.base_url + "/internal/catalog-full/quote", method="POST",
                          data=json.dumps(payload).encode(), headers={
                              "Content-Type": "application/json",
                              "X-COMPETITIVE-WORKER-SECRET": "local-worker-secret",
                          })
        with urlopen(request, timeout=15) as response:
            self.assertEqual(response.status, 200)
            result = json.load(response)
        self.assertEqual(result["status"], "strategy_without_values")
        self.assertEqual(result["price_quotes"], [])
        self.assertFalse(result["financial_quotes_verified"])
        self.assertIn("financial_profile_missing", result["data_gaps"])
        self.assertFalse(result["executed"])

    @classmethod
    def setUpClass(cls):
        db.init_db()
        # This suite shares one temporary database across modules in discovery.
        # Keep signup throttling fixtures local to these HTTP route tests.
        conn = db.get_conn()
        try:
            conn.execute("DELETE FROM self_signup_tokens")
        finally:
            conn.close()
        class UnavailableAgent(BaseHTTPRequestHandler):
            def do_GET(self):
                self.server.request_paths.append(self.path)
                raw = b'{"ok":false,"error":"synthetic_upstream_unavailable"}'
                self.send_response(503)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *_args):
                pass

        # Unconfigured HTTP fixtures must never reach the production agent.
        cls.agent = ThreadingHTTPServer(("127.0.0.1", 0), UnavailableAgent)
        cls.agent.request_paths = []
        cls.agent_thread = threading.Thread(target=cls.agent.serve_forever, daemon=True)
        cls.agent_thread.start()
        cls.agent_base_patch = patch.object(app, "AGENTE_ML_BASE_URL", f"http://127.0.0.1:{cls.agent.server_port}")
        cls.agent_base_patch.start()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        cls.base_url = f"http://127.0.0.1:{cls.server.server_port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)
        cls.agent_base_patch.stop()
        cls.agent.shutdown()
        cls.agent.server_close()
        cls.agent_thread.join(timeout=3)

    def setUp(self):
        self._governance_rule_loader = patch.object(
            app,
            "_load_snapshot_completeness_governance_rule",
            return_value=active_online_governance_rule(),
        )
        self._governance_rule_loader.start()

    def tearDown(self):
        self._governance_rule_loader.stop()

    def _login_cookie(self, email="cliente@example.com"):
        # Cada usuario de teste representa uma identidade Eduzz distinta.
        fixture_id = "1" if email == "cliente@example.com" else hashlib.sha256(email.encode()).hexdigest()[:12]
        existing = db.get_user_by_email(email)
        user_id = db.upsert_user_from_webhook(
            email=email,
            name="Cliente Teste",
            buyer_id=existing["eduzz_buyer_id"] if existing and existing["eduzz_buyer_id"] else f"buyer-{fixture_id}",
            contract_id=existing["eduzz_contract_id"] if existing and existing["eduzz_contract_id"] else f"contract-{fixture_id}",
            plan="ADS ML",
            status="active",
            expires_at=None,
        )
        db.set_password(user_id, auth.hash_password("123456"))
        token = auth.new_session_token()
        db.create_session(user_id, token, "127.0.0.1", "tests")
        return user_id, f"{auth.SESSION_COOKIE}={token}"

    def _admin_cookie(self):
        db.ensure_admin("admin@example.com", auth.hash_password("123456"))
        token = auth.create_admin_session("admin@example.com")
        return f"{auth.ADMIN_COOKIE}={token}"

    def test_listing_stock_http_is_account_scoped_and_requires_csrf(self):
        user_id,cookie=self._login_cookie('stock-reader@example.com')
        account_id=db.upsert_user_ml_link(user_id,client_id='stock-demo',seller_id='42',slot_number=1,admin_granted=True)
        session_token=cookie.split('=',1)[1]
        csrf=app._promotion_csrf_token(db.get_user_by_id(user_id),session_token)
        class Agent(BaseHTTPRequestHandler):
            wrong=False
            def do_GET(self):
                self.reply({k:v[0] for k,v in parse_qs(urlparse(self.path).query).items()})
            def do_POST(self):
                self.reply(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
            def reply(self,values):
                payload={'ok':True,'client_id':'foreign' if self.wrong else values['client_id'],
                         'item_id':values['item_id'],'observation':{'stock':{'full':{'quantity':0,'status':'observed'},'own':{'quantity':12,'status':'observed'}}}}
                raw=json.dumps(payload).encode();self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
            def log_message(self,*args):pass
        agent=ThreadingHTTPServer(('127.0.0.1',0),Agent)
        thread=threading.Thread(target=agent.serve_forever,daemon=True);thread.start()
        try:
            with patch.object(app,'AGENTE_ML_BASE_URL',f'http://127.0.0.1:{agent.server_port}'):
                query=urlencode({'item_id':'MLB1','account_id':account_id})
                with urlopen(Request(self.base_url+'/online/listing-observation?'+query,headers={'Cookie':cookie}),timeout=8) as response:
                    result=json.load(response)
                self.assertNotIn('client_id',result)
                self.assertEqual(result['observation']['stock']['full']['quantity'],0)
                self.assertEqual(result['observation']['stock']['own']['quantity'],12)
                for body,extra,status in (({'item_id':'MLB1'}, {},403),
                                          ({'item_id':'MLB1','account_id':999999},{'X-Promotion-CSRF':csrf},403),
                                          ({'item_id':'MLB1','client_id':'foreign'},{'X-Promotion-CSRF':csrf},400)):
                    req=Request(self.base_url+'/online/listing-observation',data=json.dumps(body).encode(),headers={'Cookie':cookie,'Content-Type':'application/json',**extra})
                    with self.assertRaises(HTTPError) as raised:urlopen(req,timeout=8)
                    self.assertEqual(raised.exception.code,status)
                    raised.exception.close()
                req=Request(self.base_url+'/online/listing-observation',data=b'{"item_id":"MLB1"}',headers={'Cookie':cookie,'Content-Type':'application/json','X-Promotion-CSRF':csrf})
                with urlopen(req,timeout=8) as response:self.assertTrue(json.load(response)['ok'])
                Agent.wrong=True
                with self.assertRaises(HTTPError) as raised:urlopen(Request(self.base_url+'/online/listing-observation?'+query,headers={'Cookie':cookie}),timeout=8)
                self.assertEqual(raised.exception.code,502)
                raised.exception.close()
        finally:
            agent.shutdown();agent.server_close();thread.join(timeout=3)

    def _no_redirect_opener(self):
        class NoRedirect(HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        return build_opener(NoRedirect)

    @staticmethod
    def _minimal_xlsx(sheet_name, rows):
        """Small valid OOXML workbook for the public upload seam; no external fixture."""
        ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
        cells = []
        for row_number, values in rows:
            row_cells = "".join(
                f'<c r="{chr(64 + column)}{row_number}" t="inlineStr"><is><t>{xml_escape(str(value))}</t></is></c>'
                for column, value in values.items()
            )
            cells.append(f'<row r="{row_number}">{row_cells}</row>')
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as workbook:
            workbook.writestr("xl/workbook.xml", (
                f'<workbook xmlns="{ns}" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                f'<sheets><sheet name="{xml_escape(sheet_name)}" sheetId="1" r:id="rId1"/></sheets></workbook>'
            ))
            workbook.writestr("xl/_rels/workbook.xml.rels", (
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Target="worksheets/sheet1.xml" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet"/>'
                '</Relationships>'
            ))
            workbook.writestr("xl/worksheets/sheet1.xml", f'<worksheet xmlns="{ns}"><sheetData>{"".join(cells)}</sheetData></worksheet>')
        return stream.getvalue()

    def test_self_signup_optional_contacts_and_brazil_country_code(self):
        cases = [({}, None), ({"phone": "", "cnpj": ""}, None),
                 ({"phone": "+55 (12) 99999-1234"}, "12999991234"),
                 ({"phone": "5512999991234"}, "12999991234"),
                 ({"phone": "0055 12 3333-4444"}, "1233334444"),
                 ({"phone": "(55) 99999-1234"}, "55999991234")]
        with patch.object(app, "_send_self_signup_email", return_value=True) as send:
            for index, (contacts, expected) in enumerate(cases):
                with self.subTest(contacts=contacts):
                    email = f"optional-{index}@example.com"
                    request = Request(f"{self.base_url}/cadastro", data=urlencode({
                        "name": "Teste", "email": email, **contacts}).encode())
                    with urlopen(request, timeout=5) as response:
                        self.assertEqual(response.status, 200)
                    conn = db.get_conn()
                    try:
                        row = conn.execute("SELECT phone,cnpj FROM self_signup_tokens WHERE email=?", (email,)).fetchone()
                        self.assertEqual(tuple(row), (expected, None))
                    finally:
                        conn.close()
                    self.assertIsNone(db.get_user_by_email(email))
            self.assertEqual(send.call_count, len(cases))

    def test_self_signup_contact_errors_identify_only_the_invalid_field(self):
        for contacts, expected, excluded in [
                ({"phone": "+55 12 123"}, "Telefone invalido", "CNPJ invalido"),
                ({"phone": "+1 212 555-1234"}, "Telefone invalido", "CNPJ invalido"),
                ({"phone": "129999912345"}, "Telefone invalido", "CNPJ invalido"),
                ({"cnpj": "123"}, "CNPJ invalido", "Telefone invalido")]:
            with self.subTest(contacts=contacts), patch.object(app, "_send_self_signup_email") as send:
                req = Request(f"{self.base_url}/cadastro", data=urlencode({
                    "name": "Teste", "email": "invalid-contact@example.com", **contacts}).encode())
                with self.assertRaises(HTTPError) as denied:
                    urlopen(req, timeout=5)
                self.assertEqual(denied.exception.code, 400)
                body = denied.exception.read().decode()
                denied.exception.close()
                self.assertIn(expected, body)
                self.assertNotIn(excluded, body)
                send.assert_not_called()

    def test_self_signup_requires_email_proof_then_opens_offline_only(self):
        email = "new-offline-user@example.com"
        with urlopen(f"{self.base_url}/cadastro", timeout=5) as response:
            signup_page = response.read()
            self.assertIn(b"Criar conta gratuita", signup_page)
            self.assertIn(b'<input type="text" name="name"', signup_page)
            self.assertIn(b'name="phone"', signup_page)
            self.assertIn(b'name="cnpj"', signup_page)

        delivered = []
        with patch.object(app, "_send_self_signup_email", side_effect=lambda address, token: delivered.append((address, token)) or True):
            request = Request(
                f"{self.base_url}/cadastro",
                data=urlencode({"name": "Cliente Offline", "email": email,
                                "phone": "(11) 99999-1234", "cnpj": "00.000.000/E08G-12"}).encode(),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            with urlopen(request, timeout=5) as response:
                self.assertIn(b"verifique", response.read().lower())
        self.assertEqual(len(delivered), 1)
        self.assertEqual(delivered[0][0], email)

        token = delivered[0][1]
        opener = self._no_redirect_opener()
        login_before = Request(
            f"{self.base_url}/login",
            data=urlencode({"email": email, "password": "SenhaSegura123!"}).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        with self.assertRaises(HTTPError) as denied:
            opener.open(login_before, timeout=5)
        self.assertEqual(denied.exception.code, 401)
        denied.exception.close()

        with urlopen(f"{self.base_url}/ativar-conta?{urlencode({'token': token})}", timeout=5) as response:
            self.assertIn(b"Definir senha", response.read())
        activate = Request(
            f"{self.base_url}/ativar-conta",
            data=urlencode({"token": token, "password": "SenhaSegura123!", "password2": "SenhaSegura123!"}).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        with urlopen(activate, timeout=5) as response:
            self.assertIn(b"Conta ativada", response.read())
        user = db.get_user_by_email(email)
        self.assertEqual(user["phone"], "11999991234")
        self.assertEqual(user["cnpj"], "00000000E08G12")
        conn = db.get_conn()
        try:
            self.assertEqual(tuple(conn.execute("SELECT phone,cnpj FROM self_signup_tokens WHERE email=?", (email,)).fetchone()), (None, None))
        finally:
            conn.close()

        with self.assertRaises(HTTPError) as reused:
            urlopen(activate, timeout=5)
        self.assertEqual(reused.exception.code, 400)
        reused.exception.close()

        with self.assertRaises(HTTPError) as logged_in:
            opener.open(login_before, timeout=5)
        self.assertEqual(logged_in.exception.code, 302)
        cookie = logged_in.exception.headers.get("Set-Cookie", "").split(";", 1)[0]
        logged_in.exception.close()
        with urlopen(Request(f"{self.base_url}/", headers={"Cookie": cookie}), timeout=5) as response:
            home = response.read().decode()
        self.assertIn("Modo offline", home)
        self.assertNotIn("Abrir online beta", home)
        self.assertIn('href="/online">Conhecer modo online</a>', home)
        with self.assertRaises(HTTPError) as online:
            urlopen(Request(f"{self.base_url}/online?confirmed=1", headers={"Cookie": cookie}), timeout=5)
        self.assertEqual(online.exception.code, 403)
        self.assertIn("Nao, continuar no offline", online.exception.read().decode())
        online.exception.close()

        for path in ("/contas", "/ml-link/start", "/inteligencia-vendas", "/online/consolidado", "/api/promotions", "/api/finance-profile"):
            with self.subTest(path=path), self.assertRaises(HTTPError) as blocked:
                urlopen(Request(f"{self.base_url}{path}", headers={"Cookie": cookie}), timeout=5)
            self.assertEqual(blocked.exception.code, 403)
            blocked.exception.close()

        admin_cookie = self._admin_cookie()
        with urlopen(Request(f"{self.base_url}/admin?q={email}", headers={"Cookie": admin_cookie}), timeout=5) as response:
            admin_page = response.read().decode()
        self.assertIn(email, admin_page)
        self.assertIn("Cadastro proprio", admin_page)

    def test_self_signup_existing_email_is_not_claimed_or_disclosed(self):
        existing = "already-eduzz@example.com"
        self._login_cookie(existing)
        sent = []
        with patch.object(app, "_send_self_signup_email", side_effect=lambda address, token: sent.append(address) or True):
            bodies = []
            for email in (existing, "fresh-for-neutral-response@example.com"):
                request = Request(
                    f"{self.base_url}/cadastro",
                    data=urlencode({"name": "Mesmo Nome", "email": email}).encode(),
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                    method="POST",
                )
                with urlopen(request, timeout=5) as response:
                    bodies.append(response.read())
        self.assertEqual(bodies[0], bodies[1])
        self.assertEqual(sent, ["fresh-for-neutral-response@example.com"])

    def test_self_signup_expired_link_and_request_limit(self):
        email = "signup-limit@example.com"
        delivered = []
        with patch.object(app, "_send_self_signup_email", side_effect=lambda address, token: delivered.append(token) or True):
            for _ in range(4):
                request = Request(
                    f"{self.base_url}/cadastro",
                    data=urlencode({"name": "Limite", "email": email}).encode(),
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                    method="POST",
                )
                with urlopen(request, timeout=5) as response:
                    self.assertEqual(response.status, 200)
        self.assertEqual(len(delivered), 3)

        expired = "expired-signup-link"
        self.assertTrue(db.save_self_signup_token("expired-signup@example.com", "Expirado", expired, "other-test-ip", ttl_seconds=-1))
        with urlopen(f"{self.base_url}/ativar-conta?token={expired}", timeout=5) as response:
            self.assertIn(b"Link invalido ou expirado", response.read())
        request = Request(
            f"{self.base_url}/ativar-conta",
            data=urlencode({"token": expired, "password": "SenhaSegura123!", "password2": "SenhaSegura123!"}).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        with self.assertRaises(HTTPError) as blocked:
            urlopen(request, timeout=5)
        self.assertEqual(blocked.exception.code, 400)
        blocked.exception.close()

    def test_self_signup_failed_delivery_and_bad_password_attempts_never_activate(self):
        failed_token = []
        with patch.object(app, "_send_self_signup_email", side_effect=lambda address, token: failed_token.append(token) or False):
            request = Request(
                f"{self.base_url}/cadastro",
                data=urlencode({"name": "Sem Entrega", "email": "undelivered-signup@example.com"}).encode(),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            with urlopen(request, timeout=5) as response:
                self.assertEqual(response.status, 200)
        self.assertFalse(db.self_signup_token_valid(failed_token[0]))
        self.assertIsNone(db.get_user_by_email("undelivered-signup@example.com"))

        token = "too-many-bad-signup-passwords"
        self.assertTrue(db.save_self_signup_token("bad-attempts@example.com", "Tentativas", token, "attempts-test-ip"))
        for _ in range(5):
            request = Request(
                f"{self.base_url}/ativar-conta",
                data=urlencode({"token": token, "password": "short", "password2": "short"}).encode(),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            with self.assertRaises(HTTPError) as blocked:
                urlopen(request, timeout=5)
            self.assertEqual(blocked.exception.code, 400)
            blocked.exception.close()
        self.assertFalse(db.self_signup_token_valid(token))
        self.assertFalse(db.redeem_self_signup_token(token, auth.hash_password("SenhaSegura123!")))
        self.assertIsNone(db.get_user_by_email("bad-attempts@example.com"))

    def test_self_signup_user_can_generate_offline_dashboard_without_persisting_uploads(self):
        email = "self-upload@example.com"
        token = "self-upload-verification-token"
        self.assertTrue(db.save_self_signup_token(email, "Usuario Offline", token, "upload-test-ip"))
        self.assertTrue(db.redeem_self_signup_token(token, auth.hash_password("SenhaSegura123!")))
        login = Request(
            f"{self.base_url}/login",
            data=urlencode({"email": email, "password": "SenhaSegura123!"}).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        with self.assertRaises(HTTPError) as logged_in:
            self._no_redirect_opener().open(login, timeout=5)
        cookie = logged_in.exception.headers.get("Set-Cookie", "").split(";", 1)[0]
        logged_in.exception.close()

        sales = self._minimal_xlsx("Vendas BR", [
            (6, {1: "SKU", 2: "# de anúncio", 3: "Data de venda", 4: "Unidades", 5: "Receita por produtos (BRL)", 6: "Título do anúncio", 7: "Preço unitário de venda do anúncio (BRL)"}),
            (7, {1: "SKU-TESTE", 2: "MLB123456", 3: "1 de dezembro de 2026 09:00 hs.", 4: "1", 5: "100", 6: "Produto teste", 7: "100"}),
        ])
        ads = self._minimal_xlsx("Relatório Anúncios patrocinados", [
            (2, {3: "Campanha", 4: "Título do anúncio patrocinado", 5: "Código do anúncio", 6: "Status", 7: "Impressões", 8: "Cliques", 12: "Receita", 13: "Investimento", 18: "Vendas por publicidade", 19: "Receita por vendas diretas", 20: "Receita por vendas indiretas"}),
            (3, {1: "01-nov-2026", 2: "01-dez-2026", 3: "Campanha teste", 4: "Produto teste", 5: "MLB123456", 6: "Ativo", 7: "1000", 8: "20", 12: "50", 13: "10", 18: "1", 19: "50", 20: "0"}),
        ])
        boundary = b"self-signup-upload-boundary"
        body = b""
        for field, filename, content in (("sales", "vendas.xlsx", sales), ("ads", "ads.xlsx", ads)):
            body += b"--" + boundary + b"\r\n"
            body += f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'.encode()
            body += b"Content-Type: application/vnd.openxmlformats-officedocument.spreadsheetml.sheet\r\n\r\n"
            body += content + b"\r\n"
        body += b"--" + boundary + b"--\r\n"
        before = set(pathlib.Path(TEST_DIR.name).rglob("*.xlsx"))
        request = Request(
            f"{self.base_url}/gerar",
            data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary.decode()}", "Cookie": cookie},
            method="POST",
        )
        with patch.object(db, "get_active_ml_link_for_user", return_value={"client_id": "another-client", "advertiser_id": "123"}), \
             patch.object(app, "_build_online_beta_payload", side_effect=AssertionError("online cache leaked to free user")):
            with urlopen(request, timeout=10) as response:
                output = response.read().decode()
                self.assertEqual(response.status, 200)
        self.assertTrue("Produto teste" in output, "offline output omitted product title")
        self.assertTrue("MLB123456" in output, "offline output omitted item identifier")
        self.assertEqual(before, set(pathlib.Path(TEST_DIR.name).rglob("*.xlsx")))
        usage = db.usage_stats_for_users([db.get_user_by_email(email)["id"]])[db.get_user_by_email(email)["id"]]
        self.assertEqual(usage["offline_30d"], 1)
        self.assertEqual(usage["online_30d"], 0)
        with urlopen(Request(f"{self.base_url}/admin?q={email}", headers={"Cookie": self._admin_cookie()}), timeout=5) as response:
            admin_page = response.read().decode()
        self.assertIn("Uso (30 dias UTC)", admin_page)
        self.assertIn("<b>Offline:</b> 1", admin_page)

    def test_sales_only_upload_accepts_omitted_ads(self):
        from test_sales_only import sales_workbook
        user_id, cookie = self._login_cookie("sales-only-upload@example.com")
        db.upsert_user_ml_link(user_id, "sales-only-owned", ml_user_id="sales-only-owned-id")
        boundary = b"sales-only-boundary"
        body = (b"--" + boundary + b'\r\nContent-Disposition: form-data; name="sales"; filename="sales.xlsx"\r\n'
                b"Content-Type: application/vnd.openxmlformats-officedocument.spreadsheetml.sheet\r\n\r\n"
                + sales_workbook() + b"\r\n--" + boundary + b"--\r\n")
        request = Request(f"{self.base_url}/gerar", data=body,
                          headers={"Content-Type": "multipart/form-data; boundary=sales-only-boundary", "Cookie": cookie}, method="POST")
        before_requests = len(self.agent.request_paths)
        with urlopen(request, timeout=10) as response:
            output = response.read().decode()
            self.assertEqual(response.status, 200)
        self.assertEqual(len(self.agent.request_paths), before_requests)
        self.assertIn("Somente vendas", output)
        self.assertIn("ORDER-A", output)
        self.assertIn("Publicidade não enviada", output)
        with urlopen(Request(self.base_url + "/", headers={"Cookie": cookie}), timeout=5) as response:
            form = response.read().decode()
        ads_input = form.split('name="ads"', 1)[1].split('>', 1)[0]
        self.assertNotIn("required", ads_input)
        self.assertEqual(db.usage_stats_for_users([user_id])[user_id]["offline_30d"], 1)

    def test_rejected_offline_upload_does_not_count_usage(self):
        user_id, cookie = self._login_cookie("usage-rejected-105@example.com")
        request = Request(
            f"{self.base_url}/gerar", data=b"invalid",
            headers={"Content-Type": "multipart/form-data; boundary=missing", "Cookie": cookie}, method="POST",
        )
        with self.assertRaises(HTTPError) as rejected:
            urlopen(request, timeout=5)
        self.assertEqual(rejected.exception.code, 400)
        rejected.exception.close()
        self.assertEqual(db.usage_stats_for_users([user_id])[user_id]["offline_30d"], 0)

    def test_self_signup_eduzz_upgrade_preserves_identity_and_releases_free_entitlement_block(self):
        email = "later-buyer@example.com"
        token = "buyer-signup-token"
        self.assertTrue(db.save_self_signup_token(email, "Cliente Gratuito", token, "upgrade-test-ip"))
        self.assertTrue(db.redeem_self_signup_token(token, auth.hash_password("SenhaSegura123!")))
        before = db.get_user_by_email(email)
        self.assertEqual(before["beta_enabled"], 0)
        user_id = db.upsert_user_from_webhook(email, "Cliente Pago", "buyer-101", "contract-101", "online", "active", None)
        after = db.get_user_by_email(email)
        self.assertEqual(user_id, before["id"])
        self.assertEqual(after["password_hash"], before["password_hash"])
        self.assertEqual(after["access_origin"], "eduzz")
        self.assertIsNone(after["beta_enabled"])
        self.assertEqual(after["sales_enabled"], 1)

    def test_promotions_api_requires_authenticated_user(self):
        for path, method in (
            ("/api/promotions?item_id=MLB123", "GET"),
            ("/api/promotions/preview", "POST"),
            ("/api/promotions/confirm", "POST"),
        ):
            request = Request(
                f"{self.base_url}{path}",
                data=b"{}" if method == "POST" else None,
                headers={"Content-Type": "application/json"},
                method=method,
            )
            with self.assertRaises(HTTPError) as raised:
                urlopen(request, timeout=5)
            self.assertEqual(raised.exception.code, 401)

    def test_promotions_api_rejects_missing_csrf(self):
        user_id, cookie = self._login_cookie("promotion-csrf@example.com")
        db.set_user_beta_access(user_id, True)
        previous = app.beta_config.BETA_MODE
        app.beta_config.BETA_MODE = True
        try:
            for path in ("/api/promotions/preview", "/api/promotions/confirm"):
                request = Request(
                    f"{self.base_url}{path}",
                    data=json.dumps({"item_id": "MLB123"}).encode("utf-8"),
                    headers={"Cookie": cookie, "Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(HTTPError) as raised:
                    urlopen(request, timeout=5)
                self.assertEqual(raised.exception.code, 403)
                payload_value = json.loads(raised.exception.read().decode("utf-8"))
                self.assertEqual(payload_value["message"], "Confirmacao de seguranca invalida.")
        finally:
            app.beta_config.BETA_MODE = previous

    def test_beta_assertion_is_identity_only_and_single_use(self):
        user_id, _ = self._login_cookie("beta-assertion@example.com")
        db.set_user_beta_access(user_id, True)
        db.set_user_sales_access(user_id, False)
        db.set_user_ml_slot_limit(user_id, 2)
        user = db.get_user_by_id(user_id)
        link = {
            "client_id": "client-1",
            "ml_user_id": "ml-1",
            "nickname": "Lonas Online",
            "official_store": "Lonas Online",
            "advertiser_id": "adv-1",
            "seller_id": "seller-1",
            "site_id": "MLB",
            "status": "active",
        }
        accounts = [
            {**link, "slot_number": 1, "client_id": "client-1"},
            {
                **link,
                "slot_number": 2,
                "client_id": "client-2",
                "nickname": "Art Paper",
                "access_token": "never-copy-access",
                "refresh_token": "never-copy-refresh",
                "password_hash": "never-copy-password",
            },
        ]
        base_now = int(app.time.time())
        token = beta_bridge.create_assertion(
            "secret", user, link, "https://beta.example/beta/callback",
            now=base_now, ml_accounts=accounts,
        )
        self.assertNotIn("access_token", token)
        self.assertNotIn("refresh_token", token)
        payload_value = beta_bridge.verify_assertion(token, "secret", "https://beta.example/beta/callback", now=base_now + 1)
        self.assertEqual(payload_value["user"]["email"], "beta-assertion@example.com")
        self.assertIs(payload_value["user"]["beta_enabled"], True)
        self.assertIs(payload_value["user"]["sales_enabled"], False)
        self.assertEqual(payload_value["user"]["ml_slot_limit"], 2)
        self.assertEqual(payload_value["ml"]["client_id"], "client-1")
        self.assertEqual([row["client_id"] for row in payload_value["ml_accounts"]], ["client-1", "client-2"])
        serialized = json.dumps(payload_value, sort_keys=True)
        self.assertNotIn("never-copy-access", serialized)
        self.assertNotIn("never-copy-refresh", serialized)
        self.assertNotIn("never-copy-password", serialized)
        self.assertTrue(db.claim_beta_handoff(payload_value["nonce"], payload_value["exp"]))
        self.assertFalse(db.claim_beta_handoff(payload_value["nonce"], payload_value["exp"]))

    def test_beta_assertion_rejects_tamper_and_expiry(self):
        user_id, _ = self._login_cookie("beta@example.com")
        user = db.get_user_by_id(user_id)
        token = beta_bridge.create_assertion("secret", user, None, "https://beta.example/beta/callback", now=100)
        body, signature = token.split(".", 1)
        tampered = body[:-1] + ("A" if body[-1] != "A" else "B") + "." + signature
        with self.assertRaises(ValueError):
            beta_bridge.verify_assertion(tampered, "secret", "https://beta.example/beta/callback", now=101)
        with self.assertRaises(ValueError):
            beta_bridge.verify_assertion(token, "secret", "https://beta.example/beta/callback", now=221)

    def test_multicontas_requires_explicit_selection_and_keeps_session_isolated(self):
        user_id, cookie = self._login_cookie("charme@example.com")
        db.set_user_ml_slot_limit(user_id, 5)
        db.upsert_user_ml_link(user_id, client_id="charme-a", nickname="Charme A", slot_number=1)
        second_id = db.upsert_user_ml_link(user_id, client_id="charme-b", nickname="Charme B", slot_number=2)
        opener = self._no_redirect_opener()
        with self.assertRaises(HTTPError) as raised:
            opener.open(Request(
                f"{self.base_url}/online?confirmed=1",
                headers={"Cookie": cookie},
            ), timeout=5)
        self.assertEqual(raised.exception.code, 302)
        self.assertTrue(raised.exception.headers.get("Location", "").startswith("/contas?"))
        raised.exception.close()
        with urlopen(Request(f"{self.base_url}/contas", headers={"Cookie": cookie}), timeout=5) as response:
            body = response.read().decode("utf-8")
        self.assertIn("Charme A", body)
        self.assertIn("Charme B", body)
        self.assertIn("Slot 5: livre", body)
        self.assertIn("/ml-link/start?slot=5", body)
        select_request = Request(
            f"{self.base_url}/contas/select",
            data=urlencode({"account_id": second_id, "return_to": "/"}).encode("utf-8"),
            headers={"Content-Type": "application/x-www-form-urlencoded", "Cookie": cookie},
            method="POST",
        )
        with self.assertRaises(HTTPError) as selected:
            opener.open(select_request, timeout=5)
        self.assertEqual(selected.exception.code, 302)
        selected.exception.close()
        token = cookie.split("=", 1)[1]
        self.assertEqual(db.get_session(token)["selected_ml_account_id"], second_id)

    def test_multicontas_oauth_state_preserves_requested_slot(self):
        user_id, cookie = self._login_cookie("charme-oauth@example.com")
        db.set_user_ml_slot_limit(user_id, 5)
        opener = self._no_redirect_opener()
        request = Request(
            f"{self.base_url}/ml-link/start?slot=4&return_to=/contas",
            headers={"Cookie": cookie},
        )
        with self.assertRaises(HTTPError) as raised:
            opener.open(request, timeout=5)
        self.assertEqual(raised.exception.code, 302)
        location = raised.exception.headers.get("Location", "")
        raised.exception.close()
        query = parse_qs(urlparse(location).query)
        bridge_state = query["bridge_state"][0]
        state_row = db.get_ml_link_state(bridge_state)
        self.assertEqual(state_row["user_id"], user_id)
        self.assertEqual(state_row["slot_number"], 4)
        self.assertEqual(state_row["return_to"], "/contas")

    def test_sync_beta_access_posts_signed_assertion(self):
        user_id, _ = self._login_cookie("beta-sync@example.com")
        db.set_user_beta_access(user_id, True)
        db.set_user_ml_slot_limit(user_id, 2)
        db.upsert_user_ml_link(
            user_id, client_id="beta-sync-a", nickname="Conta A", slot_number=1,
        )
        db.upsert_user_ml_link(
            user_id, client_id="beta-sync-b", nickname="Conta B", slot_number=2,
        )
        user = db.get_user_by_id(user_id)
        received = {}

        class FakeBeta(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or 0)
                form = parse_qs(self.rfile.read(length).decode("utf-8"))
                token = form.get("assertion", [""])[0]
                audience = f"http://127.0.0.1:{self.server.server_port}/internal/beta/access-sync"
                received.update(beta_bridge.verify_assertion(token, "sync-secret", audience))
                body = b'{"ok":true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        fake = ThreadingHTTPServer(("127.0.0.1", 0), FakeBeta)
        thread = threading.Thread(target=fake.serve_forever, daemon=True)
        thread.start()
        original_secret = app.beta_config.BETA_SHARED_AUTH_SECRET
        original_public_url = app.beta_config.BETA_PUBLIC_URL
        app.beta_config.BETA_SHARED_AUTH_SECRET = "sync-secret"
        app.beta_config.BETA_PUBLIC_URL = f"http://127.0.0.1:{fake.server_port}"
        try:
            self.assertTrue(app._sync_beta_access(user))
            self.assertIs(received["user"]["beta_enabled"], True)
            self.assertEqual(received["user"]["ml_slot_limit"], 2)
            self.assertEqual(
                [(row["slot_number"], row["client_id"]) for row in received["ml_accounts"]],
                [(1, "beta-sync-a"), (2, "beta-sync-b")],
            )
            serialized = json.dumps(received, sort_keys=True)
            self.assertNotIn("password_hash", serialized)
            self.assertNotIn("access_token", serialized)
            self.assertNotIn("refresh_token", serialized)
        finally:
            app.beta_config.BETA_SHARED_AUTH_SECRET = original_secret
            app.beta_config.BETA_PUBLIC_URL = original_public_url
            fake.shutdown()
            fake.server_close()
            thread.join(timeout=3)

    def test_sync_beta_ml_accounts_replaces_snapshot_and_clears_selection(self):
        user_id, cookie = self._login_cookie("beta-accounts@example.com")
        db.set_user_ml_slot_limit(user_id, 2)
        db.upsert_user_ml_link(user_id, client_id="old-a", nickname="Antiga A", slot_number=1)
        old_second_id = db.upsert_user_ml_link(
            user_id, client_id="old-b", nickname="Antiga B", slot_number=2,
        )
        token = cookie.split("=", 1)[1]
        self.assertTrue(db.set_session_selected_ml_account(token, user_id, old_second_id))
        self.assertEqual(db.get_session(token)["selected_ml_account_id"], old_second_id)

        count = db.sync_beta_ml_accounts(user_id, [
            {"slot_number": 1, "client_id": "new-a", "nickname": "Nova A", "status": "active"},
            {"slot_number": 2, "client_id": "new-b", "nickname": "Nova B", "status": "active"},
        ])

        self.assertEqual(count, 2)
        rows = db.list_active_ml_links_for_user(user_id)
        self.assertEqual(
            [(row["slot_number"], row["client_id"], row["nickname"]) for row in rows],
            [(1, "new-a", "Nova A"), (2, "new-b", "Nova B")],
        )
        self.assertIsNone(db.get_session(token)["selected_ml_account_id"])

    def test_beta_admin_is_centrally_managed_by_production(self):
        original = (app.beta_config.BETA_MODE, app.beta_config.BETA_SHARED_AUTH_URL)
        app.beta_config.BETA_MODE = True
        app.beta_config.BETA_SHARED_AUTH_URL = "https://auth.example.test"
        opener = self._no_redirect_opener()
        try:
            with self.assertRaises(HTTPError) as raised:
                opener.open(Request(f"{self.base_url}/admin", method="GET"), timeout=5)
            self.assertEqual(raised.exception.code, 302)
            self.assertEqual(raised.exception.headers.get("Location"), "https://auth.example.test/admin")
            raised.exception.close()

            request = Request(
                f"{self.base_url}/admin/login",
                data=urlencode({"email": "admin@example.com", "password": "123456"}).encode("utf-8"),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            with self.assertRaises(HTTPError) as rejected:
                urlopen(request, timeout=5)
            self.assertEqual(rejected.exception.code, 403)
            rejected.exception.close()
        finally:
            app.beta_config.BETA_MODE, app.beta_config.BETA_SHARED_AUTH_URL = original

    def test_health_and_custom_delivery(self):
        with urlopen(f"{self.base_url}/healthz", timeout=5) as response:
            self.assertEqual(response.status, 200)
            health = json.loads(response.read())
            self.assertTrue(health["ok"])
            self.assertIn("revision", health)
        request = Request(
            f"{self.base_url}/eduzz/custom-delivery",
            data=b'{"test":true}',
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(request, timeout=5) as response:
            body = json.loads(response.read())
            self.assertEqual(response.status, 200)
            self.assertTrue(body["success"])
            self.assertEqual(body["access_url"], app.APP_PUBLIC_URL)

    def test_reconcile_rejects_missing_secret(self):
        request = Request(
            f"{self.base_url}/internal/eduzz/reconcile",
            data=b"",
            method="POST",
        )
        with self.assertRaises(HTTPError) as raised:
            urlopen(request, timeout=5)
        self.assertEqual(raised.exception.code, 401)
        raised.exception.close()

    def test_beta_entry_is_disabled_by_default(self):
        original = app.beta_config.BETA_MODE
        app.beta_config.BETA_MODE = False
        try:
            request = Request(f"{self.base_url}/teste", method="GET")
            with self.assertRaises(HTTPError) as raised:
                urlopen(request, timeout=5)
            self.assertEqual(raised.exception.code, 404)
            raised.exception.close()
        finally:
            app.beta_config.BETA_MODE = original

    def test_beta_entry_requires_allowlist_and_shows_isolation(self):
        user_id, cookie = self._login_cookie("beta@example.com")
        original = (
            app.beta_config.BETA_MODE,
            app.beta_config.BETA_ALLOWED_EMAILS,
            app.beta_config.BETA_SHARED_AUTH_URL,
            app.beta_config.BETA_SHARED_AUTH_SECRET,
            app.beta_config.BETA_SHARED_ML_URL,
        )
        app.beta_config.BETA_MODE = True
        app.beta_config.BETA_ALLOWED_EMAILS = frozenset()
        try:
            request = Request(f"{self.base_url}/teste", headers={"Cookie": cookie}, method="GET")
            with self.assertRaises(HTTPError) as raised:
                urlopen(request, timeout=5)
            self.assertEqual(raised.exception.code, 403)
            raised.exception.close()
            app.beta_config.BETA_ALLOWED_EMAILS = frozenset({"beta@example.com"})
            app.beta_config.BETA_SHARED_AUTH_URL = "https://auth.example.test"
            app.beta_config.BETA_SHARED_AUTH_SECRET = "test-secret"
            app.beta_config.BETA_SHARED_ML_URL = "https://ml.example.test"
            request = Request(f"{self.base_url}/teste", headers={"Cookie": cookie}, method="GET")
            with urlopen(request, timeout=5) as response:
                body = response.read().decode("utf-8", errors="replace")
            self.assertEqual(response.status, 200)
            self.assertIn("Ambiente beta privado", body)
            self.assertIn("Ponte compartilhada de identidade/OAuth", body)
            self.assertIn("bloqueados neste beta", body)
        finally:
            (
                app.beta_config.BETA_MODE,
                app.beta_config.BETA_ALLOWED_EMAILS,
                app.beta_config.BETA_SHARED_AUTH_URL,
                app.beta_config.BETA_SHARED_AUTH_SECRET,
                app.beta_config.BETA_SHARED_ML_URL,
            ) = original

    def test_beta_rejects_billing_delivery(self):
        original = (app.beta_config.BETA_MODE, app.beta_config.BETA_REJECT_BILLING_WEBHOOKS)
        app.beta_config.BETA_MODE = True
        app.beta_config.BETA_REJECT_BILLING_WEBHOOKS = True
        try:
            request = Request(
                f"{self.base_url}/eduzz/custom-delivery",
                data=b'{"test":true}',
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(HTTPError) as raised:
                urlopen(request, timeout=5)
            self.assertEqual(raised.exception.code, 404)
            self.assertIn("desativada no ambiente beta", raised.exception.read().decode("utf-8", errors="replace"))
        finally:
            app.beta_config.BETA_MODE, app.beta_config.BETA_REJECT_BILLING_WEBHOOKS = original

    def test_dash_ads_diagnostic_proxy_requires_secret(self):
        request = Request(f"{self.base_url}/internal/dash-ads/ml-context?client=conta-ativa", method="GET")
        with self.assertRaises(HTTPError) as raised:
            urlopen(request, timeout=5)
        self.assertEqual(raised.exception.code, 401)
        raised.exception.close()

    def test_dash_ads_diagnostic_proxy_sanitizes_response(self):
        seen = {}

        class FakeAgenteML(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                return

            def do_GET(self):
                seen.setdefault("paths", []).append(self.path)
                seen["secret"] = self.headers.get("X-COMPETITIVE-WORKER-SECRET")
                body = json.dumps({
                    "ok": True,
                    "client_id": "conta-ativa",
                    "ml_user_id": 14252670,
                    "nickname": "LONAS_ONLINE",
                    "advertiser_id": "164424",
                    "access_token": "nao-deve-voltar",
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        fake = ThreadingHTTPServer(("127.0.0.1", 0), FakeAgenteML)
        thread = threading.Thread(target=fake.serve_forever, daemon=True)
        original_base = app.AGENTE_ML_BASE_URL
        app.AGENTE_ML_BASE_URL = f"http://127.0.0.1:{fake.server_port}"
        thread.start()
        try:
            request = Request(
                f"{self.base_url}/internal/dash-ads/ml-context?client=conta-ativa&bad=ignored",
                headers={"X-COMPETITIVE-WORKER-SECRET": os.environ["COMPETITIVE_WORKER_SECRET"]},
                method="GET",
            )
            with urlopen(request, timeout=5) as response:
                body = json.loads(response.read())
            self.assertEqual(response.status, 200)
            self.assertTrue(body["ok"])
            self.assertEqual(body["client_id"], "conta-ativa")
            self.assertEqual(body["advertiser_id"], "164424")
            self.assertFalse(body["token_exposed"])
            self.assertNotIn("access_token", body)
            self.assertEqual(seen["secret"], os.environ["COMPETITIVE_WORKER_SECRET"])
            self.assertEqual(seen["paths"][0], "/internal/dash-ads/ml-context?client=conta-ativa")
            request = Request(
                f"{self.base_url}/internal/dash-ads/online-cache-refresh?client=conta-ativa&max_items=3&bad=ignored",
                headers={"X-COMPETITIVE-WORKER-SECRET": os.environ["COMPETITIVE_WORKER_SECRET"]},
                method="GET",
            )
            with urlopen(request, timeout=5) as response:
                cache_body = json.loads(response.read())
            self.assertEqual(response.status, 200)
            self.assertTrue(cache_body["ok"])
            self.assertNotIn("access_token", cache_body)
            self.assertEqual(seen["paths"][1], "/internal/dash-ads/online-cache-refresh?client=conta-ativa&max_items=3")
        finally:
            app.AGENTE_ML_BASE_URL = original_base
            fake.shutdown()
            fake.server_close()
            thread.join(timeout=3)

    def test_online_renders_dash_ads_when_link_exists(self):
        user_id, cookie = self._login_cookie("usage-online-105@example.com")
        account_id = db.upsert_user_ml_link(
            user_id,
            client_id="conta-ativa",
            ml_user_id="14252670",
            nickname="LONAS_ONLINE",
            advertiser_id="164424",
        )
        original = app._build_online_dashboard_data
        app._build_online_dashboard_data = lambda *_args, **_kwargs: ({
            "kpis": {"clientName": "LONAS_ONLINE", "products": 0, "units": 0, "revenue": 0, "adsRevenue": 0, "adsDirectRevenue": 0, "organicRevenue": 0, "tacosBaseRevenue": 0, "investment": 0, "investmentNoAdsSales": 0, "cvr": 0, "tacos": 0, "roas": 0, "adsNoSales": 0, "adsOnlyNoTotalSales": 0, "tacosHigh": 0, "salesNoAds": 0},
            "meta": {"onlineMode": {"notice": "Modo online beta: dados parciais."}},
            "items": [], "decisionItems": [], "adsNoSales": [], "highTacos": [], "salesNoAds": [], "skuAds": [], "campaignAds": [], "adsByProduct": [], "finishedNoSku": [], "onlineBeta": {"enabled": True},
        }, "")
        try:
            request = Request(f"{self.base_url}/online?confirmed=1", headers={"Cookie": cookie}, method="GET")
            with urlopen(request, timeout=5) as response:
                body = response.read().decode("utf-8", errors="replace")
            self.assertEqual(response.status, 200)
            self.assertIn("Dashboard ADS Mercado Livre", body)
            self.assertIn("Modo online beta: dados parciais.", body)
            self.assertIn('data-view-mode="campaign"', body)
            self.assertIn("Ver leitura", body)
            self.assertIn("Dependencia de Ads &gt; 50%", body)
            self.assertNotIn("agente-ml.onrender.com/relatorio", body)
            scripts = "\n".join(re.findall(r"<script>(.*?)</script>", body, flags=re.S))
            script_path = pathlib.Path(TEST_DIR.name) / "online-dashboard-syntax.js"
            script_path.write_text(scripts, encoding="utf-8")
            syntax = subprocess.run(
                ["node", "--check", str(script_path)],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(syntax.returncode, 0, syntax.stderr)
            self.assertEqual(db.usage_stats_for_users([user_id])[user_id]["online_30d"], 1)
            for path in ("/online?confirmed=1", "/online?confirmed=1&period=7d"):
                with urlopen(Request(f"{self.base_url}{path}", headers={"Cookie": cookie}), timeout=5) as repeated:
                    self.assertEqual(repeated.status, 200)
                    repeated.read()
            self.assertEqual(db.usage_stats_for_users([user_id])[user_id]["online_30d"], 1)
            self.assertEqual(db.usage_stats_for_users([user_id])[user_id]["last_online_at"] is not None, True)
            self.assertEqual(db.get_ml_account_for_user(user_id, account_id)["id"], account_id)
        finally:
            app._build_online_dashboard_data = original

    def test_online_integrity_block_hides_financial_kpis_exports_and_auto_refresh(self):
        user_id, cookie = self._login_cookie("integrity-block@example.com")
        db.upsert_user_ml_link(
            user_id,
            client_id="conta-ativa",
            ml_user_id="14252670",
            nickname="LONAS_ONLINE",
            advertiser_id="164424",
        )
        original = app._build_online_dashboard_data
        app._build_online_dashboard_data = lambda *_args, **_kwargs: (
            None,
            app.ONLINE_CACHE_INTEGRITY_PREFIX + (
                "Período solicitado: 2026-07-01 a 2026-07-30. Dados financeiros não foram exibidos. "
                "Estado da reparação: blocked. Cobertura: vendas: 0/1 fatos persistidos; faltam 1."
            ),
        )
        try:
            request = Request(f"{self.base_url}/online?confirmed=1", headers={"Cookie": cookie}, method="GET")
            with self.assertRaises(HTTPError) as raised:
                urlopen(request, timeout=5)
            self.assertEqual(raised.exception.code, 409)
            body = raised.exception.read().decode("utf-8", errors="replace")
            raised.exception.close()
        finally:
            app._build_online_dashboard_data = original

        self.assertIn("Dados financeiros indisponiveis", body)
        self.assertIn("2026-07-01 a 2026-07-30", body)
        for forbidden in ("Receita Total", "Gerar excel", "Baixar HTML", "data-view-mode", "Ver leitura", "setTimeout", "R$"):
            self.assertNotIn(forbidden, body)
        self.assertEqual(db.usage_stats_for_users([user_id])[user_id]["online_30d"], 0)

    def test_online_repair_pending_retries_without_rendering_financial_values(self):
        user_id, cookie = self._login_cookie("integrity-pending@example.com")
        db.upsert_user_ml_link(
            user_id,
            client_id="conta-ativa",
            ml_user_id="14252670",
            nickname="LONAS_ONLINE",
            advertiser_id="164424",
        )
        original = app._build_online_dashboard_data
        app._build_online_dashboard_data = lambda *_args, **_kwargs: (
            None,
            app.ONLINE_CACHE_PENDING_PREFIX + (
                "Período solicitado: 2026-07-01 a 2026-07-30. Dados financeiros não foram exibidos. "
                "Estado da reparação: repair_pending. Cobertura: vendas: 0/1 fatos persistidos; faltam 1."
            ),
        )
        try:
            request = Request(f"{self.base_url}/online?confirmed=1", headers={"Cookie": cookie}, method="GET")
            with urlopen(request, timeout=5) as response:
                body = response.read().decode("utf-8", errors="replace")
            self.assertEqual(response.status, 202)
        finally:
            app._build_online_dashboard_data = original

        self.assertIn("Preparando o periodo selecionado", body)
        self.assertIn("setTimeout", body)
        for forbidden in ("Receita Total", "Gerar excel", "Baixar HTML", "data-view-mode", "Ver leitura", "R$"):
            self.assertNotIn(forbidden, body)

    def test_online_dashboard_deduplicates_exact_ads_cache_rows(self):
        duplicate_row = {
            "item_id": "MLB123",
            "campaign_id": "456",
            "status": "active",
            "sku": "SKU-123",
            "title": "Produto Teste",
            "cost": 10,
            "total_amount": 100,
            "direct_amount": 70,
            "units_quantity": 2,
            "prints": 1000,
            "clicks": 50,
            "price": 50,
        }
        payload = {
            **complete_online_integrity_contract("conta-ativa", "164424", "2026-07-01", "2026-07-30"),
            "ok": True,
            "latest": {"date_from": "2026-07-01", "date_to": "2026-07-30", "sales": {"complete": True}},
            "ads": {"date_from": "2026-07-01", "date_to": "2026-07-30", "items": [dict(duplicate_row), dict(duplicate_row)]},
            "sales": {"date_from": "2026-07-01", "date_to": "2026-07-30", "items": {"MLB123": {"revenue_total": 200, "units_total": 4}}},
        }
        original_fetch = app._fetch_dash_ads_json
        app._fetch_dash_ads_json = lambda *_args, **_kwargs: payload
        try:
            data, message = app._build_online_dashboard_data("conta-ativa", "164424", "2026-07-01", "2026-07-30")
        finally:
            app._fetch_dash_ads_json = original_fetch

        self.assertEqual(message, "")
        self.assertEqual(data["kpis"]["products"], 1)
        self.assertEqual(data["kpis"]["investment"], 10)
        self.assertEqual(data["kpis"]["adsRevenue"], 100)
        self.assertEqual(data["kpis"]["revenue"], 200)
        self.assertEqual(data["items"][0]["organicRevenue"], 130)
        self.assertEqual(data["items"][0]["tacosBaseRevenue"], 200)
        self.assertAlmostEqual(data["items"][0]["tacos"], 10 / 200)
        self.assertEqual(data["kpis"]["organicRevenue"], 130)
        self.assertEqual(data["kpis"]["tacosBaseRevenue"], 200)
        self.assertAlmostEqual(data["kpis"]["tacos"], 0.05)
        self.assertEqual(data["meta"]["adsDeduplication"]["removedRows"], 1)
        self.assertIn("linhas duplicadas do cache de Ads", data["meta"]["onlineMode"]["notice"])

    def test_online_dashboard_deduplicates_same_ad_metrics_with_conflicting_status(self):
        base_row = {
            "item_id": "MLB123",
            "campaign_id": "456",
            "ad_group_id": "789",
            "sku": "SKU-123",
            "cost": 10,
            "total_amount": 100,
            "direct_amount": 70,
            "units_quantity": 2,
            "prints": 1000,
            "clicks": 50,
        }
        payload = {
            **complete_online_integrity_contract("conta-ativa", "164424", "2026-07-01", "2026-07-30"),
            "ok": True,
            "latest": {"date_from": "2026-07-01", "date_to": "2026-07-30", "sales": {"complete": True}},
            "ads": {"date_from": "2026-07-01", "date_to": "2026-07-30", "items": [
                {**base_row, "status": "paused"},
                {**base_row, "status": "active"},
            ]},
            "sales": {"date_from": "2026-07-01", "date_to": "2026-07-30", "items": {"MLB123": {"revenue_total": 200, "units_total": 4}}},
        }
        original_fetch = app._fetch_dash_ads_json
        app._fetch_dash_ads_json = lambda *_args, **_kwargs: payload
        try:
            data, message = app._build_online_dashboard_data("conta-ativa", "164424", "2026-07-01", "2026-07-30")
        finally:
            app._fetch_dash_ads_json = original_fetch

        self.assertEqual(message, "")
        self.assertEqual(len(data["items"]), 1)
        self.assertEqual(data["items"][0]["campaignStatus"], "Ativa")
        self.assertEqual(data["kpis"]["investment"], 10)
        self.assertEqual(data["kpis"]["adsRevenue"], 100)
        self.assertEqual(data["meta"]["adsDeduplication"]["removedSemanticRows"], 1)

    def test_online_dashboard_uses_enriched_cache_metadata(self):
        payload = {
            **complete_online_integrity_contract("conta-ativa", "164424", "2026-07-01", "2026-07-30"),
            "ok": True,
            "latest": {"date_from": "2026-07-01", "date_to": "2026-07-30", "sales": {"complete": True}},
            "ads": {"date_from": "2026-07-01", "date_to": "2026-07-30", "items": [{
                "item_id": "MLB123",
                "campaign_id": "456",
                "campaign_name": "Campanha Principal",
                "status": "paused",
                "sku": "SKU-123",
                "title": "Produto Teste",
                "price": 59.9,
            }]},
            "sales": {"date_from": "2026-07-01", "date_to": "2026-07-30", "items": {"MLB123": {
                "revenue_total": 100,
                "units_total": 2,
                "last_sale_date": "2026-07-30T10:00:00-03:00",
                "last_price": 49.9,
            }}},
        }
        original_fetch = app._fetch_dash_ads_json
        app._fetch_dash_ads_json = lambda *_args, **_kwargs: payload
        try:
            data, message = app._build_online_dashboard_data("conta-ativa", "164424", "2026-07-01", "2026-07-30")
        finally:
            app._fetch_dash_ads_json = original_fetch

        self.assertEqual(message, "")
        item = data["items"][0]
        self.assertEqual(item["sku"], "SKU-123")
        self.assertEqual(item["title"], "Produto Teste")
        self.assertEqual(item["campaign"], "Campanha Principal")
        self.assertEqual(item["lastSaleDate"], "2026-07-30T10:00:00-03:00")
        self.assertEqual(item["lastPrice"], 49.9)
        self.assertEqual(item["campaignStatus"], "Anuncio inativo na campanha")

    def test_online_dashboard_counts_sales_once_for_same_item_in_different_campaigns(self):
        payload = {
            **complete_online_integrity_contract("conta-ativa", "164424", "2026-07-01", "2026-07-30"),
            "ok": True,
            "latest": {"date_from": "2026-07-01", "date_to": "2026-07-30", "sales": {"complete": True}},
            "ads": {"date_from": "2026-07-01", "date_to": "2026-07-30", "items": [
                {"item_id": "MLB123", "campaign_id": "A", "cost": 10, "total_amount": 100},
                {"item_id": "MLB123", "campaign_id": "B", "cost": 5, "total_amount": 50},
            ]},
            "sales": {"date_from": "2026-07-01", "date_to": "2026-07-30", "items": {"MLB123": {"revenue_total": 200, "units_total": 4}}},
        }
        original_fetch = app._fetch_dash_ads_json
        app._fetch_dash_ads_json = lambda *_args, **_kwargs: payload
        try:
            data, message = app._build_online_dashboard_data("conta-ativa", "164424", "2026-07-01", "2026-07-30")
        finally:
            app._fetch_dash_ads_json = original_fetch

        self.assertEqual(message, "")
        self.assertEqual(data["kpis"]["revenue"], 200)
        self.assertEqual(data["kpis"]["units"], 4)
        self.assertEqual(data["kpis"]["organicRevenue"], 200)
        self.assertEqual(data["kpis"]["tacosBaseRevenue"], 200)
        self.assertEqual(len(data["campaignAds"]), 2)
        self.assertTrue(all(item["campaignRevenueAmbiguous"] for item in data["campaignAds"]))
        self.assertTrue(all(item["confidence"] == "hipotese" for item in data["campaignAds"]))

    def test_online_dashboard_includes_sales_without_ads_rows(self):
        payload = {
            **complete_online_integrity_contract("conta-ativa", "164424", "2026-07-01", "2026-07-30"),
            "ok": True,
            "latest": {"date_from": "2026-07-01", "date_to": "2026-07-30", "sales": {"complete": True}},
            "ads": {"date_from": "2026-07-01", "date_to": "2026-07-30", "items": [{"item_id": "MLB123", "cost": 10, "total_amount": 100}]},
            "sales": {"date_from": "2026-07-01", "date_to": "2026-07-30", "items": {
                "MLB123": {"revenue_total": 200, "units_total": 4},
                "MLB456": {"revenue_total": 300, "units_total": 2, "sku": "SKU-456"},
            }},
        }
        original_fetch = app._fetch_dash_ads_json
        app._fetch_dash_ads_json = lambda *_args, **_kwargs: payload
        try:
            data, message = app._build_online_dashboard_data("conta-ativa", "164424", "2026-07-01", "2026-07-30")
        finally:
            app._fetch_dash_ads_json = original_fetch

        self.assertEqual(message, "")
        self.assertEqual(data["kpis"]["products"], 2)
        self.assertEqual(data["kpis"]["revenue"], 500)
        self.assertEqual(data["kpis"]["units"], 6)
        self.assertEqual(data["items"][1]["code"], "MLB456")

    def test_online_product_tacos_uses_indirect_revenue_without_product_sale(self):
        payload = {
            **complete_online_integrity_contract("conta-ativa", "164424", "2026-07-01", "2026-07-30"),
            "ok": True,
            "latest": {"date_from": "2026-07-01", "date_to": "2026-07-30", "sales": {"complete": True}},
            "ads": {"date_from": "2026-07-01", "date_to": "2026-07-30", "items": [{"item_id": "MLB123", "cost": 2000, "total_amount": 50000, "direct_amount": 0}]},
            # A receita atribuída por Ads pode ser indireta para MLB123, mas o
            # total Ads nunca pode superar o faturamento bruto exato da janela.
            "sales": {"date_from": "2026-07-01", "date_to": "2026-07-30", "items": {
                "MLB123": {"revenue_total": 0, "units_total": 0},
                "MLB456": {"revenue_total": 50000, "units_total": 1},
            }},
        }
        original_fetch = app._fetch_dash_ads_json
        app._fetch_dash_ads_json = lambda *_args, **_kwargs: payload
        try:
            data, message = app._build_online_dashboard_data("conta-ativa", "164424", "2026-07-01", "2026-07-30")
        finally:
            app._fetch_dash_ads_json = original_fetch

        self.assertEqual(message, "")
        advertised_item = next(item for item in data["items"] if item["code"] == "MLB123")
        self.assertEqual(advertised_item["tacosBaseRevenue"], 0)
        self.assertEqual(advertised_item["tacos"], 0)
        self.assertEqual(data["kpis"]["tacosBaseRevenue"], 50000)

    def test_online_dashboard_blocks_partial_sales_before_calculating_kpis(self):
        payload = {
            **complete_online_integrity_contract("conta-ativa", "164424", "2026-07-01", "2026-07-30"),
            "ok": True,
            "latest": {"date_from": "2026-07-01", "date_to": "2026-07-30", "sales": {"complete": False}},
            "ads": {"date_from": "2026-07-01", "date_to": "2026-07-30", "items": [{"item_id": "MLB123", "campaign_id": "A", "cost": 10, "total_amount": 100}]},
            "sales": {"date_from": "2026-07-01", "date_to": "2026-07-30", "items": {"MLB123": {"revenue_total": 50, "units_total": 1}}},
        }
        original_fetch = app._fetch_dash_ads_json
        app._fetch_dash_ads_json = lambda *_args, **_kwargs: payload
        try:
            data, message = app._build_online_dashboard_data("conta-ativa", "164424", "2026-07-01", "2026-07-30")
        finally:
            app._fetch_dash_ads_json = original_fetch

        self.assertIsNone(data)
        self.assertTrue(message.startswith(app.ONLINE_CACHE_INTEGRITY_PREFIX))
        self.assertIn("vendas não estão completas", message)

    def test_consolidated_readiness_selects_a_common_historical_cutoff_without_loading_values(self):
        from copy import deepcopy
        from comparison_http_fixture import certified_agent
        user_id, cookie = self._login_cookie("common-cutoff@example.com")
        db.set_user_ml_slot_limit(user_id, 2)
        first = db.upsert_user_ml_link(user_id, client_id="cliente-continuity", slot_number=1)
        second = db.upsert_user_ml_link(user_id, client_id="cliente-ahead", slot_number=2)
        with certified_agent() as agent:
            old_ahead = deepcopy(agent.selection)
            old_ahead["client_id"] = "cliente-ahead"
            old_ahead["served"]["publication_id"] = "2" * 24
            old_ahead["state"] = "held"
            current_ahead = deepcopy(old_ahead)
            current_ahead.update(requested_ready=True, state="ready")
            current_ahead["served"]["publication_id"] = "3" * 24
            for role in ("primary", "comparison"):
                current_ahead["served"][role].update(current_ahead["requested"][role])
            agent.selections[("cliente-ahead", "")] = current_ahead
            agent.selections[("cliente-ahead", "2026-12-06")] = old_ahead
            query = urlencode({"period": "30d", "account_id": [first, second]}, doseq=True)
            with urlopen(Request(f"{self.base_url}/online/consolidado/comparison-readiness?{query}",
                                 headers={"Cookie": cookie}), timeout=10) as response:
                payload = json.loads(response.read())
                self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertTrue(payload["served_certified"])
            self.assertEqual(payload["served"]["primary"]["date_to"], "2026-12-06")
            self.assertEqual(payload["requested"]["primary"]["date_to"], "2026-12-07")
            self.assertEqual(payload["accounts"][str(second)]["served"]["publication_id"], "2" * 24)
            self.assertFalse(payload["requested_ready"])
            self.assertFalse(payload["financial_values_included"])
            self.assertTrue(all(path == "/internal/dash-ads/certified-comparison" for path, _ in agent.seen))

    def test_consolidated_readiness_does_not_substitute_an_ahead_pair_or_a_foreign_account(self):
        from copy import deepcopy
        from comparison_http_fixture import certified_agent
        user_id, cookie = self._login_cookie("common-cutoff-invalid@example.com")
        db.set_user_ml_slot_limit(user_id, 2)
        first = db.upsert_user_ml_link(user_id, client_id="cliente-continuity", slot_number=1)
        second = db.upsert_user_ml_link(user_id, client_id="cliente-ahead", slot_number=2)
        other, _ = self._login_cookie("common-cutoff-foreign@example.com")
        foreign = db.upsert_user_ml_link(other, client_id="cliente-foreign", slot_number=1)
        with certified_agent() as agent:
            ahead = deepcopy(agent.selection)
            ahead.update(client_id="cliente-ahead", state="ready", requested_ready=True)
            for role in ("primary", "comparison"):
                ahead["served"][role].update(ahead["requested"][role])
            agent.selections[("cliente-ahead", "")] = ahead
            # A broken provider ignores 'before': it must not enter the total.
            agent.selections[("cliente-ahead", "2026-12-06")] = ahead
            query = urlencode({"period": "30d", "account_id": [first, second]}, doseq=True)
            with self.assertRaises(HTTPError) as denied:
                urlopen(Request(f"{self.base_url}/online/consolidado/comparison-readiness?account_id={foreign}",
                                headers={"Cookie": cookie}), timeout=10)
            self.assertEqual(denied.exception.code, 403)
            denied.exception.close()
            self.assertEqual(agent.seen, [])
            with urlopen(Request(f"{self.base_url}/online/consolidado/comparison-readiness?{query}",
                                 headers={"Cookie": cookie}), timeout=10) as response:
                payload = json.loads(response.read())
                self.assertEqual(response.status, 202)
            self.assertFalse(payload["served_certified"])
            self.assertIsNone(payload["served"])
            self.assertEqual(payload["accounts"], {})
            self.assertFalse(payload["financial_values_included"])

    def test_admin_retention_view_refuses_another_account_or_a_mutating_or_inconsistent_response(self):
        from copy import deepcopy
        from comparison_http_fixture import certified_agent
        user_id, _ = self._login_cookie("retention-invalid@example.com")
        account = db.upsert_user_ml_link(user_id, client_id="cliente-continuity", advertiser_id="123", slot_number=1)
        with certified_agent() as agent:
            valid = {"ok": True, "read_only": True, "deletion_enabled": False, "client_id": agent.client,
                     "policy_id": "dash-ads-preserve-evidence-preview-v1", "proposal_id": "a" * 64,
                     "scan_complete": True, "content_checks_complete": True, "proposed_count": 0,
                     "proposed_logical_bytes": 0, "items": []}
            cookie = self._admin_cookie()
            for change in ({"client_id": "foreign"}, {"deletion_enabled": True}, {"proposed_count": 1},
                           {"items": [{"path": "../../external-private", "classification": "protected", "size_bytes": 1}]},
                           {"proposed_count": 1, "proposed_logical_bytes": 1,
                            "items": [{"path": "dash-ads-cache/.sales_by_item.json.999.1.tmp", "classification": "candidate",
                                       "size_bytes": 1, "selected_for_proposal": True, "sha256": "b" * 64}]},
                           *({"proposed_count": 1, "proposed_logical_bytes": 1,
                              "items": [{"path": "dash-ads-cache/.sales_by_item.json.999.1.tmp", "classification": "candidate",
                                         "size_bytes": 1, "selected_for_proposal": True, "sha256": "b" * 64,
                                         "source_path": "dash-ads-cache/sales_by_item.json", "reason": "stale_atomic_duplicate", **bad}]}
                             for bad in ({"path": None}, {"path": "agente.db", "reason": "canonical_sql"},
                                         {"source_path": "foreign-client/private-secret.json"},
                                         {"path": "dash-ads-cache/unique.json"}, {"reason": "unknown"}))):
                agent.responses["/internal/dash-ads/retention-preview"] = {**deepcopy(valid), **change}
                with self.assertRaises(HTTPError) as rejected:
                    urlopen(Request(f"{self.base_url}/admin/retention-preview?account_id={account}",
                                    headers={"Cookie": cookie}), timeout=10)
                self.assertEqual(rejected.exception.code, 503)
                body = rejected.exception.read().decode()
                rejected.exception.close()
                self.assertNotIn("external-private", body)
                self.assertNotIn("<table>", body)

    def test_admin_can_inspect_retention_proposal_without_enabling_deletion_or_leaking_source_fields(self):
        from comparison_http_fixture import certified_agent
        user_id, cookie = self._login_cookie("retention-view@example.com")
        account = db.upsert_user_ml_link(user_id, client_id="cliente-continuity", advertiser_id="123", slot_number=1)
        with certified_agent() as agent:
            agent.responses["/internal/dash-ads/retention-preview"] = {
                "ok": True, "read_only": True, "deletion_enabled": False, "client_id": agent.client,
                "policy_id": "dash-ads-preserve-evidence-preview-v1", "proposal_id": "a" * 64,
                "scan_complete": False, "content_checks_complete": True,
                "proposed_count": 1, "proposed_logical_bytes": 10,
                "access_token": "must-not-be-rendered",
                "items": [
                    {"path": "dash-ads-cache/.sales_by_item.json.999.1.tmp", "size_bytes": 10,
                     "classification": "candidate", "reason": "stale_atomic_duplicate", "selected_for_proposal": True,
                     "source_path": "dash-ads-cache/sales_by_item.json", "sha256": "b" * 64},
                    {"path": "agente.db", "size_bytes": 2048, "classification": "protected", "reason": "canonical_sql"},
                ],
            }
            path = f"{self.base_url}/admin/retention-preview?account_id={account}"
            with self.assertRaises(HTTPError) as denied:
                self._no_redirect_opener().open(Request(path, headers={"Cookie": cookie}), timeout=10)
            self.assertEqual(denied.exception.code, 302)
            denied.exception.close()
            self.assertEqual(agent.seen, [])
            with urlopen(Request(path, headers={"Cookie": self._admin_cookie()}), timeout=10) as response:
                body = response.read().decode()
            self.assertIn("Prévia de retenção", body)
            self.assertIn("Nenhum arquivo foi excluído", body)
            self.assertIn("Inventário parcial", body)
            self.assertIn("agente.db", body)
            self.assertIn("10 bytes", body)
            self.assertNotIn("must-not-be-rendered", body)
            self.assertEqual(agent.seen, [("/internal/dash-ads/retention-preview", {"client_id": [agent.client]})])

    def test_consolidated_page_keeps_accounts_and_previous_summary_on_the_common_certified_cutoff(self):
        from copy import deepcopy
        from comparison_http_fixture import certified_agent, add_certified_account
        user_id, cookie = self._login_cookie("common-page@example.com")
        db.set_user_ml_slot_limit(user_id, 2)
        first = db.upsert_user_ml_link(user_id, client_id="cliente-continuity", advertiser_id="123", nickname="Loja A", slot_number=1)
        second = db.upsert_user_ml_link(user_id, client_id="cliente-ahead", advertiser_id="123", nickname="Loja B", slot_number=2)
        with certified_agent() as agent:
            old = add_certified_account(agent, "cliente-ahead", "2" * 24)
            agent.selections[("cliente-ahead", "2026-12-06")] = deepcopy(old)
            old.update(requested_ready=True, state="ready")
            old["served"]["publication_id"] = "3" * 24
            for role in ("primary", "comparison"):
                old["served"][role].update(old["requested"][role])
            with urlopen(Request(f"{self.base_url}/online/consolidado", headers={"Cookie": cookie}), timeout=10) as response:
                body = response.read().decode()
            self.assertIn("Dados de 07/12 em processamento", body)
            config = json.loads(re.search(r'id="comparison-request">(.*?)</script>', body, re.S).group(1))
            self.assertEqual(config["current"]["revenue"], 600)
            self.assertEqual(config["current"]["investment"], 60)
            self.assertEqual(config["period"]["dateTo"], "2026-12-06")
            self.assertEqual(config["previous"][str(first)]["revenue"], 150)
            self.assertEqual(config["previous"][str(second)]["revenue"], 150)
            chart = json.loads(re.search(r'id="consolidated-daily">(.*?)</script>', body, re.S).group(1))
            self.assertEqual(sum(row["revenue"] for row in chart), 600)
            script = re.search(r'id="comparison-request">.*?</script><script>(.*?)</script>', body, re.S).group(1)
            probe = "const vm=require('node:vm');let fetches=0;const revenue={dataset:{metric:'revenue'},textContent:'N/D'},returns={dataset:{metric:'returnsAmount'},textContent:'N/D'};"
            probe += "const sandbox={document:{getElementById:()=>({textContent:" + json.dumps(json.dumps(config)) + "}),querySelectorAll:()=>[revenue,returns]},"
            probe += "URLSearchParams,AbortController,setTimeout,clearTimeout,fetch:async()=>{fetches++;throw Error('Unexpected live comparison read')}};"
            probe += "vm.runInNewContext(" + json.dumps(script) + ",sandbox);setImmediate(()=>console.log(JSON.stringify({revenue:revenue.textContent,returns:returns.textContent,fetches})));"
            result = subprocess.run(["node"], input=probe, text=True, encoding="utf-8", capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            visible = json.loads(result.stdout)
            self.assertIn("100%", visible["revenue"])
            self.assertEqual(visible["returns"], "N/D")
            self.assertEqual(visible["fetches"], 0)
            self.assertFalse(any(path.endswith(("/operational-cache", "/sales-daily", "/ads-daily")) for path, _ in agent.seen))

    def test_consolidated_detail_remains_on_its_account_publication_after_the_account_advances(self):
        from comparison_http_fixture import certified_agent, add_certified_account
        user_id, cookie = self._login_cookie("common-detail@example.com")
        db.set_user_ml_slot_limit(user_id, 2)
        db.upsert_user_ml_link(user_id, client_id="cliente-continuity", advertiser_id="123", slot_number=1)
        second = db.upsert_user_ml_link(user_id, client_id="cliente-second", advertiser_id="123", slot_number=2)
        with certified_agent() as agent:
            old = add_certified_account(agent, "cliente-second", "2" * 24)
            with urlopen(Request(f"{self.base_url}/online/consolidado", headers={"Cookie": cookie}), timeout=10) as response:
                body = response.read().decode()
            period = json.loads(re.search(r'id="consolidated-period">(.*?)</script>', body, re.S).group(1))
            self.assertIn("publications", period)
            self.assertEqual(period["publications"][str(second)], "2" * 24)
            old["served"]["publication_id"] = "3" * 24
            query = urlencode(dict(account_id=second, codes="MLB1", date_from=period["dateFrom"],
                                   date_to=period["dateTo"], days=30, publication_id=period["publications"][str(second)]))
            with urlopen(Request(f"{self.base_url}/online/consolidado/item-daily?{query}",
                                 headers={"Cookie": cookie}), timeout=10) as response:
                payload = json.loads(response.read())
            self.assertEqual(payload["comparison_publication_id"], "2" * 24)
            self.assertEqual(sum(row["revenue"] for row in payload["series"]["MLB1"]), 300)
            self.assertFalse(any(path.endswith(("/sales-daily", "/ads-daily")) for path, _ in agent.seen))

    def test_consolidated_browser_advances_only_when_all_selected_accounts_share_the_new_cutoff(self):
        from copy import deepcopy
        from comparison_http_fixture import certified_agent, add_certified_account
        user_id, cookie = self._login_cookie("common-watch@example.com")
        db.set_user_ml_slot_limit(user_id, 2)
        db.upsert_user_ml_link(user_id, client_id="cliente-continuity", advertiser_id="123", slot_number=1)
        db.upsert_user_ml_link(user_id, client_id="cliente-second", advertiser_id="123", slot_number=2)
        with certified_agent() as agent:
            second = add_certified_account(agent, "cliente-second", "2" * 24)
            agent.selections[(agent.client, "2026-12-06")] = deepcopy(agent.selection)
            with urlopen(Request(f"{self.base_url}/online/consolidado", headers={"Cookie": cookie}), timeout=10) as response:
                body = response.read().decode()
            watch = re.search(r'<script data-certified-consolidated-watch>(.*?)</script>', body, re.S)
            self.assertIsNotNone(watch)
            config = re.search(r'id="certified-consolidated-selection">(.*?)</script>', body, re.S).group(1)
            for selection, publication, expected in ((agent.selection, "3" * 24, 0), (second, "4" * 24, 1)):
                selection.update(state="ready", requested_ready=True)
                selection["served"]["publication_id"] = publication
                for role in ("primary", "comparison"):
                    selection["served"][role].update(selection["requested"][role])
                probe = "const vm=require('node:vm');const jobs=[];let reloads=0;const notice={textContent:''};"
                probe += "const sandbox={document:{visibilityState:'visible',getElementById:()=>({textContent:" + json.dumps(config) + "}),querySelector:()=>notice},"
                probe += "window:{location:{reload:()=>reloads++}},URLSearchParams,AbortController,clearTimeout,setTimeout:(fn,ms)=>ms===60000?(jobs.push(fn),0):setTimeout(fn,ms),"
                probe += "fetch:(path,opts)=>fetch(" + json.dumps(self.base_url) + "+path,{...opts,headers:{Cookie:" + json.dumps(cookie) + "}})};"
                probe += "vm.runInNewContext(" + json.dumps(watch.group(1)) + ",sandbox);"
                probe += "(async()=>{await jobs.shift()();console.log(JSON.stringify({reloads}));})().catch(e=>{console.error(e);process.exitCode=1});"
                result = subprocess.run(["node"], input=probe, text=True, capture_output=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)["reloads"], expected)

    def test_consolidated_pair_loss_blocks_the_whole_financial_page_and_custom_never_holds(self):
        from comparison_http_fixture import certified_agent, add_certified_account
        user_id, cookie = self._login_cookie("common-corrupt@example.com")
        db.set_user_ml_slot_limit(user_id, 2)
        db.upsert_user_ml_link(user_id, client_id="cliente-continuity", advertiser_id="123", slot_number=1)
        db.upsert_user_ml_link(user_id, client_id="cliente-second", advertiser_id="123", slot_number=2)
        with certified_agent() as agent:
            add_certified_account(agent, "cliente-second", "2" * 24)
            agent.responses[("cliente-second", f"/internal/dash-ads/certified-comparison/{'2' * 24}/comparison")]["financial_daily_generation"] = "3" * 24
            with self.assertRaises(HTTPError) as rejected:
                urlopen(Request(f"{self.base_url}/online/consolidado", headers={"Cookie": cookie}), timeout=10)
            self.assertEqual(rejected.exception.code, 409)
            body = rejected.exception.read().decode()
            rejected.exception.close()
            self.assertNotIn('id="comparison-request"', body)
            self.assertNotIn('id="consolidated-daily"', body)
            agent.seen.clear()
            with urlopen(Request(f"{self.base_url}/online/consolidado?period=custom&date_from=2026-11-01&date_to=2026-11-10",
                                 headers={"Cookie": cookie}), timeout=10) as response:
                custom = response.read().decode()
            self.assertNotIn("data-certified-consolidated-watch", custom)
            self.assertFalse(any("certified-comparison" in path for path, _ in agent.seen))

    def test_online_holds_certified_kpis_and_chart_instead_of_reading_current_sql(self):
        from comparison_http_fixture import certified_agent
        user_id, cookie = self._login_cookie("sealed-page@example.com")
        db.upsert_user_ml_link(user_id, client_id="cliente-continuity", ml_user_id="456",
                              nickname="Conta teste", advertiser_id="123", slot_number=1)
        with certified_agent() as agent:
            # Real accounts exceed the old 8 MB transport cap. This unused
            # source block must be accepted within the large-response budget
            # without being duplicated into the rendered dashboard.
            agent.responses[f"/internal/dash-ads/certified-comparison/{'1' * 24}/primary"]["diagnostic_padding"] = "X" * 8_000_000
            request = Request(f"{self.base_url}/online?confirmed=1&period=30d", headers={"Cookie": cookie})
            with urlopen(request, timeout=10) as response:
                body = response.read().decode()
            self.assertIn("Dados de 07/12 em processamento", body)
            self.assertLess(len(body), 1_000_000)
            payload = json.JSONDecoder().raw_decode(body.split("const DATA = ", 1)[1])[0]
            self.assertEqual(payload["meta"]["period"], {"dateFrom": "2026-11-07", "dateTo": "2026-12-06"})
            self.assertEqual(payload["kpis"]["revenue"], 300)
            self.assertEqual(payload["kpis"]["investment"], 30)
            self.assertEqual(sum(row["revenue"] for row in payload["accountDailySeries"]), 300)
            self.assertEqual(sum(row["investment"] for row in payload["accountDailySeries"]), 30)
            self.assertEqual(payload["meta"]["certifiedComparison"]["served"]["publication_id"], "1" * 24)
            self.assertEqual(payload["periodComparison"]["period"], {"dateFrom": "2026-10-08", "dateTo": "2026-11-06"})
            self.assertEqual(payload["periodComparison"]["metrics"]["revenue"]["status"], "available")
            self.assertEqual(payload["periodComparison"]["metrics"]["revenue"]["previous"], 150)
            self.assertEqual(payload["periodComparison"]["metrics"]["revenue"]["change"], 1)
            self.assertFalse(payload["kpis"]["returnsAvailable"])
            financial_paths = {path for path, _ in agent.seen if path.endswith(("/sales-daily", "/ads-daily", "/operational-cache"))}
            self.assertEqual(financial_paths, set())
            watch = re.search(r'<script data-certified-comparison-watch>(.*?)</script>', body, re.S)
            self.assertIsNotNone(watch)
            agent.selection.update(requested_ready=True, state="ready", warning="")
            agent.selection["served"] = {"publication_id": "2" * 24,
                "primary": {"date_from": "2026-11-08", "date_to": "2026-12-07", "generation": "new-primary"},
                "comparison": {"date_from": "2026-10-09", "date_to": "2026-11-07", "generation": "new-comparison"}}
            probe = "const vm=require('node:vm'); const jobs=[];let reloads=0;const notice={textContent:''};\n"
            probe += "const sandbox={DATA:" + json.dumps(payload) + ",document:{visibilityState:'visible',querySelector:()=>notice},"
            probe += "window:{location:{reload:()=>reloads++}},setTimeout:(fn,ms)=>{jobs.push(fn);return 1},"
            probe += "fetch:(path)=>fetch(" + json.dumps(self.base_url) + "+path,{headers:{Cookie:" + json.dumps(cookie) + "}})};\n"
            probe += "vm.runInNewContext(" + json.dumps(watch.group(1)) + ",sandbox);\n"
            probe += "(async()=>{await jobs.shift()();console.log(JSON.stringify({reloads,pending:jobs.length}));})().catch(e=>{console.error(e);process.exitCode=1});"
            result = subprocess.run(["node"], input=probe, text=True, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {"reloads": 1, "pending": 0})

    def test_certified_finance_does_not_discard_independently_verified_visits(self):
        from comparison_http_fixture import certified_agent
        user_id, cookie = self._login_cookie("sealed-visits@example.com")
        db.upsert_user_ml_link(user_id, client_id="cliente-continuity", ml_user_id="456",
                              nickname="Conta teste", advertiser_id="123", slot_number=1)
        with certified_agent(visits_available=True):
            with urlopen(Request(f"{self.base_url}/online?confirmed=1&period=30d", headers={"Cookie": cookie}), timeout=10) as response:
                body = response.read().decode()
            payload = json.JSONDecoder().raw_decode(body.split("const DATA = ", 1)[1])[0]
            self.assertEqual(payload["periodSummary"]["visits"], 60)
            self.assertEqual(sum(row["visits"] for row in payload["accountDailySeries"]), 60)
            self.assertEqual(payload["kpis"]["revenue"], 300)

    def test_certified_comparison_keeps_returns_dependent_on_its_own_exact_receipts(self):
        from comparison_http_fixture import certified_agent
        user_id, cookie = self._login_cookie("sealed-returns@example.com")
        db.upsert_user_ml_link(user_id, client_id="cliente-continuity", ml_user_id="456",
                              nickname="Conta teste", advertiser_id="123", slot_number=1)
        with certified_agent(returns_available=True):
            with urlopen(Request(f"{self.base_url}/online?confirmed=1&period=30d", headers={"Cookie": cookie}), timeout=10) as response:
                body = response.read().decode()
            payload = json.JSONDecoder().raw_decode(body.split("const DATA = ", 1)[1])[0]
            self.assertTrue(payload["kpis"]["returnsAvailable"])
            self.assertEqual(payload["periodComparison"]["metrics"]["returnsAmount"]["previous"], 5)
            self.assertEqual(payload["periodComparison"]["metrics"]["returnsAmount"]["change"], 1)

    def test_online_item_detail_uses_the_same_preserved_publication(self):
        from comparison_http_fixture import certified_agent
        user_id, cookie = self._login_cookie("sealed-detail@example.com")
        db.upsert_user_ml_link(user_id, client_id="cliente-continuity", ml_user_id="456",
                              nickname="Conta teste", advertiser_id="123", slot_number=1)
        with certified_agent() as agent:
            query = urlencode({"codes": "MLB1", "date_from": "2026-11-07", "date_to": "2026-12-06",
                               "publication_id": "1" * 24, "days": 30, "partial": "0"})
            with urlopen(Request(f"{self.base_url}/online/item-daily?{query}", headers={"Cookie": cookie}), timeout=10) as response:
                payload = json.loads(response.read())
            self.assertTrue(payload["ok"], payload)
            self.assertEqual(payload["comparison_publication_id"], "1" * 24)
            self.assertEqual(len(payload["series"]["MLB1"]), 30)
            self.assertEqual(sum(row["revenue"] for row in payload["series"]["MLB1"]), 300)
            self.assertEqual(sum(row["investment"] for row in payload["series"]["MLB1"]), 30)
            self.assertFalse(any(path.endswith(("/sales-daily", "/ads-daily")) for path, _ in agent.seen))

    def test_comparison_transport_failure_is_unavailable_not_a_broken_certificate(self):
        from comparison_http_fixture import certified_agent
        user_id, cookie = self._login_cookie("comparison-transport@example.com")
        db.upsert_user_ml_link(user_id, client_id="cliente-continuity", advertiser_id="123", slot_number=1)
        with certified_agent() as agent:
            for role in ("selection", "primary", "comparison"):
                with self.subTest(role=role):
                    original = app.urlopen
                    target = ("/internal/dash-ads/certified-comparison" if role == "selection" else
                              f"/internal/dash-ads/certified-comparison/{'1' * 24}/{role}")
                    def request(req, *args, **kwargs):
                        if urlparse(req.full_url).path == target:
                            raise TimeoutError("timed out")
                        return original(req, *args, **kwargs)
                    agent.seen.clear()
                    with patch.object(app, "urlopen", side_effect=request):
                        with self.assertRaises(HTTPError) as unavailable:
                            urlopen(Request(f"{self.base_url}/online?confirmed=1&period=30d", headers={"Cookie": cookie}), timeout=10)
                        self.assertEqual(unavailable.exception.code, 503)
                        body = unavailable.exception.read().decode()
                        unavailable.exception.close()
                    self.assertIn("Tempo limite", body)
                    self.assertNotIn("const DATA =", body)
                    self.assertNotIn("não comprovou", body)
                    self.assertFalse(any(path.endswith('/operational-cache') for path, _ in agent.seen))

    def test_comparison_readiness_reports_transport_failure_without_certifying_or_polling_again(self):
        from comparison_http_fixture import certified_agent
        user_id, cookie = self._login_cookie("comparison-readiness-transport@example.com")
        db.upsert_user_ml_link(user_id, client_id="cliente-continuity", advertiser_id="123", slot_number=1)
        with certified_agent():
            with patch.object(app, "urlopen", side_effect=TimeoutError("timed out")) as request:
                with self.assertRaises(HTTPError) as unavailable:
                    urlopen(Request(f"{self.base_url}/online/comparison-readiness?period=30d", headers={"Cookie": cookie}), timeout=10)
                self.assertEqual(unavailable.exception.code, 503)
                payload = json.loads(unavailable.exception.read())
                unavailable.exception.close()
            self.assertEqual(request.call_count, 1)
            self.assertEqual(payload["error"], "comparison_transport_unavailable")
            self.assertIsNone(payload["served"])
            self.assertFalse(payload["served_certified"])

    def test_consolidated_transport_failure_never_becomes_partial_or_invalid_certificate(self):
        from comparison_http_fixture import certified_agent, add_certified_account
        user_id, cookie = self._login_cookie("common-transport@example.com")
        db.set_user_ml_slot_limit(user_id, 2)
        db.upsert_user_ml_link(user_id, client_id="cliente-continuity", advertiser_id="123", slot_number=1)
        db.upsert_user_ml_link(user_id, client_id="cliente-second", advertiser_id="123", slot_number=2)
        with certified_agent() as agent:
            add_certified_account(agent, "cliente-second", "2" * 24)
            for role in ("selection", "primary", "comparison"):
                with self.subTest(role=role):
                    original = app.urlopen
                    target = ("/internal/dash-ads/certified-comparison" if role == "selection" else
                              f"/internal/dash-ads/certified-comparison/{'2' * 24}/{role}")
                    def request(req, *args, **kwargs):
                        if urlparse(req.full_url).path == target:
                            raise TimeoutError("timed out")
                        return original(req, *args, **kwargs)
                    with patch.object(app, "urlopen", side_effect=request):
                        with self.assertRaises(HTTPError) as unavailable:
                            urlopen(Request(f"{self.base_url}/online/consolidado", headers={"Cookie": cookie}), timeout=10)
                        self.assertEqual(unavailable.exception.code, 503)
                        body = unavailable.exception.read().decode()
                        unavailable.exception.close()
                    self.assertIn("Tempo limite", body)
                    self.assertNotIn('id="consolidated-daily"', body)

    def test_online_rejects_a_comparison_half_from_another_publication(self):
        from comparison_http_fixture import certified_agent
        user_id, cookie = self._login_cookie("sealed-wrong-publication@example.com")
        db.upsert_user_ml_link(user_id, client_id="cliente-continuity", ml_user_id="456",
                              nickname="Conta teste", advertiser_id="123", slot_number=1)
        with certified_agent() as agent:
            agent.responses[f"/internal/dash-ads/certified-comparison/{'1' * 24}/comparison"]["financial_daily_generation"] = "2" * 24
            request = Request(f"{self.base_url}/online?confirmed=1&period=30d", headers={"Cookie": cookie})
            with self.assertRaises(HTTPError) as rejected:
                urlopen(request, timeout=10)
            self.assertEqual(rejected.exception.code, 409)
            body = rejected.exception.read().decode()
            rejected.exception.close()
            self.assertNotIn("const DATA =", body)
            self.assertNotIn("Baixar HTML com dados", body)

    def test_comparison_readiness_uses_the_session_account_and_reports_the_held_pair(self):
        user_id, cookie = self._login_cookie("continuity@example.com")
        db.upsert_user_ml_link(user_id, client_id="cliente-continuity", ml_user_id="456",
                               nickname="Conta teste", advertiser_id="123", slot_number=1)
        seen = []
        answer = {
            "ok": True, "read_only": True, "client_id": "cliente-continuity", "served_certified": True,
            "requested_ready": False, "state": "processing", "financial_values_included": False,
            "requested": {"primary": {"date_from": "2026-11-08", "date_to": "2026-12-07"},
                          "comparison": {"date_from": "2026-10-09", "date_to": "2026-11-07"}},
            "served": {"publication_id": "1" * 24,
                       "primary": {"date_from": "2026-11-07", "date_to": "2026-12-06", "generation": "old-primary"},
                       "comparison": {"date_from": "2026-10-08", "date_to": "2026-11-06", "generation": "old-comparison"}},
            "warning": "Dados de 07/12 em processamento. Exibindo dados certificados até 06/12.",
        }

        class AgentHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((urlparse(self.path).path, parse_qs(urlparse(self.path).query)))
                body = json.dumps(answer).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                value = datetime(2026, 12, 8, 12, tzinfo=app.ONLINE_TZ)
                return value.astimezone(tz) if tz else value.replace(tzinfo=None)

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), AgentHandler)
        worker = threading.Thread(target=upstream.serve_forever, daemon=True)
        worker.start()
        try:
            with patch.object(app, "AGENTE_ML_BASE_URL", f"http://127.0.0.1:{upstream.server_port}"), patch.object(app, "datetime", Clock):
                request = Request(f"{self.base_url}/online/comparison-readiness?period=30d", headers={"Cookie": cookie})
                with urlopen(request, timeout=5) as response:
                    payload = json.loads(response.read())
            self.assertEqual(response.status, 200)
            self.assertEqual(payload["served"], answer["served"])
            self.assertEqual(payload["requested"], answer["requested"])
            self.assertEqual(payload["warning"], answer["warning"])
            self.assertEqual(response.headers.get("Cache-Control"), "no-store")
            self.assertEqual(seen, [("/internal/dash-ads/certified-comparison", {"client_id": ["cliente-continuity"], "days": ["30"]})])
            self.assertFalse(payload["financial_values_included"])
            for malformed in (
                {"served_certified": False, "served": None, "requested_ready": True, "state": "ready"},
                {"served_certified": False, "served": None, "requested_ready": False, "state": []},
                {"served_certified": False, "served": None, "requested_ready": False, "state": {}},
            ):
                with self.subTest(upstream_state=malformed["state"]):
                    answer.update(malformed)
                    with patch.object(app, "AGENTE_ML_BASE_URL", f"http://127.0.0.1:{upstream.server_port}"), patch.object(app, "datetime", Clock):
                        with self.assertRaises(HTTPError) as caught:
                            urlopen(request, timeout=5)
                    self.assertEqual(caught.exception.code, 502)
                    rejected = json.loads(caught.exception.read())
                    caught.exception.close()
                    self.assertEqual(rejected["state"], "failure")
                    self.assertEqual(rejected["error"], "comparison_selection_invalid")
                    self.assertIsNone(rejected["served"])
        finally:
            upstream.shutdown()
            upstream.server_close()
            worker.join(timeout=3)

    def test_online_requires_beta_confirmation_before_redirect(self):
        user_id, cookie = self._login_cookie("warn@example.com")
        db.set_user_ml_slot_limit(user_id, 2)
        first_id = db.upsert_user_ml_link(
            user_id,
            client_id="conta-aviso",
            ml_user_id="14252670",
            nickname="LONAS_ONLINE",
            advertiser_id="164424",
            slot_number=1,
        )
        second_id = db.upsert_user_ml_link(
            user_id,
            client_id="conta-aviso-2",
            ml_user_id="2389041137",
            nickname="ALTATEC INF",
            advertiser_id="686713",
            slot_number=2,
        )
        token = cookie.split("=", 1)[1]
        self.assertTrue(db.set_session_selected_ml_account(token, user_id, second_id))
        request = Request(f"{self.base_url}/online", headers={"Cookie": cookie}, method="GET")
        with urlopen(request, timeout=5) as response:
            body = response.read().decode("utf-8", errors="replace")
        self.assertEqual(response.status, 200)
        self.assertIn("Modo online beta", body)
        self.assertIn("fase de testes", body)
        self.assertIn('action="/contas/select"', body)
        self.assertIn('name="return_to" value="/online?confirmed=1"', body)
        self.assertIn(f'name="account_id" value="{first_id}"', body)
        self.assertIn(f'name="account_id" value="{second_id}" checked', body)
        self.assertIn("LONAS_ONLINE", body)
        self.assertIn("ALTATEC INF", body)
        self.assertIn("2 de 2 contas ativas", body)
        self.assertIn("Continuar mesmo assim", body)
        self.assertIn("Gerenciar contas vinculadas", body)
        self.assertIn('class="manage-link" href="/contas?return_to=/online"', body)

    def test_internal_ml_link_attach_and_finish_flow(self):
        user_id, cookie = self._login_cookie("attach@example.com")
        bridge_state = "mlink-test-state"
        db.save_ml_link_state(bridge_state, user_id, return_to="/online?confirmed=1")
        payload = json.dumps({
            "bridge_state": bridge_state,
            "client_id": "conta-ativa",
            "ml_user_id": "14252670",
            "nickname": "LONAS_ONLINE",
            "official_store": "Lonas Online",
            "advertiser_id": "164424",
            "seller_id": "seller-1",
            "site_id": "MLB",
        }).encode("utf-8")
        request = Request(
            f"{self.base_url}/internal/ml-link/attach",
            data=payload,
            headers={
                "Content-Type": "application/json",
                "X-Internal-Secret": os.environ["ML_LINK_ATTACH_SECRET"],
            },
            method="POST",
        )
        with urlopen(request, timeout=5) as response:
            body = json.loads(response.read())
        self.assertEqual(response.status, 200)
        self.assertTrue(body["ok"])
        link = db.get_active_ml_link_for_user(user_id)
        self.assertEqual(link["client_id"], "conta-ativa")
        opener = self._no_redirect_opener()
        finish_request = Request(
            f"{self.base_url}/ml-link/finish?state={bridge_state}",
            headers={"Cookie": cookie},
            method="GET",
        )
        with self.assertRaises(HTTPError) as raised:
            opener.open(finish_request, timeout=5)
        self.assertEqual(raised.exception.code, 302)
        self.assertEqual(raised.exception.headers.get("Location"), "/online?confirmed=1")
        raised.exception.close()

    def test_reconnect_rejects_wrong_ml_identity_without_replacing_slot(self):
        user_id, _ = self._login_cookie("reconnect-identity@example.com")
        db.upsert_user_ml_link(user_id, "conquistadistribuidora-6806", "1463556806")
        state = "reconnect-wrong-identity"
        db.save_ml_link_state(
            state, user_id, mode="reconnect",
            expected_client_id="conquistadistribuidora-6806",
            expected_ml_user_id="1463556806",
        )
        def attach(ml_user_id):
            return Request(
                f"{self.base_url}/internal/ml-link/attach",
                data=json.dumps({"bridge_state": state, "client_id": "conquistadistribuidora-6806",
                                 "ml_user_id": ml_user_id}).encode(),
                headers={"Content-Type": "application/json",
                         "X-Internal-Secret": os.environ["ML_LINK_ATTACH_SECRET"]},
                method="POST",
            )
        with self.assertRaises(HTTPError) as raised:
            urlopen(attach("another-seller"), timeout=5)
        self.assertEqual(raised.exception.code, 409)
        raised.exception.close()
        self.assertIsNone(db.get_ml_link_state(state)["attached_at"])
        with urlopen(attach("1463556806"), timeout=5) as response:
            self.assertEqual(response.status, 200)
        conn = db.get_conn()
        try:
            rows = conn.execute("SELECT * FROM user_ml_accounts WHERE user_id=?", (user_id,)).fetchall()
        finally:
            conn.close()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["ml_user_id"], "1463556806")

    def test_ml_attach_rolls_back_slot_when_state_commit_fails(self):
        user_id, _ = self._login_cookie("attach-atomic@example.com")
        state = "attach-atomic-state"
        db.save_ml_link_state(state, user_id)
        original = db.upsert_user_ml_link
        def fail_after_write(*args, **kwargs):
            original(*args, **kwargs)
            raise ValueError("simulated state failure")
        with patch.object(db, "upsert_user_ml_link", side_effect=fail_after_write):
            with self.assertRaisesRegex(ValueError, "simulated state failure"):
                db.attach_ml_link_from_state(state, client_id="new-client", ml_user_id="123")
        self.assertIsNone(db.get_ml_account_by_slot(user_id, 1))
        self.assertIsNone(db.get_ml_link_state(state)["attached_at"])

    def test_password_reset_is_single_use_expires_and_invalidates_sessions(self):
        user_id, cookie = self._login_cookie("reset-single-use@example.com")
        expired = "expired-reset-token"
        self.assertTrue(db.save_password_reset_token(user_id, expired, ttl_seconds=-1))
        self.assertFalse(db.password_reset_token_valid(expired))
        token = "valid-reset-token"
        self.assertTrue(db.save_password_reset_token(user_id, token))
        new_hash = auth.hash_password("NovaSenha123!")
        self.assertTrue(db.redeem_password_reset_token(token, new_hash))
        self.assertFalse(db.redeem_password_reset_token(token, new_hash))
        self.assertFalse(db.password_reset_token_valid(token))
        conn = db.get_conn()
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM sessions WHERE user_id=?", (user_id,)).fetchone()[0], 0)
        finally:
            conn.close()

    def test_password_reset_invalid_attempts_lock_link(self):
        user_id, _ = self._login_cookie("reset-attempts@example.com")
        token = "attempt-limit-token"
        self.assertTrue(db.save_password_reset_token(user_id, token))
        for _ in range(5):
            db.record_password_reset_attempt(token)
        self.assertFalse(db.password_reset_token_valid(token))
        self.assertFalse(db.redeem_password_reset_token(token, auth.hash_password("NovaSenha123!")))

    def test_password_reset_http_flow_changes_login_and_invalidates_old_session(self):
        email = "reset-http-flow@example.com"
        user_id, old_cookie = self._login_cookie(email)
        captured = []

        def capture_email(recipient, token):
            captured.append((recipient, token))
            return True

        with patch.object(app, "_send_password_reset_email", side_effect=capture_email):
            request = Request(
                f"{self.base_url}/cadastrar",
                data=urlencode({"email": email}).encode(),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            with urlopen(request, timeout=5) as response:
                self.assertEqual(response.status, 200)
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0][0], email)
        token = captured[0][1]

        with urlopen(f"{self.base_url}/redefinir-senha?{urlencode({'token': token})}", timeout=5) as response:
            self.assertIn(b"Salvar nova senha", response.read())

        request = Request(
            f"{self.base_url}/redefinir-senha",
            data=urlencode({"token": token, "password": "NovaSenha123!", "password2": "NovaSenha123!"}).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        with urlopen(request, timeout=5) as response:
            self.assertEqual(response.status, 200)
            self.assertIn(b"Senha redefinida", response.read())
        self.assertFalse(db.password_reset_token_valid(token))
        self.assertIsNone(db.get_session(old_cookie.split("=", 1)[1]))
        self.assertEqual(
            [entry["action"] for entry in db.list_recent_audit_for_user(user_id)].count("password_reset.redeemed"),
            1,
        )

        opener = self._no_redirect_opener()
        for password, expected_status in (("123456", 401), ("NovaSenha123!", 302)):
            request = Request(
                f"{self.base_url}/login",
                data=urlencode({"email": email, "password": password}).encode(),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            try:
                response = opener.open(request, timeout=5)
            except HTTPError as exc:
                response = exc
            self.assertEqual(response.status, expected_status)
            response.close()

        request = Request(
            f"{self.base_url}/redefinir-senha",
            data=urlencode({"token": token, "password": "OutraSenha123!", "password2": "OutraSenha123!"}).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        with self.assertRaises(HTTPError) as raised:
            urlopen(request, timeout=5)
        self.assertEqual(raised.exception.code, 400)

    def test_admin_can_create_manual_access_with_expiration(self):
        admin_cookie = self._admin_cookie()
        payload = urlencode({
            "email": "manual@example.com",
            "name": "Manual Teste",
            "plan": "cortesia",
            "days": "7",
        }).encode("utf-8")
        request = Request(
            f"{self.base_url}/admin/users/manual_access",
            data=payload,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Cookie": admin_cookie,
            },
            method="POST",
        )
        opener = self._no_redirect_opener()
        with self.assertRaises(HTTPError) as raised:
            opener.open(request, timeout=5)
        self.assertEqual(raised.exception.code, 302)
        user = db.get_user_by_email("manual@example.com")
        self.assertIsNotNone(user)
        self.assertEqual(user["status"], "active")
        self.assertEqual(user["plan"], "cortesia")
        self.assertGreater(user["expires_at"], int(app.time.time()) + (6 * 86400))
        raised.exception.close()

    def test_admin_demo_is_cookie_only_and_never_returns_real_identifiers(self):
        user_id, _ = self._login_cookie("demo-privacy@example.com")
        account_id = db.upsert_user_ml_link(
            user_id, client_id="lonas-online-real", nickname="LONAS_ONLINE", slot_number=1,
            advertiser_id="adv-real",
        )
        admin_cookie = self._admin_cookie()
        opener = self._no_redirect_opener()
        activate = Request(
            f"{self.base_url}/admin/demo/activate",
            data=urlencode({"account_id": account_id}).encode("utf-8"),
            headers={"Content-Type": "application/x-www-form-urlencoded", "Cookie": admin_cookie},
            method="POST",
        )
        with self.assertRaises(HTTPError) as raised:
            opener.open(activate, timeout=5)
        self.assertEqual(raised.exception.code, 302)
        self.assertEqual(raised.exception.headers.get("Location"), "/online?confirmed=1")
        demo_cookie = raised.exception.headers.get("Set-Cookie", "").split(";", 1)[0]
        raised.exception.close()
        self.assertTrue(demo_cookie.startswith(f"{auth.DEMO_COOKIE}="))

        dashboard = {
            "kpis": {"clientName": "lonas-online-real", "revenue": 30000, "investment": 800},
            "meta": {"onlineMode": {"enabled": True, "onlinePeriod": {"dateFrom": "2026-09-01", "dateTo": "2026-09-07"}}},
            "items": [{"sku": "LAZ-5X4", "code": "MLB5913675930", "title": "Lona Real", "thumbnailUrl": "https://real.example/image.jpg", "totalRevenue": 30000, "investment": 800}],
            "onlineBeta": {"enabled": True, "client": "lonas-online-real", "latest": {"secret": "not-for-browser"}},
        }
        with patch.object(app, "_build_online_dashboard_data", return_value=(dashboard, "")):
            with urlopen(Request(f"{self.base_url}/online?confirmed=1", headers={"Cookie": demo_cookie}), timeout=5) as response:
                body = response.read().decode("utf-8")
            app._build_online_dashboard_data.assert_called_once()
            args, kwargs = app._build_online_dashboard_data.call_args
        self.assertEqual(args[0], "lonas-online-real")
        self.assertEqual(kwargs["advertiser_id"], "adv-real")
        self.assertIn("MODO DEMO ATIVO", body)
        self.assertNotIn("lonas-online-real", body)
        self.assertNotIn("LAZ-5X4", body)
        self.assertNotIn("MLB5913675930", body)
        self.assertNotIn("real.example", body)
        self.assertIn("SKU DEMO 001", body)

        deactivate = Request(
            f"{self.base_url}/admin/demo/deactivate", data=b"",
            headers={"Cookie": f"{admin_cookie}; {demo_cookie}"}, method="POST",
        )
        with self.assertRaises(HTTPError) as cleared:
            opener.open(deactivate, timeout=5)
        self.assertEqual(cleared.exception.code, 302)
        self.assertEqual(cleared.exception.headers.get("Location"), "/admin?info=Modo%20Demo%20desativado")
        self.assertIn(f"{auth.DEMO_COOKIE}=;", "\n".join(cleared.exception.headers.get_all("Set-Cookie") or []))
        cleared.exception.close()

    def test_admin_can_impersonate_client_without_ending_client_session(self):
        user_id, client_cookie = self._login_cookie("impersonated-client@example.com")
        account_id = db.upsert_user_ml_link(
            user_id,
            client_id="impersonated-client",
            nickname="Cliente Administrado",
            slot_number=1,
        )
        original_token = client_cookie.split("=", 1)[1]
        admin_cookie = self._admin_cookie()
        request = Request(
            f"{self.base_url}/admin/users/{user_id}/impersonate",
            data=urlencode({"return_to": "/online?confirmed=1"}).encode("utf-8"),
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Cookie": admin_cookie,
            },
            method="POST",
        )
        opener = self._no_redirect_opener()
        with self.assertRaises(HTTPError) as raised:
            opener.open(request, timeout=5)
        self.assertEqual(raised.exception.code, 302)
        self.assertEqual(raised.exception.headers.get("Location"), "/online?confirmed=1")
        set_cookie = raised.exception.headers.get("Set-Cookie", "")
        raised.exception.close()
        impersonation_token = set_cookie.split(";", 1)[0].split("=", 1)[1]

        self.assertIsNotNone(db.get_session(original_token))
        session = db.get_session(impersonation_token)
        self.assertEqual(session["user_id"], user_id)
        self.assertEqual(session["impersonated_by_admin"], "admin@example.com")
        self.assertEqual(session["selected_ml_account_id"], account_id)

        with urlopen(Request(
            f"{self.base_url}/",
            headers={"Cookie": f"{auth.SESSION_COOKIE}={impersonation_token}"},
        ), timeout=5) as response:
            body = response.read().decode("utf-8", errors="replace")
        self.assertIn("Acesso administrativo temporario", body)
        self.assertIn("impersonated-client@example.com", body)
        self.assertIn("/admin/stop-impersonation", body)

        stop_request = Request(
            f"{self.base_url}/admin/stop-impersonation",
            data=b"",
            headers={"Cookie": f"{admin_cookie}; {auth.SESSION_COOKIE}={impersonation_token}"},
            method="POST",
        )
        with self.assertRaises(HTTPError) as raised:
            opener.open(stop_request, timeout=5)
        self.assertEqual(raised.exception.code, 302)
        self.assertEqual(raised.exception.headers.get("Location"), "/admin")
        raised.exception.close()
        self.assertIsNone(db.get_session(impersonation_token))
        self.assertIsNotNone(db.get_session(original_token))

    def test_admin_impersonation_uses_account_selector_for_multiple_accounts(self):
        user_id, _ = self._login_cookie("impersonated-multi@example.com")
        db.set_user_ml_slot_limit(user_id, 2)
        db.upsert_user_ml_link(user_id, client_id="multi-a", nickname="Conta A", slot_number=1)
        db.upsert_user_ml_link(user_id, client_id="multi-b", nickname="Conta B", slot_number=2)
        request = Request(
            f"{self.base_url}/admin/users/{user_id}/impersonate",
            data=urlencode({"return_to": "/inteligencia-vendas"}).encode("utf-8"),
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Cookie": self._admin_cookie(),
            },
            method="POST",
        )
        opener = self._no_redirect_opener()
        with self.assertRaises(HTTPError) as raised:
            opener.open(request, timeout=5)
        self.assertEqual(raised.exception.code, 302)
        self.assertEqual(
            raised.exception.headers.get("Location"),
            "/contas?return_to=%2Finteligencia-vendas",
        )
        raised.exception.close()

    def test_consolidated_route_is_account_scoped_and_admin_can_open_it(self):
        user_id, cookie = self._login_cookie("consolidated-owner@example.com")
        db.set_user_ml_slot_limit(user_id, 2)
        first_id = db.upsert_user_ml_link(user_id, client_id="owner-a", nickname="Conta A", slot_number=1)
        second_id = db.upsert_user_ml_link(user_id, client_id="owner-b", nickname="Conta B", slot_number=2)
        other_id, _ = self._login_cookie("consolidated-other@example.com")
        foreign_id = db.upsert_user_ml_link(other_id, client_id="foreign", nickname="Alheia", slot_number=1)
        mock_data = {
            "meta": {"period": {}, "onlineMode": {"complete": True, "periodMatch": True}},
            "kpis": {"revenue": 100, "investment": 10, "adsRevenue": 20, "units": 1,
                     "tacosBaseRevenue": 100},
            "accountDailySeries": [], "items": [],
        }
        # This account-scope test supplies legacy data locally. Do not let its
        # unrelated comparison/official-metric reads contact a real upstream.
        with patch.object(app, "_fetch_dash_ads_json", return_value={"ok": False}), \
                patch.object(app, "_build_online_dashboard_data", return_value=(mock_data, "")) as build:
            request = Request(f"{self.base_url}/online/consolidado?account_id={first_id}&account_id={second_id}",
                              headers={"Cookie": cookie})
            with urlopen(request, timeout=5) as response:
                body = response.read().decode("utf-8")
            self.assertEqual(response.status, 200)
            self.assertIn("Conta A", body)
            self.assertIn("Conta B", body)
            self.assertIn("Visão incompleta", body)
            self.assertEqual(build.call_count, 2)
            self.assertEqual({call.args[0] for call in build.call_args_list}, {"owner-a", "owner-b"})
            forbidden = Request(f"{self.base_url}/online/consolidado?account_id={foreign_id}",
                                headers={"Cookie": cookie})
            with self.assertRaises(HTTPError) as raised:
                urlopen(forbidden, timeout=5)
            self.assertEqual(raised.exception.code, 403)
            raised.exception.close()
            self.assertEqual(build.call_count, 2)
        request = Request(
            f"{self.base_url}/admin/users/{user_id}/impersonate",
            data=urlencode({"return_to": "/online/consolidado"}).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded", "Cookie": self._admin_cookie()},
            method="POST",
        )
        with self.assertRaises(HTTPError) as raised:
            self._no_redirect_opener().open(request, timeout=5)
        self.assertEqual(raised.exception.code, 302)
        self.assertEqual(raised.exception.headers.get("Location"), "/online/consolidado")
        raised.exception.close()

    def test_consolidated_route_renders_totals_chart_and_account_identity(self):
        user_id, cookie = self._login_cookie("consolidated-chart@example.com")
        db.set_user_ml_slot_limit(user_id, 2)
        first_id = db.upsert_user_ml_link(user_id, client_id="chart-a", nickname="Loja A", slot_number=1)
        second_id = db.upsert_user_ml_link(user_id, client_id="chart-b", nickname="Loja B", slot_number=2)

        def complete_dashboard(client, **kwargs):
            start, end = kwargs["date_from"], kwargs["date_to"]
            cursor = date.fromisoformat(start)
            last = date.fromisoformat(end)
            multiplier = 1 if client == "chart-a" else 3
            days = (last - cursor).days + 1
            daily = []
            while cursor <= last:
                daily.append({"date": cursor.isoformat(), "revenue": 100 * multiplier / days,
                              "investment": 10 * multiplier / days,
                              "adsRevenue": 20 * multiplier / days, "units": 1 / days,
                              "partial": False})
                cursor += timedelta(days=1)
            return ({
                "meta": {"period": {"dateFrom": start, "dateTo": end},
                         "onlineMode": {"complete": True, "periodMatch": True}},
                "kpis": {"revenue": 100 * multiplier, "investment": 10 * multiplier,
                         "adsRevenue": 20 * multiplier, "units": 1,
                         "tacosBaseRevenue": 100 * multiplier},
                "accountDailySeries": daily,
                "items": [{"code": f"MLB{multiplier}", "sku": "SKU-IGUAL", "title": "Produto",
                           "totalRevenue": 100 * multiplier, "investment": 10 * multiplier,
                           "adsRevenue": 20 * multiplier,
                           "units": 1, "orders": 1}],
            }, "")

        with patch.object(app, "_fetch_dash_ads_json", return_value={"ok": False}), \
                patch.object(app, "_build_online_dashboard_data", side_effect=complete_dashboard) as build:
            request = Request(f"{self.base_url}/online/consolidado?account_id={first_id}&account_id={second_id}&view=sku",
                              headers={"Cookie": cookie})
            with urlopen(request, timeout=5) as response:
                body = response.read().decode("utf-8")
            self.assertEqual(response.status, 200)
            self.assertEqual(build.call_count, 2)
            self.assertIn("R$ 400,00", body)
            self.assertIn("10,00%", body)
            self.assertIn("Desempenho diário das contas", body)
            self.assertIn("Loja A", body)
            self.assertIn("Loja B", body)
            self.assertNotIn("Gráfico N/D", body)

    def test_consolidated_item_daily_reads_only_an_owned_account(self):
        owner_id, cookie = self._login_cookie("consolidated-detail-owner@example.com")
        owned_id = db.upsert_user_ml_link(owner_id, client_id="detail-owned", nickname="Própria", slot_number=1)
        foreign_user_id, _ = self._login_cookie("consolidated-detail-other@example.com")
        foreign_id = db.upsert_user_ml_link(foreign_user_id, client_id="detail-foreign", nickname="Alheia", slot_number=1)
        period = app._resolve_online_period(mode="7d", compare="previous")
        params = {"codes": "MLB123", "date_from": period["dateFrom"], "date_to": period["dateTo"]}
        with patch.object(app, "_item_daily_payload", return_value={"ok": True, "series": []}) as read:
            own_query = urlencode(dict(params, account_id=owned_id))
            with urlopen(Request(f"{self.base_url}/online/consolidado/item-daily?{own_query}",
                                 headers={"Cookie": cookie}), timeout=5) as response:
                self.assertTrue(json.load(response)["ok"])
            read.assert_called_once_with("detail-owned", ["MLB123"], period["dateFrom"], period["dateTo"], False)
            foreign_query = urlencode(dict(params, account_id=foreign_id))
            with self.assertRaises(HTTPError) as raised:
                urlopen(Request(f"{self.base_url}/online/consolidado/item-daily?{foreign_query}",
                                headers={"Cookie": cookie}), timeout=5)
            self.assertEqual(raised.exception.code, 403)
            raised.exception.close()
            self.assertEqual(read.call_count, 1)

    def test_consolidated_comparison_is_scoped_and_requires_exact_complete_period(self):
        user_id, cookie = self._login_cookie("consolidated-comparison@example.com")
        own_id = db.upsert_user_ml_link(user_id, client_id="compare-owned", nickname="Própria", slot_number=1)
        other_id, _ = self._login_cookie("consolidated-comparison-other@example.com")
        foreign_id = db.upsert_user_ml_link(other_id, client_id="compare-foreign", nickname="Alheia", slot_number=1)
        period = app._resolve_online_period(mode="30d", compare="previous")
        previous_period = period["comparePeriod"]
        start = date.fromisoformat(previous_period["dateFrom"])
        end = date.fromisoformat(previous_period["dateTo"])
        rows = []
        while start <= end:
            rows.append({"date": start.isoformat(), "partial": False, "visits": 10})
            start += timedelta(days=1)
        complete = {"meta": {"period": {"dateFrom": previous_period["dateFrom"],
                                        "dateTo": previous_period["dateTo"]}},
                    "kpis": {"revenue": 300, "investment": 30, "adsRevenue": 60, "units": 3},
                    "accountDailySeries": rows, "items": [{"orders": 2, "visitsCoverageComplete": True}]}
        query = urlencode({"account_id": own_id, "date_from": period["dateFrom"], "date_to": period["dateTo"]})
        with patch.object(app, "_previous_period_compact", return_value=complete) as build:
            request = Request(f"{self.base_url}/online/consolidado/comparison?{query}", headers={"Cookie": cookie})
            with urlopen(request, timeout=5) as response:
                payload = json.load(response)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["summary"]["revenue"], 300)
            self.assertEqual(build.call_count, 1)
            forbidden = Request(f"{self.base_url}/online/consolidado/comparison?" +
                                urlencode({"account_id": foreign_id, "date_from": period["dateFrom"],
                                           "date_to": period["dateTo"]}), headers={"Cookie": cookie})
            with self.assertRaises(HTTPError) as raised:
                urlopen(forbidden, timeout=5)
            self.assertEqual(raised.exception.code, 403)
            raised.exception.close()
            self.assertEqual(build.call_count, 1)
            incomplete = dict(complete, accountDailySeries=rows[:-1])
            build.return_value = incomplete
            with urlopen(request, timeout=5) as response:
                self.assertFalse(json.load(response)["ok"])

    def test_admin_impersonation_selects_requested_account_directly(self):
        user_id, _ = self._login_cookie("impersonated-exact@example.com")
        db.set_user_ml_slot_limit(user_id, 2)
        first_id = db.upsert_user_ml_link(user_id, client_id="charme", nickname="Charme", slot_number=1)
        lima_id = db.upsert_user_ml_link(user_id, client_id="lima-shop-premium-0884", nickname="Lima Shop", slot_number=2)
        request = Request(
            f"{self.base_url}/admin/users/{user_id}/impersonate",
            data=urlencode({"account_id": str(lima_id), "return_to": "/online?confirmed=1"}).encode("utf-8"),
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Cookie": self._admin_cookie(),
            },
            method="POST",
        )
        opener = self._no_redirect_opener()
        with self.assertRaises(HTTPError) as raised:
            opener.open(request, timeout=5)
        self.assertEqual(raised.exception.code, 302)
        self.assertEqual(raised.exception.headers.get("Location"), "/online?confirmed=1")
        set_cookie = raised.exception.headers.get("Set-Cookie", "")
        raised.exception.close()
        token = set_cookie.split(";", 1)[0].split("=", 1)[1]
        self.assertNotEqual(first_id, lima_id)
        self.assertEqual(db.get_session(token)["selected_ml_account_id"], lima_id)

    def test_admin_can_allow_and_block_beta_without_changing_real_access(self):
        user_id = db.upsert_manual_user(
            email="beta-toggle@example.com",
            name="Cliente Beta",
            plan="cortesia",
            status="active",
            expires_at=None,
        )
        admin_cookie = self._admin_cookie()
        opener = self._no_redirect_opener()
        original_sync = app._sync_beta_access
        app._sync_beta_access = lambda user: True
        try:
            for enabled, expected in (("1", 1), ("0", 0)):
                request = Request(
                    f"{self.base_url}/admin/users/{user_id}/set_beta_access",
                    data=urlencode({"enabled": enabled}).encode("utf-8"),
                    headers={
                        "Content-Type": "application/x-www-form-urlencoded",
                        "Cookie": admin_cookie,
                    },
                    method="POST",
                )
                with self.assertRaises(HTTPError) as raised:
                    opener.open(request, timeout=5)
                self.assertEqual(raised.exception.code, 302)
                raised.exception.close()
                user = db.get_user_by_id(user_id)
                self.assertEqual(user["beta_enabled"], expected)
                self.assertEqual(user["status"], "active")
                self.assertEqual(user["access_origin"], "manual")
                self.assertIsNone(user["expires_at"])
        finally:
            app._sync_beta_access = original_sync

        request = Request(
            f"{self.base_url}/admin?q=beta-toggle%40example.com",
            headers={"Cookie": admin_cookie},
            method="GET",
        )
        with urlopen(request, timeout=5) as response:
            body = response.read().decode("utf-8", errors="replace")
        self.assertIn("Beta bloqueado", body)
        self.assertIn("Liberar beta", body)
        self.assertIn(f"/admin/users/{user_id}/set_beta_access", body)

    def test_admin_can_resync_all_explicit_beta_users_and_accounts(self):
        enabled_id = db.upsert_manual_user(
            email="beta-resync-enabled@example.com",
            name="Cliente Beta Liberado",
            plan="cortesia",
            status="active",
            expires_at=None,
        )
        blocked_id = db.upsert_manual_user(
            email="beta-resync-blocked@example.com",
            name="Cliente Beta Bloqueado",
            plan="cortesia",
            status="active",
            expires_at=None,
        )
        implicit_id = db.upsert_manual_user(
            email="beta-resync-implicit@example.com",
            name="Cliente Sem Regra Beta",
            plan="cortesia",
            status="active",
            expires_at=None,
        )
        db.set_user_beta_access(enabled_id, True)
        db.set_user_beta_access(blocked_id, False)
        db.upsert_user_ml_link(
            enabled_id,
            client_id="beta-resync-account",
            nickname="Conta Segura",
            slot_number=1,
        )

        synced = []
        original_sync = app._sync_beta_access
        app._sync_beta_access = lambda user: synced.append(user["id"]) or True
        try:
            admin_cookie = self._admin_cookie()
            request = Request(
                f"{self.base_url}/admin/beta-sync-all",
                data=b"",
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Cookie": admin_cookie,
                },
                method="POST",
            )
            opener = self._no_redirect_opener()
            with self.assertRaises(HTTPError) as raised:
                opener.open(request, timeout=5)
            self.assertEqual(raised.exception.code, 302)
            location = raised.exception.headers.get("Location", "")
            raised.exception.close()
        finally:
            app._sync_beta_access = original_sync

        self.assertTrue({enabled_id, blocked_id}.issubset(set(synced)))
        self.assertNotIn(implicit_id, synced)
        self.assertIn("Sincronizacao+beta+concluida", location)
        self.assertIn("0+falha%28s%29", location)

        with urlopen(Request(
            f"{self.base_url}/admin",
            headers={"Cookie": self._admin_cookie()},
        ), timeout=5) as response:
            body = response.read().decode("utf-8", errors="replace")
        self.assertIn("/admin/beta-sync-all", body)
        self.assertIn("Sincronizar usuarios e contas com o beta", body)

    def test_admin_can_allow_and_block_sales_intelligence_access(self):
        user_id = db.upsert_manual_user(
            email="sales-toggle@example.com",
            name="Cliente Vendas",
            plan="cortesia",
            status="active",
            expires_at=None,
        )
        admin_cookie = self._admin_cookie()
        opener = self._no_redirect_opener()

        for enabled, expected, expected_label in (("0", 0, "Vendas bloqueada"), ("1", 1, "Vendas liberada")):
            request = Request(
                f"{self.base_url}/admin/users/{user_id}/set_sales_access",
                data=urlencode({"enabled": enabled}).encode("utf-8"),
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Cookie": admin_cookie,
                },
                method="POST",
            )
            with self.assertRaises(HTTPError) as raised:
                opener.open(request, timeout=5)
            self.assertEqual(raised.exception.code, 302)
            raised.exception.close()
            user = db.get_user_by_id(user_id)
            self.assertEqual(user["sales_enabled"], expected)

            request = Request(
                f"{self.base_url}/admin?q=sales-toggle%40example.com",
                headers={"Cookie": admin_cookie},
                method="GET",
            )
            with urlopen(request, timeout=5) as response:
                body = response.read().decode("utf-8", errors="replace")
            self.assertIn(expected_label, body)
            self.assertIn(f"/admin/users/{user_id}/set_sales_access", body)

    def test_beta_access_sync_blocks_user_and_ends_beta_session(self):
        user_id, cookie = self._login_cookie("beta-block@example.com")
        db.set_user_beta_access(user_id, False)
        user = db.get_user_by_id(user_id)
        original_mode = app.beta_config.BETA_MODE
        original_secret = app.beta_config.BETA_SHARED_AUTH_SECRET
        original_public_url = app.beta_config.BETA_PUBLIC_URL
        app.beta_config.BETA_MODE = True
        app.beta_config.BETA_SHARED_AUTH_SECRET = "sync-secret"
        app.beta_config.BETA_PUBLIC_URL = self.base_url
        try:
            audience = f"{self.base_url}/internal/beta/access-sync"
            token = beta_bridge.create_assertion("sync-secret", user, None, audience)
            request = Request(
                audience,
                data=urlencode({"assertion": token}).encode("utf-8"),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            with urlopen(request, timeout=5) as response:
                result = json.loads(response.read())
            self.assertTrue(result["ok"])
            session_token = cookie.split("=", 1)[1]
            self.assertIsNone(db.get_session(session_token))
            self.assertEqual(db.get_user_by_id(user_id)["beta_enabled"], 0)
        finally:
            app.beta_config.BETA_MODE = original_mode
            app.beta_config.BETA_SHARED_AUTH_SECRET = original_secret
            app.beta_config.BETA_PUBLIC_URL = original_public_url
    def test_admin_can_bind_ml_link_manually_for_existing_user(self):
        user_id = db.upsert_manual_user(
            email="lonas@example.com",
            name="Lonas Online",
            plan="cortesia",
            status="active",
            expires_at=None,
        )
        admin_cookie = self._admin_cookie()
        payload = urlencode({
            "email": "lonas@example.com",
            "client_id": "conta-ativa",
            "ml_user_id": "14252670",
            "nickname": "LONAS_ONLINE",
            "official_store": "Lonas Online",
            "advertiser_id": "164424",
            "site_id": "MLB",
        }).encode("utf-8")
        request = Request(
            f"{self.base_url}/admin/users/bind_ml_link",
            data=payload,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Cookie": admin_cookie,
            },
            method="POST",
        )
        opener = self._no_redirect_opener()
        with self.assertRaises(HTTPError) as raised:
            opener.open(request, timeout=5)
        self.assertEqual(raised.exception.code, 302)
        link = db.get_active_ml_link_for_user(user_id)
        self.assertIsNotNone(link)
        self.assertEqual(link["client_id"], "conta-ativa")
        self.assertEqual(link["ml_user_id"], "14252670")
        self.assertEqual(link["advertiser_id"], "164424")
        raised.exception.close()

    def test_sales_intelligence_route_requires_permission(self):
        user_id, cookie = self._login_cookie("sales-route@example.com")

        request = Request(
            f"{self.base_url}/inteligencia-vendas",
            headers={"Cookie": cookie},
            method="GET",
        )
        with urlopen(request, timeout=5) as response:
            body = response.read().decode("utf-8", errors="replace")
        self.assertIn("Inteligencia de Vendas Marketplace", body)

        db.set_user_sales_access(user_id, False)
        blocked_request = Request(
            f"{self.base_url}/inteligencia-vendas",
            headers={"Cookie": cookie},
            method="GET",
        )
        with self.assertRaises(HTTPError) as raised:
            urlopen(blocked_request, timeout=5)
        self.assertEqual(raised.exception.code, 403)
        blocked_body = raised.exception.read().decode("utf-8", errors="replace")
        self.assertIn("Inteligencia de Vendas esta bloqueada", blocked_body)
        raised.exception.close()

    def test_sales_intelligence_route_injects_online_snapshot_when_link_exists(self):
        user_id, cookie = self._login_cookie("sales-online@example.com")
        db.upsert_user_ml_link(
            user_id,
            client_id="conta-ativa",
            ml_user_id="14252670",
            nickname="LONAS_ONLINE",
            advertiser_id="164424",
        )
        original = app._build_sales_intelligence_memory_data
        app._build_sales_intelligence_memory_data = lambda *_args, **_kwargs: ({
            "clientName": "LONAS_ONLINE",
            "pageSubtitle": "Leitura online beta da conta vinculada.",
            "sales": [{
                "dedupeKey": "pedido-1|2026-08-10T10:00:00-03:00|SKU-1|MLB1|1|10.00|10.00",
                "importId": "online:conta-ativa",
                "fileName": "OAuth Mercado Livre - LONAS_ONLINE",
                "rowNumber": 1,
                "client": "LONAS_ONLINE",
                "channel": "Mercado Livre",
                "saleNumber": "pedido-1",
                "date": "2026-08-10T10:00:00-03:00",
                "month": "2026-08",
                "status": "paid",
                "statusDescription": "Venda online por OAuth/cache",
                "packageMulti": "",
                "isKit": "",
                "units": 1,
                "productRevenue": 10,
                "unitPrice": 10,
                "total": 10,
                "sellingFee": 0,
                "shippingRevenue": 0,
                "shippingFee": 0,
                "discounts": 0,
                "refunds": 0,
                "billingMonth": "2026-08",
                "adsSale": "",
                "sku": "SKU-1",
                "mlb": "MLB1",
                "title": "Produto teste",
                "listingType": "",
                "deliveryMethod": "",
                "result": "",
                "destination": "",
                "resultReason": "",
                "complaintOpened": "",
                "complaintClosed": "",
                "mediation": "",
                "lineType": "item_sale",
                "eventClass": "venda",
                "promoClass": "indefinido",
            }],
            "imports": [{
                "importId": "online:conta-ativa",
                "fileName": "OAuth Mercado Livre - LONAS_ONLINE",
                "periodStart": "2026-04-13",
                "periodEnd": "2026-08-10",
                "rows": 1,
                "newRows": 1,
                "duplicateRows": 0,
                "units": 1,
                "revenue": 10,
                "status": "Online / OAuth cache bruto",
                "importedAt": "2026-08-11T09:00:00-03:00",
            }],
            "events": [],
            "reportWindow": "7d",
            "profitWindow": "30d",
            "globalSearchScope": "code",
            "globalSearch": "",
            "noSalesRejected": {},
        }, "")
        try:
            request = Request(
                f"{self.base_url}/inteligencia-vendas",
                headers={"Cookie": cookie},
                method="GET",
            )
            with urlopen(request, timeout=5) as response:
                body = response.read().decode("utf-8", errors="replace")
            self.assertEqual(response.status, 200)
            self.assertIn("salesIntelligenceBootstrap", body)
            self.assertIn("OAuth Mercado Livre - LONAS_ONLINE", body)
            self.assertIn("pedido-1", body)
            self.assertIn("Leitura online beta da conta vinculada.", body)
        finally:
            app._build_sales_intelligence_memory_data = original

    def test_sales_intelligence_integrity_block_hides_online_recommendations(self):
        user_id, cookie = self._login_cookie("sales-integrity-block@example.com")
        db.upsert_user_ml_link(
            user_id,
            client_id="conta-ativa",
            ml_user_id="14252670",
            nickname="LONAS_ONLINE",
            advertiser_id="164424",
        )
        original = app._build_sales_intelligence_memory_data
        app._build_sales_intelligence_memory_data = lambda *_args, **_kwargs: (
            None,
            app.ONLINE_CACHE_INTEGRITY_PREFIX + (
                "Período solicitado: 2026-07-01 a 2026-07-30. Dados financeiros não foram exibidos. "
                "Estado da reparação: blocked. Cobertura: Ads: 0/1 fatos persistidos; faltam 1."
            ),
        )
        try:
            request = Request(
                f"{self.base_url}/inteligencia-vendas",
                headers={"Cookie": cookie},
                method="GET",
            )
            with self.assertRaises(HTTPError) as raised:
                urlopen(request, timeout=5)
            self.assertEqual(raised.exception.code, 409)
            body = raised.exception.read().decode("utf-8", errors="replace")
            raised.exception.close()
        finally:
            app._build_sales_intelligence_memory_data = original

        self.assertIn("Dados financeiros indisponiveis", body)
        self.assertNotIn("salesIntelligenceBootstrap", body)
        self.assertNotIn("setTimeout", body)
        self.assertNotIn("R$", body)

    def test_admin_can_extend_existing_user_for_x_days(self):
        user_id = db.upsert_manual_user(
            email="renew@example.com",
            name="Cliente Renovado",
            plan="cortesia",
            status="suspended",
            expires_at=None,
        )
        admin_cookie = self._admin_cookie()
        payload = urlencode({"days": "15"}).encode("utf-8")
        request = Request(
            f"{self.base_url}/admin/users/{user_id}/grant_access",
            data=payload,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Cookie": admin_cookie,
            },
            method="POST",
        )
        opener = self._no_redirect_opener()
        with self.assertRaises(HTTPError) as raised:
            opener.open(request, timeout=5)
        self.assertEqual(raised.exception.code, 302)
        user = db.get_user_by_id(user_id)
        self.assertEqual(user["status"], "active")
        self.assertGreater(user["expires_at"], int(app.time.time()) + (14 * 86400))
        raised.exception.close()

    def test_manual_user_keeps_manual_origin_after_admin_extension(self):
        user_id = db.upsert_manual_user(
            email="manual-origin@example.com",
            name="Origem Manual",
            plan="cortesia",
            status="active",
            expires_at=None,
        )
        admin_cookie = self._admin_cookie()
        payload = urlencode({"days": "10"}).encode("utf-8")
        request = Request(
            f"{self.base_url}/admin/users/{user_id}/grant_access",
            data=payload,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Cookie": admin_cookie,
            },
            method="POST",
        )
        opener = self._no_redirect_opener()
        with self.assertRaises(HTTPError):
            opener.open(request, timeout=5)
        user = db.get_user_by_id(user_id)
        self.assertEqual(user["access_origin"], "manual")

    def test_admin_activate_clears_expired_access_window(self):
        user_id = db.upsert_manual_user(
            email="expired-activate@example.com",
            name="Expirado Reativado",
            plan="cortesia",
            status="expired",
            expires_at=int(app.time.time()) - 86400,
        )
        admin_cookie = self._admin_cookie()
        payload = urlencode({"status": "active"}).encode("utf-8")
        request = Request(
            f"{self.base_url}/admin/users/{user_id}/set_status",
            data=payload,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Cookie": admin_cookie,
            },
            method="POST",
        )
        opener = self._no_redirect_opener()
        with self.assertRaises(HTTPError) as raised:
            opener.open(request, timeout=5)
        self.assertEqual(raised.exception.code, 302)
        user = db.get_user_by_id(user_id)
        self.assertEqual(user["status"], "active")
        self.assertIsNone(user["expires_at"])
        self.assertTrue(auth.user_is_active(user))
        raised.exception.close()

    def test_list_users_normalizes_overdue_active_users(self):
        db.upsert_manual_user(
            email="overdue-list@example.com",
            name="Expirado na Lista",
            plan="cortesia",
            status="active",
            expires_at=int(app.time.time()) - 3600,
        )
        users = db.list_users("overdue-list@example.com")
        self.assertEqual(len(users), 1)
        self.assertEqual(users[0]["status"], "expired")

    def test_get_session_normalizes_overdue_active_user(self):
        user_id = db.upsert_manual_user(
            email="overdue-session@example.com",
            name="Expirado na Sessao",
            plan="cortesia",
            status="active",
            expires_at=int(app.time.time()) - 3600,
        )
        token = auth.new_session_token()
        db.create_session(user_id, token, "127.0.0.1", "tests")
        sess = db.get_session(token)
        self.assertEqual(sess["status"], "expired")
        self.assertFalse(auth.user_is_active(sess))

    def test_expired_eduzz_customer_can_log_in_offline_but_not_open_online(self):
        email = "expired-offline-102@example.com"
        user_id = db.upsert_user_from_webhook(
            email=email, name="Cliente Vencido", buyer_id="buyer-102-expired",
            contract_id="contract-102-expired", plan="ADS ML", status="active",
            expires_at=int(app.time.time()) - 86400,
        )
        db.set_password(user_id, auth.hash_password("SenhaSegura123!"))
        request = Request(
            f"{self.base_url}/login",
            data=urlencode({"email": email, "password": "SenhaSegura123!", "return_to": "/online"}).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"}, method="POST",
        )
        with self.assertRaises(HTTPError) as logged_in:
            self._no_redirect_opener().open(request, timeout=5)
        self.assertEqual(logged_in.exception.code, 302)
        self.assertEqual(logged_in.exception.headers.get("Location"), "/")
        cookie = logged_in.exception.headers.get("Set-Cookie", "").split(";", 1)[0]
        logged_in.exception.close()
        with urlopen(Request(f"{self.base_url}/", headers={"Cookie": cookie}), timeout=5) as response:
            home = response.read().decode()
        self.assertTrue("Modo offline" in home, "offline option not shown")
        self.assertTrue("assinatura ativa" in home, "subscription explanation missing")
        self.assertFalse("Abrir online beta" in home, "online option leaked")
        self.assertIn('href="/online">Conhecer modo online</a>', home)
        for path in ("/online?confirmed=1", "/contas", "/ml-link/start", "/beta/authorize", "/api/promotions", "/api/finance-profile"):
            with self.subTest(path=path), self.assertRaises(HTTPError) as denied:
                urlopen(Request(f"{self.base_url}{path}", headers={"Cookie": cookie}), timeout=5)
            self.assertEqual(denied.exception.code, 403)
            if path.startswith("/online"):
                self.assertIn("renovar", denied.exception.read().decode().lower())
            denied.exception.close()

    def test_checkout_choice_requires_verified_official_offer_and_never_promises_unverified_trial(self):
        user_id = db.upsert_user_from_webhook(
            email="checkout-expired-103@example.com", name="Cliente Vencido",
            buyer_id="buyer-103", contract_id="contract-103", plan="ADS ML",
            status="expired", expires_at=None,
        )
        token = auth.new_session_token()
        db.create_session(user_id, token, "127.0.0.1", "tests")
        cookie = f"{auth.SESSION_COOKIE}={token}"
        promotional_url = "https://chk.eduzz.com/trial-offer-103"
        standard_url = "https://sun.eduzz.com/KW8ZVKJB01"

        def read_choice():
            with self.assertRaises(HTTPError) as denied:
                urlopen(Request(f"{self.base_url}/online?confirmed=1", headers={"Cookie": cookie}), timeout=5)
            self.assertEqual(denied.exception.code, 403)
            page = denied.exception.read().decode()
            denied.exception.close()
            return page

        with patch.dict(os.environ, {
            "EDUZZ_CHECKOUT_URL": promotional_url,
            "EDUZZ_CHECKOUT_OFFER_VERIFIED": "1",
            "EDUZZ_SEVEN_DAY_TRIAL_VERIFIED": "1",
            "EDUZZ_REACTIVATION_CHECKOUT_URL": "",
            "EDUZZ_REACTIVATION_OFFER_VERIFIED": "",
        }):
            page = read_choice()
            self.assertIn("Nao, continuar no offline", page)
            self.assertNotIn(promotional_url, page)
            self.assertNotIn("7 dias de teste", page)
            self.assertIn("checkout promocional para novas assinaturas nao sera usado", page)

        for invalid_url in (
            "https://chk.eduzz.com.evil.example/offer",
            "http://chk.eduzz.com/offer",
            "https://chk.eduzz.com/",
            "https://user:pass@chk.eduzz.com/offer",
            "https://chk.eduzz.com:8443/offer",
            "https://chk.eduzz.com/offer#fragment",
        ):
            with self.subTest(invalid_url=invalid_url), patch.dict(os.environ, {
                "EDUZZ_CHECKOUT_URL": promotional_url,
                "EDUZZ_CHECKOUT_OFFER_VERIFIED": "1",
                "EDUZZ_SEVEN_DAY_TRIAL_VERIFIED": "1",
                "EDUZZ_REACTIVATION_CHECKOUT_URL": invalid_url,
                "EDUZZ_REACTIVATION_OFFER_VERIFIED": "1",
            }):
                page = read_choice()
                self.assertNotIn(invalid_url, page)
                self.assertNotIn(promotional_url, page)
                self.assertIn("oferta propria verificada", page)

        with patch.dict(os.environ, {
            "EDUZZ_CHECKOUT_URL": promotional_url,
            "EDUZZ_CHECKOUT_OFFER_VERIFIED": "1",
            "EDUZZ_SEVEN_DAY_TRIAL_VERIFIED": "1",
            "EDUZZ_REACTIVATION_CHECKOUT_URL": standard_url,
            "EDUZZ_REACTIVATION_OFFER_VERIFIED": "1",
        }):
            page = read_choice()
            self.assertIn(f'href="{standard_url}"', page)
            self.assertNotIn(promotional_url, page)
            self.assertIn("Sim, quero renovar sua assinatura na Eduzz", page)
            self.assertNotIn("7 dias de teste", page)
            with urlopen(Request(f"{self.base_url}/", headers={"Cookie": cookie}), timeout=5) as response:
                self.assertIn("Usar uploads offline", response.read().decode())

    def test_new_offline_customer_sees_trial_only_with_both_offer_proofs(self):
        email = "checkout-free-103@example.com"
        self.assertTrue(db.save_self_signup_token(email, "Cliente Gratuito", "signup-103", "127.0.0.1"))
        self.assertTrue(db.redeem_self_signup_token("signup-103", auth.hash_password("SenhaSegura123!")))
        user = db.get_user_by_email(email)
        token = auth.new_session_token()
        db.create_session(user["id"], token, "127.0.0.1", "tests")
        cookie = f"{auth.SESSION_COOKIE}={token}"
        env = {"EDUZZ_CHECKOUT_URL": "https://sun.eduzz.com/verified-offer-103", "EDUZZ_CHECKOUT_OFFER_VERIFIED": "1"}
        with patch.dict(os.environ, {**env, "EDUZZ_SEVEN_DAY_TRIAL_VERIFIED": ""}):
            with self.assertRaises(HTTPError) as denied:
                urlopen(Request(f"{self.base_url}/online", headers={"Cookie": cookie}), timeout=5)
            page = denied.exception.read().decode()
            self.assertIn("Sim, quero assinar na Eduzz", page)
            self.assertNotIn("7 dias de teste", page)
            denied.exception.close()
        with patch.dict(os.environ, {**env, "EDUZZ_SEVEN_DAY_TRIAL_VERIFIED": "1"}):
            with self.assertRaises(HTTPError) as denied:
                urlopen(Request(f"{self.base_url}/online", headers={"Cookie": cookie}), timeout=5)
            self.assertIn("7 dias de teste gratis", denied.exception.read().decode())
            denied.exception.close()

    def test_canceled_eduzz_customer_keeps_existing_session_and_offline_login(self):
        email = "canceled-offline-102@example.com"
        user_id, old_cookie = self._login_cookie(email)
        db.set_user_status(user_id, "suspended")
        with urlopen(Request(f"{self.base_url}/", headers={"Cookie": old_cookie}), timeout=5) as response:
            self.assertTrue("Modo offline" in response.read().decode())
        with self.assertRaises(HTTPError) as blocked:
            urlopen(Request(f"{self.base_url}/api/promotions", headers={"Cookie": old_cookie}), timeout=5)
        self.assertEqual(blocked.exception.code, 403)
        blocked.exception.close()
        with self.assertRaises(HTTPError) as choice:
            urlopen(Request(f"{self.base_url}/online", headers={"Cookie": old_cookie}), timeout=5)
        self.assertEqual(choice.exception.code, 403)
        self.assertIn("renovar", choice.exception.read().decode().lower())
        choice.exception.close()
        request = Request(
            f"{self.base_url}/login",
            data=urlencode({"email": email, "password": "123456"}).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"}, method="POST",
        )
        with self.assertRaises(HTTPError) as logged_in:
            self._no_redirect_opener().open(request, timeout=5)
        self.assertEqual(logged_in.exception.code, 302)
        logged_in.exception.close()

    def test_active_eduzz_customer_keeps_online_options_and_manual_suspension_stays_blocked(self):
        active_id, active_cookie = self._login_cookie("active-offline-102@example.com")
        with urlopen(Request(f"{self.base_url}/", headers={"Cookie": active_cookie}), timeout=5) as response:
            self.assertTrue("Abrir online beta" in response.read().decode())
        with urlopen(Request(f"{self.base_url}/contas", headers={"Cookie": active_cookie}), timeout=5) as response:
            self.assertEqual(response.status, 200)
        with urlopen(Request(f"{self.base_url}/online", headers={"Cookie": active_cookie}), timeout=5) as response:
            online_page = response.read().decode()
        self.assertIn("Modo online beta", online_page)
        self.assertNotIn("Modo online requer assinatura ativa", online_page)
        self.assertEqual(db.get_user_by_id(active_id)["status"], "active")

        manual_id = db.upsert_manual_user(
            email="manual-suspended-102@example.com", name="Cortesia Suspensa",
            plan="cortesia", status="suspended", expires_at=None,
        )
        db.set_password(manual_id, auth.hash_password("SenhaSegura123!"))
        request = Request(
            f"{self.base_url}/login",
            data=urlencode({"email": "manual-suspended-102@example.com", "password": "SenhaSegura123!"}).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"}, method="POST",
        )
        with self.assertRaises(HTTPError) as blocked:
            self._no_redirect_opener().open(request, timeout=5)
        self.assertEqual(blocked.exception.code, 403)
        blocked.exception.close()

    def test_admin_suspension_blocks_eduzz_offline_even_after_billing_callback(self):
        email = "admin-blocked-102@example.com"
        user_id, cookie = self._login_cookie(email)
        admin_request = Request(
            f"{self.base_url}/admin/users/{user_id}/set_status",
            data=urlencode({"status": "suspended"}).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded", "Cookie": self._admin_cookie()},
            method="POST",
        )
        with self.assertRaises(HTTPError) as suspended:
            self._no_redirect_opener().open(admin_request, timeout=5)
        self.assertEqual(suspended.exception.code, 302)
        suspended.exception.close()
        db.upsert_user_from_webhook(
            email=email, name="Cliente Bloqueado", buyer_id=db.get_user_by_id(user_id)["eduzz_buyer_id"],
            contract_id=db.get_user_by_id(user_id)["eduzz_contract_id"], plan="ADS ML", status="active", expires_at=None,
        )
        with self.assertRaises(HTTPError) as denied:
            urlopen(Request(
                f"{self.base_url}/login",
                data=urlencode({"email": email, "password": "123456"}).encode(),
                headers={"Content-Type": "application/x-www-form-urlencoded", "Cookie": cookie},
                method="POST",
            ), timeout=5)
        self.assertEqual(denied.exception.code, 403)
        denied.exception.close()
        self.assertFalse(auth.user_can_use_offline(db.get_user_by_id(user_id)))
        db.set_user_access_window(user_id, status="active", expires_at=None)
        self.assertTrue(auth.user_can_use_offline(db.get_user_by_id(user_id)))
        for admin_status in ("expired", "refunded"):
            with self.subTest(admin_status=admin_status):
                request = Request(
                    f"{self.base_url}/admin/users/{user_id}/set_status",
                    data=urlencode({"status": admin_status}).encode(),
                    headers={"Content-Type": "application/x-www-form-urlencoded", "Cookie": self._admin_cookie()},
                    method="POST",
                )
                with self.assertRaises(HTTPError) as changed:
                    self._no_redirect_opener().open(request, timeout=5)
                self.assertEqual(changed.exception.code, 302)
                changed.exception.close()
                self.assertFalse(auth.user_can_use_offline(db.get_user_by_id(user_id)))
                db.set_user_access_window(user_id, status="active", expires_at=None)

    def test_expired_eduzz_customer_generates_offline_with_linked_account_without_online_cache(self):
        email = "expired-upload-102@example.com"
        user_id = db.upsert_user_from_webhook(
            email=email, name="Cliente Offline", buyer_id="buyer-upload-102",
            contract_id="contract-upload-102", plan="ADS ML", status="expired", expires_at=None,
        )
        db.set_password(user_id, auth.hash_password("SenhaSegura123!"))
        db.upsert_user_ml_link(user_id, client_id="existing-link-102", nickname="Loja Original", slot_number=1)
        other_id = db.upsert_user_from_webhook(
            email="other-upload-102@example.com", name="Outro Cliente", buyer_id="buyer-other-102",
            contract_id="contract-other-102", plan="ADS ML", status="active", expires_at=None,
        )
        db.upsert_user_ml_link(other_id, client_id="other-link-102", nickname="Loja de Outro Cliente", slot_number=1)
        login = Request(
            f"{self.base_url}/login",
            data=urlencode({"email": email, "password": "SenhaSegura123!"}).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"}, method="POST",
        )
        with self.assertRaises(HTTPError) as logged_in:
            self._no_redirect_opener().open(login, timeout=5)
        self.assertEqual(logged_in.exception.code, 302)
        cookie = logged_in.exception.headers.get("Set-Cookie", "").split(";", 1)[0]
        logged_in.exception.close()

        sales = self._minimal_xlsx("Vendas BR", [
            (6, {1: "SKU", 2: "# de anúncio", 3: "Data de venda", 4: "Unidades", 5: "Receita por produtos (BRL)", 6: "Título do anúncio", 7: "Preço unitário de venda do anúncio (BRL)"}),
            (7, {1: "SKU-102", 2: "MLB102", 3: "1 de dezembro de 2026 09:00 hs.", 4: "1", 5: "100", 6: "Produto offline", 7: "100"}),
        ])
        ads = self._minimal_xlsx("Relatório Anúncios patrocinados", [
            (2, {3: "Campanha", 4: "Título do anúncio patrocinado", 5: "Código do anúncio", 6: "Status", 7: "Impressões", 8: "Cliques", 12: "Receita", 13: "Investimento", 18: "Vendas por publicidade", 19: "Receita por vendas diretas", 20: "Receita por vendas indiretas"}),
            (3, {1: "01-nov-2026", 2: "01-dez-2026", 3: "Campanha offline", 4: "Produto offline", 5: "MLB102", 6: "Ativo", 7: "1000", 8: "20", 12: "50", 13: "10", 18: "1", 19: "50", 20: "0"}),
        ])
        boundary = b"expired-eduzz-upload-102"
        body = b""
        for field, filename, content in (("sales", "vendas.xlsx", sales), ("ads", "ads.xlsx", ads)):
            body += b"--" + boundary + b"\r\n"
            body += f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'.encode()
            body += b"Content-Type: application/vnd.openxmlformats-officedocument.spreadsheetml.sheet\r\n\r\n"
            body += content + b"\r\n"
        body += b"--" + boundary + b"--\r\n"
        request = Request(
            f"{self.base_url}/gerar", data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary.decode()}", "Cookie": cookie},
            method="POST",
        )
        with urlopen(request, timeout=10) as response:
            output = response.read().decode()
        self.assertTrue("Produto offline" in output, "offline report omitted product")
        self.assertFalse('"onlineBeta"' in output, "online cache leaked into offline report")
        self.assertNotIn("Loja de Outro Cliente", output)
        self.assertNotIn("other-link-102", output)

    def test_expired_eduzz_customer_can_request_password_reset_for_offline_access(self):
        email = "expired-reset-102@example.com"
        user_id = db.upsert_user_from_webhook(
            email=email, name="Cliente Vencido", buyer_id="buyer-reset-102",
            contract_id="contract-reset-102", plan="ADS ML", status="expired", expires_at=None,
        )
        db.set_password(user_id, auth.hash_password("SenhaAntiga123!"))
        sent = []
        with patch.object(app, "_send_password_reset_email", side_effect=lambda address, token: sent.append(address) or True):
            request = Request(
                f"{self.base_url}/cadastrar",
                data=urlencode({"email": email}).encode(),
                headers={"Content-Type": "application/x-www-form-urlencoded"}, method="POST",
            )
            with urlopen(request, timeout=5) as response:
                self.assertEqual(response.status, 200)
        self.assertEqual(sent, [email])


if __name__ == "__main__":
    unittest.main(verbosity=2)
