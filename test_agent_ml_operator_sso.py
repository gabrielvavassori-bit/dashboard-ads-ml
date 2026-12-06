import os
import re
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import urlparse
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, build_opener
from urllib.request import urlopen

TEST_DIR = tempfile.TemporaryDirectory()
os.environ["DATA_DIR"] = TEST_DIR.name

import app
import beta_bridge


class AgentMlOperatorSsoTests(unittest.TestCase):
    def setUp(self):
        self.handler = object.__new__(app.Handler)
        self.user = {
            "id": 7, "email": "operator@example.com", "name": "Operador",
            "plan": "active", "status": "active", "expires_at": None,
            "access_origin": "eduzz", "admin_access_blocked": 0,
        }
        self.link = {
            "client_id": "charme-line", "ml_user_id": "123", "status": "active",
            "access_token": "oauth-must-not-travel",
        }

    def test_issuer_requires_login_and_selected_link(self):
        url = urlparse("/agent-ml/authorize?client=charme-line&view=serp-dashboard")
        with patch.dict(os.environ, {"AGENTE_ML_OPERATOR_SSO_SECRET": "test-sso-secret"}), \
             patch.object(app, "_current_user", return_value=(None, None)), \
             patch.object(app, "_redirect") as redirect:
            self.handler._agent_ml_authorize(url)
        self.assertIn("/login?", redirect.call_args.args[1])
        with patch.dict(os.environ, {"AGENTE_ML_OPERATOR_SSO_SECRET": "test-sso-secret"}), \
             patch.object(app, "_current_user", return_value=(self.user, None)), \
             patch.object(app.db, "list_active_ml_links_for_user", return_value=[]), \
             patch.object(app, "_send_html") as send_html:
            self.handler._agent_ml_authorize(url)
        self.assertEqual(send_html.call_args.args[2], 403)

    def test_issuer_sends_only_selected_account_in_short_signed_form(self):
        url = urlparse("/agent-ml/authorize?client=charme-line&view=serp-dashboard")
        with patch.dict(os.environ, {"AGENTE_ML_OPERATOR_SSO_SECRET": "test-sso-secret"}), \
             patch.object(app, "_current_user", return_value=(self.user, None)), \
             patch.object(app.db, "list_active_ml_links_for_user", return_value=[self.link]), \
             patch.object(app, "_send_html") as send_html:
            self.handler._agent_ml_authorize(url)
        html = send_html.call_args.args[1]
        self.assertIn('action="https://agente-ml.onrender.com/operator/callback"', html)
        self.assertNotIn("oauth-must-not-travel", html)
        assertion = re.search(r'name="assertion" value="([^"]+)"', html).group(1)
        payload = beta_bridge.verify_assertion(
            assertion, "test-sso-secret", "https://agente-ml.onrender.com/operator/callback"
        )
        self.assertEqual(payload["ml"]["client_id"], "charme-line")
        self.assertNotIn("access_token", payload["ml"])

    def test_issuer_rejects_missing_secret_and_ambiguous_client(self):
        with patch.dict(os.environ, {"AGENTE_ML_OPERATOR_SSO_SECRET": ""}), \
             patch.object(app, "_send_html") as send_html:
            self.handler._agent_ml_authorize(urlparse("/agent-ml/authorize?client=charme-line"))
        self.assertEqual(send_html.call_args.args[2], 503)
        with patch.dict(os.environ, {"AGENTE_ML_OPERATOR_SSO_SECRET": "test-sso-secret"}), \
             patch.object(app, "_current_user") as current_user, \
             patch.object(app, "_send_html") as send_html:
            self.handler._agent_ml_authorize(urlparse("/agent-ml/authorize?client=charme-line&client=conta-ativa"))
        self.assertEqual(send_html.call_args.args[2], 400)
        current_user.assert_not_called()

    def test_issuer_is_online_only_route(self):
        self.assertTrue(app._online_only_path("/agent-ml/authorize"))
        self.assertTrue(app._online_only_path("/agent-ml/accounts"))

    def test_account_chooser_requires_login_and_lists_only_owned_links(self):
        with patch.object(app, "_current_user", return_value=(None, None)), \
             patch.object(app, "_redirect") as redirect:
            self.handler._agent_ml_accounts()
        self.assertIn("/login?", redirect.call_args.args[1])
        self.assertIn("agent-ml", redirect.call_args.args[1])
        with patch.dict(os.environ, {"AGENTE_ML_OPERATOR_SSO_SECRET": "test-sso-secret"}), \
             patch.object(app, "_current_user", return_value=(self.user, None)), \
             patch.object(app.db, "list_active_ml_links_for_user", return_value=[self.link]), \
             patch.object(app, "_send_html") as send_html:
            self.handler._agent_ml_accounts()
        page = send_html.call_args.args[1]
        self.assertIn("/agent-ml/authorize?client=charme-line&amp;view=clientes", page)
        self.assertNotIn("oauth-must-not-travel", page)

    def test_http_route_issues_selected_account_assertion(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with patch.dict(os.environ, {"AGENTE_ML_OPERATOR_SSO_SECRET": "test-sso-secret"}), \
                 patch.object(app, "_current_user", return_value=(self.user, None)), \
                 patch.object(app.db, "list_active_ml_links_for_user", return_value=[self.link]):
                with urlopen(f"http://127.0.0.1:{server.server_port}/agent-ml/accounts", timeout=5) as accounts:
                    self.assertIn(b"/agent-ml/authorize?client=charme-line&amp;view=clientes", accounts.read())
                with urlopen(
                    f"http://127.0.0.1:{server.server_port}/agent-ml/authorize?client=charme-line&view=serp-dashboard",
                    timeout=5,
                ) as response:
                    self.assertEqual(response.status, 200)
                    page = response.read().decode("utf-8")
            self.assertIn('action="https://agente-ml.onrender.com/operator/callback"', page)
            self.assertNotIn("oauth-must-not-travel", page)
            token = re.search(r'name="assertion" value="([^"]+)"', page).group(1)
            self.assertEqual(beta_bridge.verify_assertion(
                token, "test-sso-secret", "https://agente-ml.onrender.com/operator/callback"
            )["ml"]["client_id"], "charme-line")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)

    def test_http_issuer_login_preserves_destination(self):
        class NoRedirect(HTTPRedirectHandler):
            def redirect_request(self, request, response, code, message, headers, new_url):
                return None

        server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with patch.dict(os.environ, {"AGENTE_ML_OPERATOR_SSO_SECRET": "test-sso-secret"}), \
                 patch.object(app, "_current_user", return_value=(None, None)):
                opener = build_opener(NoRedirect)
                with self.assertRaises(HTTPError) as caught:
                    opener.open(
                        f"http://127.0.0.1:{server.server_port}/agent-ml/authorize?client=charme-line&view=serp-dashboard",
                        timeout=5,
                    )
                self.assertEqual(caught.exception.code, 302)
                login_url = caught.exception.headers["Location"]
                self.assertIn("/login?return_to=", login_url)
                with urlopen(f"http://127.0.0.1:{server.server_port}{login_url}", timeout=5) as login:
                    page = login.read().decode("utf-8")
                self.assertIn('name="return_to" value="/agent-ml/authorize?', page)
                self.assertIn('client=charme-line&amp;view=serp-dashboard', page)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
