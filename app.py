"""
Servidor principal do Dashboard ADS Mercado Livre (versao web).

Endpoints publicos:
  GET  /                -> tela de login OU painel se logado
  GET  /login           -> tela de login
  POST /login           -> processa login
  GET  /logout          -> destroi sessao e volta para login
  GET  /cadastrar       -> tela para criar senha (cliente recem-comprado)
  POST /cadastrar       -> processa cadastro de senha
  POST /gerar           -> recebe os 2 xlsx e devolve o dashboard HTML
  GET  /healthz         -> healthcheck para o Render/Railway
  POST /webhook/eduzz   -> recebe eventos da Eduzz
  GET/POST /eduzz/custom-delivery -> validacao de entrega customizada Eduzz

Endpoints admin:
  GET  /admin           -> lista clientes
  GET  /admin/login     -> login admin
  POST /admin/login     -> processa
  GET  /admin/logout    -> sair
  POST /admin/users/manual_access
  POST /admin/users/bind_ml_link
  POST /admin/users/<id>/reset_password
  POST /admin/users/<id>/grant_access
  POST /admin/users/<id>/set_status

Variaveis de ambiente:
  PORT                    Porta (padrao 4182)
  DATA_DIR                Pasta do banco SQLite (padrao ./data, em prod /var/data)
  APP_PUBLIC_URL          URL publica do app (ex: https://dashboard.unclic.com.br)
  EDUZZ_WEBHOOK_SECRET    Chave configurada na Eduzz para assinar webhooks
  EDUZZ_PRODUCT_IDS       IDs dos produtos validos, separados por virgula (opcional)
  EDUZZ_CLIENT_ID         Client ID do aplicativo OAuth Eduzz
  EDUZZ_CLIENT_SECRET     Client secret do aplicativo OAuth Eduzz
  EDUZZ_RECONCILE_SECRET  Segredo do endpoint interno de reconciliacao
  DEFAULT_ACCESS_DAYS     Dias de acesso quando o payload nao traz nextChargeDate
  ADMIN_EMAIL             Email do admin
  ADMIN_PASSWORD          Senha do admin (so usada no boot para criar/atualizar)
  MAX_UPLOAD_MB           Limite por arquivo (padrao 20)
"""
import html as _html
import calendar
import copy
import gzip
import hashlib
import hmac
import json
import math
import os
import pathlib
import re
import secrets
import tempfile
import traceback
import threading
import zlib
import time
from datetime import date, datetime, timedelta
from email import policy
from email.parser import BytesParser
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlencode, urlparse
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import auth
import beta_bridge
import beta_config
import db
import eduzz_api
import templates
import webhook as eduzz_webhook
from gerar_dashboard_ads_ml import (
    aggregate_by_campaign,
    aggregate_by_sku,
    apply_abc,
    apply_alerts,
    build_data,
    cvr_class,
    decision,
    mark_condition_context,
    mark_possible_catalog,
    anonymize_dashboard_data,
    render_dashboard,
)

HOST = "0.0.0.0"
PORT = int(os.environ.get("PORT", "4182"))
APP_VERSION = "Meli beta v6 - online"
APP_PUBLIC_URL = os.environ.get("APP_PUBLIC_URL", "https://dashboard-ads-ml.onrender.com")
MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "20"))
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024
# Limita 2 arquivos + overhead de multipart
MAX_BODY_BYTES = MAX_UPLOAD_BYTES * 2 + 1 * 1024 * 1024
AGENTE_ML_BASE_URL = os.environ.get("AGENTE_ML_BASE_URL", "https://agente-ml.onrender.com").rstrip("/")
ML_LINK_ATTACH_SECRET = (
    os.environ.get("ML_LINK_ATTACH_SECRET")
    or os.environ.get("DASH_ADS_INTERNAL_SECRET")
    or os.environ.get("COMPETITIVE_WORKER_SECRET", "")
).strip()
RESEND_API_KEY = os.environ.get("RESEND_API_KEY", "").strip()
RESET_EMAIL_FROM = os.environ.get("RESET_EMAIL_FROM", "").strip()


def _send_password_reset_email(recipient: str, token: str) -> bool:
    """A Resend acceptance is not proof of inbox delivery; never log the link."""
    if not RESEND_API_KEY or not RESET_EMAIL_FROM or not APP_PUBLIC_URL.startswith("https://"):
        return False
    link = _absolute_app_url(f"/redefinir-senha?token={quote(token, safe='')}")
    body = json.dumps({
        "from": RESET_EMAIL_FROM,
        "to": [recipient],
        "subject": "Redefinir acesso ao Dash Ads",
        "html": (
            "<p>Para criar ou redefinir sua senha, abra este link de uso unico "
            "(valido por 30 minutos):</p><p><a href=\""
            + _html.escape(link, quote=True) + "\">Redefinir senha</a></p>"
            "<p>Se voce nao solicitou isto, ignore esta mensagem.</p>"
        ),
    }).encode("utf-8")
    request = Request("https://api.resend.com/emails", data=body, method="POST", headers={
        "Authorization": f"Bearer {RESEND_API_KEY}",
        "Content-Type": "application/json",
        # Cloudflare rejects urllib's default Python-urllib user agent (1010).
        # The same request from this service is accepted with this explicit UA.
        "User-Agent": "curl/8.0",
    })
    try:
        with urlopen(request, timeout=10) as response:
            answer = json.load(response)
            return response.status in (200, 201, 202) and bool(answer.get("id"))
    except (HTTPError, URLError, TimeoutError, ValueError):
        return False


def _send_self_signup_email(recipient: str, token: str) -> bool:
    """Send an address-verification link; provider acceptance is not delivery proof."""
    if not RESEND_API_KEY or not RESET_EMAIL_FROM or not APP_PUBLIC_URL.startswith("https://"):
        return False
    link = _absolute_app_url(f"/ativar-conta?token={quote(token, safe='')}")
    body = json.dumps({
        "from": RESET_EMAIL_FROM,
        "to": [recipient],
        "subject": "Confirme seu cadastro no Dash Ads",
        "html": (
            "<p>Confirme seu e-mail e defina sua senha para usar o modo offline. "
            "Este link e de uso unico e vale por 30 minutos:</p><p><a href=\""
            + _html.escape(link, quote=True) + "\">Ativar conta</a></p>"
            "<p>Se voce nao solicitou isto, ignore esta mensagem.</p>"
        ),
    }).encode("utf-8")
    request = Request("https://api.resend.com/emails", data=body, method="POST", headers={
        "Authorization": f"Bearer {RESEND_API_KEY}",
        "Content-Type": "application/json",
        "User-Agent": "curl/8.0",
    })
    try:
        with urlopen(request, timeout=10) as response:
            answer = json.load(response)
            return response.status in (200, 201, 202) and bool(answer.get("id"))
    except (HTTPError, URLError, TimeoutError, ValueError):
        return False
ONLINE_TZ = ZoneInfo("America/Sao_Paulo")
ONLINE_CACHE_PENDING_PREFIX = "__ONLINE_CACHE_PENDING__:"
ONLINE_CACHE_INTEGRITY_PREFIX = "__ONLINE_CACHE_INTEGRITY__:"
DASH_ADS_SNAPSHOT_COMPLETENESS_RULE_ID = (
    "RULE-SHARED-DASH-ADS-SNAPSHOT-COMPLETENESS-FAIL-CLOSED-20260911"
)
# A consulta e curta o suficiente para detectar uma mudança central de regra, mas
# evita uma chamada remota por página aberta pelo mesmo processo Render.
try:
    GOVERNANCE_RULE_CACHE_TTL_SECONDS = max(
        5, int(os.environ.get("GOVERNANCE_RULE_CACHE_TTL_SECONDS", "60"))
    )
except (TypeError, ValueError):
    GOVERNANCE_RULE_CACHE_TTL_SECONDS = 60
_governance_rule_cache_lock = threading.Lock()
_governance_rule_cache = {
    "key": None,
    "expires_at": 0.0,
    "result": None,
}
ADMIN_IMPERSONATION_MAX_AGE = 2 * 60 * 60
SALES_INTELLIGENCE_HTML = pathlib.Path(__file__).resolve().parent / "assets" / "inteligencia-vendas-marketplace.html"

# Serializa geracoes pesadas para nao estourar memoria em planos pequenos.
# 2 dashboards em paralelo eh saudavel ate em 512MB-1GB RAM.
_dashboard_semaphore = threading.Semaphore(int(os.environ.get("MAX_PARALLEL_DASHBOARDS", "2")))

# /online expande milhares de linhas do cache em objetos Python e depois as
# serializa para HTML. No plano Starter (512 MB), uma unica conta grande pode
# usar quase todo o limite durante essa etapa. Mantenha uma renderizacao por vez
# e segure a vaga ate a resposta terminar de ser escrita.
try:
    MAX_PARALLEL_ONLINE = max(1, min(2, int(os.environ.get("MAX_PARALLEL_ONLINE", "1"))))
except (TypeError, ValueError):
    MAX_PARALLEL_ONLINE = 1
_online_dashboard_semaphore = threading.Semaphore(MAX_PARALLEL_ONLINE)


# ------------------ Helpers HTTP ------------------

def _client_ip(handler) -> str:
    return handler.headers.get("X-Forwarded-For", handler.client_address[0]).split(",")[0].strip()


def _get_cookies(handler) -> dict:
    raw = handler.headers.get("Cookie", "")
    if not raw:
        return {}
    c = SimpleCookie()
    try:
        c.load(raw)
    except Exception:
        return {}
    return {k: v.value for k, v in c.items()}


def _parse_form(handler):
    """Parse de application/x-www-form-urlencoded."""
    length = int(handler.headers.get("Content-Length", "0") or 0)
    if length <= 0 or length > 1_000_000:
        return {}
    body = handler.rfile.read(length).decode("utf-8", errors="replace")
    parsed = parse_qs(body, keep_blank_values=True)
    return {k: v[0] for k, v in parsed.items()}


def _parse_json_body(handler):
    length = int(handler.headers.get("Content-Length", "0") or 0)
    if length <= 0 or length > MAX_BODY_BYTES:
        raise ValueError("Corpo da requisicao invalido ou muito grande.")
    payload = json.loads(handler.rfile.read(length).decode("utf-8", errors="replace"))
    if not isinstance(payload, dict):
        raise ValueError("Payload JSON invalido.")
    return payload


def _parse_multipart(handler):
    """Le multipart/form-data respeitando MAX_BODY_BYTES."""
    length = int(handler.headers.get("Content-Length", "0") or 0)
    if length <= 0:
        raise ValueError("Requisicao vazia.")
    if length > MAX_BODY_BYTES:
        raise ValueError(f"Arquivos muito grandes. Limite total: {MAX_BODY_BYTES // (1024*1024)} MB.")
    body = handler.rfile.read(length)
    content_type = handler.headers.get("Content-Type", "")
    message = BytesParser(policy=policy.default).parsebytes(
        f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8") + body
    )
    files, fields = {}, {}
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        filename = part.get_filename()
        if name and filename:
            data = part.get_payload(decode=True) or b""
            if len(data) > MAX_UPLOAD_BYTES:
                raise ValueError(f"O arquivo {filename!r} ultrapassa {MAX_UPLOAD_MB} MB.")
            files[name] = data
        elif name:
            fields[name] = part.get_payload(decode=True).decode("utf-8", errors="replace") if part.get_payload(decode=True) else ""
    return files, fields


def _send_html(handler, html: str, status: int = 200, set_cookie: str | list[str] | tuple[str, ...] | None = None):
    html = _inject_admin_impersonation_banner(handler, html)
    data = html.encode("utf-8")
    # The online dashboards embed large product tables.  Compress the exact
    # same HTML before writing it to the socket so a slow client does not hold
    # the only rendering slot while tens of MB are transferred.
    accepts_gzip = False
    for encoding in handler.headers.get("Accept-Encoding", "").split(","):
        name, *parameters = encoding.strip().lower().split(";")
        if name != "gzip":
            continue
        quality = next((part.strip()[2:] for part in parameters if part.strip().startswith("q=")), "1")
        try:
            accepts_gzip = float(quality) > 0
        except ValueError:
            accepts_gzip = False
        break
    compressed = accepts_gzip and len(data) >= 64 * 1024
    if compressed:
        data = gzip.compress(data, compresslevel=1)
    handler.send_response(status)
    handler.send_header("Content-Type", "text/html; charset=utf-8")
    handler.send_header("Vary", "Accept-Encoding")
    if compressed:
        handler.send_header("Content-Encoding", "gzip")
    handler.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
    handler.send_header("Pragma", "no-cache")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("X-Frame-Options", "SAMEORIGIN")
    handler.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
    for cookie in (set_cookie if isinstance(set_cookie, (list, tuple)) else [set_cookie]):
        if cookie:
            handler.send_header("Set-Cookie", cookie)
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)


def _redirect(handler, location: str, set_cookie: str | list[str] | tuple[str, ...] | None = None, status: int = 302):
    handler.send_response(status)
    handler.send_header("Location", location)
    for cookie in (set_cookie if isinstance(set_cookie, (list, tuple)) else [set_cookie]):
        if cookie:
            handler.send_header("Set-Cookie", cookie)
    handler.send_header("Content-Length", "0")
    handler.end_headers()


def _send_json(handler, payload: dict, status: int = 200, *, private: bool = False):
    data = json.dumps(payload).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(data)))
    if private:
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Vary", "Cookie")
    handler.end_headers()
    handler.wfile.write(data)


def _read_and_discard_body(handler):
    length = int(handler.headers.get("Content-Length", "0") or 0)
    if length > 0:
        handler.rfile.read(length)


def _absolute_app_url(path: str) -> str:
    return f"{APP_PUBLIC_URL.rstrip('/')}{path}"


def _inject_admin_impersonation_banner(handler, page_html: str) -> str:
    if urlparse(getattr(handler, "path", "")).path.startswith("/admin"):
        return page_html
    token = _get_cookies(handler).get(auth.SESSION_COOKIE)
    session = db.get_session(token) if token else None
    if not session or not session["impersonated_by_admin"]:
        return page_html
    client = _html.escape(session["name"] or session["email"] or "cliente")
    email = _html.escape(session["email"] or "")
    banner = f"""
    <div id="admin-impersonation-banner" class="admin-impersonation-banner" style="position:sticky;top:0;z-index:2147483647;background:#fff3cd;border-bottom:1px solid #e5bd55;color:#513c00;padding:10px 18px;display:flex;gap:14px;align-items:center;justify-content:center;font:600 14px Arial,sans-serif">
      <span>Acesso administrativo temporario: <strong>{client}</strong> ({email})</span>
      <form method="post" action="/admin/stop-impersonation" style="margin:0">
        <button type="submit" style="border:0;border-radius:8px;background:#10243b;color:#fff;padding:8px 12px;font-weight:700;cursor:pointer">Voltar ao painel admin</button>
      </form>
    </div>
    <script>
      (() => {{
        const banner = document.getElementById('admin-impersonation-banner');
        if (!banner) return;
        const updateOffset = () => document.documentElement.style.setProperty(
          '--admin-impersonation-banner-height',
          `${{Math.ceil(banner.getBoundingClientRect().height)}}px`
        );
        updateOffset();
        window.addEventListener('resize', updateOffset, {{ passive: true }});
        if ('ResizeObserver' in window) new ResizeObserver(updateOffset).observe(banner);
      }})();
    </script>
    """
    lower = page_html.lower()
    body_start = lower.find("<body")
    if body_start >= 0:
        body_end = lower.find(">", body_start)
        if body_end >= 0:
            return page_html[:body_end + 1] + banner + page_html[body_end + 1:]
    return banner + page_html


# Séries diárias por anúncio crescem com o catálogo (Lonas: visits-daily 8,6 MB em 06/10/2026
# com 1.054 anúncios × 30 dias) e eram cortadas no limite antigo de 8 MB.
_DASH_ADS_LARGE_RESPONSE_PATHS = ("/order-financials", "/visits-daily", "/sales-daily", "/ads-daily")


def _dash_ads_max_response_bytes(path: str) -> int:
    return 64_000_000 if (path.endswith(_DASH_ADS_LARGE_RESPONSE_PATHS)
                         or path.startswith("/internal/dash-ads/certified-comparison/")) else 8_000_000


def _fetch_dash_ads_json(path: str, params: dict | None = None) -> dict:
    secret = os.environ.get("DASH_ADS_INTERNAL_SECRET") or os.environ.get("COMPETITIVE_WORKER_SECRET", "")
    if not secret:
        return {"ok": False, "message": "Segredo interno do Dash ADS nao configurado."}
    query = urlencode({k: v for k, v in (params or {}).items() if v not in (None, "")})
    url = f"{AGENTE_ML_BASE_URL}{path}"
    if query:
        url = f"{url}?{query}"
    req = Request(
        url,
        headers={
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "X-COMPETITIVE-WORKER-SECRET": secret,
        },
        method="GET",
    )
    try:
        max_response_bytes = _dash_ads_max_response_bytes(path)
        # A leitura operacional certifica o período antes de responder; contas
        # grandes podem levar mais de 18 s mesmo com cache íntegro.
        timeout = 45 if (path == "/internal/dash-ads/operational-cache"
                         or path.startswith("/internal/dash-ads/certified-comparison")) else 18
        with urlopen(req, timeout=timeout) as response:
            # +1 byte: distingue resposta que coube exatamente de resposta cortada.
            raw = response.read(max_response_bytes + 1)
            status = response.status
    except HTTPError as exc:
        raw = exc.read(max_response_bytes + 1)
        status = exc.code
    except (URLError, TimeoutError) as exc:
        timed_out = isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None), TimeoutError) or "timed out" in str(exc).lower()
        return {
            "ok": False,
            "http_status": 504 if timed_out else 502,
            "message": "Tempo limite da consulta ao agente-ml excedido." if timed_out else "Falha ao consultar agente-ml.",
            "error": "agent_timeout" if timed_out else exc.__class__.__name__,
        }
    if len(raw) > max_response_bytes:
        # Nunca interpretar uma resposta cortada: vira erro explícito (N/D), não "formato inválido".
        return {
            "ok": False,
            "http_status": 502,
            "error": "agent_response_too_large",
            "message": "Resposta do agente acima do limite de leitura.",
            "limit_bytes": max_response_bytes,
            "token_exposed": False,
        }
    try:
        payload = json.loads(raw.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        payload = {
            "ok": False,
            "error": "agent_response_not_json",
            "message": "O agente de promoções respondeu em formato inválido. A consulta pode ser repetida com segurança.",
            "upstream_status": status,
            "upstream_content_type": "indisponível",
        }
    if isinstance(payload, dict):
        payload.pop("access_token", None)
        payload.pop("refresh_token", None)
        payload.pop("client_secret", None)
        payload.setdefault("http_status", status)
        payload.setdefault("token_exposed", False)
    return payload if isinstance(payload, dict) else {"ok": False, "payload": payload, "http_status": status}


def _admin_integrity_recovery_view(users: list[dict]) -> dict:
    """Prepara uma visão administrativa não financeira e somente de leitura."""
    labels: dict[str, dict] = {}
    for user in users:
        for link in user.get("ml_links") or []:
            client_id = str(link.get("client_id") or "").strip()
            if client_id:
                labels[client_id] = {
                    "account": link.get("official_store") or link.get("nickname") or client_id,
                    "user": user.get("name") or user.get("email") or "Cliente",
                }
    payload = _fetch_dash_ads_json("/internal/dash-ads/integrity-recovery-admin")
    if not payload.get("ok"):
        return {"available": False, "rows": [], "message": "Diagnostico de recuperacao indisponivel no agente."}
    rows: list[dict] = []
    for client in payload.get("clients") or []:
        if not isinstance(client, dict):
            continue
        client_id = str(client.get("client_id") or "").strip()
        label = labels.get(client_id, {"account": client_id or "Conta nao mapeada", "user": "Nao associado"})
        for record in client.get("records") or []:
            if not isinstance(record, dict):
                continue
            rows.append({
                "account": str(label["account"]),
                "user": str(label["user"]),
                "date_from": str(record.get("date_from") or "-"),
                "date_to": str(record.get("date_to") or "-"),
                "status": str(record.get("status") or "repair_pending"),
                "attempts": max(0, int(record.get("attempts") or 0)),
                "coverage_missing_item_days": max(0, int(record.get("coverage_missing_item_days") or 0)),
                "stalled": bool(record.get("stalled")),
                "reason": str(record.get("reason") or "integrity_repair_snapshot_not_ready"),
                "next_retry_at": str(record.get("next_retry_at") or "-"),
            })
    rows.sort(key=lambda row: (not row["stalled"], row["account"], row["date_from"], row["date_to"]))
    return {
        "available": True,
        "rows": rows,
        "stalled": sum(1 for row in rows if row["stalled"]),
        "artifact_pending": sum(1 for row in rows if row["reason"] == "integrity_repair_period_artifacts_unready"),
        "source_pending": sum(1 for row in rows if row["reason"] != "integrity_repair_period_artifacts_unready"),
        "coverage_missing_item_days": sum(row["coverage_missing_item_days"] for row in rows),
    }


def _fetch_governance_bundle() -> tuple[dict, int]:
    """Lê a regra efetivamente usada pelo agente, via canal interno autenticado."""
    payload = _fetch_dash_ads_json("/internal/dash-ads/governance-rule")
    files = payload.get("files") if isinstance(payload.get("files"), dict) else {}
    registry = payload.get("registry") if isinstance(payload.get("registry"), dict) else {}
    if payload.get("ok") is True and isinstance(registry.get("rules"), list):
        return {
            "files": files if isinstance(
                (files.get("shared_rules.json") if isinstance(files, dict) else None), dict
            ) else {"shared_rules.json": registry},
            "published_at": payload.get("loaded_at") or "agent_bundle",
            "bundle_sha256": str(payload.get("bundle_sha256") or "").strip(),
        }, 200
    return {
        "ok": False,
        "error": str(payload.get("error") or payload.get("erro") or "agent_governance_unavailable"),
    }, int(payload.get("http_status") or 502)


def _load_snapshot_completeness_governance_rule() -> dict:
    """Carrega a regra local do agente que autoriza KPIs online.

    O Dashboard não depende de um Hub externo: confere a regra carregada pelo
    agente no mesmo canal interno que fornece os contratos financeiros.
    """
    cache_key = AGENTE_ML_BASE_URL
    now = time.monotonic()
    with _governance_rule_cache_lock:
        cached = _governance_rule_cache.get("result")
        if (
            _governance_rule_cache.get("key") == cache_key
            and isinstance(cached, dict)
            and float(_governance_rule_cache.get("expires_at") or 0) > now
        ):
            return cached

        try:
            bundle, status = _fetch_governance_bundle()
        except Exception as exc:  # defesa de disponibilidade: nunca abre KPI sem a regra
            bundle, status = {"ok": False, "error": exc.__class__.__name__}, 502
        result = {
            "ok": False,
            "reason": "regra central indisponível",
            "source_file": "shared_rules.json",
        }
        if status == 200 and isinstance(bundle, dict):
            files = bundle.get("files") if isinstance(bundle.get("files"), dict) else {}
            registry = files.get("shared_rules.json") if isinstance(files.get("shared_rules.json"), dict) else {}
            rules = registry.get("rules") if isinstance(registry.get("rules"), list) else []
            rule = next(
                (
                    candidate for candidate in rules
                    if isinstance(candidate, dict)
                    and candidate.get("id") == DASH_ADS_SNAPSHOT_COMPLETENESS_RULE_ID
                ),
                None,
            )
            if not isinstance(rule, dict):
                result["reason"] = "regra central não foi encontrada"
            elif rule.get("classification") != "COMPARTILHADA":
                result["reason"] = "classificação da regra central diverge"
            elif rule.get("active", True) is not True:
                result["reason"] = "regra central está inativa"
            elif str(rule.get("status") or "").strip().lower() in {"inactive", "disabled"}:
                result["reason"] = "status da regra central está inativo"
            elif rule.get("changes_behavior") is not True:
                result["reason"] = "regra central não exige mudança de comportamento"
            else:
                result = {
                    "ok": True,
                    "rule": {
                        "id": rule.get("id"),
                        "classification": rule.get("classification"),
                        "active": True,
                        "changes_behavior": True,
                        "status": rule.get("status"),
                        "implementation_status": rule.get("implementation_status"),
                        "source_file": "shared_rules.json",
                        "rule_sha256": hashlib.sha256(json.dumps(
                            rule, ensure_ascii=False, sort_keys=True,
                            separators=(",", ":"),
                        ).encode("utf-8")).hexdigest(),
                        "bundle_sha256": str(bundle.get("bundle_sha256") or "").strip(),
                    },
                    "source_file": "shared_rules.json",
                    "loaded_at": bundle.get("published_at") or "agent_bundle",
                }
        elif isinstance(bundle, dict) and bundle.get("error"):
            result["reason"] = f"regra central indisponível ({bundle['error']})"

        _governance_rule_cache.update({
            "key": cache_key,
            "expires_at": now + GOVERNANCE_RULE_CACHE_TTL_SECONDS,
            "result": result,
        })
        return result
def _decode_dash_ads_response(raw: bytes, *, content_encoding: str = "", content_type: str = "") -> tuple[dict | None, str | None]:
    """Decodifica o contrato interno sem deixar erro HTML virar resposta genérica."""
    encoding = str(content_encoding or "").lower().strip()
    try:
        if encoding == "gzip":
            raw = gzip.decompress(raw)
        elif encoding == "deflate":
            raw = zlib.decompress(raw)
    except (OSError, zlib.error) as exc:
        return None, f"codificacao_invalida:{exc.__class__.__name__}"
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        detail = f"json_invalido:{exc.__class__.__name__}"
        if content_type:
            detail += f";content_type={content_type}"
        if encoding:
            detail += f";content_encoding={encoding}"
        return None, detail
    if not isinstance(parsed, dict):
        return None, "json_nao_objeto"
    return parsed, None


def _post_dash_ads_json(path: str, payload: dict) -> dict:
    secret = os.environ.get("DASH_ADS_INTERNAL_SECRET") or os.environ.get("COMPETITIVE_WORKER_SECRET", "")
    if not secret:
        return {"ok": False, "http_status": 503, "message": "Segredo interno do Dash ADS nao configurado."}
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    req = Request(
        f"{AGENTE_ML_BASE_URL}{path}",
        data=body,
        headers={
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "Content-Type": "application/json",
            "X-COMPETITIVE-WORKER-SECRET": secret,
        },
        method="POST",
    )
    response_headers = None
    try:
        with urlopen(req, timeout=45) as response:
            raw = response.read(8_000_000)
            status = response.status
            response_headers = response.headers
    except HTTPError as exc:
        raw = exc.read(8_000_000)
        status = exc.code
        response_headers = exc.headers
    except (URLError, TimeoutError) as exc:
        return {"ok": False, "http_status": 502, "message": "Falha ao consultar agente-ml.", "error": exc.__class__.__name__}
    content_type = str(response_headers.get("Content-Type") or "") if response_headers else ""
    content_encoding = str(response_headers.get("Content-Encoding") or "") if response_headers else ""
    response_payload, decode_error = _decode_dash_ads_response(
        raw, content_encoding=content_encoding, content_type=content_type,
    )
    if response_payload is None:
        response_payload = {
            "ok": False,
            "message": "A resposta do agente-ml não pôde ser interpretada. Tente novamente; se persistir, informe o código exibido.",
            "error": "agent_response_not_json",
            "upstream_status": status,
            "upstream_content_type": content_type or "indisponivel",
            "response_contract": decode_error,
        }
    for sensitive_key in ("access_token", "refresh_token", "client_secret"):
        response_payload.pop(sensitive_key, None)
    response_payload.setdefault("http_status", status)
    response_payload.setdefault("token_exposed", False)
    return response_payload


def _promotion_csrf_token(user, session_token: str) -> str:
    secret = os.environ.get("DASH_ADS_INTERNAL_SECRET") or os.environ.get("COMPETITIVE_WORKER_SECRET", "")
    if not secret:
        return ""
    message = f"promotion:{user['id']}:{session_token}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def _promotion_csrf_valid(handler, user, session_token: str) -> bool:
    supplied = (handler.headers.get("X-Promotion-CSRF") or "").strip()
    expected = _promotion_csrf_token(user, session_token)
    return bool(supplied and expected) and hmac.compare_digest(supplied, expected)


def _exact_mlb(value) -> str:
    value = str(value or "").strip().upper()
    return value if re.fullmatch(r"MLB\d+", value) else ""


def _fetch_governance_summary() -> tuple[dict, int]:
    bundle, status = _fetch_governance_bundle()
    if status != 200 or not isinstance(bundle, dict):
        return (bundle if isinstance(bundle, dict) else {"ok": False, "error": "invalid_bundle"}), status

    files = bundle.get("files") if isinstance(bundle.get("files"), dict) else {}
    active_rules = []
    for filename in ("global_rules.json", "shared_rules.json"):
        registry = files.get(filename) if isinstance(files.get(filename), dict) else {}
        for rule in registry.get("rules") or []:
            if not isinstance(rule, dict) or rule.get("active", True) is False:
                continue
            if str(rule.get("status") or "active").lower() in {"inactive", "disabled"}:
                continue
            active_rules.append(rule)
    decisions_registry = files.get("shared_human_decisions.json")
    decisions = (decisions_registry.get("decisions") or []) if isinstance(decisions_registry, dict) else []
    knowledge_registry = files.get("marketplace_knowledge.json")
    knowledge = (knowledge_registry.get("entries") or []) if isinstance(knowledge_registry, dict) else []
    selected_knowledge_ids = {
        "MK-AGML-ADS-RULE-CATALOG-INTAKE",
        "MK-AGML-SKU-CATALOG-OFFER-FALLBACK",
        "MK-ML-CATALOG-DEMAND-REQUIRES-INDIVIDUAL-AND-AGGREGATE-VIEW",
        "MK-ML-CONVERSION-PROXY-IS-LOWER-BOUND",
        "MK-ML-CATALOG-HEAT-USES-AGGREGATED-VISITS",
    }
    project_decisions = []
    for decision in decisions:
        if not isinstance(decision, dict):
            continue
        origin = " ".join(str(decision.get(key) or "") for key in ("source_project", "agent_of_origin")).lower()
        if "un clic" not in origin and "un-clic" not in origin and "unclic" not in origin:
            continue
        project_decisions.append({
            key: decision.get(key)
            for key in ("id", "description", "status", "classification")
        })
    return {
        "ok": True,
        "version": bundle.get("version"),
        "sha256": bundle.get("sha256"),
        "loaded_at": bundle.get("published_at"),
        "required_files": list(bundle.get("required_files") or []),
        "consulted_files": sorted(files.keys()),
        "central_rules_count": len(active_rules),
        "shared_human_decisions_count": len(decisions),
        "local_rules_checked": [],
        "conflicts": [],
        "affected_rules": [],
        "consulted_human_decisions": [],
        "blocked_count": 0,
        "altered_behavior_count": 0,
        "rule_catalog": [
            {"id": str(rule.get("id") or ""), "description": str(rule.get("description") or "")}
            for rule in active_rules if str(rule.get("id") or "").strip()
        ],
        "knowledge_catalog": [
            {"id": str(entry.get("id") or ""), "description": str(entry.get("description") or "")}
            for entry in knowledge
            if isinstance(entry, dict) and str(entry.get("id") or "").strip() in selected_knowledge_ids
        ],
        "project_decisions": project_decisions,
    }, 200


def _parse_iso_date(value: str) -> date | None:
    try:
        return date.fromisoformat(str(value or "").strip())
    except (TypeError, ValueError):
        return None


def _shift_month(value: date, months: int) -> date:
    index = value.year * 12 + value.month - 1 + months
    year, month_index = divmod(index, 12)
    month = month_index + 1
    return value.replace(year=year, month=month, day=min(value.day, calendar.monthrange(year, month)[1]))


def _resolve_online_period(mode: str = "30d", month: str = "", date_from: str = "", date_to: str = "", compare: str = "none", now: datetime | None = None) -> dict:
    current = (now or datetime.now(ONLINE_TZ)).date()
    yesterday = current - timedelta(days=1)
    normalized = (mode or "30").strip().lower()
    aliases = {"7": "7d", "15": "15d", "30": "30d", "today": "today", "hoje": "today", "yesterday": "yesterday", "ontem": "yesterday", "month": "month", "mes": "month", "custom": "custom", "personalizado": "custom"}
    normalized = aliases.get(normalized, normalized)
    partial = False
    warning = ""
    error = ""
    if normalized == "today":
        start = end = current
        partial = True
        warning = "Hoje esta em andamento; os valores podem mudar ate o fechamento do dia."
        label = "Hoje"
    elif normalized == "yesterday":
        start = end = yesterday
        label = "Ontem"
    elif normalized in {"7d", "15d", "30d"}:
        days = int(normalized[:-1])
        start, end = current - timedelta(days=days), yesterday
        label = f"Ultimos {days} dias fechados"
    elif normalized == "month":
        selected = _parse_iso_date(f"{month}-01") if month else current.replace(day=1)
        if not selected:
            error = "Mes invalido."
            start = end = yesterday
            label = "Periodo invalido"
        else:
            start = selected.replace(day=1)
            end = selected.replace(day=calendar.monthrange(selected.year, selected.month)[1])
            if selected.year == current.year and selected.month == current.month and end >= current:
                end = yesterday
                partial = True
                warning = "O mes atual foi limitado ate ontem porque hoje ainda nao foi fechado."
            label = f"Mes {selected.year:04d}-{selected.month:02d}"
    elif normalized == "custom":
        start, end = _parse_iso_date(date_from), _parse_iso_date(date_to)
        label = "Personalizado"
        if not start or not end:
            error = "Informe data inicial e data final validas."
            start, end = yesterday, yesterday
        elif start > end:
            error = "A data inicial nao pode ser posterior a data final."
        elif end >= current:
            partial = True
            warning = "O periodo personalizado inclui hoje, que ainda esta em andamento."
    else:
        error = "Periodo invalido."
        normalized, start, end, label = "30d", current - timedelta(days=30), yesterday, "Ultimos 30 dias fechados"

    compare_mode = (compare or "none").strip().lower()
    if compare_mode not in {"none", "previous", "previous_month", "previous_year"}:
        compare_mode = "none"
    compare_period = None
    if not error and compare_mode != "none":
        if compare_mode == "previous":
            span = end - start
            compare_start, compare_end = start - span - timedelta(days=1), start - timedelta(days=1)
        elif compare_mode == "previous_month":
            compare_start = _shift_month(start, -1)
            compare_end = _shift_month(end, -1)
        else:
            try:
                compare_start, compare_end = start.replace(year=start.year - 1), end.replace(year=end.year - 1)
            except ValueError:
                compare_start, compare_end = start.replace(year=start.year - 1, day=28), end.replace(year=end.year - 1, day=28)
        compare_period = {"dateFrom": compare_start.isoformat(), "dateTo": compare_end.isoformat(), "label": compare_mode}
    return {
        "mode": normalized,
        "month": month or "",
        "dateFrom": start.isoformat(),
        "dateTo": end.isoformat(),
        "label": label,
        "partial": partial,
        "warning": warning,
        "compareMode": compare_mode,
        "comparePeriod": compare_period,
        "error": error,
    }


def _normalize_mlb_code(value) -> str:
    text_value = str(value or "").strip().upper()
    return text_value if text_value.startswith("MLB") else ""


def _number(value) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _deduplicate_online_ads_rows(ads_rows: list) -> tuple[list, dict]:
    deduped_rows = []
    seen = set()
    semantic_seen = {}
    removed_rows = 0
    removed_semantic_rows = 0
    removed_investment = 0.0
    removed_ads_revenue = 0.0

    for raw in ads_rows:
        if not isinstance(raw, dict):
            deduped_rows.append(raw)
            continue
        key = json.dumps(raw, sort_keys=True, ensure_ascii=True, default=str)
        if key in seen:
            removed_rows += 1
            removed_investment += _number(raw.get("cost"))
            removed_ads_revenue += _number(raw.get("total_amount"))
            continue
        seen.add(key)

        code = _normalize_mlb_code(raw.get("item_id") or raw.get("id"))
        campaign_id = str(raw.get("campaign_id") or "").strip()
        semantic_key = None
        if code and campaign_id:
            semantic_key = (
                code,
                campaign_id,
                str(raw.get("ad_group_id") or "").strip(),
                *(
                    _number(raw.get(field))
                    for field in (
                        "cost", "total_amount", "direct_amount", "units_quantity",
                        "direct_units_quantity", "indirect_units_quantity", "prints", "clicks",
                    )
                ),
            )
        if semantic_key in semantic_seen:
            existing_index = semantic_seen[semantic_key]
            existing = deduped_rows[existing_index]
            existing_status = str(existing.get("status") or "").strip().lower()
            current_status = str(raw.get("status") or "").strip().lower()
            existing_active = existing_status.startswith(("active", "ativo"))
            current_active = current_status.startswith(("active", "ativo"))
            if current_active and not existing_active:
                deduped_rows[existing_index] = raw
            removed_rows += 1
            removed_semantic_rows += 1
            removed_investment += _number(raw.get("cost"))
            removed_ads_revenue += _number(raw.get("total_amount"))
            continue
        if semantic_key is not None:
            semantic_seen[semantic_key] = len(deduped_rows)
        deduped_rows.append(raw)

    return deduped_rows, {
        "hasDuplicates": removed_rows > 0,
        "removedRows": removed_rows,
        "removedSemanticRows": removed_semantic_rows,
        "removedInvestment": removed_investment,
        "removedAdsRevenue": removed_ads_revenue,
    }


def _daily_series_by_item(daily_sales_rows, daily_ads_rows, daily_visits_rows, daily_partial):
    """Série diária por anúncio a partir das linhas do agente (página e detalhe sob demanda usam a mesma)."""
    daily_by_item_date: dict[str, dict[str, dict]] = {}
    for daily_raw in daily_sales_rows:
        daily_code = _normalize_mlb_code(daily_raw.get("item_id") or daily_raw.get("id"))
        snapshot_date = str(daily_raw.get("snapshot_date") or daily_raw.get("date") or "").strip()
        if not daily_code or not snapshot_date:
            continue
        daily_by_item_date.setdefault(daily_code, {})[snapshot_date] = {
            "date": snapshot_date,
            "salesPresent": True,
            "adsPresent": False,
            "orders": _number(daily_raw.get("orders_count")),
            "units": _number(daily_raw.get("units_total")),
            "revenue": _number(daily_raw.get("revenue_total")),
            "lastSaleDate": str(daily_raw.get("last_sale_date") or "").strip(),
            "lastSalePrice": _number(daily_raw.get("last_price")),
            "adsRevenue": 0.0,
            "adsDirectRevenue": 0.0,
            "adsIndirectRevenue": 0.0,
            "investment": 0.0,
            "impressions": 0.0,
            "clicks": 0.0,
            "adsUnits": 0.0,
            "visits": 0.0,
        }
    for daily_raw in daily_ads_rows:
        daily_code = _normalize_mlb_code(daily_raw.get("item_id") or daily_raw.get("id"))
        snapshot_date = str(daily_raw.get("snapshot_date") or daily_raw.get("date") or "").strip()
        if not daily_code or not snapshot_date:
            continue
        daily = daily_by_item_date.setdefault(daily_code, {}).setdefault(snapshot_date, {
            "date": snapshot_date, "orders": 0.0, "units": 0.0, "revenue": 0.0,
            "lastSaleDate": "", "lastSalePrice": 0.0,
        })
        daily.update({
            "adsPresent": True,
            "adsRevenue": _number(daily_raw.get("total_amount")),
            "adsDirectRevenue": _number(daily_raw.get("direct_amount")),
            "adsIndirectRevenue": _number(daily_raw.get("indirect_amount")),
            "investment": _number(daily_raw.get("cost")),
            "impressions": _number(daily_raw.get("prints")),
            "clicks": _number(daily_raw.get("clicks")),
            "adsUnits": _number(daily_raw.get("units_quantity")),
        })
    for daily_raw in daily_visits_rows:
        daily_code = _normalize_mlb_code(daily_raw.get("item_id") or daily_raw.get("id"))
        snapshot_date = str(daily_raw.get("snapshot_date") or daily_raw.get("date") or "").strip()
        if not daily_code or not snapshot_date:
            continue
        daily = daily_by_item_date.setdefault(daily_code, {}).setdefault(snapshot_date, {
            "date": snapshot_date, "orders": 0.0, "units": 0.0, "revenue": 0.0,
            "lastSaleDate": "", "lastSalePrice": 0.0,
        })
        daily["visits"] = _number(daily_raw.get("visits_total"))
    daily_series_by_item: dict[str, list[dict]] = {}
    for daily_code, daily_by_date in daily_by_item_date.items():
        daily_series = []
        for daily in daily_by_date.values():
            daily["partial"] = daily_partial
            daily.setdefault("salesPresent", False)
            # Attribution is not additional turnover. Use the same base as the KPI.
            daily["tacosBaseRevenue"] = _number(daily.get("revenue"))
            daily_series.append(daily)
        daily_series_by_item[daily_code] = sorted(daily_series, key=lambda row: row["date"])
    return daily_by_item_date, daily_series_by_item


_ITEM_DAILY_MAX_CODES = 50


def _trace_item_daily_response(client: str, codes: list[str], date_from: str, date_to: str,
                               partial: bool, sources: dict, response: dict) -> None:
    """Correlaciona a resposta do detalhe com as fontes, sem registrar valores financeiros."""
    def source_summary(rows):
        raw_codes = sorted({str(row.get("item_id") or row.get("id") or "").strip()[:64]
                            for row in rows if isinstance(row, dict)})
        raw_codes = [code for code in raw_codes if code]
        normalized = sorted({_normalize_mlb_code(code) for code in raw_codes} - {""})
        return {"rows": len(rows), "raw_codes": raw_codes[:50],
                "normalized_codes": normalized[:50], "codes_truncated": len(raw_codes) > 50}

    def safe_error(error):
        code = str(error or "")
        return code if re.fullmatch(r"[a-z][a-z0-9_]{0,79}", code) else ("unclassified" if code else "")

    series = response.get("series") or {}
    row_counts = {code: len(series.get(code) or []) for code in codes}
    source_codes = set()
    for rows, _error in sources.values():
        source_codes.update(_normalize_mlb_code(row.get("item_id") or row.get("id"))
                            for row in rows if isinstance(row, dict))
    event = {
        "event": "item_daily_response", "trace_id": response["trace_id"],
        "at": datetime.now(ZoneInfo("UTC")).isoformat(timespec="seconds"),
        "client_id": client, "date_from": date_from, "date_to": date_to,
        "requested_codes": codes, "partial": partial,
        "sources": {name: {**source_summary(rows), "error": safe_error(error)}
                    for name, (rows, error) in sources.items()},
        "response": {"ok": response.get("ok") is True,
                     "error": safe_error(response.get("error")),
                     "series_rows_by_code": row_counts,
                     "codes_without_series": [code for code, count in row_counts.items() if not count],
                     "codes_absent_from_sources": [code for code in codes if code not in source_codes]},
    }
    print("[item-daily-trace] " + json.dumps(event, ensure_ascii=False, separators=(",", ":")), flush=True)


def _strip_item_daily_series(data: dict) -> None:
    """Página normal: histórico diário por anúncio sai do HTML e é buscado ao abrir o detalhe.

    Lonas (06/10/2026): 14 MB dos 37 MB da página eram ``items[].dailySeries`` que só o
    detalhe de um anúncio usa. Gráfico da conta e comparações já foram calculados antes.
    """
    def strip(node):
        if isinstance(node, dict):
            node.pop("dailySeries", None)
            node.pop("dailySeriesItemIndex", None)
            for child in node.get("children") or []:
                strip(child)
    for item in data.get("items") or []:
        strip(item)
    # Filhos dos agrupamentos SKU/Campanha também (falha da REGRESSION-035 original:
    # o detalhe nessas visões mostrava série vazia em vez de carregar).
    for key in ("skuAds", "campaignAds"):
        for group in data.get(key) or []:
            strip(group)
    data.setdefault("meta", {})["itemDailyOnDemand"] = True


def _item_daily_payload(client: str, codes: list[str], date_from: str, date_to: str, partial: bool) -> dict:
    ids = ",".join(codes)
    sales, sales_coverage, sales_err = _sales_intelligence_fetch_daily_sales(client, date_from, date_to, ids)
    ads, ads_coverage, ads_err = _sales_intelligence_fetch_daily_ads(client, date_from, date_to, ids)
    visits, visits_coverage, visits_err = _sales_intelligence_fetch_daily_visits(client, date_from, date_to, ids)
    sources = {"sales": (sales, sales_err), "ads": (ads, ads_err), "visits": (visits, visits_err)}
    trace_id = secrets.token_hex(6)
    if sales_err or ads_err:
        # Nunca devolve série financeira incompleta como se fosse zero: o detalhe mostra indisponível.
        response = {"ok": False, "error": sales_err or ads_err, "trace_id": trace_id}
        _trace_item_daily_response(client, codes, date_from, date_to, partial, sources, response)
        return response
    _by_date, series = _daily_series_by_item(sales, ads, visits, partial)
    # The agent omits explicit-zero rows from the sparse financial series. Its
    # exact, item-filtered daily receipts are required before the UI can render
    # an absent row as zero. Do not infer coverage from HTTP 200 or row counts.
    def verified_days(receipts):
        return {day: receipt.get("complete") is True and not any(
            receipt.get(key) for key in ("error", "erro", "errors", "source_errors", "coverage_error")
        ) for day, receipt in receipts.items() if isinstance(receipt, dict)} if isinstance(receipts, dict) else {}

    response = {"ok": True, "series": {code: series.get(code, []) for code in codes},
                "coverage": {"sales": verified_days(sales_coverage),
                             "ads": verified_days(ads_coverage),
                             "visits": {code: receipt.get("complete") is True
                                        for code, receipt in visits_coverage.items()
                                        if isinstance(receipt, dict)}},
                "trace_id": trace_id}
    _trace_item_daily_response(client, codes, date_from, date_to, partial, sources, response)
    return response


def _build_online_dashboard_data(client: str, advertiser_id: str = "", date_from: str = "", date_to: str = "", requested_period: dict | None = None, *, prefer_certified: bool = False, comparison_selection: dict | None = None) -> tuple[dict | None, str]:
    """Converte apenas o cache autenticado do agente em dados para o Dash ADS."""
    requested_at = datetime.now().astimezone().isoformat(timespec="seconds")
    requested_from = date_from or (requested_period or {}).get("dateFrom") or ""
    requested_to = date_to or (requested_period or {}).get("dateTo") or ""
    # Só um recibo completo, exato e vinculado à conta pode chegar ao cálculo.
    # A rotina de coleta/reparo é acionada pela helper sem reutilizar cache
    # parcial ou uma janela antiga como fallback.
    certified_selection = None
    latest_payload = None
    cache_error = ""
    if comparison_selection is not None or (prefer_certified and (requested_period or {}).get("mode") in {"7d", "15d", "30d"} and requested_period.get("compareMode") == "previous"):
        selection = comparison_selection
        if selection is None:
            selection, _status = _certified_comparison_selection(client, requested_period)
        if selection.get("error") == "comparison_transport_unavailable":
            return None, selection["message"]
        if selection.get("served_certified"):
            latest_payload, cache_error = _certified_comparison_snapshot(client, advertiser_id, selection, "primary")
            if latest_payload is None:
                if cache_error in _COMPARISON_TRANSPORT_MESSAGES:
                    return None, cache_error
                return None, ONLINE_CACHE_INTEGRITY_PREFIX + cache_error
            certified_selection = selection
            requested_from = selection["served"]["primary"]["date_from"]
            requested_to = selection["served"]["primary"]["date_to"]
            requested_period = {**requested_period, "dateFrom": requested_from, "dateTo": requested_to,
                                "comparePeriod": {"dateFrom": selection["served"]["comparison"]["date_from"],
                                                  "dateTo": selection["served"]["comparison"]["date_to"]}}
    if latest_payload is None:
        latest_payload, cache_error = _dash_ads_fetch_operational_latest(
            client, advertiser_id, requested_from, requested_to,
        )
    if not latest_payload:
        return None, cache_error

    daily_partial = bool(latest_payload.get("operational_partial")) and not latest_payload.get("chart_period_verified", False)

    latest = latest_payload.get("latest") if isinstance(latest_payload.get("latest"), dict) else {}
    ads = latest_payload.get("ads") if isinstance(latest_payload.get("ads"), dict) else {}
    sales = latest_payload.get("sales") if isinstance(latest_payload.get("sales"), dict) else {}
    latest_date_from = latest.get("date_from") or ads.get("date_from") or ""
    latest_date_to = latest.get("date_to") or ads.get("date_to") or ""
    period_cache_hit = latest_payload.get("period_cache_hit") is not False
    period_match = not (requested_from or requested_to) or (
        period_cache_hit
        and latest_date_from == requested_from
        and latest_date_to == requested_to
        and ads.get("date_from") == requested_from
        and ads.get("date_to") == requested_to
        and sales.get("date_from") == requested_from
        and sales.get("date_to") == requested_to
    )
    campaigns = latest_payload.get("campaigns") if isinstance(latest_payload.get("campaigns"), dict) else {}
    campaign_rows = campaigns.get("campaigns") if isinstance(campaigns.get("campaigns"), list) else []
    campaign_config_by_id = {
        str(row.get("campaign_id") or row.get("id") or "").strip(): row
        for row in campaign_rows
        if isinstance(row, dict) and str(row.get("campaign_id") or row.get("id") or "").strip()
    }
    ads_rows = ads.get("items") if isinstance(ads.get("items"), list) else []
    sales_by_item = sales.get("items") if isinstance(sales.get("items"), dict) else {}
    if not ads_rows and not sales_by_item:
        return None, "Ainda nao existem dados de publicidade em cache para esta conta. Aguarde a coleta online e tente novamente."
    # A ausencia de miniatura e apenas um problema de metadado visual. Ela nao
    # pode disparar um refresh financeiro da mesma janela: aquele refresh
    # invalida o commit enquanto coleta e transforma um painel pronto em
    # ``repair_pending``. Enquanto nao houver um enriquecimento proprio, a
    # imagem pode aparecer como ausente; este leitor permanece estritamente
    # read-only para o snapshot financeiro.
    ads_rows, ads_deduplication = _deduplicate_online_ads_rows(ads_rows)
    # A reconciliacao de Ads e somente diagnostica. Ela nunca pode substituir
    # as linhas que alimentam KPIs depois que o contrato de integridade foi
    # validado: uma divergencia exige bloquear esta janela e repará-la na
    # origem, não trocar silenciosamente a fonte financeira em tela.
    cached_sales_revenue = sum(
        _number(value.get("revenue_total"))
        for value in sales_by_item.values()
        if isinstance(value, dict)
    )
    cached_ads_revenue = sum(
        _number(value.get("total_amount"))
        for value in ads_rows
        if isinstance(value, dict)
    )
    if not latest_payload.get("operational_partial") and cached_ads_revenue > cached_sales_revenue + 0.01:
        return None, (
            f"{ONLINE_CACHE_INTEGRITY_PREFIX}Período solicitado: {requested_from or 'sem data'} a {requested_to or 'sem data'}. "
            "Dados financeiros não foram exibidos. A receita atribuída por Ads supera o faturamento bruto "
            "do cache completo; a janela precisa ser reparada na origem. Estado da reparação: blocked."
        )
    daily_sales_result = ([], {}, "") if certified_selection else (latest_payload.get("daily_sales", []), {}, "partial_operational_cache") if daily_partial else _sales_intelligence_fetch_daily_sales(
        client,
        latest_date_from,
        latest_date_to,
    )
    if len(daily_sales_result) == 2:
        daily_sales_rows, daily_sales_error = daily_sales_result
        daily_sales_coverage_days = {}
    else:
        daily_sales_rows, daily_sales_coverage_days, daily_sales_error = daily_sales_result
    # Listing visits are independent facts; incomplete Ads cannot suppress them.
    daily_visits_rows, daily_visits_coverage_by_item, daily_visits_error = _sales_intelligence_fetch_daily_visits(
        client, latest_date_from, latest_date_to)
    daily_ads_rows, daily_ads_coverage_days, daily_ads_error = ([], {}, "") if certified_selection else (latest_payload.get("daily_ads", []), {}, "partial_operational_cache") if daily_partial else _sales_intelligence_fetch_daily_ads(
        client,
        latest_date_from,
        latest_date_to,
    )
    if not daily_sales_error and _daily_coverage_needs_exact_contract(daily_sales_coverage_days):
        daily_sales_coverage_days = _daily_coverage_from_exact_contract(
            latest_payload, "sales", latest_date_from, latest_date_to
        )
    if not daily_ads_error and _daily_coverage_needs_exact_contract(daily_ads_coverage_days):
        daily_ads_coverage_days = _daily_coverage_from_exact_contract(
            latest_payload, "ads", latest_date_from, latest_date_to
        )
    daily_coverage_issues = [
        issue
        for issue in (
            _daily_financial_coverage_issue(
                "vendas", daily_sales_coverage_days, latest_date_from, latest_date_to, daily_sales_error
            ),
            _daily_financial_coverage_issue(
                "Ads", daily_ads_coverage_days, latest_date_from, latest_date_to, daily_ads_error
            ),
        )
        if issue
    ]
    if daily_coverage_issues and not daily_partial and not certified_selection:
        return None, (
            f"{ONLINE_CACHE_INTEGRITY_PREFIX}Período solicitado: {requested_from or 'sem data'} a {requested_to or 'sem data'}. "
            f"Dados financeiros não foram exibidos. {'; '.join(daily_coverage_issues)}. "
            "Estado da reparação: blocked."
        )
    daily_by_item_date, daily_series_by_item = _daily_series_by_item(
        daily_sales_rows, daily_ads_rows, daily_visits_rows, daily_partial
    )
    account_daily_by_date: dict[str, dict] = {}
    for daily_by_date in daily_by_item_date.values():
        for daily in daily_by_date.values():
            snapshot_date = str(daily.get("date") or "").strip()
            if not snapshot_date:
                continue
            account_daily = account_daily_by_date.setdefault(snapshot_date, {
                "date": snapshot_date,
                "partial": daily_partial,
                "salesPresent": False,
                "adsPresent": False,
                "orders": 0.0,
                "units": 0.0,
                "revenue": 0.0,
                "adsRevenue": 0.0,
                "adsDirectRevenue": 0.0,
                "adsIndirectRevenue": 0.0,
                "investment": 0.0,
                "tacosBaseRevenue": 0.0,
                "impressions": 0.0,
                "clicks": 0.0,
                "adsUnits": 0.0,
                "visits": 0.0,
                "priceFallback": 0.0,
            })
            account_daily["salesPresent"] |= daily.get("salesPresent", False)
            account_daily["adsPresent"] |= daily.get("adsPresent", False)
            for field in (
                "orders", "units", "revenue", "adsRevenue", "adsDirectRevenue",
                "adsIndirectRevenue", "investment", "tacosBaseRevenue", "impressions",
                "clicks", "adsUnits", "visits",
            ):
                account_daily[field] += _number(daily.get(field))
            if _number(daily.get("lastSalePrice")) > 0:
                account_daily["priceFallback"] = _number(daily.get("lastSalePrice"))
    if daily_partial:
        cursor = date.fromisoformat(latest_date_from)
        end = date.fromisoformat(latest_date_to)
        while cursor <= end:
            key = cursor.isoformat()
            account_daily_by_date.setdefault(key, {
                "date": key, "partial": True, "salesPresent": False, "adsPresent": False,
                "revenue": 0, "units": 0, "priceFallback": 0, "adsRevenue": 0,
                "investment": 0, "tacosBaseRevenue": 0,
            })
            cursor += timedelta(days=1)
    account_daily_series = []
    for account_daily in sorted(account_daily_by_date.values(), key=lambda row: row["date"]):
        account_daily["price"] = (
            account_daily["revenue"] / account_daily["units"]
            if account_daily["units"]
            else account_daily["priceFallback"]
        )
        account_daily["roas"] = (
            account_daily["adsRevenue"] / account_daily["investment"]
            if account_daily["investment"]
            else 0.0
        )
        account_daily["tacos"] = (
            account_daily["investment"] / account_daily["tacosBaseRevenue"]
            if account_daily["tacosBaseRevenue"]
            else 0.0
        )
        account_daily_series.append(account_daily)
    if certified_selection:
        # Preserve independent visits without replacing any frozen finance.
        account_daily_series = [{**row, **({"visits": account_daily_by_date[row["date"]]["visits"]}
            if not daily_visits_error and row["date"] in account_daily_by_date else {})}
            for row in latest_payload["account_daily_series"]]
    ads_codes = {
        _normalize_mlb_code(raw.get("item_id") or raw.get("id"))
        for raw in ads_rows
        if isinstance(raw, dict)
    }
    ads_codes.discard("")
    for code in sales_by_item:
        normalized_code = _normalize_mlb_code(code)
        if normalized_code and normalized_code not in ads_codes:
            ads_rows.append({"item_id": normalized_code})
            ads_codes.add(normalized_code)
    sales_state = latest.get("sales") if isinstance(latest.get("sales"), dict) else {}
    complete = bool(sales_state.get("complete"))

    items = []
    sales_codes_seen = set()
    for raw in ads_rows:
        if not isinstance(raw, dict):
            continue
        code = _normalize_mlb_code(raw.get("item_id") or raw.get("id"))
        if not code:
            continue
        from listing_observation import display_identity
        observation = (latest_payload.get('listing_observations') or {}).get(code, {})
        raw = display_identity(raw, observation)
        sale = sales_by_item.get(code) if isinstance(sales_by_item.get(code), dict) else {}
        sale_sku = str(
            sale.get("sku") or sale.get("seller_sku") or sale.get("sellerSku") or ""
        ).strip()
        sale_title = str(
            sale.get("title") or sale.get("item_title") or sale.get("itemTitle") or ""
        ).strip()
        sale_last_date = str(
            sale.get("last_sale_date")
            or sale.get("lastSaleDate")
            or sale.get("last_sale_at")
            or sale.get("lastSaleAt")
            or ""
        ).strip()
        investment = _number(raw.get("cost"))
        ads_revenue = _number(raw.get("total_amount"))
        ads_direct_revenue = _number(raw.get("direct_amount"))
        ads_indirect_revenue = max(0.0, ads_revenue - ads_direct_revenue)
        sale_already_counted = code in sales_codes_seen
        sales_codes_seen.add(code)
        total_revenue = 0.0 if sale_already_counted else _number(sale.get("revenue_total"))
        orders = 0.0 if sale_already_counted else _number(sale.get("orders_count"))
        units = 0.0 if sale_already_counted else _number(sale.get("units_total"))
        ads_sales = _number(raw.get("units_quantity"))
        impressions = _number(raw.get("prints"))
        clicks = _number(raw.get("clicks"))
        organic_revenue = max(0.0, total_revenue - ads_direct_revenue)
        tacos_base = total_revenue
        campaign_id = str(raw.get("campaign_id") or "").strip()
        campaign_config = campaign_config_by_id.get(campaign_id, {})
        campaign_observed = set(campaign_config.get("observed_fields") or [])
        campaign_name = str(
            raw.get("campaign_name") or raw.get("campaign_title") or raw.get("campaign") or ""
        ).strip()
        campaign_label = campaign_name or (f"Campanha {campaign_id}" if campaign_id else "Sem campanha identificada")
        status = str(raw.get("status") or "").strip().lower()
        active = status.startswith("active") or status.startswith("ativo")
        campaign_status = (
            "Ativa"
            if active
            else ("Anuncio inativo na campanha" if status else "Status do anuncio nao informado")
        )
        current_price = _number(
            raw.get("price_effective")
            or raw.get("preco_efetivo")
            or raw.get("sale_price")
            or raw.get("price")
            or raw.get("current_price")
        )
        # Legacy listings can have several seller SKUs under one MLB. Their
        # root metadata is refreshed independently of immutable daily facts;
        # never present an old parent-level quote as a current SKU price.
        possible_legacy_multisku = bool(
            not str(raw.get("sku") or "").strip()
            and not str(raw.get("family_id") or "").strip()
            and not str(raw.get("user_product_id") or "").strip()
            and raw.get("legacy_multi_sku") is not False
        )
        quote_at = str(raw.get("price_updated_at") or "").strip()
        quote_fresh = False
        if possible_legacy_multisku and (raw.get("legacy_multi_sku") is True
                                         or raw.get("price_source") == "sale_price") and quote_at:
            try:
                quote_dt = datetime.fromisoformat(quote_at.replace("Z", "+00:00"))
                quote_fresh = bool(quote_dt.tzinfo and 0 <=
                                   (datetime.now(ONLINE_TZ) - quote_dt).total_seconds() <= 7200)
            except ValueError:
                pass
        price_status = ("verified_legacy_multisku" if raw.get("legacy_multi_sku") is True
                        else "verified_official_quote") if quote_fresh else (
            "pending_legacy_quote" if possible_legacy_multisku else "ordinary_snapshot"
        )
        if possible_legacy_multisku and not quote_fresh:
            current_price = 0.0
        last_sale_price = _number(sale.get("last_price") or sale.get("lastPrice"))
        last_price = last_sale_price or current_price
        avg_sale_price = (total_revenue / units) if units else last_sale_price
        price_reference = last_sale_price or avg_sale_price
        price_change_pct = (
            ((current_price - price_reference) / price_reference)
            if current_price and price_reference
            else 0.0
        )
        suggested_test_price = 0.0
        pricing_signal = "dados_insuficientes"
        if current_price > price_reference > 0 and sale_last_date:
            suggested_test_price = round(price_reference + ((current_price - price_reference) * 0.60), 2)
            pricing_signal = "indicio_alta_preco_com_interrupcao"
        shipping = raw.get("shipping") if isinstance(raw.get("shipping"), dict) else {}
        free_shipping = raw.get("free_shipping") if "free_shipping" in raw else shipping.get("free_shipping")
        fast_shipping = raw.get("fast_shipping")
        if fast_shipping is None:
            fast_shipping = raw.get("fastShipping")
        if fast_shipping is None:
            fast_shipping = shipping.get("fast_shipping")
        if fast_shipping is None:
            fast_shipping = shipping.get("is_fast")
        item = {
            "sku": str(raw.get("sku") or "").strip() or sale_sku,
            # Vendas são agregadas por MLB. Um SKU vindo apenas da última
            # venda é referência, não prova de atribuição das unidades a ele.
            "skuIsReference": bool(raw.get('sku_is_reference')) or (not bool(str(raw.get("sku") or "").strip()) and bool(sale_sku)),
            "listingObservation": observation,
            "legacyMultiSku": bool(raw.get("legacy_multi_sku")),
            "variationSkus": raw.get("variation_skus") if isinstance(raw.get("variation_skus"), list) else [],
            "priceStatus": price_status,
            "priceUpdatedAt": quote_at if quote_fresh else "",
            "code": code,
            "salesRowPrimary": not sale_already_counted,
            "title": str(raw.get("title") or "").strip() or sale_title,
            "lastSaleDate": sale_last_date,
            "lastSaleSort": 0,
            "lastPrice": last_price,
            "lastSalePrice": last_sale_price,
            "currentPrice": current_price,
            "avgSalePrice": avg_sale_price,
            "priceReference": price_reference,
            "priceChangePct": price_change_pct,
            "suggestedTestPrice": suggested_test_price,
            "pricingSignal": pricing_signal,
            "dailySeries": daily_series_by_item.get(code, []),
            "performance7d": {
                **{key: latest_payload.get("performance_7d", {}).get(key) for key in
                   ("date_from", "date_to", "previous_to", "current_from", "schema_version", "timezone", "day_policy", "source")},
                **latest_payload.get("performance_7d", {}).get("items", {}).get(code, {}),
            } if (
                isinstance(latest_payload.get("performance_7d"), dict)
                and latest_payload["performance_7d"].get("client_id") == client
                and isinstance(latest_payload["performance_7d"].get("items"), dict)
                and isinstance(latest_payload["performance_7d"]["items"].get(code, {}), dict)
            ) else {},
            # Visitas são uma métrica operacional independente: somente
            # habilitamos a comparação quando cada dia do período foi salvo.
            "visitsCoverageComplete": (
                bool(daily_visits_coverage_by_item.get(code, {}).get("complete"))
                if not daily_visits_error else None
            ),
            "listingTypeId": str(raw.get("listing_type_id") or raw.get("listingTypeId") or "").strip(),
            "logisticType": str(raw.get("logistic_type") or shipping.get("logistic_type") or "").strip(),
            "freeShipping": bool(free_shipping) if free_shipping is not None else None,
            "fastShipping": bool(fast_shipping) if fast_shipping is not None else None,
            "shippingCost": _number(
                raw.get("shipping_cost")
                or raw.get("estimated_shipping_cost")
                or shipping.get("cost")
            ),
            "promotionEligibility": "nao_consultada_no_cache_atual",
            "orders": orders,
            "units": units,
            "productRevenue": total_revenue,
            "indirectRevenue": ads_indirect_revenue,
            "totalRevenue": total_revenue,
            "investment": investment,
            "adsRevenue": ads_revenue,
            "adsDirectRevenue": ads_direct_revenue,
            "adsIndirectRevenue": ads_indirect_revenue,
            "organicRevenue": organic_revenue,
            "tacosBaseRevenue": tacos_base,
            "tacosDefined": tacos_base > 0,
            "revenueOutsideAds": organic_revenue,
            "adsDependencyRatio": (ads_direct_revenue / total_revenue) if total_revenue else 0.0,
            "outsideAdsRatio": (organic_revenue / total_revenue) if total_revenue else 0.0,
            "adsAttributedRatio": (ads_revenue / total_revenue) if total_revenue else 0.0,
            "campaign": campaign_label,
            "campaignId": campaign_id,
            "campaignName": campaign_name,
            "campaignBudget": (
                _number(campaign_config.get("campaign_budget"))
                if "campaign_budget" in campaign_observed else None
            ),
            "campaignTargetRoas": (
                _number(campaign_config.get("target_roas"))
                if "target_roas" in campaign_observed else None
            ),
            "adsCampaigns": f"Campanha {campaign_id}" if campaign_id else "",
            "campaignStatus": campaign_status,
            "familyId": str(raw.get("family_id") or raw.get("familyId") or sale.get("family_id") or sale.get("familyId") or "").strip(),
            "familyName": str(raw.get("family_name") or raw.get("familyName") or sale.get("family_name") or sale.get("familyName") or "").strip(),
            "userProductId": str(raw.get("user_product_id") or raw.get("userProductId") or sale.get("user_product_id") or sale.get("userProductId") or "").strip(),
            "userProductName": str(raw.get("user_product_name") or raw.get("userProductName") or sale.get("user_product_name") or sale.get("userProductName") or "").strip(),
            "catalogProductId": str(raw.get("catalog_product_id") or raw.get("catalogProductId") or sale.get("catalog_product_id") or sale.get("catalogProductId") or "").strip(),
            "catalogListing": bool(raw.get("catalog_listing") or raw.get("catalogListing") or sale.get("catalog_listing") or sale.get("catalogListing")),
            "thumbnailUrl": str(
                raw.get("thumbnail_url")
                or raw.get("secure_thumbnail")
                or raw.get("thumbnail")
                or sale.get("thumbnail_url")
                or sale.get("secure_thumbnail")
                or sale.get("thumbnail")
                or sale.get("picture")
                or ""
            ).strip(),
            "impressions": impressions,
            "clicks": clicks,
            "adsSales": ads_sales,
            "ctr": (clicks / impressions) if impressions else 0.0,
            "cvr": (ads_sales / clicks) if clicks else 0.0,
            "cpc": (investment / clicks) if clicks else 0.0,
            "tacos": (investment / tacos_base) if tacos_base else 0.0,
            "roas": (ads_revenue / investment) if investment else 0.0,
            "avgAdsOrder": (ads_revenue / ads_sales) if ads_sales else last_price,
            "maxCpc": 0.0,
            "possibleCatalog": False,
            "salesCoverageComplete": complete,
        }
        item["maxCpc"] = item["avgAdsOrder"] * 0.03 * item["cvr"] if item["avgAdsOrder"] and item["cvr"] else 0.0
        item["cvrClass"] = cvr_class(item["cvr"] * 100)
        apply_alerts(item)
        item["action"], item["reason"] = decision(item)
        items.append(item)

    if not items:
        return None, "O cache online nao trouxe anuncios validos para esta conta."
    mark_possible_catalog(items)
    mark_condition_context(items)
    for item in items:
        apply_alerts(item)
        item["action"], item["reason"] = decision(item)
    sku_ads = aggregate_by_sku(items)
    campaign_ads = aggregate_by_campaign(items)
    apply_abc(items, "totalRevenue", "abcCode")
    apply_abc(sku_ads, "totalRevenue", "abcSku")
    apply_abc(campaign_ads, "totalRevenue", "abcCampaign")
    sku_abc = {
        ("mlb", item["code"]) if item.get("skuIsReference") else ("sku", item["sku"]): item["abcSku"]
        for item in sku_ads
    }
    for item in items:
        key = ("mlb", item["code"]) if item.get("skuIsReference") else ("sku", item.get("sku") or "(sem SKU)")
        item["abcSku"] = sku_abc.get(key, "C")

    total_revenue = sum(item["totalRevenue"] for item in items)
    total_investment = sum(item["investment"] for item in items)
    total_ads_revenue = sum(item["adsRevenue"] for item in items)
    total_ads_direct = sum(item["adsDirectRevenue"] for item in items)
    total_organic = max(0.0, total_revenue - total_ads_direct)
    total_tacos_base = total_revenue
    total_clicks = sum(item["clicks"] for item in items)
    total_ads_sales = sum(item["adsSales"] for item in items)
    # Devoluções vêm de uma fonte oficial independente do cache operacional.
    # Uma leitura parcial de Ads/vendas não pode ocultar uma devolução já
    # confirmada; o cálculo percentual continua condicionado ao denominador
    # comprovado abaixo.
    returns_payload = _fetch_dash_ads_json(
        "/internal/dash-ads/returns-summary",
        {
            "client": client,
            "date_from": latest_date_from,
            "date_to": latest_date_to,
        },
    )
    returns_available = bool(
        returns_payload.get("ok") is True
        and returns_payload.get("complete") is True
        and str(returns_payload.get("date_from") or "") == latest_date_from
        and str(returns_payload.get("date_to") or "") == latest_date_to
    )
    # Um recibo incompleto não certifica o total. Ainda assim, a coleta
    # oficial pode ter observado devoluções nesta conta/janela exatas.
    # Mostre-as separadamente como parciais, nunca como total ou taxa.
    returns_observed = False
    observed_amount = 0.0
    observed_orders_count = 0
    if (
        not returns_available
        and returns_payload.get("complete") is False
        and returns_payload.get("cache_hit") is True
        and returns_payload.get("read_only") is True
        and returns_payload.get("source") == "mercado_livre_claims_returns_v2"
        and str(returns_payload.get("date_from") or "") == latest_date_from
        and str(returns_payload.get("date_to") or "") == latest_date_to
        and str(returns_payload.get("observed_at") or "").strip()
    ):
        try:
            amount = float(returns_payload["amount"])
            count = int(returns_payload["returns_count"])
            orders_count = int(returns_payload["returned_orders_count"])
            if math.isfinite(amount) and amount > 0 and count > 0 and orders_count > 0:
                returns_observed = True
                observed_amount = amount
                observed_orders_count = orders_count
        except (KeyError, TypeError, ValueError, OverflowError):
            pass
    returns_amount = _number(returns_payload.get("amount")) if returns_available else 0.0
    returns_rate = (returns_amount / total_revenue) if returns_available and total_revenue else 0.0
    returns_orders_available = bool(
        returns_available and returns_payload.get("orders_total_available") is True
    )
    returns_orders_count = (
        int(_number(returns_payload.get("returned_orders_count")))
        if returns_available else 0
    )
    returns_orders_total = (
        int(_number(returns_payload.get("orders_total")))
        if returns_orders_available else 0
    )
    returns_orders_rate = (
        returns_orders_count / returns_orders_total
        if returns_orders_available and returns_orders_total > 0 else 0.0
    )
    returns_meta = {
        "available": returns_available,
        "observedPartial": returns_observed,
        "observedAmount": observed_amount if returns_observed else None,
        "observedOrdersCount": observed_orders_count if returns_observed else None,
        "amount": returns_amount,
        "rate": returns_rate,
        "count": int(_number(returns_payload.get("returns_count"))) if returns_available else 0,
        "returnedOrdersCount": returns_orders_count,
        "ordersTotal": returns_orders_total,
        "ordersRate": returns_orders_rate,
        "ordersAvailable": returns_orders_available,
        "returnedUnits": _number(returns_payload.get("returned_units")) if returns_available else 0.0,
        "returnShippingCost": (
            _number(returns_payload.get("return_shipping_cost"))
            if returns_available and returns_payload.get("return_shipping_cost") is not None
            else None
        ),
        "shippingComplete": bool(returns_payload.get("shipping_complete")) if returns_available else False,
        "source": str(returns_payload.get("source") or "mercado_livre_claims_returns_v2"),
        "error": str(returns_payload.get("error") or returns_payload.get("erro") or "") if not returns_available else "",
    }
    snapshot_at = str(latest.get("updated_at") or ads.get("updated_at") or "").strip()
    snapshot_age_seconds = None
    try:
        snapshot_dt = datetime.fromisoformat(snapshot_at.replace("Z", "+00:00"))
        requested_dt = datetime.fromisoformat(requested_at)
        if snapshot_dt.tzinfo is None:
            snapshot_dt = snapshot_dt.replace(tzinfo=requested_dt.tzinfo)
        snapshot_age_seconds = max(0, int((requested_dt - snapshot_dt).total_seconds()))
    except (TypeError, ValueError):
        pass
    snapshot_meta = {
        "requestedAt": requested_at,
        "snapshotAt": snapshot_at,
        "snapshotAgeSeconds": snapshot_age_seconds,
        "snapshotSource": "agente-ml / certified-comparison" if certified_selection else "agente-ml / online-cache-latest",
        "snapshotCadence": "diario as 00:20 (America/Sao_Paulo) + atualizacao sob demanda",
    }
    cache_status = "completo" if complete else "parcial"
    notice = (
        f"Modo online beta: leitura autenticada do faturamento bruto do cache da conta. A cobertura de vendas esta {cache_status}; "
        "confira pelo XLSX detalhado antes de qualquer decisao financeira definitiva."
    )
    if latest_payload.get("operational_partial"):
        notice = (
            "DADOS PARCIAIS — consulta operacional do cache disponível para esta conta e período. "
            "Pedidos, faturamento, Ads e taxas são provisórios e podem mudar após a coleta. "
            "A divergência ainda não foi medida; não há garantia de diferença inferior a 5%. "
            "A conciliação financeira por pedido não bloqueia este painel."
        )
    fallback_info = latest_payload.get("fallback") if isinstance(latest_payload.get("fallback"), dict) else {}
    if fallback_info.get("reason") == "latest_complete_7d":
        notice += (
            f" Exibindo o ultimo periodo completo ({latest_date_from} a {latest_date_to}) "
            "enquanto o periodo solicitado e atualizado em segundo plano."
        )
    if ads_deduplication["hasDuplicates"]:
        notice += (
            f" Foram removidas {ads_deduplication['removedRows']} linhas duplicadas do cache de Ads "
            "antes dos calculos."
        )
    if returns_available:
        notice += " Devolucoes: valor dos produtos com dinheiro reembolsado; o frete de retorno nao esta somado ao indicador."
    elif returns_observed:
        notice += " Devolucoes: ha valor e pedidos observados nesta coleta, mas o total ainda nao foi certificado; o detalhe pendente nao foi tratado como zero."
    else:
        notice += " A leitura oficial de devolucoes ainda nao ficou completa; os indicadores aparecem como N/D."
    return {
        "kpis": {
            "clientName": client,
            "salesSource": "online-cache-gross",
            "products": len(items),
            "units": sum(item["units"] for item in items),
            "revenue": total_revenue,
            "adsRevenue": total_ads_revenue,
            "adsDirectRevenue": total_ads_direct,
            "organicRevenue": total_organic,
            "returnsAvailable": returns_available,
            "returnsObservedPartial": returns_observed,
            "returnsObservedAmount": observed_amount if returns_observed else None,
            "returnsObservedOrdersCount": observed_orders_count if returns_observed else None,
            "returnsAmount": returns_amount,
            "returnsRate": returns_rate,
            "returnsOrdersAvailable": returns_orders_available,
            "returnsOrdersCount": returns_orders_count,
            "returnsOrdersTotal": returns_orders_total,
            "returnsOrdersRate": returns_orders_rate,
            "returnsUnits": _number(returns_payload.get("returned_units")) if returns_available else 0.0,
            "tacosBaseRevenue": total_tacos_base,
            "investment": total_investment,
            "investmentNoAdsSales": sum(item["investment"] for item in items if item["investment"] > 0 and item["adsRevenue"] <= 0),
            "cvr": total_ads_sales / total_clicks if total_clicks else 0.0,
            "tacos": total_investment / total_tacos_base if total_tacos_base else 0.0,
            "roas": total_ads_revenue / total_investment if total_investment else 0.0,
            "adsNoSales": len([item for item in items if item["investment"] > 0 and item["adsRevenue"] <= 0]),
            "adsOnlyNoTotalSales": len([item for item in items if item["investment"] > 0 and item["totalRevenue"] <= 0]),
            "tacosHigh": len([item for item in items if item["investment"] > 0 and item["tacos"] > 0.03]),
            "salesNoAds": len([item for item in items if item["units"] > 0 and item["investment"] == 0]),
        },
        "meta": {
            **({"certifiedComparison": certified_selection} if certified_selection else {}),
            "period": {"dateFrom": latest_date_from, "dateTo": latest_date_to},
            "revenueSource": "agente-ml / certified-comparison / pedidos brutos" if certified_selection else "agente-ml / online-cache-latest / pedidos brutos",
            "onlineMode": {"enabled": True, "notice": notice, "complete": complete, "updatedAt": snapshot_at, "onlinePeriod": requested_period or {}, "periodMatch": period_match, "snapshot": snapshot_meta},
            "adsDeduplication": ads_deduplication,
            "returns": returns_meta,
            "dailySales": {
                "source": "agente-ml / certified-comparison / sales" if certified_selection else "agente-ml / sales-daily",
                "available": not bool(daily_sales_error),
                "error": daily_sales_error,
            },
            "dailyAds": {
                "source": "agente-ml / certified-comparison / ads" if certified_selection else "agente-ml / ads-daily",
                "available": not bool(daily_ads_error),
                "error": daily_ads_error,
            },
        },
        "accountDailySeries": account_daily_series,
        "items": sorted(items, key=lambda item: (-item["investment"], -item["totalRevenue"])),
        "decisionItems": [item for item in items if item.get("sku")],
        "adsNoSales": [item for item in items if item["investment"] > 0 and item["adsRevenue"] <= 0],
        "highTacos": [item for item in items if item["investment"] > 0 and item["tacos"] > 0.03],
        "salesNoAds": [item for item in items if item["units"] > 0 and item["investment"] == 0],
        "skuAds": sku_ads,
        "campaignAds": campaign_ads,
        "adsByProduct": [item for item in items if item.get("sku")],
        "finishedNoSku": [item for item in items if not item.get("sku")],
        "onlineBeta": {"enabled": True, "client": client, "latest": latest_payload, "summary": {"totalItems": len(items)}, "requestedPeriod": requested_period or {}, "apiPeriod": {"dateFrom": latest_date_from, "dateTo": latest_date_to}, "periodMatch": period_match, "snapshot": snapshot_meta},
    }, ""


def _attach_official_account_metrics(data, client, start, end):
    """Read persisted official counts; opening the dashboard never backfills."""
    try:
        payload = _fetch_dash_ads_json('/internal/dash-ads/account-metrics',
            {'client': client, 'date_from': start, 'date_to': end})
    except Exception:
        return
    if not isinstance(payload, dict) or (payload.get('client_id'), payload.get('date_from'), payload.get('date_to')) != (client,start,end):
        return
    from datetime import date, timedelta
    expected = {(date.fromisoformat(start)+timedelta(days=n)).isoformat()
                for n in range((date.fromisoformat(end)-date.fromisoformat(start)).days+1)}
    series = {r['date']: r for r in data.get('accountDailySeries', [])}
    accepted = {}
    metrics = payload.get('metrics')
    if not isinstance(metrics, dict):
        return
    for metric in ('visits', 'cancelledOrders'):
        record = metrics.get(metric, {})
        if not isinstance(record, dict):
            continue
        rows = record.get('rows', [])
        if record.get('complete') is not True or not isinstance(rows,list):
            continue
        if len(rows)!=len(expected) or not all(isinstance(r,dict) for r in rows) or {r.get('date') for r in rows}!=expected:
            continue
        values=[r.get('value') for r in rows]
        if not all(isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v) and v>=0 for v in values):
            continue
        if record.get('total') != sum(values):
            continue
        accepted[metric]=record
        for row in rows:
            day=series.setdefault(row['date'], {'date':row['date'], 'partial':True, 'salesPresent':False, 'adsPresent':False})
            day[metric]=row['value']
    data['accountMetrics']=accepted
    data['accountDailySeries']=[series[d] for d in sorted(series)]


_PREVIOUS_PERIOD_CACHE: dict = {}
_PREVIOUS_PERIOD_CACHE_TTL_SECONDS = 1800
_PREVIOUS_PERIOD_CACHE_MAX = 64


def _previous_period_compact(client, advertiser_id, selected):
    """Resumo do período anterior para a comparação, sem segurar a página inteira.

    Montar o dashboard completo do período anterior a cada acesso dobrava tempo e
    memória da página (Passo a Passo, 06/10/2026: 15–37 s, pico 485/512 MB) e a
    conexão caía antes da entrega. Só os campos lidos por ``summary`` e pela
    verificação de cobertura são mantidos; resumos completos expiram em 30 min.
    Resumos parciais são retornados sem cache para permitir a recuperação na
    próxima consulta, depois que a fonte publicar a cobertura que faltava.
    """
    import time as _time
    key = (client, advertiser_id or "", selected['dateFrom'], selected['dateTo'])
    hit = _PREVIOUS_PERIOD_CACHE.get(key)
    if hit and hit[0] > _time.time():
        return copy.deepcopy(hit[1])
    previous, _error = _build_online_dashboard_data(
        client, advertiser_id, selected['dateFrom'], selected['dateTo']
    )
    if not previous:
        return previous
    compact = {
        'meta': {'period': (previous.get('meta') or {}).get('period')},
        'kpis': previous.get('kpis') or {},
        'items': [{'orders': x.get('orders', 0),
                   'visitsCoverageComplete': x.get('visitsCoverageComplete')}
                  for x in previous.get('items') or []],
        'accountDailySeries': [{'date': r.get('date'), 'partial': r.get('partial', True),
                                'visits': r.get('visits', 0)}
                               for r in previous.get('accountDailySeries') or []],
    }
    del previous
    series = compact['accountDailySeries']
    if series and not any(row['partial'] for row in series):
        if len(_PREVIOUS_PERIOD_CACHE) >= _PREVIOUS_PERIOD_CACHE_MAX:
            _PREVIOUS_PERIOD_CACHE.pop(next(iter(_PREVIOUS_PERIOD_CACHE)))
        _PREVIOUS_PERIOD_CACHE[key] = (_time.time() + _PREVIOUS_PERIOD_CACHE_TTL_SECONDS, compact)
    return copy.deepcopy(compact)


_COMPARISON_TRANSPORT_MESSAGES = (
    "Tempo limite na leitura da comparação certificada. Nenhuma prova foi invalidada por esta falha de comunicação; verifique novamente.",
    "A fonte da comparação certificada está temporariamente indisponível. Nenhum valor foi exibido; verifique novamente.",
)


def _comparison_transport_message(payload):
    """Unavailable response is not evidence that a pinned certificate is corrupt."""
    if payload.get("ok") is not False:
        return None
    if payload.get("error") == "agent_timeout":
        return _COMPARISON_TRANSPORT_MESSAGES[0]
    if (payload.get("http_status") in (502, 503, 504)
            or payload.get("error") in {"agent_response_too_large", "agent_response_not_json", "URLError"}):
        return _COMPARISON_TRANSPORT_MESSAGES[1]
    return None


def _certified_comparison_selection(client: str, period: dict, *, before: str | None = None) -> tuple[dict, int]:
    """Metadata only, scoped to the authenticated account and rolling request."""
    failure = {"ok": False, "read_only": True, "client_id": client,
               "served": None, "served_certified": False, "requested_ready": False,
               "financial_values_included": False, "state": "failure"}
    if period.get("mode") not in {"7d", "15d", "30d"} or period.get("compareMode") != "previous" or period.get("error"):
        return {**failure, "error": "rolling_comparison_required"}, 400
    days = int(period["mode"][:-1])
    requested = {
        "primary": {"date_from": period["dateFrom"], "date_to": period["dateTo"]},
        "comparison": {"date_from": period["comparePeriod"]["dateFrom"], "date_to": period["comparePeriod"]["dateTo"]},
    }
    params = {"client_id": client, "days": days}
    if before is not None:
        params["before"] = before
    source = _fetch_dash_ads_json("/internal/dash-ads/certified-comparison", params)
    transport_message = _comparison_transport_message(source)
    if transport_message:
        return {**failure, "error": "comparison_transport_unavailable", "message": transport_message}, 503
    if (source.get("client_id") != client or source.get("read_only") is not True
            or source.get("financial_values_included") is not False or source.get("requested") != requested
            or not isinstance(source.get("state"), str)
            or not isinstance(source.get("served_certified"), bool)
            or not isinstance(source.get("requested_ready"), bool)
            or source.get("state") not in ({"ready", "processing", "late", "failure", "held"}
                                          if before is not None else {"ready", "processing", "late", "failure"})):
        return {**failure, "error": "comparison_selection_invalid"}, 502
    result = {**failure, "requested": requested, "state": source["state"],
              "warning": str(source.get("warning") or "")[:300]}
    if source.get("served_certified") is not True:
        if (source.get("ok") is not False or source.get("served") is not None
                or source.get("requested_ready") is not False or source["state"] == "ready"):
            return {**failure, "requested": requested, "error": "comparison_selection_invalid"}, 502
        return result, 503 if source.get("http_status") == 503 else 202
    try:
        served = source["served"]
        publication_id = served["publication_id"]
        if not isinstance(publication_id, str) or not re.fullmatch(r"[0-9a-f]{24}", publication_id):
            raise ValueError("invalid_publication")
        clean = {"publication_id": publication_id}
        for role in ("primary", "comparison"):
            part = served[role]
            start, end = date.fromisoformat(part["date_from"]), date.fromisoformat(part["date_to"])
            if ((end - start).days + 1 != days or part["date_from"] != start.isoformat() or part["date_to"] != end.isoformat()
                    or not isinstance(part["generation"], str) or not 1 <= len(part["generation"]) <= 160):
                raise ValueError("invalid_period")
            clean[role] = {key: part[key] for key in ("date_from", "date_to", "generation")}
        if (date.fromisoformat(clean["comparison"]["date_to"]) + timedelta(days=1) != date.fromisoformat(clean["primary"]["date_from"])
                or clean["primary"]["date_to"] > requested["primary"]["date_to"]
                or (before is not None and clean["primary"]["date_to"] > before)):
            raise ValueError("invalid_adjacent_pair")
        ready = clean["primary"]["date_to"] == requested["primary"]["date_to"]
        if source.get("ok") is not True or source.get("requested_ready") is not ready or (source["state"] == "ready") != ready:
            raise ValueError("invalid_readiness")
        return {**result, "ok": True, "served": clean, "served_certified": True, "requested_ready": ready}, 200
    except (TypeError, KeyError, ValueError):
        return {**failure, "requested": requested, "error": "comparison_selection_invalid"}, 502


class CertifiedComparisonUnavailable(ValueError):
    """A pinned pair failed validation before the page could be delivered."""

    def __init__(self, message):
        super().__init__(message)
        self.http_status = 503 if message in _COMPARISON_TRANSPORT_MESSAGES else 409


def _consolidated_comparison_selection(links, period):
    """Intersect certified histories using bounded, metadata-only floor reads."""
    failure = {"ok": False, "read_only": True, "financial_values_included": False,
               "served_certified": False, "requested_ready": False, "served": None,
               "state": "failure", "accounts": {}}
    selections = {}
    for link in links:
        selection, _status = _certified_comparison_selection(str(link["client_id"]).strip(), period)
        if not selection.get("served_certified"):
            if selection.get("error") == "comparison_transport_unavailable":
                return {**failure, "error": selection["error"], "message": selection["message"]}, 503
            return {**failure, "error": "common_certified_pair_unavailable"}, 202
        selections[str(link["id"])] = selection
    if not selections:
        return {**failure, "error": "account_required"}, 400
    update_states = {s["state"] for s in selections.values()}
    clients = {str(link["id"]): str(link["client_id"]).strip() for link in links}
    # Every successful floor request strictly decreases an account's end date.
    # Exhaustion is explicit; it must never select a mixed or truncated result.
    for _attempt in range(64):
        cutoff = min(s["served"]["primary"]["date_to"] for s in selections.values())
        ahead = next((key for key, s in selections.items() if s["served"]["primary"]["date_to"] > cutoff), None)
        if ahead is None:
            selected = next(iter(selections.values()))
            ready = all(s["requested_ready"] for s in selections.values())
            state = "ready" if ready else next(s for s in ("failure", "late", "processing") if s in update_states)
            served = {role: {key: selected["served"][role][key] for key in ("date_from", "date_to")}
                      for role in ("primary", "comparison")}
            return {**failure, "ok": True, "served_certified": True, "requested_ready": ready,
                    "state": state, "requested": selected["requested"], "served": served,
                    "accounts": selections}, 200
        selection, _status = _certified_comparison_selection(clients[ahead], period, before=cutoff)
        if not selection.get("served_certified"):
            if selection.get("error") == "comparison_transport_unavailable":
                return {**failure, "error": selection["error"], "message": selection["message"]}, 503
            return {**failure, "error": "common_certified_pair_unavailable"}, 202
        selections[ahead] = selection
    return {**failure, "error": "comparison_history_search_budget_exhausted"}, 503


def _certified_item_daily(client, codes, start, end, publication, days):
    """Bounded item detail from the same frozen publication, never live SQL."""
    invalid = {"ok": False, "error": "certified_item_daily_invalid"}
    if (not re.fullmatch(r"[0-9a-f]{24}", publication) or not 1 <= days <= 90
            or (date.fromisoformat(end) - date.fromisoformat(start)).days + 1 != days):
        return invalid, 400
    expected_dates = {(date.fromisoformat(start) + timedelta(days=n)).isoformat() for n in range(days)}
    collected = {}
    fields = {"sales": ("orders_count", "units_total", "revenue_total"),
              "ads": ("cost", "total_amount", "direct_amount", "indirect_amount", "prints", "clicks", "units_quantity")}
    try:
        for kind in ("sales", "ads"):
            source = _fetch_dash_ads_json(f"/internal/dash-ads/certified-comparison/{publication}/primary/daily/{kind}",
                                          {"client_id": client, "days": days, "item_ids": ",".join(codes)})
            if (source.get("ok") is not True or source.get("read_only") is not True or source.get("client_id") != client
                    or source.get("date_from") != start or source.get("date_to") != end
                    or source.get("comparison_publication_id") != publication or source.get("comparison_role") != "primary"):
                return invalid, 409
            rows = source["rows"]
            not_applicable = source["not_applicable_item_ids"]
            if (not isinstance(rows, list) or len(rows) > len(codes) * days or not isinstance(not_applicable, list)
                    or not all(isinstance(code, str) for code in not_applicable)
                    or not set(not_applicable) <= set(codes) or (kind == "sales" and not_applicable)):
                return invalid, 409
            seen = set()
            for row in rows:
                key = (row["item_id"], row["snapshot_date"])
                if (key in seen or key[0] not in codes or key[0] in not_applicable or key[1] not in expected_dates
                        or row.get("verification") not in ("observed", "explicit_zero")):
                    return invalid, 409
                seen.add(key)
                for field in fields[kind]:
                    value = row[field]
                    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                        return invalid, 409
            if seen != {(code, day) for code in codes if code not in not_applicable for day in expected_dates}:
                return invalid, 409
            # Zero here follows explicit non-membership in the proven complete
            # Ads universe, never an absent/404 metric response.
            collected[kind] = rows + [{"item_id": code, "snapshot_date": day,
                                       **dict.fromkeys(fields[kind], 0.0)}
                                      for code in not_applicable for day in sorted(expected_dates)]
        visits, coverage, error = _sales_intelligence_fetch_daily_visits(client, start, end, ",".join(codes))
        _, series = _daily_series_by_item(collected["sales"], collected["ads"], visits, False)
        return {"ok": True, "comparison_publication_id": publication, "comparison_role": "primary",
                "series": {code: series.get(code, []) for code in codes},
                "coverage": {"sales": dict.fromkeys(sorted(expected_dates), True),
                             "ads": dict.fromkeys(sorted(expected_dates), True),
                             "visits": {code: {**receipt, "available": not bool(error)}
                                        for code, receipt in coverage.items() if isinstance(receipt, dict)}}}, 200
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return invalid, 409


def _certified_comparison_snapshot(client, advertiser_id, selection, role):
    """Read a pinned half and positively validate its financial daily series."""
    served = selection["served"]
    publication = served["publication_id"]
    days = (date.fromisoformat(served[role]["date_to"]) - date.fromisoformat(served[role]["date_from"])).days + 1
    payload = _fetch_dash_ads_json(f"/internal/dash-ads/certified-comparison/{publication}/{role}",
                                   {"client_id": client, "days": days})
    transport_message = _comparison_transport_message(payload)
    if transport_message:
        return None, transport_message
    start, end = served[role]["date_from"], served[role]["date_to"]
    invalid = "A publicação certificada não comprovou conta, período, geração e série diária."
    try:
        if (payload.get("ok") is not True or payload.get("read_only") is not True
                or payload.get("client_id") != client or payload.get("comparison_publication_id") != publication
                or payload.get("financial_daily_generation") != publication or payload.get("comparison_role") != role):
            return None, invalid
        sections = ["latest", "ads", "sales", "status"]
        if payload.get("campaign_financial_available") is True:
            sections.append("campaigns")
        elif payload.get("campaign_financial_available") is not False or payload.get("campaigns") != {}:
            return None, invalid
        for section in sections:
            source = payload[section]
            if (source.get("client_id") != client or source.get("date_from") != start or source.get("date_to") != end
                    or source.get("cache_generation") != served[role]["generation"]):
                return None, invalid
        if not _online_cache_integrity_state(payload, client, advertiser_id, start, end)["ready"]:
            return None, invalid
        rows = payload["account_daily_series"]
        expected_dates = [(date.fromisoformat(start) + timedelta(days=n)).isoformat() for n in range(days)]
        if not isinstance(rows, list) or [row["date"] for row in rows] != expected_dates:
            return None, invalid
        for row in rows:
            if row.get("partial") is not False or row.get("salesPresent") is not True or row.get("adsPresent") is not True:
                return None, invalid
            for field in ("orders", "units", "revenue", "investment", "adsRevenue"):
                value = row[field]
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                    return None, invalid
        # Totals must match the canonical aggregates, not a newer SQL view.
        ads, _ = _deduplicate_online_ads_rows(payload["ads"]["items"])
        sales = payload["sales"]["items"]
        totals = {"revenue": sum(float(row["revenue_total"]) for row in sales.values()),
                  "units": sum(float(row["units_total"]) for row in sales.values()),
                  "orders": sum(float(row["orders_count"]) for row in sales.values()),
                  "investment": sum(float(row["cost"]) for row in ads),
                  "adsRevenue": sum(float(row["total_amount"]) for row in ads)}
        if any(not math.isfinite(total) or abs(total - sum(row[field] for row in rows)) > 0.000001
               for field, total in totals.items()):
            return None, invalid
        return payload, ""
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
        return None, invalid


def _certified_period_compact(snapshot):
    """Previous half summary without constructing product/group dashboards."""
    rows, _ = _deduplicate_online_ads_rows(snapshot["ads"]["items"])
    sales = snapshot["sales"]["items"]
    revenue = sum(_number(row.get("revenue_total")) for row in sales.values())
    units = sum(_number(row.get("units_total")) for row in sales.values())
    investment = sum(_number(row.get("cost")) for row in rows)
    ads_revenue = sum(_number(row.get("total_amount")) for row in rows)
    ads_direct = sum(_number(row.get("direct_amount")) for row in rows)
    no_sales = [row for row in rows if _number(row.get("cost")) > 0 and _number(row.get("total_amount")) <= 0]
    return {"meta": {"period": {"dateFrom": snapshot["latest"]["date_from"], "dateTo": snapshot["latest"]["date_to"]}},
            "kpis": {"revenue": revenue, "units": units, "investment": investment, "adsRevenue": ads_revenue,
                     "organicRevenue": max(0, revenue - ads_direct), "tacosBaseRevenue": revenue,
                     "tacos": investment / revenue if revenue else None,
                     "roas": ads_revenue / investment if investment else None,
                     "adsNoSales": len(no_sales), "investmentNoAdsSales": sum(_number(row.get("cost")) for row in no_sales),
                     "returnsAvailable": False},
            "items": [{"orders": sum(_number(row.get("orders_count")) for row in sales.values())}],
            "accountDailySeries": snapshot["account_daily_series"]}


def _attach_account_period_comparison(data, client, advertiser_id, period):
    from period_comparison import summary, compare
    current_period = data.get('meta', {}).get('period', {})
    if current_period.get('dateFrom') and current_period.get('dateTo'):
        _attach_official_account_metrics(data, client, current_period['dateFrom'], current_period['dateTo'])
    data['periodSummary'] = summary(data)
    certified = data.get('meta', {}).get('certifiedComparison')
    if certified:
        period = {**period, 'dateFrom': certified['served']['primary']['date_from'],
                  'dateTo': certified['served']['primary']['date_to'],
                  'comparePeriod': {'dateFrom': certified['served']['comparison']['date_from'],
                                    'dateTo': certified['served']['comparison']['date_to']}}
    selected = period.get('comparePeriod')
    if not selected or period.get('compareMode') == 'none':
        data['periodComparison'] = {'enabled': False}
        return
    current_financial_verified = bool(data.get('accountDailySeries')) and not any(
        row.get('partial', True) for row in data['accountDailySeries'])
    if current_financial_verified:
        if certified:
            snapshot, _error = _certified_comparison_snapshot(client, advertiser_id, certified, 'comparison')
            if snapshot is None:
                raise CertifiedComparisonUnavailable(_error)
            previous = _certified_period_compact(snapshot)
            returns = _fetch_dash_ads_json("/internal/dash-ads/returns-summary", {
                "client": client, "date_from": selected["dateFrom"], "date_to": selected["dateTo"],
            })
            amount = returns.get("amount")
            if (returns.get("ok") is True and returns.get("complete") is True
                    and returns.get("client_id") == client and returns.get("date_from") == selected["dateFrom"]
                    and returns.get("date_to") == selected["dateTo"]
                    and isinstance(amount, (int, float)) and not isinstance(amount, bool)
                    and math.isfinite(amount) and amount >= 0):
                count = returns.get("returned_orders_count")
                previous["kpis"].update(returnsAvailable=True, returnsAmount=amount,
                    returnsOrdersCount=count if isinstance(count, int) and not isinstance(count, bool) and count >= 0 else None)
        else:
            previous = _previous_period_compact(client, advertiser_id, selected)
    else:
        # Financial comparison cannot be certified from a partial current
        # window. Do not allocate a second full product/history dashboard just
        # to discard it; independent official metrics need only their own rows.
        previous = {'meta': {'period': {'dateFrom': selected['dateFrom'],
                                      'dateTo': selected['dateTo']}}}
    exact = bool(previous and previous.get('meta', {}).get('period') == {
        'dateFrom': selected['dateFrom'], 'dateTo': selected['dateTo']})
    current_exact = data.get('meta', {}).get('period') == {
        'dateFrom': period['dateFrom'], 'dateTo': period['dateTo']}
    # A failed financial reader must not suppress independently certified
    # visits/cancellations for the requested comparison window.
    official_previous = previous if exact else {'meta': {'period': {
        'dateFrom': selected['dateFrom'], 'dateTo': selected['dateTo']}}}
    _attach_official_account_metrics(official_previous, client, selected['dateFrom'], selected['dateTo'])
    # Use positive daily certification, never a global health status or an old window.
    verified = bool(exact and current_exact and all(
        d.get('accountDailySeries') and not any(r.get('partial', True) for r in d['accountDailySeries'])
        for d in (data, previous)))
    verified_metrics = {key: verified for key in data['periodSummary']}
    for key in ('visits','cancelledOrders'):
        verified_metrics[key] = bool(current_exact and all(
            d.get('accountMetrics', {}).get(key, {}).get('complete') is True for d in (data,official_previous)))
    data['periodComparison'] = {
        'enabled': True, 'period': selected,
        'metrics': compare(data['periodSummary'], summary(official_previous), verified=verified_metrics),
        'available': verified,
        'reason': '' if verified else 'Comparacao N/D: cobertura dos dois periodos ainda nao comprovada.',
    }


def _build_online_beta_payload(data: dict, client: str, advertiser_id: str = "") -> dict:
    period = (data.get("meta") or {}).get("period") or {}
    date_from = period.get("dateFrom") or ""
    date_to = period.get("dateTo") or ""
    if not date_from or not date_to:
        return {
            "enabled": False,
            "integrityBlocked": True,
            "integrityMessage": "Período do relatório offline ausente; a leitura online não foi iniciada.",
        }
    context = _fetch_dash_ads_json("/internal/dash-ads/ml-context", {"client": client})
    resolved_advertiser_id = advertiser_id or context.get("advertiser_id") or ""
    latest, integrity_message = _sales_intelligence_fetch_latest(
        client,
        resolved_advertiser_id,
        date_from,
        date_to,
    )
    if not latest:
        return {
            "enabled": False,
            "integrityBlocked": True,
            "integrityMessage": integrity_message.removeprefix(ONLINE_CACHE_PENDING_PREFIX).removeprefix(ONLINE_CACHE_INTEGRITY_PREFIX),
        }
    api_reconciliation = _fetch_dash_ads_json(
        "/internal/dash-ads/ads-api-reconciliacao",
        {
            "client": client,
            "advertiser_id": resolved_advertiser_id,
            "date_from": date_from,
            "date_to": date_to,
        },
    )
    latest_period = (((latest.get("latest") or {}).get("date_from")) or latest.get("date_from") or "", ((latest.get("latest") or {}).get("date_to")) or latest.get("date_to") or "")
    period_match = bool(date_from and date_to and api_reconciliation.get("date_from") == date_from and api_reconciliation.get("date_to") == date_to)

    api_rows_raw = api_reconciliation.get("items") or []
    api_by_code = {}
    for raw in api_rows_raw:
        if not isinstance(raw, dict):
            continue
        code = _normalize_mlb_code(raw.get("item_id") or raw.get("id"))
        if not code:
            continue
        target = api_by_code.setdefault(code, {
            "code": code,
            "title": raw.get("title") or "",
            "campaignIds": set(),
            "totalAmount": 0.0,
            "directAmount": 0.0,
            "indirectAmount": 0.0,
            "cost": 0.0,
            "clicks": 0.0,
            "prints": 0.0,
            "units": 0.0,
            "directUnits": 0.0,
            "indirectUnits": 0.0,
            "ctr": 0.0,
            "cvr": 0.0,
            "roas": 0.0,
        })
        total_amount = float(raw.get("total_amount") or 0)
        direct_amount = float(raw.get("direct_amount") or 0)
        target["campaignIds"].add(str(raw.get("campaign_id") or "").strip())
        target["totalAmount"] += total_amount
        target["directAmount"] += direct_amount
        target["indirectAmount"] += max(0.0, total_amount - direct_amount)
        target["cost"] += float(raw.get("cost") or 0)
        target["clicks"] += float(raw.get("clicks") or 0)
        target["prints"] += float(raw.get("prints") or 0)
        target["units"] += float(raw.get("units_quantity") or 0)
        target["directUnits"] += float(raw.get("direct_units_quantity") or 0)
        target["indirectUnits"] += float(raw.get("indirect_units_quantity") or 0)
    for target in api_by_code.values():
        target["campaignIds"] = ", ".join(sorted(x for x in target["campaignIds"] if x))
        target["ctr"] = (target["clicks"] / target["prints"]) if target["prints"] else 0.0
        target["cvr"] = (target["units"] / target["clicks"]) if target["clicks"] else 0.0
        target["roas"] = (target["totalAmount"] / target["cost"]) if target["cost"] else 0.0

    compare_rows = []
    for item in data.get("items", []):
        code = _normalize_mlb_code(item.get("code"))
        if not code:
            continue
        api_item = api_by_code.get(code)
        xlsx_ads_revenue = float(item.get("adsRevenue") or 0)
        xlsx_investment = float(item.get("investment") or 0)
        xlsx_clicks = float(item.get("clicks") or 0)
        xlsx_direct = float(item.get("adsDirectRevenue") or 0)
        xlsx_indirect = float(item.get("adsIndirectRevenue") or 0)
        if api_item:
            api_ads_revenue = float(api_item.get("totalAmount") or 0)
            api_investment = float(api_item.get("cost") or 0)
            api_clicks = float(api_item.get("clicks") or 0)
            revenue_delta = api_ads_revenue - xlsx_ads_revenue
            investment_delta = api_investment - xlsx_investment
            clicks_delta = api_clicks - xlsx_clicks
            ok = abs(revenue_delta) <= 1.0 and abs(investment_delta) <= 1.0 and abs(clicks_delta) <= 1.0
        else:
            api_ads_revenue = 0.0
            api_investment = 0.0
            api_clicks = 0.0
            revenue_delta = 0.0 - xlsx_ads_revenue
            investment_delta = 0.0 - xlsx_investment
            clicks_delta = 0.0 - xlsx_clicks
            ok = False
        compare_rows.append({
            "code": code,
            "sku": item.get("sku") or "",
            "title": item.get("title") or "",
            "xlsxCampaign": item.get("campaign") or "",
            "apiCampaign": (api_item or {}).get("campaignIds", ""),
            "xlsxAdsRevenue": xlsx_ads_revenue,
            "apiAdsRevenue": api_ads_revenue,
            "xlsxDirectRevenue": xlsx_direct,
            "xlsxIndirectRevenue": xlsx_indirect,
            "apiDirectRevenue": float((api_item or {}).get("directAmount") or 0),
            "apiIndirectRevenue": float((api_item or {}).get("indirectAmount") or 0),
            "xlsxInvestment": xlsx_investment,
            "apiInvestment": api_investment,
            "xlsxClicks": xlsx_clicks,
            "apiClicks": api_clicks,
            "revenueDelta": revenue_delta,
            "investmentDelta": investment_delta,
            "clicksDelta": clicks_delta,
            "status": "OK" if ok else ("Sem retorno API" if not api_item else "Divergente"),
        })
    compare_rows.sort(key=lambda item: (0 if item["status"] != "OK" else 1, -abs(item["revenueDelta"]), item["code"]))

    return {
        "enabled": True,
        "client": client,
        "advertiserId": resolved_advertiser_id,
        "context": context,
        "apiReconciliation": api_reconciliation,
        "latest": latest,
        "xlsxPeriod": {"dateFrom": date_from, "dateTo": date_to},
        "apiPeriod": {"dateFrom": api_reconciliation.get("date_from") or "", "dateTo": api_reconciliation.get("date_to") or ""},
        "cachePeriod": {"dateFrom": latest_period[0], "dateTo": latest_period[1]},
        "periodMatch": period_match,
        "items": compare_rows,
        "summary": {
            "totalItems": len(compare_rows),
            "matchedItems": len([item for item in compare_rows if item["status"] == "OK"]),
            "divergentItems": len([item for item in compare_rows if item["status"] == "Divergente"]),
            "missingItems": len([item for item in compare_rows if item["status"] == "Sem retorno API"]),
        },
    }


def _current_user(handler):
    """Retorna (user_row, session_token) ou (None, None)."""
    cookies = _get_cookies(handler)
    token = cookies.get(auth.SESSION_COOKIE)
    if not token:
        return None, None
    sess = db.get_session(token)
    if not sess:
        return None, None
    is_admin_impersonation = bool(sess["impersonated_by_admin"])
    if is_admin_impersonation and (time.time() - int(sess["created_at"] or 0)) > ADMIN_IMPERSONATION_MAX_AGE:
        db.delete_session(token)
        return None, None
    if not is_admin_impersonation and auth.session_expired(sess["last_seen"]):
        db.delete_session(token)
        return None, None
    user = db.get_user_by_id(sess["user_id"])
    if not is_admin_impersonation and not auth.user_can_use_offline(user):
        return None, None
    db.touch_session(token)
    return user, token


def _offline_only_user(user) -> bool:
    return bool(user and (user["access_origin"] == "self_service" or not auth.user_is_active(user)))


def _verified_eduzz_checkout_url(url_key: str = "EDUZZ_CHECKOUT_URL", proof_key: str = "EDUZZ_CHECKOUT_OFFER_VERIFIED") -> str:
    """Fail closed until the exact product offer is verified and configured."""
    if os.environ.get(proof_key, "").strip() != "1":
        return ""
    candidate = os.environ.get(url_key, "").strip()
    try:
        parsed = urlparse(candidate)
        if (
            parsed.scheme != "https"
            or parsed.hostname not in ("sun.eduzz.com", "chk.eduzz.com")
            or parsed.port not in (None, 443)
            or parsed.username or parsed.password or parsed.fragment
            or not parsed.path.strip("/") or parsed.path.startswith("//")
        ):
            return ""
    except ValueError:
        return ""
    return candidate


def _online_only_path(path: str) -> bool:
    return (
        path == "/online" or path.startswith("/online/")
        or path == "/contas" or path.startswith("/contas/")
        or path == "/ml-link" or path.startswith("/ml-link/")
        or path in ("/inteligencia-vendas", "/inteligencia-vendas/", "/teste", "/teste/", "/beta/authorize", "/agent-ml/authorize", "/agent-ml/accounts")
        or path.startswith("/api/inteligencia/")
        or path.startswith("/api/promotions")
        or path in ("/api/finance-profile", "/api/governance/summary")
    )


def _block_offline_only_route(handler, path: str) -> bool:
    if not _online_only_path(path):
        return False
    user, _ = _current_user(handler)
    if not _offline_only_user(user):
        return False
    if path.startswith("/api/"):
        _send_json(handler, {"ok": False, "error": "assinatura_online_necessaria"}, 403)
    elif path == "/online" and handler.command == "GET" and auth.user_can_use_offline(user):
        previous_eduzz_customer = user["access_origin"] in ("eduzz", "manual_promoted_eduzz")
        checkout_url = (
            _verified_eduzz_checkout_url("EDUZZ_REACTIVATION_CHECKOUT_URL", "EDUZZ_REACTIVATION_OFFER_VERIFIED")
            if previous_eduzz_customer else _verified_eduzz_checkout_url()
        )
        _send_html(handler, templates.render_online_subscription_choice(
            user["access_origin"],
            checkout_url,
            not previous_eduzz_customer and os.environ.get("EDUZZ_SEVEN_DAY_TRIAL_VERIFIED", "").strip() == "1",
        ), 403)
    else:
        _send_html(handler, templates.render_error_page("O modo online nao esta liberado para esta conta. O modo offline continua disponivel."), 403)
    return True


def _current_ml_account(user, token):
    links = db.list_active_ml_links_for_user(user["id"])
    session = db.get_session(token) if token else None
    selected_id = session["selected_ml_account_id"] if session else None
    link = db.get_active_ml_link_for_user(user["id"], selected_id)
    return link, links, selected_id


def _safe_return_to(value: str, fallback: str = "/") -> str:
    value = (value or "").strip()
    if not value.startswith("/") or value.startswith("//"):
        return fallback
    return value


def _current_admin(handler):
    cookies = _get_cookies(handler)
    token = cookies.get(auth.ADMIN_COOKIE)
    return auth.get_admin_session(token), token


def _current_demo_account(handler):
    """Returns the selected account from the signed transient Demo cookie.

    This deliberately does not create a user session or mutate an account row.
    A malformed or stale cookie is reported separately so the caller can fail
    closed instead of falling back to a real dashboard.
    """
    token = _get_cookies(handler).get(auth.DEMO_COOKIE)
    if not token:
        return None, False
    context = auth.get_demo_context(token)
    if not context:
        return None, True
    return db.get_active_ml_account_by_id(context["account_id"]), True


def _beta_access_allowed(user) -> bool:
    if not user or not auth.user_is_active(user):
        return False
    beta_enabled = user["beta_enabled"] if "beta_enabled" in user.keys() else None
    if beta_enabled is not None:
        return bool(beta_enabled)
    return beta_config.email_allowed(user["email"])


def _sales_access_allowed(user) -> bool:
    if not user:
        return False
    if "sales_enabled" not in user.keys():
        return True
    value = user["sales_enabled"]
    if value is None:
        return True
    return bool(value)


def _render_sales_intelligence() -> str:
    if not SALES_INTELLIGENCE_HTML.exists():
        raise FileNotFoundError(f"Arquivo nao encontrado: {SALES_INTELLIGENCE_HTML}")
    return SALES_INTELLIGENCE_HTML.read_text(encoding="utf-8", errors="replace")


def _sales_intelligence_default_period(now: datetime | None = None) -> dict:
    current = (now or datetime.now(ONLINE_TZ)).date()
    yesterday = current - timedelta(days=1)
    start = current - timedelta(days=90)
    return {
        "mode": "bootstrap",
        "dateFrom": start.isoformat(),
        "dateTo": yesterday.isoformat(),
        "label": "Ultimos 90 dias fechados",
    }


def _sales_intelligence_period_from_payload(latest_payload: dict) -> dict | None:
    if not isinstance(latest_payload, dict) or not latest_payload.get("ok"):
        return None
    latest = latest_payload.get("latest") if isinstance(latest_payload.get("latest"), dict) else {}
    ads = latest_payload.get("ads") if isinstance(latest_payload.get("ads"), dict) else {}
    sales = latest_payload.get("sales") if isinstance(latest_payload.get("sales"), dict) else {}
    date_from = str(
        latest.get("date_from")
        or sales.get("date_from")
        or ads.get("date_from")
        or ""
    ).strip()
    date_to = str(
        latest.get("date_to")
        or sales.get("date_to")
        or ads.get("date_to")
        or ""
    ).strip()
    try:
        if not date_from or not date_to:
            return None
        start = date.fromisoformat(date_from)
        end = date.fromisoformat(date_to)
    except ValueError:
        return None
    if start > end:
        return None
    return {
        "mode": "bootstrap",
        "dateFrom": start.isoformat(),
        "dateTo": end.isoformat(),
        "label": "Cobertura atual do cache online",
    }


def _sales_intelligence_parse_dt(value: str) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    normalized = text.replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(normalized)
    except ValueError:
        return None


def _online_cache_status_words(payload: dict) -> set[str]:
    """Normaliza somente estados operacionais, sem expor detalhes do cache."""
    values = []
    for raw in (payload.get("status"), payload.get("background_refresh")):
        if isinstance(raw, dict):
            values.extend(raw.get(key) for key in ("status", "state", "error", "reason"))
        else:
            values.append(raw)
    return {
        str(value).strip().lower()
        for value in values
        if str(value or "").strip()
    }


def _online_cache_is_terminal(payload: dict, contract: dict | None = None) -> bool:
    state = str((contract or {}).get("state") or "").strip().lower()
    if state in {"error", "failed", "blocked", "terminal"}:
        return True
    terminal_markers = (
        "error", "failed", "blocked", "terminal", "nao_encontrado",
        "not_found", "cancelled", "canceled", "invalid",
    )
    return any(
        any(marker in word for marker in terminal_markers)
        for word in _online_cache_status_words(payload)
    )


def _online_cache_is_running(payload: dict) -> bool:
    return any(word in {"running", "queued", "pending", "repair_pending"} for word in _online_cache_status_words(payload))


def _online_cache_zero(value) -> bool:
    if isinstance(value, (list, tuple, set, dict)):
        return len(value) == 0
    if value is None or value == "":
        return False
    return _number(value) == 0


def _online_cache_coverage_errors(coverage: dict):
    """Aceita o nome novo e o alias legado emitidos pelo contrato do agente."""
    if "errors" in coverage:
        return coverage.get("errors")
    return coverage.get("source_errors")


def _online_cache_coverage_text(contract: dict) -> str:
    parts = []
    for source, label in (("sales", "vendas"), ("ads", "Ads")):
        coverage = contract.get(source) if isinstance(contract.get(source), dict) else {}
        expected = coverage.get("expected_item_days")
        persisted = coverage.get("persisted_item_days")
        missing = coverage.get("missing_item_days")
        if expected is None or persisted is None or missing is None:
            parts.append(f"{label}: recibo de cobertura ausente")
            continue
        parts.append(
            f"{label}: {int(_number(persisted))}/{int(_number(expected))} fatos persistidos; "
            f"faltam {int(_number(missing))}"
        )
    return " | ".join(parts)


def _governance_receipt_mentions_source_file(files, source_file: str) -> bool:
    """Aceita caminho relativo ou absoluto sem aceitar outro registro central."""
    if not isinstance(files, list) or not source_file:
        return False
    normalized_source = source_file.replace("\\", "/").lower()
    return any(
        str(value or "").replace("\\", "/").lower().endswith(normalized_source)
        for value in files
    )


def _online_cache_integrity_state(
    payload: dict,
    client: str,
    advertiser_id: str,
    date_from: str,
    date_to: str,
) -> dict:
    """Aplica a regra central antes que qualquer KPI financeiro seja calculado.

    O Dash não tenta inferir completude a partir das linhas disponíveis. A única
    fonte confiável é o contrato emitido pelo agente para a mesma conta e janela.
    """
    latest = payload.get("latest") if isinstance(payload.get("latest"), dict) else {}
    ads = payload.get("ads") if isinstance(payload.get("ads"), dict) else {}
    sales = payload.get("sales") if isinstance(payload.get("sales"), dict) else {}
    latest_from = str(latest.get("date_from") or ads.get("date_from") or sales.get("date_from") or "").strip()
    latest_to = str(latest.get("date_to") or ads.get("date_to") or sales.get("date_to") or "").strip()
    requested_from = str(date_from or latest_from or "").strip()
    requested_to = str(date_to or latest_to or "").strip()
    period_label = f"Período solicitado: {requested_from or 'sem data'} a {requested_to or 'sem data'}"
    contract = payload.get("integrity_contract") if isinstance(payload.get("integrity_contract"), dict) else None
    terminal = _online_cache_is_terminal(payload, contract)

    def result(state: str, reason: str, *, pending: bool = False) -> dict:
        coverage = _online_cache_coverage_text(contract) if contract else "recibo de cobertura ausente"
        message = (
            f"{period_label}. Dados financeiros não foram exibidos. {reason}. "
            f"Estado da reparação: {state}. Cobertura: {coverage}."
        )
        return {
            "ready": False,
            "pending": pending and not terminal,
            "terminal": terminal,
            "message": message,
        }

    central_rule_result = _load_snapshot_completeness_governance_rule()
    if not central_rule_result.get("ok"):
        return result(
            "blocked",
            f"A consulta da regra central falhou: {central_rule_result.get('reason') or 'motivo não informado'}",
        )
    central_rule = central_rule_result.get("rule") if isinstance(central_rule_result.get("rule"), dict) else {}

    # Sem contrato não há prova suficiente para abrir uma tabela financeira.
    # Se ainda não existe janela alguma, a primeira coleta pode ser iniciada;
    # se já há cache antigo, bloquear evita reutilização silenciosa.
    if not contract:
        if not latest_from and not latest_to and not terminal:
            return result("repair_pending", "Contrato de integridade ainda não foi emitido", pending=True)
        return result("blocked", "Contrato de integridade ausente ou não confiável")

    state = str(contract.get("state") or "").strip().lower()
    if state == "repair_pending":
        return result("repair_pending", "A cobertura exata ainda está em reparação", pending=True)
    if state != "complete":
        return result(state or "blocked", "O contrato de integridade não confirmou a janela")

    reasons = []
    if contract.get("rule_id") != DASH_ADS_SNAPSHOT_COMPLETENESS_RULE_ID:
        reasons.append("regra de integridade divergente")
    if contract.get("complete") is not True:
        reasons.append("contrato não confirmou completude")
    if contract.get("fail_closed") is not True:
        reasons.append("contrato não está em modo fail-closed")
    if "errors" not in contract or not _online_cache_zero(contract.get("errors")):
        reasons.append("contrato reportou erro de integridade")
    governance = contract.get("governance") if isinstance(contract.get("governance"), dict) else {}
    receipt_version = governance.get("receipt_version")
    if receipt_version == 2:
        receipt_hash = str(governance.get("rule_sha256") or "").strip()
        current_hash = str(central_rule.get("rule_sha256") or "").strip()
        governance_hash_matches = bool(
            re.fullmatch(r"[0-9a-f]{64}", receipt_hash)
            and re.fullmatch(r"[0-9a-f]{64}", current_hash)
            and secrets.compare_digest(receipt_hash, current_hash)
        )
    elif receipt_version is None:
        # Legacy receipts remain strict until an explicit audited revalidation.
        receipt_hash = str(governance.get("bundle_sha256") or "").strip()
        current_hash = str(central_rule.get("bundle_sha256") or "").strip()
        governance_hash_matches = bool(
            receipt_hash and current_hash
            and secrets.compare_digest(receipt_hash, current_hash)
        )
    else:
        governance_hash_matches = False
    if (
        governance.get("rule_id") != central_rule.get("id")
        or governance.get("classification") != central_rule.get("classification")
        or governance.get("active") is not True
        or governance.get("source") != "agent_bundle"
        or governance.get("source_file") != central_rule.get("source_file")
        or governance.get("status") != central_rule.get("status")
        or governance.get("implementation_status") != central_rule.get("implementation_status")
        or not isinstance(governance.get("consulted_files"), list)
        or not _governance_receipt_mentions_source_file(
            governance.get("consulted_files"), str(central_rule.get("source_file") or "")
        )
        or not governance_hash_matches
        or not str(governance.get("loaded_at") or "").strip()
    ):
        reasons.append("recibo da regra central não foi comprovado")
    requested = contract.get("requested_period") if isinstance(contract.get("requested_period"), dict) else {}
    if (
        str(requested.get("date_from") or "").strip() != requested_from
        or str(requested.get("date_to") or "").strip() != requested_to
    ):
        reasons.append("contrato não corresponde ao período solicitado")
    identity = contract.get("identity") if isinstance(contract.get("identity"), dict) else {}
    if str(identity.get("client_id") or "").strip() != str(client or "").strip():
        reasons.append("identidade da conta não corresponde ao cliente selecionado")
    if not str(identity.get("advertiser_id") or "").strip() or not str(identity.get("seller_id") or "").strip():
        reasons.append("identidade de Ads/vendedor não foi comprovada")
    if advertiser_id and str(identity.get("advertiser_id") or "").strip() != str(advertiser_id).strip():
        reasons.append("identidade do anunciante não corresponde à conta vinculada")
    if payload.get("period_cache_hit") is not True:
        reasons.append("cache não confirmou a janela exata")
    if payload.get("period_cache_complete") is not True:
        reasons.append("cache do período não está completo")
    if latest.get("sales") is not None and not isinstance(latest.get("sales"), dict):
        reasons.append("estado de vendas inválido")
    latest_sales = latest.get("sales") if isinstance(latest.get("sales"), dict) else {}
    if latest_sales.get("complete") is not True:
        reasons.append("vendas não estão completas")
    for source, label in (("sales", "vendas"), ("ads", "Ads")):
        coverage = contract.get(source) if isinstance(contract.get(source), dict) else {}
        universe = contract.get("universe") if isinstance(contract.get("universe"), dict) else {}
        universe_source = universe.get(source) if isinstance(universe.get(source), dict) else {}
        if coverage.get("complete") is not True or universe_source.get("complete") is not True:
            reasons.append(f"cobertura de {label} não foi comprovada")
        required = ("expected_item_days", "persisted_item_days", "missing_item_days", "missing_items")
        if any(key not in coverage for key in required) or not (
            "errors" in coverage or "source_errors" in coverage
        ):
            reasons.append(f"recibo de cobertura de {label} incompleto")
        elif (
            _number(coverage.get("expected_item_days")) != _number(coverage.get("persisted_item_days"))
            or not _online_cache_zero(coverage.get("missing_item_days"))
            or not _online_cache_zero(coverage.get("missing_items"))
            or not _online_cache_zero(_online_cache_coverage_errors(coverage))
        ):
            reasons.append(f"há lacuna de {label} no período")
    universe = contract.get("universe") if isinstance(contract.get("universe"), dict) else {}
    if universe.get("complete") is not True:
        reasons.append("universo de itens não está completo")
    for source_payload in (ads, sales):
        coverage = source_payload.get("coverage") if isinstance(source_payload.get("coverage"), dict) else {}
        if source_payload.get("complete") is False or coverage.get("complete") is False:
            reasons.append("fonte marcou cobertura parcial")
    for label, source in (("cache", latest), ("Ads", ads), ("vendas", sales)):
        source_from = str(source.get("date_from") or "").strip()
        source_to = str(source.get("date_to") or "").strip()
        if source_from != requested_from or source_to != requested_to:
            reasons.append(f"janela de {label} diverge do período solicitado")

    if reasons:
        return result("blocked", "; ".join(dict.fromkeys(reasons)))
    return {"ready": True, "pending": False, "terminal": False, "message": ""}


def _dash_ads_operational_matches_committed(payload: dict, committed: dict) -> bool:
    """Certify operational values only when every financial row matches the commit."""
    if not all(isinstance(source.get(section), dict)
               for source in (payload, committed) for section in ("sales", "ads")):
        return False
    operational_sales = payload["sales"].get("items")
    committed_sales = committed["sales"].get("items")
    operational_ads = payload["ads"].get("items")
    committed_ads = committed["ads"].get("items")
    if not all((isinstance(operational_sales, dict), isinstance(committed_sales, dict),
                isinstance(operational_ads, list), isinstance(committed_ads, list))):
        return False

    def sales_signature(rows):
        signature = {}
        for code, row in rows.items():
            item_id = _normalize_mlb_code(code)
            if not item_id or not isinstance(row, dict) or item_id in signature:
                return None
            values = tuple(round(_number(row.get(field)), 4) for field in
                ("orders_count", "units_total", "revenue_total"))
            if values != (0, 0, 0):
                signature[item_id] = values
        return signature

    operational_sales_signature = sales_signature(operational_sales)
    committed_sales_signature = sales_signature(committed_sales)
    if (operational_sales_signature is None or committed_sales_signature is None
            or operational_sales_signature != committed_sales_signature):
        return False

    fields = ("prints", "clicks", "cost", "total_amount", "direct_amount",
              "indirect_amount", "units_quantity")

    def ads_signature(rows):
        grouped = {}
        for row in rows:
            if not isinstance(row, dict):
                return None
            code = _normalize_mlb_code(row.get("item_id") or row.get("id"))
            if not code:
                return None
            key = (code, str(row.get("campaign_id") or "").strip())
            totals = grouped.setdefault(key, [0.0] * len(fields))
            for index, field in enumerate(fields):
                totals[index] += _number(row.get(field))
        return {key: tuple(round(value, 4) for value in totals)
                for key, totals in grouped.items()}

    operational_ads_signature = ads_signature(operational_ads)
    committed_ads_signature = ads_signature(committed_ads)
    return (operational_ads_signature is not None and committed_ads_signature is not None
            and operational_ads_signature == committed_ads_signature)


def _dash_ads_fetch_operational_latest(client: str, advertiser_id: str, date_from: str, date_to: str) -> tuple[dict | None, str]:
    """Main Ads may display explicitly partial data, never another account/window."""
    payload = _fetch_dash_ads_json("/internal/dash-ads/operational-cache", {
        "client": client, "advertiser_id": advertiser_id, "date_from": date_from, "date_to": date_to,
    })
    if not payload.get("ok"):
        error = str(payload.get("error") or "").lower()
        if error in ("agent_timeout", "timeouterror", "timeout", "readtimeout") or "timed out" in str(payload.get("message") or "").lower():
            return None, "A consulta ao cache operacional do agente excedeu o tempo limite. A integridade desta janela não foi confirmada; tente novamente."
        if error == "urlerror" and "timed out" in str(payload.get("reason") or "").lower():
            return None, "A consulta ao cache operacional do agente excedeu o tempo limite. A integridade desta janela não foi confirmada; tente novamente."
        if error == "agent_response_too_large":
            return None, "A resposta do cache operacional excedeu o limite de leitura. A integridade desta janela não foi confirmada."
        if payload.get("http_status") in (502, 503, 504):
            return None, "O agente não respondeu à consulta do cache operacional. A integridade desta janela não foi confirmada; tente novamente."
        return None, "Ainda não há dados operacionais disponíveis no cache desta conta e período."
    # O agente entrega diretamente o snapshot certificado quando a janela exata
    # já está pronta. Nunca aceita esse formato sem a prova de integridade.
    if payload.get("operational_partial") is None:
        integrity = _online_cache_integrity_state(payload, client, advertiser_id, date_from, date_to)
        if integrity["ready"]:
            return payload, ""
        return None, ONLINE_CACHE_INTEGRITY_PREFIX + integrity["message"]
    if payload.get("client_id") != client or payload.get("operational_partial") is not True:
        return None, "A identificação do cache operacional não corresponde à conta solicitada."
    for key in ("latest", "ads", "sales"):
        source = payload.get(key) or {}
        if (source.get("client_id") != client or source.get("date_from") != date_from
                or source.get("date_to") != date_to
                or (advertiser_id and str(source.get("advertiser_id") or "") != advertiser_id)):
            return None, "A conta ou o período do cache operacional não corresponde à consulta."
    committed = payload.get("committed_period")
    if isinstance(committed, dict):
        integrity = _online_cache_integrity_state(committed, client, advertiser_id, date_from, date_to)
        if integrity["ready"]:
            # Keep operational product metadata and table values intact.
            # The exact committed contract certifies the daily chart and may
            # also carry a fresher advertising status for the same immutable
            # row.  Copy only that status: financial values and product
            # metadata continue coming from the operational cache.
            operational_ads = payload.get("ads") if isinstance(payload.get("ads"), dict) else {}
            committed_ads = committed.get("ads") if isinstance(committed.get("ads"), dict) else {}
            operational_rows = operational_ads.get("items") if isinstance(operational_ads.get("items"), list) else []
            committed_rows = committed_ads.get("items") if isinstance(committed_ads.get("items"), list) else []
            if operational_rows and committed_rows:
                statuses_by_key = {}

                def status_key(row):
                    return (
                        _normalize_mlb_code(row.get("item_id") or row.get("id")),
                        str(row.get("campaign_id") or "").strip(),
                    )

                for row in committed_rows:
                    if not isinstance(row, dict):
                        continue
                    status = str(row.get("status") or "").strip()
                    if status:
                        statuses_by_key.setdefault(status_key(row), []).append(status)
                merged_rows = []
                for row in operational_rows:
                    if not isinstance(row, dict) or str(row.get("status") or "").strip():
                        merged_rows.append(row)
                        continue
                    candidates = statuses_by_key.get(status_key(row)) or []
                    if candidates:
                        merged_rows.append({**row, "status": candidates.pop(0)})
                    else:
                        merged_rows.append(row)
                payload = {
                    **payload,
                    "ads": {**operational_ads, "items": merged_rows},
                }
            if _dash_ads_operational_matches_committed(payload, committed):
                latest = payload.get("latest") if isinstance(payload.get("latest"), dict) else {}
                sales_state = latest.get("sales") if isinstance(latest.get("sales"), dict) else {}
                payload = {
                    **payload,
                    "operational_partial": False,
                    "latest": {**latest, "sales": {**sales_state, "complete": True}},
                }
            return {**payload, "chart_period_verified": True}, ""
    return payload, ""


def _sales_intelligence_fetch_latest(client: str, advertiser_id: str, date_from: str, date_to: str) -> tuple[dict | None, str]:
    params = {"client": client, "advertiser_id": advertiser_id, "date_from": date_from, "date_to": date_to}
    latest_payload = _fetch_dash_ads_json("/internal/dash-ads/online-cache-latest", params)
    if not latest_payload.get("ok"):
        return None, (
            f"{ONLINE_CACHE_INTEGRITY_PREFIX}Período solicitado: {date_from or 'sem data'} a {date_to or 'sem data'}. "
            "Dados financeiros não foram exibidos porque a integridade do cache não pôde ser verificada."
        )
    integrity = _online_cache_integrity_state(
        latest_payload, client, advertiser_id, date_from, date_to
    )
    if integrity["ready"]:
        return latest_payload, ""
    if not integrity["pending"]:
        return None, ONLINE_CACHE_INTEGRITY_PREFIX + integrity["message"]

    # Solicita no máximo uma reparação por leitura. Em estado terminal não
    # dispara novo refresh e nunca cai para uma janela diferente/antiga.
    if not _online_cache_is_running(latest_payload):
        try:
            refresh_payload = _fetch_dash_ads_json("/internal/dash-ads/online-cache-refresh", params)
        except Exception:
            refresh_payload = {"ok": False, "status": "unavailable"}
        if _online_cache_is_terminal(refresh_payload):
            return None, (
                f"{ONLINE_CACHE_INTEGRITY_PREFIX}{integrity['message']} "
                "A reparação automática informou falha terminal; nenhuma nova tentativa foi iniciada."
            )
    return None, ONLINE_CACHE_PENDING_PREFIX + integrity["message"]


def _sales_intelligence_collect_item_meta(latest_payload: dict) -> dict[str, dict]:
    sales = latest_payload.get("sales") if isinstance(latest_payload.get("sales"), dict) else {}
    sales_items = sales.get("items") if isinstance(sales.get("items"), dict) else {}
    ads = latest_payload.get("ads") if isinstance(latest_payload.get("ads"), dict) else {}
    ads_rows = ads.get("items") if isinstance(ads.get("items"), list) else []
    meta: dict[str, dict] = {}
    for raw_code, raw_sale in sales_items.items():
        code = _normalize_mlb_code(raw_code)
        sale = raw_sale if isinstance(raw_sale, dict) else {}
        if not code:
            continue
        if _number(sale.get("units_total")) <= 0 and _number(sale.get("revenue_total")) <= 0:
            continue
        meta[code] = {
            "code": code,
            "sku": str(sale.get("sku") or sale.get("seller_sku") or sale.get("sellerSku") or "").strip(),
            "title": str(sale.get("title") or sale.get("item_title") or sale.get("itemTitle") or "").strip(),
            "familyId": str(sale.get("family_id") or sale.get("familyId") or "").strip(),
            "familyName": str(sale.get("family_name") or sale.get("familyName") or "").strip(),
            "userProductId": str(sale.get("user_product_id") or sale.get("userProductId") or "").strip(),
            "userProductName": str(sale.get("user_product_name") or sale.get("userProductName") or "").strip(),
            "campaignId": str(sale.get("campaign_id") or sale.get("campaignId") or "").strip(),
            "campaignName": str(
                sale.get("campaign_name")
                or sale.get("campaignName")
                or sale.get("campaign_title")
                or sale.get("campaignTitle")
                or sale.get("campaign")
                or ""
            ).strip(),
            "thumbnailUrl": str(
                sale.get("thumbnail_url")
                or sale.get("secure_thumbnail")
                or sale.get("thumbnail")
                or sale.get("picture")
                or ""
            ).strip(),
        }
    for raw in ads_rows:
        if not isinstance(raw, dict):
            continue
        code = _normalize_mlb_code(raw.get("item_id") or raw.get("id"))
        if not code or code not in meta:
            continue
        if not meta[code]["sku"]:
            meta[code]["sku"] = str(raw.get("sku") or "").strip()
        if not meta[code]["title"]:
            meta[code]["title"] = str(raw.get("title") or "").strip()
        if not meta[code]["familyId"]:
            meta[code]["familyId"] = str(raw.get("family_id") or raw.get("familyId") or "").strip()
        if not meta[code]["familyName"]:
            meta[code]["familyName"] = str(raw.get("family_name") or raw.get("familyName") or "").strip()
        if not meta[code]["userProductId"]:
            meta[code]["userProductId"] = str(raw.get("user_product_id") or raw.get("userProductId") or "").strip()
        if not meta[code]["userProductName"]:
            meta[code]["userProductName"] = str(raw.get("user_product_name") or raw.get("userProductName") or "").strip()
        if not meta[code]["campaignId"]:
            meta[code]["campaignId"] = str(raw.get("campaign_id") or raw.get("campaignId") or "").strip()
        if not meta[code]["campaignName"]:
            meta[code]["campaignName"] = str(
                raw.get("campaign_name")
                or raw.get("campaignName")
                or raw.get("campaign_title")
                or raw.get("campaignTitle")
                or raw.get("campaign")
                or ""
            ).strip()
        if not meta[code]["thumbnailUrl"]:
            meta[code]["thumbnailUrl"] = str(
                raw.get("thumbnail_url")
                or raw.get("secure_thumbnail")
                or raw.get("thumbnail")
                or raw.get("picture")
                or ""
            ).strip()
    return meta


def _sales_intelligence_collect_never_sold_listings(
    latest_payload: dict,
    coverage_start: str,
    coverage_complete: bool,
) -> list[dict]:
    """Return active monitored listings with no evidence of a sale."""
    sales = latest_payload.get("sales") if isinstance(latest_payload.get("sales"), dict) else {}
    sales_items = sales.get("items") if isinstance(sales.get("items"), dict) else {}
    ads = latest_payload.get("ads") if isinstance(latest_payload.get("ads"), dict) else {}
    ads_rows = ads.get("items") if isinstance(ads.get("items"), list) else []
    rows_by_code: dict[str, dict] = {}

    for raw in ads_rows:
        if not isinstance(raw, dict):
            continue
        code = _normalize_mlb_code(raw.get("item_id") or raw.get("id"))
        status = str(raw.get("status") or raw.get("listing_status") or "").strip().lower()
        if not code or not status.startswith(("active", "ativo")):
            continue
        sale = sales_items.get(code) if isinstance(sales_items.get(code), dict) else {}
        has_sale = (
            _number(sale.get("units_total")) > 0
            or _number(sale.get("revenue_total")) > 0
            or bool(str(sale.get("last_sale_date") or sale.get("lastSaleDate") or "").strip())
        )
        if has_sale:
            continue
        created_at = str(raw.get("date_created") or raw.get("dateCreated") or raw.get("created_at") or raw.get("createdAt") or "").strip()
        created_date = created_at[:10]
        confirmed = bool(coverage_complete and created_date and coverage_start and coverage_start <= created_date)
        rows_by_code[code] = {
            "mlb": code,
            "sku": str(raw.get("sku") or sale.get("sku") or sale.get("seller_sku") or "").strip(),
            "title": str(raw.get("title") or sale.get("title") or sale.get("item_title") or "").strip(),
            "thumbnailUrl": str(raw.get("thumbnail_url") or raw.get("secure_thumbnail") or raw.get("thumbnail") or sale.get("thumbnail_url") or sale.get("secure_thumbnail") or sale.get("thumbnail") or "").strip(),
            "dateCreated": created_date,
            "coverageStart": coverage_start,
            "coverageComplete": coverage_complete,
            "classification": "confirmed" if confirmed else "partial",
            "reason": (
                "Sem venda desde a criacao, com cobertura completa desde a criacao."
                if confirmed
                else "Sem venda na cobertura disponivel; nao confirma ausencia de vendas anterior."
            ),
        }
    return sorted(rows_by_code.values(), key=lambda row: (row["dateCreated"] or "9999-99-99", row["mlb"]))


def _sales_intelligence_chunk_item_ids(item_ids: list[str], max_items: int = 60, max_chars: int = 2500) -> list[list[str]]:
    chunks: list[list[str]] = []
    current: list[str] = []
    current_size = 0
    for item_id in item_ids:
        extra = len(item_id) + (1 if current else 0)
        if current and (len(current) >= max_items or current_size + extra > max_chars):
            chunks.append(current)
            current = []
            current_size = 0
        current.append(item_id)
        current_size += extra
    if current:
        chunks.append(current)
    return chunks


def _sales_intelligence_fetch_orders(client: str, item_ids: list[str], date_from: str, date_to: str) -> tuple[dict[str, dict], list[str]]:
    collected: dict[str, dict] = {}
    errors: list[str] = []
    for chunk in _sales_intelligence_chunk_item_ids(item_ids):
        payload = _fetch_dash_ads_json(
            "/vendas-items-detalhado",
            {
                "client": client,
                "date_from": date_from,
                "date_to": date_to,
                "items": ",".join(chunk),
            },
        )
        if isinstance(payload.get("items"), list):
            for raw in payload["items"]:
                if not isinstance(raw, dict):
                    continue
                code = _normalize_mlb_code(raw.get("item_id"))
                if code:
                    collected[code] = raw
            continue
        errors.append(str(payload.get("erro") or payload.get("message") or "falha ao consultar pedidos"))
    return collected, errors


def _sales_intelligence_fetch_daily_sales(client: str, date_from: str, date_to: str, item_ids: str = "") -> tuple[list[dict], dict, str]:
    payload = _fetch_dash_ads_json(
        "/internal/dash-ads/sales-daily",
        {
            "client": client,
            "date_from": date_from,
            "date_to": date_to,
            "item_ids": item_ids,
        },
    )
    rows = payload.get("rows") if isinstance(payload.get("rows"), list) else []
    coverage_days = payload.get("coverage_days") if isinstance(payload.get("coverage_days"), dict) else {}
    source_error = str(payload.get("erro") or payload.get("error") or "").strip()
    if payload.get("ok") is True and not source_error:
        return [row for row in rows if isinstance(row, dict)], coverage_days, ""
    return [], coverage_days, source_error or "snapshots_diarios_indisponiveis"


def _sales_intelligence_fetch_daily_visits(client: str, date_from: str, date_to: str, item_ids: str = "") -> tuple[list[dict], dict, str]:
    """Lê somente visitas diárias já persistidas pelo agente.

    Não aciona OAuth, coleta nem repara o cache durante a consulta do beta.
    A ausência de cobertura é tratada pela interface como N/D, sem afetar a
    integridade financeira de vendas e Ads.
    """
    payload = _fetch_dash_ads_json(
        "/internal/dash-ads/visits-daily",
        {
            "client": client,
            "date_from": date_from,
            "date_to": date_to,
            "item_ids": item_ids,
        },
    )
    rows = payload.get("rows") if isinstance(payload.get("rows"), list) else []
    coverage_by_item = payload.get("coverage_by_item") if isinstance(payload.get("coverage_by_item"), dict) else {}
    source_error = str(payload.get("erro") or payload.get("error") or "").strip()
    if payload.get("ok") is True and not source_error:
        return [row for row in rows if isinstance(row, dict)], coverage_by_item, ""
    return [], coverage_by_item, source_error or "visitas_diarias_indisponiveis"


def _daily_partial_snapshot_dates(coverage_days: dict) -> set[str]:
    return {
        str(snapshot_date)
        for snapshot_date, coverage in coverage_days.items()
        if isinstance(coverage, dict) and coverage.get("complete") is False
    }


def _daily_coverage_from_exact_contract(
    payload: dict,
    source: str,
    date_from: str,
    date_to: str,
) -> dict:
    """Converte a prova agregada exata em recibos diários sem inferir zeros."""
    contract = payload.get("integrity_contract") if isinstance(payload.get("integrity_contract"), dict) else {}
    period = contract.get("requested_period") if isinstance(contract.get("requested_period"), dict) else {}
    coverage = contract.get(source) if isinstance(contract.get(source), dict) else {}
    if not (
        contract.get("complete") is True
        and contract.get("state") == "complete"
        and period.get("date_from") == date_from
        and period.get("date_to") == date_to
        and coverage.get("complete") is True
        and _number(coverage.get("expected_item_days")) == _number(coverage.get("persisted_item_days"))
        and _online_cache_zero(coverage.get("missing_item_days"))
        and _online_cache_zero(coverage.get("missing_items"))
        and _online_cache_zero(_online_cache_coverage_errors(coverage))
    ):
        return {}
    start = _parse_iso_date(date_from)
    end = _parse_iso_date(date_to)
    if not start or not end or end < start:
        return {}
    result = {}
    cursor = start
    while cursor <= end:
        result[cursor.isoformat()] = {"complete": True, "source": "exact_integrity_contract"}
        cursor += timedelta(days=1)
    return result


def _daily_coverage_needs_exact_contract(coverage_days) -> bool:
    if not isinstance(coverage_days, dict) or not coverage_days:
        return True
    return all(
        isinstance(receipt, dict)
        and receipt.get("complete") is None
        and not receipt.get("error")
        and not receipt.get("erro")
        and not receipt.get("errors")
        and not receipt.get("source_errors")
        for receipt in coverage_days.values()
    )


def _daily_financial_coverage_issue(
    source_label: str,
    coverage_days,
    date_from: str,
    date_to: str,
    source_error: str = "",
) -> str:
    """Retorna o motivo fail-closed da série diária financeira, se houver.

    Linhas diárias disponíveis não provam cobertura: todo dia exato precisa do
    recibo explícito ``complete=True`` e não pode trazer erro da fonte.
    """
    if str(source_error or "").strip():
        return f"a fonte diária de {source_label} reportou erro"
    if not isinstance(coverage_days, dict) or not coverage_days:
        return f"o recibo de cobertura diária de {source_label} está ausente"
    start = _parse_iso_date(date_from)
    end = _parse_iso_date(date_to)
    if not start or not end or end < start:
        return f"a janela de cobertura diária de {source_label} é inválida"
    incomplete_dates = []
    cursor = start
    while cursor <= end:
        snapshot_date = cursor.isoformat()
        coverage = coverage_days.get(snapshot_date)
        if not isinstance(coverage, dict) or coverage.get("complete") is not True:
            incomplete_dates.append(snapshot_date)
        else:
            nested_errors = coverage.get("errors")
            legacy_errors = coverage.get("source_errors")
            if (
                str(coverage.get("error") or coverage.get("erro") or "").strip()
                or bool(nested_errors)
                or bool(legacy_errors)
            ):
                incomplete_dates.append(snapshot_date)
        cursor += timedelta(days=1)
    if incomplete_dates:
        return (
            f"a cobertura diária de {source_label} não foi comprovada em "
            f"{', '.join(incomplete_dates)}"
        )
    return ""


def _sales_intelligence_fetch_daily_ads(client: str, date_from: str, date_to: str, item_ids: str = "") -> tuple[list[dict], dict, str]:
    payload = _fetch_dash_ads_json(
        "/internal/dash-ads/ads-daily",
        {
            "client": client,
            "date_from": date_from,
            "date_to": date_to,
            "item_ids": item_ids,
        },
    )
    rows = payload.get("rows") if isinstance(payload.get("rows"), list) else []
    coverage_days = payload.get("coverage_days") if isinstance(payload.get("coverage_days"), dict) else {}
    source_error = str(payload.get("erro") or payload.get("error") or "").strip()
    if payload.get("ok") is True and not source_error:
        return [row for row in rows if isinstance(row, dict)], coverage_days, ""
    return [], coverage_days, source_error or "snapshots_diarios_ads_indisponiveis"


def _build_sales_intelligence_memory_data(user, link) -> tuple[dict | None, str]:
    client_id = str(link["client_id"] or "").strip()
    if not client_id:
        return None, "Conta Mercado Livre vinculada sem client_id ativo."
    advertiser_id = str(link["advertiser_id"] or "").strip()
    period = _sales_intelligence_default_period()
    latest_payload, message = _sales_intelligence_fetch_latest(
        client_id,
        advertiser_id,
        period["dateFrom"],
        period["dateTo"],
    )
    if not latest_payload:
        return None, message

    actual_period = _sales_intelligence_period_from_payload(latest_payload) or period
    fallback_info = latest_payload.get("fallback") if isinstance(latest_payload.get("fallback"), dict) else {}
    is_fallback = fallback_info.get("reason") == "latest_complete_7d"

    sales = latest_payload.get("sales") if isinstance(latest_payload.get("sales"), dict) else {}
    sales_items = sales.get("items") if isinstance(sales.get("items"), dict) else {}
    item_meta = _sales_intelligence_collect_item_meta(latest_payload)
    never_sold_listings = _sales_intelligence_collect_never_sold_listings(
        latest_payload,
        actual_period["dateFrom"],
        bool(sales.get("complete")) and latest_payload.get("period_cache_complete") is not False,
    )
    daily_result = _sales_intelligence_fetch_daily_sales(
        client_id,
        actual_period["dateFrom"],
        actual_period["dateTo"],
    )
    if len(daily_result) == 2:
        daily_rows, daily_error = daily_result
        daily_coverage_days = {}
    else:
        daily_rows, daily_coverage_days, daily_error = daily_result
    if daily_error:
        daily_rows = []
    persisted_daily_rows = list(daily_rows)
    partial_daily_dates = _daily_partial_snapshot_dates(daily_coverage_days)
    if partial_daily_dates:
        return None, (
            f"{ONLINE_CACHE_INTEGRITY_PREFIX}Período solicitado: {actual_period['dateFrom']} a {actual_period['dateTo']}. "
            "Dados financeiros não foram exibidos. A fonte de snapshots diários reportou cobertura parcial "
            f"em {', '.join(sorted(partial_daily_dates))}. Estado da reparação: blocked."
        )
    if not item_meta and not daily_rows:
        if daily_error:
            return None, (
                "Nao foi possivel ler os snapshots diarios de vendas agora. "
                "A coleta continua em segundo plano; tente novamente em alguns minutos. "
                f"Detalhe tecnico: {daily_error}."
            )
        return {
            "clientName": link["official_store"] or link["nickname"] or client_id or (user["name"] or user["email"]),
            "pageSubtitle": "Leitura online beta da conta vinculada. Nenhuma venda encontrada na janela carregada.",
            "onlineNotice": "Base online sem vendas no periodo carregado. O upload manual continua disponivel para validacao historica.",
            "sales": [],
            "imports": [],
            "events": [],
            "reportWindow": "7d" if is_fallback else "30d",
            "profitWindow": "30d",
            "globalSearchScope": "code",
            "globalSearch": "",
            "noSalesRejected": {},
            "neverSoldListings": never_sold_listings,
        }, ""
    if not daily_rows and item_meta and not persisted_daily_rows:
        for code, meta in item_meta.items():
            sale = sales_items.get(code) if isinstance(sales_items.get(code), dict) else {}
            qty = max(0, int(_number(sale.get("units_total"))))
            gross = _number(sale.get("revenue_total"))
            if qty <= 0 and gross <= 0:
                continue
            raw_date = str(sale.get("last_sale_date") or "").strip()
            snapshot_date = raw_date[:10] if len(raw_date) >= 10 else actual_period["dateTo"]
            daily_rows.append({
                "item_id": code,
                "snapshot_date": snapshot_date,
                "orders_count": max(0, int(_number(sale.get("orders_count")))),
                "units_total": qty,
                "revenue_total": gross,
                "fallback_aggregate": True,
                "sku": str(meta.get("sku") or code).strip(),
                "title": str(meta.get("title") or "").strip(),
                "family_id": str(meta.get("familyId") or "").strip(),
                "family_name": str(meta.get("familyName") or "").strip(),
                "user_product_id": str(meta.get("userProductId") or "").strip(),
                "user_product_name": str(meta.get("userProductName") or "").strip(),
                "campaign_id": str(meta.get("campaignId") or "").strip(),
                "campaign_name": str(meta.get("campaignName") or "").strip(),
                "thumbnail_url": str(meta.get("thumbnailUrl") or "").strip(),
            })
    sales_rows = []
    import_id = f"online:{client_id}:{actual_period['dateFrom']}:{actual_period['dateTo']}"
    row_number = 0
    for daily in daily_rows:
        code = _normalize_mlb_code(daily.get("item_id"))
        if not code:
            continue
        meta = item_meta.get(code) or {"sku": "", "title": ""}
        row_number += 1
        qty = max(0, int(_number(daily.get("units_total"))))
        orders_count = max(0, int(_number(daily.get("orders_count"))))
        gross = _number(daily.get("revenue_total"))
        unit_price = gross / qty if qty else 0
        snapshot_date = str(daily.get("snapshot_date") or "").strip()
        date_value = f"{snapshot_date}T12:00:00-03:00" if snapshot_date else ""
        month = snapshot_date[:7] if len(snapshot_date) >= 7 else ""
        sale_number = f"daily:{snapshot_date}:{code}"
        title = str(meta.get("title") or "").strip()
        sku = str(meta.get("sku") or code).strip()
        dedupe_parts = [sale_number, date_value, sku, code, str(qty), f"{unit_price:.2f}", f"{gross:.2f}"]
        sales_rows.append({
            "dedupeKey": "|".join(dedupe_parts),
            "importId": import_id,
            "fileName": f"OAuth Mercado Livre - {client_id}",
            "rowNumber": row_number,
            "client": link["official_store"] or link["nickname"] or client_id or (user["name"] or user["email"]),
            "channel": "Mercado Livre",
            "saleNumber": sale_number,
            "ordersCount": orders_count,
            "date": date_value,
            "month": month,
            "status": "paid",
            "statusDescription": "Venda online por OAuth/cache",
            "packageMulti": "",
            "isKit": "",
            "units": qty,
            "productRevenue": gross,
            "unitPrice": unit_price,
            "total": gross,
            "buyerPriceIncrease": _number(daily.get("buyer_price_increase") or daily.get("buyerPriceIncrease")),
            "sellingFee": _number(daily.get("selling_fee") or daily.get("sellingFee")),
            "installmentFee": _number(daily.get("installment_fee") or daily.get("installmentFee")),
            "shippingRevenue": _number(daily.get("shipping_revenue") or daily.get("shippingRevenue")),
            "shippingFee": _number(daily.get("shipping_fee") or daily.get("shippingFee")),
            "shippingExchangeCost": _number(daily.get("shipping_exchange_cost") or daily.get("shippingExchangeCost")),
            "shippingMeasurementCost": _number(daily.get("shipping_measurement_cost") or daily.get("shippingMeasurementCost")),
            "shippingWeightDifferenceCost": _number(daily.get("shipping_weight_difference_cost") or daily.get("shippingWeightDifferenceCost")),
            "discounts": _number(daily.get("discounts")),
            "refunds": _number(daily.get("refunds")),
            "billingMonth": month,
            "adsSale": "",
            "sku": sku,
            "mlb": code,
            "title": title,
            "familyId": str(daily.get("family_id") or meta.get("familyId") or "").strip(),
            "familyName": str(daily.get("family_name") or meta.get("familyName") or "").strip(),
            "userProductId": str(daily.get("user_product_id") or meta.get("userProductId") or "").strip(),
            "userProductName": str(daily.get("user_product_name") or meta.get("userProductName") or "").strip(),
            "campaignId": str(daily.get("campaign_id") or meta.get("campaignId") or "").strip(),
            "campaignName": str(daily.get("campaign_name") or meta.get("campaignName") or "").strip(),
            "campaign": str(daily.get("campaign_name") or meta.get("campaignName") or "").strip(),
            "thumbnailUrl": str(daily.get("thumbnail_url") or meta.get("thumbnailUrl") or "").strip(),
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
        })
    sales_rows.sort(key=lambda row: (str(row.get("date") or ""), str(row.get("saleNumber") or ""), str(row.get("mlb") or "")))
    total_units = sum(_number(row.get("units")) for row in sales_rows)
    total_revenue = sum(_number(row.get("productRevenue")) for row in sales_rows)
    imported_at = datetime.now(ONLINE_TZ).isoformat(timespec="seconds")
    client_label = link["official_store"] or link["nickname"] or client_id or (user["name"] or user["email"])
    online_notice = (
        f"Base online carregada via snapshots SQL para {client_label}. Cobertura solicitada: {period['dateFrom']} ate {period['dateTo']}."
    )
    if is_fallback:
        online_notice += (
            f" A janela mais recente ainda esta em coleta; exibindo a ultima janela completa de "
            f"{actual_period['dateFrom']} ate {actual_period['dateTo']} enquanto a solicitada segue em segundo plano."
        )
    if latest_payload.get("period_cache_complete") is False:
        coverage = sales.get("coverage") if isinstance(sales.get("coverage"), dict) else {}
        persisted = int(_number(coverage.get("sales_item_days_persisted")))
        expected = int(_number(coverage.get("item_days_expected")))
        online_notice = (
            f"Base online parcialmente materializada para {client_label}: {persisted} de {expected} "
            "item-dias ja persistidos. A coleta desta mesma janela continua em segundo plano."
        )
    if any(daily.get("fallback_aggregate") for daily in daily_rows):
        online_notice += " Fonte: cache agregado da conta usado como fallback porque os snapshots diarios ainda nao estavam disponiveis."
    else:
        online_notice += " Fonte: snapshots diarios persistidos; a abertura da pagina nao refaz a busca de pedidos no Mercado Livre."
    return {
        "clientName": client_label,
        "pageSubtitle": "Leitura online beta da conta vinculada. O upload manual continua disponivel para validacao e historico completo.",
        "onlineNotice": online_notice,
        "sales": sales_rows,
        "imports": [{
            "importId": import_id,
            "fileName": f"OAuth Mercado Livre - {client_label}",
            "periodStart": actual_period["dateFrom"],
            "periodEnd": actual_period["dateTo"],
            "rows": len(sales_rows),
            "newRows": len(sales_rows),
            "duplicateRows": 0,
            "units": total_units,
            "revenue": total_revenue,
            "status": "Online / OAuth cache bruto",
            "importedAt": imported_at,
        }],
        "events": [],
        "reportWindow": "7d" if is_fallback else "30d",
        "profitWindow": "30d",
        "globalSearchScope": "code",
        "globalSearch": "",
        "noSalesRejected": {},
        "neverSoldListings": never_sold_listings,
    }, ""


def _inject_sales_intelligence_memory_data(html_text: str, payload: dict) -> str:
    snapshot = json.dumps(payload, ensure_ascii=False).replace("<", "\\u003c")
    loader = f"""<script id="salesIntelligenceBootstrap" type="application/json">{snapshot}</script>
<script>
(function () {{
  function boot() {{
    try {{
      var node = document.getElementById('salesIntelligenceBootstrap');
      if (!node || !window.__marketplaceApp || !window.__marketplaceApp.setMemoryData) return false;
      var data = JSON.parse(node.textContent || '{{}}');
      var applyData = function () {{
        var clientInput = document.getElementById('clientName');
        if (clientInput && data.clientName) clientInput.value = data.clientName;
        var subtitle = document.getElementById('pageSubtitle');
        if (subtitle && data.pageSubtitle) subtitle.textContent = data.pageSubtitle;
        window.__marketplaceApp.setMemoryData(data);
      }};
      if (window.__marketplaceAppReady && typeof window.__marketplaceAppReady.then === 'function') {{
        window.__marketplaceAppReady.then(applyData);
      }} else {{
        applyData();
      }}
      return true;
    }} catch (err) {{
      console.error('Falha ao hidratar Inteligencia de Vendas online', err);
      return true;
    }}
  }}
  if (!boot()) {{
    var timer = setInterval(function () {{
      if (boot()) clearInterval(timer);
    }}, 120);
    setTimeout(function () {{ clearInterval(timer); }}, 8000);
  }}
}})();
</script>"""
    head, sep, tail = html_text.rpartition("</body>")
    if sep:
        return head + loader + "\n</body>" + tail
    return html_text + loader


def _sync_beta_access(user) -> bool:
    if beta_config.BETA_MODE:
        return True
    if not beta_config.bridge_enabled():
        return False
    audience = f"{beta_config.BETA_PUBLIC_URL}/internal/beta/access-sync"
    ml_accounts = db.list_active_ml_links_for_user(user["id"])
    legacy_ml_link = ml_accounts[0] if ml_accounts else None
    assertion = beta_bridge.create_assertion(
        beta_config.BETA_SHARED_AUTH_SECRET,
        user,
        legacy_ml_link,
        audience,
        ml_accounts=ml_accounts,
    )
    request = Request(
        audience,
        data=urlencode({"assertion": assertion}).encode("utf-8"),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=10) as response:
            payload = json.loads(response.read(100_000).decode("utf-8", errors="replace"))
        return response.status == 200 and payload.get("ok") is True
    except (HTTPError, URLError, TimeoutError, json.JSONDecodeError):
        return False


def _sync_beta_user_if_enabled(user_id: int) -> bool:
    if beta_config.BETA_MODE:
        return True
    user = db.get_user_by_id(user_id)
    if not user or not bool(user["beta_enabled"]):
        return True
    return _sync_beta_access(user)


# ------------------ Handler ------------------

class Handler(BaseHTTPRequestHandler):
    # silencia o log padrao verboso
    def log_message(self, format, *args):  # noqa: A002
        return

    def _intelligence_finance_context(self, require_sales=True):
        user, token = _current_user(self)
        if not user:
            _send_json(self, {"ok": False, "error": "unauthorized"}, 401)
            return None
        if require_sales and not _sales_access_allowed(user):
            _send_json(self, {"ok": False, "error": "sales_access_blocked"}, 403)
            return None
        link, _, _ = _current_ml_account(user, token)
        if not link:
            _send_json(self, {"ok": False, "error": "ml_account_not_selected"}, 404)
            return None
        return user, link

    def _get_intelligence_finance_cache(self, require_sales=True):
        context = self._intelligence_finance_context(require_sales=require_sales)
        if not context:
            return
        user, link = context
        payload = db.get_intelligence_finance_cache(user["id"], link["client_id"])
        payload.update({"ok": True, "clientId": link["client_id"]})
        _send_json(self, payload)

    def _get_intelligence_order_financials(self):
        context = self._intelligence_finance_context()
        if not context:
            return
        _, link = context
        qs = parse_qs(urlparse(self.path).query or "")
        date_from = (qs.get("date_from", [""])[0] or "").strip()
        date_to = (qs.get("date_to", [""])[0] or "").strip()
        if not date_from or not date_to:
            _send_json(self, {"ok": False, "error": "periodo_obrigatorio"}, 400)
            return
        payload = _fetch_dash_ads_json(
            "/internal/dash-ads/order-financials",
            {"client": link["client_id"], "date_from": date_from, "date_to": date_to},
        )
        _send_json(self, payload, 200 if payload.get("ok") else 502)

    def _post_intelligence_finance_cache(self, require_sales=True):
        context = self._intelligence_finance_context(require_sales=require_sales)
        if not context:
            _read_and_discard_body(self)
            return
        user, link = context
        try:
            payload = _parse_json_body(self)
            if "skuChanges" in payload:
                changes = payload["skuChanges"]
                if not isinstance(changes, list) or not 1 <= len(changes) <= 100:
                    raise ValueError("Lista de SKUs invalida.")
                clean_changes = []
                seen_skus = set()
                for change in changes:
                    if not isinstance(change, dict):
                        raise ValueError("Alteracao de SKU invalida.")
                    sku = str(change.get("sku") or "").strip()[:300]
                    cost, expected_cost = change.get("cost"), change.get("expectedCost")
                    fiscal, expected_fiscal = change.get("fiscal"), change.get("expectedFiscal")
                    partial = "fiscalPatch" in change
                    fiscal_patch = change.get("fiscalPatch") if partial else None
                    if not sku or (expected_fiscal is not None and not isinstance(expected_fiscal, dict)) or (partial and not isinstance(fiscal_patch, dict)) or (not partial and not isinstance(fiscal, dict)):
                        raise ValueError("Dados fiscais do SKU invalidos.")
                    if partial and not fiscal_patch and "cost" not in change:
                        raise ValueError("Nenhum campo alterado.")
                    if sku in seen_skus:
                        raise ValueError("SKU duplicado na alteracao.")
                    seen_skus.add(sku)
                    if len(json.dumps(fiscal_patch if partial else fiscal, ensure_ascii=True).encode("utf-8")) > 50_000:
                        raise ValueError("Dados fiscais do SKU excedem o limite permitido.")
                    for value in (cost, expected_cost):
                        if value is not None and (not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 <= value <= 1e15 or not math.isfinite(value)):
                            raise ValueError("Custo do SKU invalido.")
                    cleaned = {"sku": sku, "expectedFiscal": expected_fiscal}
                    if "cost" in change:
                        cleaned.update(cost=cost, expectedCost=expected_cost)
                    if partial:
                        cleaned["fiscalPatch"] = fiscal_patch
                    else:
                        cleaned["fiscal"] = fiscal
                    clean_changes.append(cleaned)
                saved_profile = db.update_finance_skus(user["id"], link["client_id"], clean_changes)
                _send_json(self, {"ok": True, "clientId": link["client_id"], "profile": saved_profile})
                return
            if not require_sales:
                raise ValueError("Pagina antiga de custos. Atualize o dashboard antes de salvar.")
            profile = payload.get("costProfile") or {}
            rows = payload.get("saleCosts") or []
            if not isinstance(profile, dict) or not isinstance(rows, list) or len(rows) > 10000:
                raise ValueError("Dados financeiros invalidos.")

            def number(value):
                value = float(value or 0)
                if not math.isfinite(value) or abs(value) > 1e15:
                    raise ValueError("Valor financeiro invalido.")
                return value

            def clean_map(value):
                if not isinstance(value, dict):
                    return {}
                result = {}
                for key, value in value.items():
                    key = str(key or "").strip()[:300]
                    if key:
                        result[key] = number(value)
                return result

            clean_profile = {
                "costBySku": clean_map(profile.get("costBySku")),
                "costByKey": clean_map(profile.get("costByKey")),
                "profitTaxRate": number(profile.get("profitTaxRate")),
                "flexCarrierCost": number(profile.get("flexCarrierCost")),
            }
            if "fiscalMode" in profile:
                fiscal_mode = str(profile.get("fiscalMode") or "simple").strip().lower()
                if fiscal_mode not in {"simple", "detailed"}:
                    raise ValueError("Modo fiscal invalido.")
                clean_profile["fiscalMode"] = fiscal_mode
            if "taxRegime" in profile:
                tax_regime = str(profile.get("taxRegime") or "simple").strip().lower()
                if tax_regime not in {"mei", "simple", "presumed", "real"}:
                    raise ValueError("Regime tributario invalido.")
                clean_profile["taxRegime"] = tax_regime
            for field in ("fiscalProfile", "fiscalBySku"):
                if field not in profile:
                    continue
                value = profile.get(field)
                if not isinstance(value, dict):
                    raise ValueError("Configuracao fiscal invalida.")
                encoded = json.dumps(value, ensure_ascii=True, separators=(",", ":"))
                if len(encoded.encode("utf-8")) > 500_000:
                    raise ValueError("Configuracao fiscal excede o limite permitido.")
                clean_profile[field] = json.loads(encoded)
            fields = (
                "productRevenue", "buyerPriceIncrease", "shippingRevenue", "sellingFee",
                "installmentFee", "shippingFee", "shippingExchangeCost",
                "shippingMeasurementCost", "shippingWeightDifferenceCost", "discounts", "refunds",
            )
            clean_rows = []
            for raw_row in rows:
                if not isinstance(raw_row, dict):
                    continue
                order_key = str(raw_row.get("orderKey") or raw_row.get("saleNumber") or "").strip()[:200]
                line_key = str(raw_row.get("lineKey") or raw_row.get("id") or order_key).strip()[:300]
                if not order_key or not line_key:
                    continue
                row = {
                    "orderKey": order_key, "lineKey": line_key,
                    "saleNumber": str(raw_row.get("saleNumber") or "").strip()[:200],
                    "date": str(raw_row.get("date") or "").strip()[:80],
                    "sku": str(raw_row.get("sku") or "").strip()[:300],
                    "mlb": str(raw_row.get("mlb") or "").strip()[:300],
                    "mlbu": str(raw_row.get("mlbu") or "").strip()[:300],
                    "family": str(raw_row.get("family") or "").strip()[:300],
                    "isFlex": bool(raw_row.get("isFlex")),
                    "source": str(raw_row.get("source") or "").strip()[:100],
                    "capturedAt": str(raw_row.get("capturedAt") or "").strip()[:80],
                    "raw": raw_row.get("raw") if isinstance(raw_row.get("raw"), dict) else {},
                }
                row.update({field: number(raw_row.get(field)) for field in fields})
                clean_rows.append(row)
            saved = db.upsert_intelligence_finance_cache(user["id"], link["client_id"], clean_profile, clean_rows)
            persisted = db.get_intelligence_finance_cache(user["id"], link["client_id"])
            _send_json(self, {
                "ok": True, "clientId": link["client_id"], "saved": saved,
                "profile": persisted.get("profile") or {},
            })
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            _send_json(self, {"ok": False, "error": str(exc)}, 400)
        except Exception:
            traceback.print_exc()
            _send_json(self, {"ok": False, "error": "Nao foi possivel salvar o cache financeiro."}, 500)

    # ----------- GET -----------
    def do_GET(self):
        url = urlparse(self.path)
        path = url.path
        try:
            if _block_offline_only_route(self, path):
                return
            if path == "/healthz":
                _send_json(self, {"ok": True, "revision": os.environ.get("RENDER_GIT_COMMIT", "")[:12]})
                return
            if path == "/online/consolidado/comparison-readiness":
                user, _token = _current_user(self)
                if not user:
                    _send_json(self, {"ok": False, "error": "unauthorized"}, 401, private=True)
                    return
                if beta_config.BETA_MODE and not _beta_access_allowed(user):
                    _send_json(self, {"ok": False, "error": "forbidden"}, 403, private=True)
                    return
                query = parse_qs(url.query or "", keep_blank_values=True)
                links = {int(link["id"]): link for link in db.list_active_ml_links_for_user(user["id"])}
                try:
                    if set(query) - {"period", "account_id"} or len(query.get("period", [])) > 1:
                        raise ValueError("invalid_scope")
                    selected_ids = {int(value) for value in query.get("account_id", [])} if "account_id" in query else set(links)
                    if not selected_ids or not selected_ids.issubset(links):
                        _send_json(self, {"ok": False, "error": "forbidden"}, 403, private=True)
                        return
                except ValueError:
                    _send_json(self, {"ok": False, "error": "invalid_comparison_scope"}, 400, private=True)
                    return
                period = _resolve_online_period(mode=query.get("period", ["30d"])[0], compare="previous")
                if period.get("error") or period.get("mode") not in {"7d", "15d", "30d"}:
                    _send_json(self, {"ok": False, "error": "rolling_comparison_required"}, 400, private=True)
                    return
                payload, status = _consolidated_comparison_selection([links[key] for key in sorted(selected_ids)], period)
                _send_json(self, payload, status, private=True)
                return
            if path == "/online/comparison-readiness":
                user, token = _current_user(self)
                if not user:
                    _send_json(self, {"ok": False, "error": "unauthorized"}, 401)
                    return
                if beta_config.BETA_MODE and not _beta_access_allowed(user):
                    _send_json(self, {"ok": False, "error": "beta_not_allowed"}, 403)
                    return
                query = parse_qs(url.query or "", keep_blank_values=True)
                if set(query) - {"period"} or len(query.get("period", [])) > 1:
                    _send_json(self, {"ok": False, "error": "invalid_comparison_scope"}, 400)
                    return
                link, _, _ = _current_ml_account(user, token)
                if not link or not str(link["client_id"] or "").strip():
                    _send_json(self, {"ok": False, "error": "account_required"}, 400)
                    return
                period = _resolve_online_period(mode=query.get("period", ["30d"])[0], compare="previous")
                payload, status = _certified_comparison_selection(str(link["client_id"]).strip(), period)
                _send_json(self, payload, status, private=True)
                return
            if beta_config.BETA_MODE and (path == "/admin" or path.startswith("/admin/")):
                target = beta_config.BETA_SHARED_AUTH_URL.rstrip("/") + path
                if url.query:
                    target += "?" + url.query
                _redirect(self, target)
                return
            if path == "/api/promotions":
                user, token = _current_user(self)
                if not user:
                    _send_json(self, {"ok": False, "error": "unauthorized"}, 401)
                    return
                if beta_config.BETA_MODE and not _beta_access_allowed(user):
                    _send_json(self, {"ok": False, "message": "Usuario sem acesso ao ambiente beta."}, 403)
                    return
                link, _, _ = _current_ml_account(user, token)
                item_id = _exact_mlb(parse_qs(url.query or "").get("item_id", [""])[0])
                if not link or not item_id:
                    _send_json(self, {"ok": False, "message": "Selecione uma conta e um anuncio MLB individual."}, 400)
                    return
                payload = _fetch_dash_ads_json(
                    "/internal/dash-ads/promotions",
                    {"client": (link["client_id"] or "").strip(), "item_id": item_id},
                )
                _send_json(self, payload, int(payload.get("http_status") or (200 if payload.get("ok") else 502)))
                return
            if path in ("/api/promotions/campaigns", "/api/promotions/campaign-items"):
                user, token = _current_user(self)
                if not user:
                    _send_json(self, {"ok": False, "error": "unauthorized"}, 401)
                    return
                if beta_config.BETA_MODE and not _beta_access_allowed(user):
                    _send_json(self, {"ok": False, "message": "Usuario sem acesso ao ambiente beta."}, 403)
                    return
                link, _, _ = _current_ml_account(user, token)
                if not link:
                    _send_json(self, {"ok": False, "message": "Selecione uma conta Mercado Livre."}, 400)
                    return
                params = {"client": (link["client_id"] or "").strip()}
                agent_path = "/internal/dash-ads/promotions/campaigns"
                if path.endswith("/campaign-items"):
                    query = parse_qs(url.query or "")
                    promotion_id = str(query.get("promotion_id", [""])[0] or "").strip()
                    promotion_type = str(query.get("promotion_type", [""])[0] or "").strip().upper()
                    search_after = str(query.get("search_after", [""])[0] or "").strip()
                    if not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", promotion_id) or not re.fullmatch(r"[A-Z_]{2,60}", promotion_type):
                        _send_json(self, {"ok": False, "message": "Selecione uma campanha valida da conta."}, 400)
                        return
                    if len(search_after) > 300 or any(ord(char) < 32 for char in search_after):
                        _send_json(self, {"ok": False, "message": "Cursor de campanha invalido."}, 400)
                        return
                    params.update({"promotion_id": promotion_id, "promotion_type": promotion_type})
                    if search_after:
                        params["search_after"] = search_after
                    agent_path = "/internal/dash-ads/promotions/campaign-items"
                payload = _fetch_dash_ads_json(agent_path, params)
                _send_json(self, payload, int(payload.get("http_status") or (200 if payload.get("ok") else 502)))
                return
            if path == "/api/promotions/audit":
                user, token = _current_user(self)
                if not user:
                    _send_json(self, {"ok": False, "error": "unauthorized"}, 401)
                    return
                if beta_config.BETA_MODE and not _beta_access_allowed(user):
                    _send_json(self, {"ok": False, "message": "Usuario sem acesso ao ambiente beta."}, 403)
                    return
                link, _, _ = _current_ml_account(user, token)
                if not link:
                    _send_json(self, {"ok": False, "message": "Selecione uma conta Mercado Livre."}, 400)
                    return
                rows = db.list_promotion_action_audit(user["id"], (link["client_id"] or "").strip())
                _send_json(self, {"ok": True, "entries": [dict(row) for row in rows]})
                return
            if path == "/api/governance/summary":
                user, _ = _current_user(self)
                if not user:
                    _send_json(self, {"ok": False, "error": "unauthorized"}, 401)
                    return
                payload, status = _fetch_governance_summary()
                _send_json(self, payload, status)
                return
            if path.startswith("/internal/dash-ads/"):
                self._internal_dash_ads_diagnostico(path, url)
                return
            if path in ("/eduzz/custom-delivery", "/eduzz-delivery"):
                self._eduzz_custom_delivery()
                return
            if path == "/login":
                user, _ = _current_user(self)
                if user:
                    _redirect(self, "/")
                    return
                qs = parse_qs(url.query or "")
                return_to = (qs.get("return_to", [""])[0] or "").strip()
                _send_html(self, templates.render_login(return_to=return_to))
                return
            if path == "/logout":
                _, token = _current_user(self)
                if token:
                    db.delete_session(token)
                _redirect(self, "/login", set_cookie=auth.make_clear_cookie())
                return
            if path == "/cadastrar":
                _send_html(self, templates.render_register())
                return
            if path == "/cadastro":
                _send_html(self, templates.render_self_signup())
                return
            if path == "/ativar-conta":
                signup_token = (parse_qs(url.query or "").get("token", [""])[0] or "").strip()
                _send_html(self, templates.render_self_signup_activation(signup_token, db.self_signup_token_valid(signup_token)))
                return
            if path == "/redefinir-senha":
                reset_token = (parse_qs(url.query or "").get("token", [""])[0] or "").strip()
                _send_html(self, templates.render_password_reset(reset_token, valid=db.password_reset_token_valid(reset_token)))
                return
            if path == "/internal/ml-link/intent":
                supplied = self.headers.get("X-Internal-Secret", "")
                if not ML_LINK_ATTACH_SECRET or not supplied or not secrets.compare_digest(supplied, ML_LINK_ATTACH_SECRET):
                    _send_json(self, {"ok": False}, 401)
                    return
                bridge_state = (parse_qs(url.query or "").get("bridge_state", [""])[0] or "").strip()
                row = db.get_ml_link_state(bridge_state) if bridge_state else None
                if not row or row["expires_at"] < db.now() or row["used_at"]:
                    _send_json(self, {"ok": False}, 404)
                    return
                _send_json(self, {"ok": True, "mode": row["mode"], "expected_client_id": row["expected_client_id"], "expected_ml_user_id": row["expected_ml_user_id"]})
                return
            if path == "/admin/login":
                _send_html(self, templates.render_admin_login())
                return
            if path == "/admin/logout":
                _, token = _current_admin(self)
                if token:
                    auth.destroy_admin_session(token)
                _redirect(
                    self,
                    "/admin/login",
                    set_cookie=[auth.make_admin_clear_cookie(), auth.make_demo_clear_cookie()],
                )
                return
            if path == "/admin/eduzz/connect":
                admin, _ = _current_admin(self)
                if not admin:
                    _redirect(self, "/admin/login")
                    return
                _redirect(self, eduzz_api.authorization_url())
                return
            if path == "/admin/eduzz/status":
                admin, _ = _current_admin(self)
                if not admin:
                    _send_json(self, {"ok": False, "message": "Nao autorizado"}, 401)
                    return
                _send_json(self, {"ok": True, **eduzz_api.connection_status()})
                return
            if path == "/admin/retention-preview":
                admin, _token = _current_admin(self)
                if not admin:
                    _redirect(self, "/admin/login")
                    return
                query = parse_qs(url.query or "", keep_blank_values=True)
                try:
                    if set(query) != {"account_id"} or len(query["account_id"]) != 1:
                        raise ValueError("invalid_scope")
                    account_id = int(query["account_id"][0])
                except (ValueError, KeyError):
                    _send_html(self, templates.render_error_page("Selecione uma conta vinculada válida."), 400)
                    return
                link = next((item for item in db.list_active_ml_accounts_for_admin() if item["id"] == account_id), None)
                if not link:
                    _send_html(self, templates.render_error_page("Conta vinculada indisponível."), 404)
                    return
                client = str(link["client_id"] or "").strip()
                payload = _fetch_dash_ads_json("/internal/dash-ads/retention-preview", {"client_id": client})
                try:
                    import retention_preview_ui
                    page = retention_preview_ui.render(link["official_store"] or link["nickname"] or client, client, payload)
                except (ValueError, TypeError, KeyError):
                    _send_html(self, templates.render_error_page("Prévia indisponível ou sem comprovação. Nenhum arquivo foi excluído."), 503)
                    return
                _send_html(self, page)
                return
            if path == "/oauth/eduzz/callback":
                self._eduzz_oauth_callback(url)
                return
            if path == "/beta/authorize":
                self._beta_authorize(url)
                return
            if path == "/agent-ml/authorize":
                self._agent_ml_authorize(url)
                return
            if path == "/agent-ml/accounts":
                self._agent_ml_accounts()
                return
            if path == "/beta/callback":
                self._beta_callback(url)
                return
            if path == "/admin" or path == "/admin/":
                admin, _ = _current_admin(self)
                if not admin:
                    _redirect(self, "/admin/login")
                    return
                qs = parse_qs(url.query or "")
                q = (qs.get("q", [""])[0] or "").strip()
                users = []
                for raw_user in db.list_users(q):
                    user = dict(raw_user)
                    links = db.list_active_ml_links_for_user(user["id"])
                    user["ml_links"] = [dict(link) for link in links]
                    if links:
                        link = links[0]
                        user["ml_link_label"] = (
                            link["official_store"]
                            or link["nickname"]
                            or link["client_id"]
                            or ""
                        )
                        user["ml_link_count"] = len(links)
                        user["ml_link_detail"] = " | ".join(
                            part for part in [
                                link["client_id"] or "",
                                link["ml_user_id"] or "",
                                link["advertiser_id"] or "",
                            ] if part
                        )
                    else:
                        user["ml_link_label"] = ""
                        user["ml_link_detail"] = ""
                    users.append(user)
                usage_stats = db.usage_stats_for_users(user["id"] for user in users)
                for user in users:
                    user["usage"] = usage_stats.get(user["id"], {})
                info = (qs.get("info", [""])[0] or "")
                recovery_view = _admin_integrity_recovery_view(users)
                demo_context = auth.get_demo_context(_get_cookies(self).get(auth.DEMO_COOKIE))
                _send_html(
                    self,
                    templates.render_admin_users(
                        users,
                        q,
                        info,
                        recovery_view,
                        demo_accounts=db.list_active_ml_accounts_for_admin(),
                        demo_account_id=(demo_context or {}).get("account_id"),
                    ),
                )
                return
            if path == "/":
                user, token = _current_user(self)
                if not user:
                    _redirect(self, "/login")
                    return
                if beta_config.BETA_MODE and not _beta_access_allowed(user):
                    _send_html(self, templates.render_error_page("Este usuario nao esta autorizado para o ambiente beta."), 403)
                    return
                link, links, _ = _current_ml_account(user, token)
                linked_name = ""
                if link:
                    linked_name = link["official_store"] or link["nickname"] or link["client_id"] or ""
                _send_html(
                    self,
                    templates.render_app_shell(
                        user["name"] or user["email"],
                        APP_VERSION,
                        linked_client_name=linked_name,
                        sales_enabled=_sales_access_allowed(user),
                        account_count=len(links),
                        offline_only=_offline_only_user(user),
                    ),
                )
                return
            if path == "/contas":
                user, token = _current_user(self)
                if not user:
                    _redirect(self, "/login?return_to=/contas")
                    return
                qs = parse_qs(url.query or "")
                return_to = _safe_return_to(qs.get("return_to", ["/"])[0], "/")
                _, links, selected_id = _current_ml_account(user, token)
                _send_html(self, templates.render_ml_account_selector(
                    user["name"] or user["email"], links, selected_id, return_to,
                    int(user["ml_slot_limit"] or 1),
                ))
                return
            if path in ("/inteligencia-vendas", "/inteligencia-vendas/"):
                user, token = _current_user(self)
                if not user:
                    _redirect(self, "/login?return_to=/inteligencia-vendas")
                    return
                if not _sales_access_allowed(user):
                    _send_html(self, templates.render_error_page("A Inteligencia de Vendas esta bloqueada para este cliente no painel admin."), 403)
                    return
                link, links, _ = _current_ml_account(user, token)
                if links and not link:
                    _redirect(self, "/contas?return_to=/inteligencia-vendas")
                    return
                html = _render_sales_intelligence()
                if link:
                    payload, message = _build_sales_intelligence_memory_data(user, link)
                    if payload:
                        html = _inject_sales_intelligence_memory_data(html, payload)
                    elif message.startswith(ONLINE_CACHE_PENDING_PREFIX):
                        _send_html(
                            self,
                            templates.render_online_cache_pending(
                                message[len(ONLINE_CACHE_PENDING_PREFIX):],
                            ),
                            202,
                        )
                        return
                    elif message.startswith(ONLINE_CACHE_INTEGRITY_PREFIX):
                        _send_html(
                            self,
                            templates.render_online_cache_blocked(
                                message[len(ONLINE_CACHE_INTEGRITY_PREFIX):],
                            ),
                            409,
                        )
                        return
                    elif message:
                        _send_html(self, templates.render_error_page(message), 503)
                        return
                _send_html(self, html)
                return
            if path == "/api/inteligencia/finance-cache":
                self._get_intelligence_finance_cache()
                return
            if path == "/api/finance-profile":
                self._get_intelligence_finance_cache(require_sales=False)
                return
            if path == "/api/inteligencia/order-financials":
                self._get_intelligence_order_financials()
                return
            if path == '/online/listing-observation':
                self._listing_observation_request()
                return
            if path == "/online/item-daily":
                demo_link, _demo_cookie = _current_demo_account(self)
                if demo_link is not None:
                    _send_json(self, {"ok": False, "error": "indisponivel_no_demo"}, 404)
                    return
                user, token = _current_user(self)
                if not user:
                    _send_json(self, {"ok": False, "error": "nao_autenticado"}, 401)
                    return
                if beta_config.BETA_MODE and not _beta_access_allowed(user):
                    _send_json(self, {"ok": False, "error": "nao_autorizado"}, 403)
                    return
                link, _links, _selected = _current_ml_account(user, token)
                client_id = ((link["client_id"] or "") if link else "").strip()
                qs = parse_qs(url.query or "")
                codes = sorted({_normalize_mlb_code(c) for c in (qs.get("codes", [""])[0] or "").split(",") if _normalize_mlb_code(c)})
                date_from = (qs.get("date_from", [""])[0] or "").strip()
                date_to = (qs.get("date_to", [""])[0] or "").strip()
                try:
                    valid_period = date.fromisoformat(date_from) <= date.fromisoformat(date_to)
                except ValueError:
                    valid_period = False
                if not client_id or not codes or len(codes) > _ITEM_DAILY_MAX_CODES or not valid_period:
                    _send_json(self, {"ok": False, "error": "parametros_invalidos"}, 400)
                    return
                partial = (qs.get("partial", ["1"])[0] or "1") != "0"
                if "publication_id" in qs:
                    if (set(qs) - {"codes", "date_from", "date_to", "partial", "publication_id", "days"}
                            or any(len(values) != 1 for values in qs.values())):
                        _send_json(self, {"ok": False, "error": "parametros_invalidos"}, 400, private=True)
                        return
                    try:
                        days = int(qs.get("days", [""])[0])
                    except ValueError:
                        _send_json(self, {"ok": False, "error": "parametros_invalidos"}, 400, private=True)
                        return
                    payload, status = _certified_item_daily(client_id, codes, date_from, date_to, qs["publication_id"][0], days)
                    _send_json(self, payload, status, private=True)
                    return
                _send_json(self, _item_daily_payload(client_id, codes, date_from, date_to, partial))
                return
            if path == "/online/consolidado/item-daily":
                user, _token = _current_user(self)
                if not user:
                    _send_json(self, {"ok": False, "error": "unauthorized"}, 401)
                    return
                if beta_config.BETA_MODE and not _beta_access_allowed(user):
                    _send_json(self, {"ok": False, "error": "forbidden"}, 403)
                    return
                qs = parse_qs(url.query or "")
                try:
                    account_id = int(qs.get("account_id", [""])[0])
                except ValueError:
                    _send_json(self, {"ok": False, "error": "invalid_account"}, 400)
                    return
                links = {int(link["id"]): link for link in db.list_active_ml_links_for_user(user["id"])}
                if account_id not in links:
                    _send_json(self, {"ok": False, "error": "forbidden"}, 403)
                    return
                codes = sorted({_normalize_mlb_code(code) for code in (qs.get("codes", [""])[0] or "").split(",") if _normalize_mlb_code(code)})
                start, end = qs.get("date_from", [""])[0], qs.get("date_to", [""])[0]
                try:
                    first, last = date.fromisoformat(start), date.fromisoformat(end)
                    valid_period = first <= last < datetime.now(ONLINE_TZ).date() and (last - first).days <= 89
                except ValueError:
                    valid_period = False
                if not codes or len(codes) > _ITEM_DAILY_MAX_CODES or not valid_period:
                    _send_json(self, {"ok": False, "error": "invalid_parameters"}, 400)
                    return
                if "publication_id" in qs:
                    try:
                        days = int(qs.get("days", [""])[0])
                    except ValueError:
                        _send_json(self, {"ok": False, "error": "invalid_parameters"}, 400, private=True)
                        return
                    payload, status = _certified_item_daily((links[account_id]["client_id"] or "").strip(), codes,
                                                           start, end, qs["publication_id"][0], days)
                    _send_json(self, payload, status, private=True)
                    return
                _send_json(self, _item_daily_payload((links[account_id]["client_id"] or "").strip(), codes, start, end, False))
                return
            if path == "/online/consolidado/comparison":
                user, _token = _current_user(self)
                if not user:
                    _send_json(self, {"ok": False, "error": "unauthorized"}, 401)
                    return
                if beta_config.BETA_MODE and not _beta_access_allowed(user):
                    _send_json(self, {"ok": False, "error": "forbidden"}, 403)
                    return
                qs = parse_qs(url.query or "")
                try:
                    account_id = int(qs.get("account_id", [""])[0])
                except ValueError:
                    _send_json(self, {"ok": False, "error": "invalid_account"}, 400)
                    return
                links = {int(link["id"]): link for link in db.list_active_ml_links_for_user(user["id"])}
                if account_id not in links:
                    _send_json(self, {"ok": False, "error": "forbidden"}, 403)
                    return
                mode = (qs.get("period", ["30d"])[0] or "30d").strip()
                if mode not in {"7d", "15d", "30d", "custom"}:
                    _send_json(self, {"ok": False, "error": "invalid_period"}, 400)
                    return
                period = _resolve_online_period(mode=mode, date_from=qs.get("date_from", [""])[0],
                                                date_to=qs.get("date_to", [""])[0], compare="previous")
                if period["error"] or period["partial"] or (date.fromisoformat(period["dateTo"]) - date.fromisoformat(period["dateFrom"])).days > 89:
                    _send_json(self, {"ok": False, "error": "invalid_period"}, 400)
                    return
                if (qs.get("date_from", [""])[0], qs.get("date_to", [""])[0]) != (period["dateFrom"], period["dateTo"]):
                    _send_json(self, {"ok": False, "error": "period_changed"}, 409)
                    return
                previous_period = period["comparePeriod"]
                link = links[account_id]
                with _online_dashboard_semaphore:
                    previous = _previous_period_compact(
                        (link["client_id"] or "").strip(), (link["advertiser_id"] or "").strip(), previous_period)
                if previous:
                    _attach_official_account_metrics(previous, (link["client_id"] or "").strip(),
                                                     previous_period["dateFrom"], previous_period["dateTo"])
                rows = (previous or {}).get("accountDailySeries") or []
                days = (date.fromisoformat(previous_period["dateTo"]) - date.fromisoformat(previous_period["dateFrom"])).days + 1
                complete = bool(previous and (previous.get("meta") or {}).get("period") == {
                    "dateFrom": previous_period["dateFrom"], "dateTo": previous_period["dateTo"]}
                    and len(rows) == days and {row.get("date") for row in rows} == {
                        (date.fromisoformat(previous_period["dateFrom"]) + timedelta(days=offset)).isoformat()
                        for offset in range(days)}
                    and all(not row.get("partial", True) for row in rows))
                from period_comparison import summary as _period_summary
                _send_json(self, {"ok": complete, "period": previous_period,
                                  "summary": _period_summary(previous) if complete else {}})
                return
            if path == "/online/consolidado":
                user, token = _current_user(self)
                if not user:
                    _redirect(self, "/login?return_to=/online/consolidado")
                    return
                if beta_config.BETA_MODE and not _beta_access_allowed(user):
                    _send_html(self, templates.render_error_page("Este usuario nao esta autorizado para o ambiente beta."), 403)
                    return
                links = db.list_active_ml_links_for_user(user["id"])
                if len(links) < 2:
                    _send_html(self, templates.render_error_page("A visao consolidada exige ao menos duas contas vinculadas ao mesmo cliente."), 400)
                    return
                qs = parse_qs(url.query or "")
                permitted = {int(link["id"]): link for link in links}
                requested = qs.get("account_id", [])
                try:
                    selected_ids = {int(value) for value in requested} if requested else (set() if "selection" in qs else set(permitted))
                except ValueError:
                    _send_html(self, templates.render_error_page("Selecao de contas invalida."), 400)
                    return
                if not selected_ids or not selected_ids.issubset(permitted):
                    _send_html(self, templates.render_error_page("Uma das contas selecionadas nao pertence a este cliente."), 403)
                    return
                try:
                    page = max(1, int(qs.get("page", ["1"])[0]))
                except ValueError:
                    page = 1
                mode = (qs.get("period", ["30d"])[0] or "30d").strip()
                if mode not in {"7d", "15d", "30d", "custom"}:
                    _send_html(self, templates.render_error_page("Periodo invalido."), 400)
                    return
                period = _resolve_online_period(mode=mode, date_from=qs.get("date_from", [""])[0],
                                                date_to=qs.get("date_to", [""])[0], compare="previous")
                if period["error"] or period["partial"] or (date.fromisoformat(period["dateTo"]) - date.fromisoformat(period["dateFrom"])).days > 89:
                    _send_html(self, templates.render_error_page("Selecione ate 90 dias ja fechados."), 400)
                    return
                import consolidated_dashboard
                import gc
                common = {}
                if mode in {"7d", "15d", "30d"}:
                    common, _status = _consolidated_comparison_selection([permitted[key] for key in sorted(selected_ids)], period)
                    if common.get("error") == "comparison_transport_unavailable":
                        _send_html(self, templates.render_error_page(common["message"]), 503)
                        return
                    if common.get("served_certified"):
                        period = {**period, "dateFrom": common["served"]["primary"]["date_from"],
                                  "dateTo": common["served"]["primary"]["date_to"],
                                  "comparePeriod": {"dateFrom": common["served"]["comparison"]["date_from"],
                                                    "dateTo": common["served"]["comparison"]["date_to"]},
                                  "certifiedComparison": common}
                projections, failures, delivered_account_ids = [], [], []
                for account_id in sorted(selected_ids):
                    link = permitted[account_id]
                    with _online_dashboard_semaphore:
                        dashboard_data, message = _build_online_dashboard_data(
                            (link["client_id"] or "").strip(),
                            advertiser_id=(link["advertiser_id"] or "").strip(),
                            date_from=period["dateFrom"], date_to=period["dateTo"],
                            requested_period=period,
                            **({"comparison_selection": common["accounts"][str(account_id)]} if common.get("served_certified") else {}),
                        )
                    if dashboard_data:
                        if common.get("served_certified"):
                            try:
                                _attach_account_period_comparison(dashboard_data, (link["client_id"] or "").strip(),
                                                                  (link["advertiser_id"] or "").strip(), period)
                            except CertifiedComparisonUnavailable as exc:
                                message = str(exc) if exc.http_status == 503 else "A dupla certificada mudou ou perdeu sua comprovação. Verifique novamente."
                                _send_html(self, templates.render_error_page(message), exc.http_status)
                                return
                        else:
                            _attach_official_account_metrics(dashboard_data, (link["client_id"] or "").strip(),
                                                             period["dateFrom"], period["dateTo"])
                        projections.append(consolidated_dashboard.project_account(link, dashboard_data))
                        delivered_account_ids.append(account_id)
                        del dashboard_data
                        gc.collect()
                    else:
                        if common.get("served_certified"):
                            transport = message in _COMPARISON_TRANSPORT_MESSAGES
                            reason = message if transport else "A dupla certificada mudou ou perdeu sua comprovação. Verifique novamente."
                            _send_html(self, templates.render_error_page(reason), 503 if transport else 409)
                            return
                        failures.append(link["official_store"] or link["nickname"] or link["client_id"])
                _send_html(self, consolidated_dashboard.render(
                    links, selected_ids, period, projections, failures,
                    view=qs.get("view", ["hibrida"])[0], page=page,
                    stock_csrf=_promotion_csrf_token(user, token),
                ))
                for account_id in delivered_account_ids:
                    db.record_user_usage(user["id"], "online", token, account_id)
                return
            if path == "/online":
                demo_link, demo_cookie_present = _current_demo_account(self)
                is_demo = demo_link is not None
                if demo_cookie_present and not is_demo:
                    _send_html(
                        self,
                        templates.render_error_page("O Modo Demo expirou ou a conta selecionada nao esta mais ativa. Volte ao Admin para selecionar uma conta."),
                        403,
                    )
                    return
                user = token = None
                if not is_demo:
                    user, token = _current_user(self)
                    if not user:
                        _redirect(self, "/login")
                        return
                    if beta_config.BETA_MODE and not _beta_access_allowed(user):
                        _send_html(self, templates.render_error_page("Este usuario nao esta autorizado para o ambiente beta."), 403)
                        return
                qs = parse_qs(url.query or "")
                confirmed = is_demo or (qs.get("confirmed", [""])[0] or "").strip() == "1"
                period = _resolve_online_period(
                    mode=qs.get("period", ["30d"])[0],
                    month=qs.get("month", [""])[0],
                    date_from=qs.get("date_from", [""])[0],
                    date_to=qs.get("date_to", [""])[0],
                    compare=qs.get("compare", ["previous"])[0],
                )
                if period["error"]:
                    _send_html(self, templates.render_error_page(period["error"]), 400)
                    return
                if is_demo:
                    link, links, selected_account_id = demo_link, [demo_link], demo_link["id"]
                else:
                    link, links, selected_account_id = _current_ml_account(user, token)
                if links and not link:
                    _redirect(self, "/contas?" + urlencode({"return_to": self.path}))
                    return
                linked_name = ""
                if link:
                    linked_name = link["official_store"] or link["nickname"] or link["client_id"] or ""
                if not confirmed:
                    _send_html(self, templates.render_online_beta_warning(
                        linked_name,
                        account_count=len(links),
                        slot_limit=int(user["ml_slot_limit"] or 1),
                        accounts=links,
                        selected_account_id=selected_account_id or (link["id"] if link else None),
                    ))
                    return
                if not link:
                    _redirect(self, "/ml-link/start?return_to=/online?confirmed=1")
                    return
                client_id = (link["client_id"] or "").strip()
                if not client_id:
                    if is_demo:
                        _send_html(self, templates.render_error_page("A conta selecionada nao possui identificador ativo para o Modo Demo."), 400)
                    else:
                        db.mark_user_ml_link_disconnected(user["id"], link["id"])
                        _redirect(self, "/ml-link/start?return_to=/online?confirmed=1")
                    return
                with _online_dashboard_semaphore:
                    dashboard_data, message = _build_online_dashboard_data(
                        client_id,
                        advertiser_id=(link["advertiser_id"] or "").strip(),
                        date_from=period["dateFrom"],
                        date_to=period["dateTo"],
                        requested_period=period,
                        prefer_certified=not is_demo,
                    )
                    if not dashboard_data:
                        if message.startswith(ONLINE_CACHE_PENDING_PREFIX):
                            _send_html(
                                self,
                                templates.render_online_cache_pending(
                                    message[len(ONLINE_CACHE_PENDING_PREFIX):],
                                ),
                                202,
                            )
                            return
                        if message.startswith(ONLINE_CACHE_INTEGRITY_PREFIX):
                            _send_html(
                                self,
                                templates.render_online_cache_blocked(
                                    message[len(ONLINE_CACHE_INTEGRITY_PREFIX):],
                                ),
                                409,
                            )
                            return
                        _send_html(self, templates.render_error_page(message), 503)
                        return
                    from gerar_dashboard_ads_ml import _compact_dashboard_transport
                    dashboard_data = _compact_dashboard_transport(dashboard_data)
                    try:
                        _attach_account_period_comparison(
                            dashboard_data, client_id, (link['advertiser_id'] or '').strip(), period
                        )
                    except CertifiedComparisonUnavailable as exc:
                        page = templates.render_error_page(str(exc)) if exc.http_status == 503 else templates.render_online_cache_blocked(str(exc))
                        _send_html(self, page, exc.http_status)
                        return
                    if not is_demo:
                        _strip_item_daily_series(dashboard_data)
                        from gerar_dashboard_ads_ml import _dedupe_group_children
                        dashboard_data = _dedupe_group_children(dashboard_data)
                    if is_demo:
                        try:
                            dashboard_data = anonymize_dashboard_data(dashboard_data)
                        except Exception:
                            _send_html(
                                self,
                                templates.render_error_page("A anonimização do Modo Demo falhou; nenhum dado comercial foi exibido."),
                                503,
                            )
                            return
                    # Modo demo é estritamente somente leitura e não possui
                    # sessão de usuário apta a assinar ações promocionais.
                    promotion_csrf = None if is_demo else _promotion_csrf_token(user, token)
                    dashboard_data["promotionApi"] = {
                        "enabled": bool(promotion_csrf),
                        # O fluxo individual validado pode operar no principal.
                        # A execução coletiva permanece isolada no beta até o
                        # worker persistente e os testes de grande volume.
                        "bulkEnabled": bool(beta_config.BETA_MODE),
                        "csrfToken": promotion_csrf,
                    }
                    _send_html(self, render_dashboard(dashboard_data))
                if not is_demo:
                    db.record_user_usage(user["id"], "online", token, link["id"])
                return
            if path in ("/teste", "/teste/"):
                self._beta_entry()
                return
            if path == "/ml-link/start":
                user, _ = _current_user(self)
                if not user:
                    _redirect(self, "/login")
                    return
                qs = parse_qs(url.query or "")
                return_to = _safe_return_to(qs.get("return_to", ["/online"])[0], "/online")
                try:
                    slot_number = int(qs.get("slot", ["1"])[0] or 1)
                except ValueError:
                    _send_html(self, templates.render_error_page("Slot de conta invalido."), 400)
                    return
                if slot_number < 1 or slot_number > int(user["ml_slot_limit"] or 1):
                    _send_html(self, templates.render_error_page("Este slot ainda nao foi liberado pelo administrador."), 403)
                    return
                mode = str(qs.get("mode", ["new"])[0] or "new").strip()
                if mode not in {"new", "reconnect", "replace"}:
                    _send_html(self, templates.render_error_page("Modo de vinculo invalido."), 400)
                    return
                existing = db.get_ml_account_by_slot(user["id"], slot_number)
                if (mode == "new" and existing) or (mode in {"reconnect", "replace"} and not existing):
                    _send_html(self, templates.render_error_page("O estado deste slot mudou. Atualize a pagina."), 409)
                    return
                bridge_state = f"mlink-{secrets.token_hex(16)}"
                db.save_ml_link_state(
                    bridge_state, user["id"], return_to=return_to, slot_number=slot_number,
                    mode=mode,
                    expected_client_id=str(existing["client_id"] or "") if existing else "",
                    expected_ml_user_id=str(existing["ml_user_id"] or "") if existing else "",
                )
                connect_url = (
                    f"{AGENTE_ML_BASE_URL}/conectar-conta?"
                    f"{urlencode({'bridge_state': bridge_state, 'return_to': _absolute_app_url('/ml-link/finish')})}"
                )
                _redirect(self, connect_url)
                return
            if path == "/ml-link/finish":
                user, token = _current_user(self)
                if not user:
                    _redirect(self, "/login")
                    return
                qs = parse_qs(url.query or "")
                bridge_state = (qs.get("state", [""])[0] or "").strip()
                if not bridge_state:
                    _redirect(self, "/?info=ativacao-invalida")
                    return
                state_row = db.get_ml_link_state(bridge_state)
                if state_row and state_row["user_id"] != user["id"]:
                    _send_html(self, templates.render_error_page("A vinculacao desta conta nao pertence a sua sessao atual."), 403)
                    return
                state_row = db.consume_ml_link_state(bridge_state)
                if not state_row:
                    _send_html(self, templates.render_error_page("Nao consegui concluir a vinculacao da conta Mercado Livre."), 400)
                    return
                account = db.get_ml_account_by_slot(user["id"], state_row["slot_number"])
                if account:
                    db.set_session_selected_ml_account(token, user["id"], account["id"])
                _redirect(self, state_row["return_to"] or "/online")
                return

            _send_html(self, templates.render_error_page("Pagina nao encontrada."), 404)
        except Exception as exc:
            tb = traceback.format_exc()
            _send_html(self, templates.render_error_page(str(exc), tb), 500)

    def do_OPTIONS(self):
        url = urlparse(self.path)
        if url.path in ("/eduzz/custom-delivery", "/eduzz-delivery"):
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    # ----------- POST -----------
    def do_POST(self):
        url = urlparse(self.path)
        path = url.path
        try:
            if _block_offline_only_route(self, path):
                return
            if path == '/online/listing-observation':
                self._listing_observation_request(refresh=True)
                return
            if path in ("/api/promotions/preview", "/api/promotions/confirm"):
                user, token = _current_user(self)
                if not user:
                    _send_json(self, {"ok": False, "error": "unauthorized"}, 401)
                    return
                if beta_config.BETA_MODE and not _beta_access_allowed(user):
                    _send_json(self, {"ok": False, "message": "Usuario sem acesso ao ambiente beta."}, 403)
                    return
                if not _promotion_csrf_valid(self, user, token):
                    _send_json(self, {"ok": False, "message": "Confirmacao de seguranca invalida."}, 403)
                    return
                link, _, _ = _current_ml_account(user, token)
                if not link:
                    _send_json(self, {"ok": False, "message": "Selecione uma conta Mercado Livre."}, 400)
                    return
                body = _parse_json_body(self)
                item_id = _exact_mlb(body.get("item_id"))
                if not item_id:
                    _send_json(self, {"ok": False, "message": "Selecione um anuncio MLB individual."}, 400)
                    return
                body["item_id"] = item_id
                body["client"] = (link["client_id"] or "").strip()
                agent_path = "/internal/dash-ads/promotions/preview" if path.endswith("/preview") else "/internal/dash-ads/promotions/confirm"
                payload = _post_dash_ads_json(agent_path, body)
                if path.endswith("/confirm"):
                    db.record_promotion_action(
                        user["id"], (link["client_id"] or "").strip(), item_id, payload,
                    )
                _send_json(self, payload, int(payload.get("http_status") or (200 if payload.get("ok") else 502)))
                return
            if path == "/login":
                self._post_login()
                return
            if path == "/cadastrar":
                self._post_register()
                return
            if path == "/cadastro":
                self._post_self_signup()
                return
            if path == "/ativar-conta":
                self._post_self_signup_activation()
                return
            if path == "/redefinir-senha":
                self._post_password_reset()
                return
            if path == "/gerar":
                self._post_gerar()
                return
            if path == "/webhook/eduzz":
                self._post_webhook()
                return
            if path == "/internal/eduzz/reconcile":
                self._post_eduzz_reconcile()
                return
            if path == "/internal/ml-link/attach":
                self._post_internal_ml_link_attach()
                return
            if path == "/internal/beta/access-sync":
                self._post_internal_beta_access_sync()
                return
            if path == "/internal/catalog-full/quote":
                self._post_catalog_full_quote()
                return
            if beta_config.BETA_MODE and (path == "/admin" or path.startswith("/admin/")):
                _read_and_discard_body(self)
                _send_json(self, {"ok": False, "error": "Admin gerenciado no ambiente original."}, 403)
                return
            if path == "/contas/select":
                self._post_select_ml_account()
                return
            if path.endswith("/set_sales_access"):
                self._post_admin_set_sales_access(path)
                return
            if path in ("/eduzz/custom-delivery", "/eduzz-delivery"):
                self._eduzz_custom_delivery()
                return
            if path == "/admin/login":
                self._post_admin_login()
                return
            if path == "/admin/users/manual_access":
                self._post_admin_manual_access()
                return
            if path == "/admin/users/bind_ml_link":
                self._post_admin_bind_ml_link()
                return
            if path == "/api/inteligencia/finance-cache":
                self._post_intelligence_finance_cache()
                return
            if path == "/api/finance-profile":
                self._post_intelligence_finance_cache(require_sales=False)
                return
            if path == "/admin/beta-sync-all":
                self._post_admin_beta_sync_all()
                return
            if path == "/admin/demo/activate":
                self._post_admin_demo_activate()
                return
            if path == "/admin/demo/deactivate":
                self._post_admin_demo_deactivate()
                return
            if path.startswith("/admin/users/") and path.endswith("/reset_password"):
                self._post_admin_reset_password(path)
                return
            if path.startswith("/admin/users/") and path.endswith("/grant_access"):
                self._post_admin_grant_access(path)
                return
            if path.startswith("/admin/users/") and path.endswith("/set_status"):
                self._post_admin_set_status(path)
                return
            if path.startswith("/admin/users/") and path.endswith("/set_beta_access"):
                self._post_admin_set_beta_access(path)
                return
            if path.startswith("/admin/users/") and path.endswith("/set_ml_slot_limit"):
                self._post_admin_set_ml_slot_limit(path)
                return
            if path.startswith("/admin/users/") and path.endswith("/impersonate"):
                self._post_admin_impersonate(path)
                return
            if path == "/admin/stop-impersonation":
                self._post_admin_stop_impersonation()
                return

            _send_html(self, templates.render_error_page("Rota nao encontrada."), 404)
        except Exception as exc:
            tb = traceback.format_exc()
            _send_html(self, templates.render_error_page(str(exc), tb), 500)

    # ----------- Handlers especificos -----------

    def _listing_observation_request(self, refresh=False):
        demo, _ = _current_demo_account(self)
        user, token = _current_user(self)
        if demo is not None or not user:
            _send_json(self, {'ok':False,'error':'unauthorized'},401,private=True)
            return
        if beta_config.BETA_MODE and not _beta_access_allowed(user):
            _send_json(self, {'ok':False,'error':'forbidden'},403,private=True)
            return
        if refresh and not _promotion_csrf_valid(self,user,token):
            _send_json(self, {'ok':False,'error':'invalid_csrf'},403,private=True)
            return
        try:
            if refresh:
                if not 0 < int(self.headers.get('Content-Length','0')) <= 2048:
                    raise ValueError('invalid_size')
                values = _parse_json_body(self)
            else:
                query = parse_qs(urlparse(self.path).query,keep_blank_values=True)
                if any(len(v)!=1 for v in query.values()):
                    raise ValueError('ambiguous_parameters')
                values = {k:v[0] for k,v in query.items()}
            if not isinstance(values,dict) or set(values)-{'item_id','account_id'}:
                raise ValueError('invalid_scope')
            item_id = _exact_mlb(values.get('item_id'))
            if not item_id:
                raise ValueError('invalid_item')
            if 'account_id' in values:
                accounts={int(a['id']):a for a in db.list_active_ml_links_for_user(user['id'])}
                link=accounts.get(int(values['account_id']))
                if not link:
                    _send_json(self,{'ok':False,'error':'forbidden'},403,private=True)
                    return
            else:
                link,_,_ = _current_ml_account(user,token)
            if not link or not link['client_id']:
                raise ValueError('account_required')
        except (ValueError,TypeError,KeyError):
            _send_json(self,{'ok':False,'error':'invalid_parameters'},400,private=True)
            return
        params={'client_id':link['client_id'],'item_id':item_id}
        endpoint='/internal/dash-ads/listing-observation'
        payload=_post_dash_ads_json(endpoint,params) if refresh else _fetch_dash_ads_json(endpoint,params)
        if (payload.get('ok') is True and (payload.get('client_id')!=link['client_id']
                or payload.get('item_id')!=item_id or not isinstance(payload.get('observation'),dict))):
            payload={'ok':False,'error':'observation_identity_mismatch','http_status':502}
        # The browser never needs the internal account identifier.
        payload=dict(payload)
        payload.pop('client_id',None)
        _send_json(self,payload,int(payload.get('http_status') or (200 if payload.get('ok') else 502)),private=True)

    def _reject_catalog_quote(self, error, status, unread_body_size=0):
        # Complete small rejected uploads before closing, avoiding resets while
        # clients are still sending. Bound both bytes and total drain time.
        if 0 < unread_body_size <= 128_001:
            previous_timeout = self.connection.gettimeout()
            deadline = time.monotonic() + 2
            try:
                remaining = unread_body_size
                while remaining:
                    timeout = deadline - time.monotonic()
                    if timeout <= 0:
                        break
                    self.connection.settimeout(timeout)
                    chunk = self.rfile.read1(min(remaining, 16_384))
                    if not chunk:
                        break
                    remaining -= len(chunk)
            except (OSError, ValueError):
                pass
            finally:
                self.connection.settimeout(previous_timeout)
        self.close_connection = True
        _send_json(self, {"ok": False, "error": error}, status, private=True)

    def _post_catalog_full_quote(self):
        # This internal read never trusts caller-supplied financial verdicts.
        try:
            body_size = int(self.headers.get("Content-Length", "0"))
        except (ValueError, TypeError):
            body_size = 0
        expected = os.environ.get("DASH_ADS_INTERNAL_SECRET") or os.environ.get("COMPETITIVE_WORKER_SECRET", "")
        supplied = (self.headers.get("X-COMPETITIVE-WORKER-SECRET")
                    or self.headers.get("X-Internal-Secret")
                    or self.headers.get("Authorization", "").removeprefix("Bearer ").strip())
        if not expected or not supplied or not secrets.compare_digest(expected.encode("utf-8"), supplied.encode("utf-8")):
            self._reject_catalog_quote("unauthorized", 401, body_size)
            return
        body_read_started = False
        try:
            if not 0 < body_size <= 128_000:
                raise ValueError("invalid_body_size")
            body_read_started = True
            payload = _parse_json_body(self)
            client_id, seller_id = payload.get("client_id"), payload.get("seller_id")
            if (not isinstance(client_id, str) or not client_id or len(client_id) > 120
                    or not isinstance(seller_id, str) or not seller_id.isascii() or not seller_id.isdigit()):
                raise ValueError("invalid_account_identity")
        except (ValueError, TypeError, RecursionError):
            self._reject_catalog_quote("invalid_quote_request", 400, 0 if body_read_started else body_size)
            return
        links = [link for link in db.list_active_ml_accounts_for_admin() if link["client_id"] == client_id]
        if not links or any(str(link.get("ml_user_id") or "") != seller_id for link in links):
            _send_json(self, {"ok": False, "error": "account_identity_unverified"}, 403, private=True)
            return
        profile = db.get_intelligence_finance_cache(links[0]["user_id"], client_id, include_sale_costs=False)["profile"]
        # The numeric producer is intentionally not enabled until its verified
        # financial, commercial, stock and expiry checks are all implemented.
        gap = "financial_profile_missing" if not profile else "financial_quote_producer_pending"
        check = {"evaluated": False}
        if profile:
            from catalog_full_finance import check_receipt_margin, check_receipt_pair
            evaluate = check_receipt_pair if "offer_receipts" in payload else check_receipt_margin
            check = evaluate(
                profile, payload, expected, _online_dashboard_semaphore,
                read_current_profile=lambda: db.get_intelligence_finance_cache(
                    links[0]["user_id"], client_id, include_sale_costs=False)["profile"],
            )
        _send_json(self, {"ok": True, "status": "strategy_without_values", "price_quotes": [],
                          "financial_quotes_verified": False, "data_gaps": [gap, *check.pop("data_gaps", [])],
                          "model_check": check, "executed": False},
                   private=True)

    def _post_select_ml_account(self):
        user, token = _current_user(self)
        if not user:
            _redirect(self, "/login?return_to=/contas")
            return
        form = _parse_form(self)
        try:
            account_id = int((form.get("account_id", "") or "").strip())
        except ValueError:
            _send_html(self, templates.render_error_page("Conta Mercado Livre invalida."), 400)
            return
        if not db.set_session_selected_ml_account(token, user["id"], account_id):
            _send_html(self, templates.render_error_page("Esta conta nao pertence ao usuario autenticado."), 403)
            return
        db.log_audit(user["id"], "ml_account.select", str(account_id), _client_ip(self))
        _redirect(self, _safe_return_to(form.get("return_to", "/"), "/"))

    def _post_login(self):
        form = _parse_form(self)
        email = (form.get("email", "") or "").strip().lower()
        password = form.get("password", "") or ""
        return_to = (form.get("return_to", "") or "").strip()
        if not return_to.startswith("/") or return_to.startswith("//"):
            return_to = "/"
        if not email or not password:
            _send_html(self, templates.render_login("Informe email e senha.", email=email, return_to=return_to), 400)
            return
        user = db.get_user_by_email(email)
        if not user or not user["password_hash"] or not auth.verify_password(password, user["password_hash"]):
            db.log_audit(user["id"] if user else None, "login.fail", email, _client_ip(self))
            _send_html(self, templates.render_login("Email ou senha invalidos.", email=email, return_to=return_to), 401)
            return
        if not auth.user_can_use_offline(user):
            db.log_audit(user["id"], "login.inactive", user["status"], _client_ip(self))
            _send_html(self, templates.render_login(
                "Sua assinatura nao esta ativa. Verifique seu pagamento na Eduzz ou fale com o suporte.", email=email, return_to=return_to
            ), 403)
            return
        token = auth.new_session_token()
        db.create_session(user["id"], token, _client_ip(self), self.headers.get("User-Agent", "")[:200])
        db.log_audit(user["id"], "login.ok", "", _client_ip(self))
        _redirect(self, "/" if _offline_only_user(user) else return_to, set_cookie=auth.make_set_cookie(token))

    def _post_register(self):
        form = _parse_form(self)
        email = (form.get("email", "") or "").strip().lower()
        if not email or "@" not in email or len(email) > 254:
            _send_html(self, templates.render_register("Informe um email valido.", email=email), 400)
            return
        user = db.get_user_by_email(email)
        if user and auth.user_can_use_offline(user):
            token = secrets.token_urlsafe(32)
            if not db.save_password_reset_token(user["id"], token):
                _send_html(self, templates.render_register("Limite de solicitacoes atingido. Tente novamente mais tarde.", email=email), 429)
                return
            if not _send_password_reset_email(email, token):
                db.cancel_password_reset_token(token)
                db.log_audit(user["id"], "password_reset.send_failed", "", _client_ip(self))
                _send_html(self, templates.render_register("O envio do email esta indisponivel. Nenhuma senha foi alterada.", email=email), 503)
                return
            db.log_audit(user["id"], "password_reset.accepted_by_provider", "", _client_ip(self))
        _send_html(self, templates.render_register(info="Se a conta estiver apta ao acesso offline, o link foi solicitado ao provedor de email. Confira a caixa de entrada e spam."))

    def _post_self_signup(self):
        form = _parse_form(self)
        name = (form.get("name", "") or "").strip()
        email = (form.get("email", "") or "").strip().lower()
        phone_raw = (form.get("phone", "") or "").strip()
        cnpj_raw = (form.get("cnpj", "") or "").strip()
        from signup_contact import normalize_phone
        try:
            phone = normalize_phone(phone_raw)
        except ValueError:
            _send_html(self, templates.render_self_signup("Telefone invalido. Informe DDD e numero completo, por exemplo (12) 99999-9999, ou deixe vazio.", name=name, email=email, phone=phone_raw, cnpj=cnpj_raw), 400)
            return
        cnpj = re.sub(r"[^A-Za-z0-9]", "", cnpj_raw).upper()
        if not name or len(name) > 100 or not email or "@" not in email or len(email) > 254:
            _send_html(self, templates.render_self_signup("Informe nome e email validos.", name=name, email=email, phone=phone_raw, cnpj=cnpj_raw), 400)
            return
        if cnpj_raw and (not re.fullmatch(r"[A-Za-z\d\s./\-]+", cnpj_raw) or len(cnpj) != 14 or not cnpj[-2:].isdigit()):
            _send_html(self, templates.render_self_signup("CNPJ invalido. Confira o CNPJ informado ou deixe o campo vazio; ele e opcional.", name=name, email=email, phone=phone_raw, cnpj=cnpj_raw), 400)
            return
        token = secrets.token_urlsafe(32)
        if db.save_self_signup_token(email, name, token, _client_ip(self), phone=phone, cnpj=cnpj):
            if not _send_self_signup_email(email, token):
                db.cancel_self_signup_token(token)
                db.log_audit(None, "self_signup.send_failed", "", _client_ip(self))
        _send_html(self, templates.render_self_signup(
            info="Se o endereco puder ser cadastrado, verifique seu email para confirmar a conta. Se o link nao chegar, tente novamente mais tarde."
        ))

    def _post_self_signup_activation(self):
        form = _parse_form(self)
        token = str(form.get("token") or "").strip()
        password = form.get("password", "") or ""
        password2 = form.get("password2", "") or ""
        if not db.self_signup_token_valid(token):
            _send_html(self, templates.render_self_signup_activation(token, False), 400)
            return
        if password != password2:
            db.record_self_signup_attempt(token)
            _send_html(self, templates.render_self_signup_activation(
                token, db.self_signup_token_valid(token), "As senhas nao conferem."
            ), 400)
            return
        try:
            password_hash = auth.hash_password(password)
        except ValueError as exc:
            db.record_self_signup_attempt(token)
            _send_html(self, templates.render_self_signup_activation(
                token, db.self_signup_token_valid(token), str(exc)
            ), 400)
            return
        if not db.redeem_self_signup_token(token, password_hash):
            _send_html(self, templates.render_self_signup_activation(token, False), 400)
            return
        _send_html(self, templates.render_login(info="Conta ativada. Entre para usar o modo offline."))

    def _post_password_reset(self):
        form = _parse_form(self)
        token = str(form.get("token") or "").strip()
        password = form.get("password", "") or ""
        password2 = form.get("password2", "") or ""
        if not db.password_reset_token_valid(token):
            _send_html(self, templates.render_password_reset(token, False), 400)
            return
        if password != password2:
            db.record_password_reset_attempt(token)
            _send_html(self, templates.render_password_reset(token, db.password_reset_token_valid(token), "As senhas nao conferem."), 400)
            return
        try:
            pwd_hash = auth.hash_password(password)
        except ValueError as exc:
            db.record_password_reset_attempt(token)
            _send_html(self, templates.render_password_reset(token, db.password_reset_token_valid(token), str(exc)), 400)
            return
        if not db.redeem_password_reset_token(token, pwd_hash):
            _send_html(self, templates.render_password_reset(token, False), 400)
            return
        _send_html(self, templates.render_login(info="Senha redefinida. Entre novamente; as sessoes anteriores foram encerradas."))

    def _post_gerar(self):
        user, token = _current_user(self)
        if not user:
            _redirect(self, "/login")
            return
        try:
            files, fields = _parse_multipart(self)
        except ValueError as exc:
            link = db.get_active_ml_link_for_user(user["id"])
            linked_name = link["official_store"] or link["nickname"] or link["client_id"] if link else ""
            _send_html(
                self,
                templates.render_app_shell(
                    user["name"] or user["email"],
                    APP_VERSION,
                    str(exc),
                    linked_client_name=linked_name,
                    sales_enabled=_sales_access_allowed(user),
                    offline_only=_offline_only_user(user),
                ),
                400,
            )
            return
        if "sales" not in files:
            link = db.get_active_ml_link_for_user(user["id"])
            linked_name = link["official_store"] or link["nickname"] or link["client_id"] if link else ""
            _send_html(
                self,
                templates.render_app_shell(
                    user["name"] or user["email"],
                    APP_VERSION,
                    "Envie a planilha de vendas. O relatorio de publicidade e opcional.",
                    linked_client_name=linked_name,
                    sales_enabled=_sales_access_allowed(user),
                    offline_only=_offline_only_user(user),
                ),
                400,
            )
            return
        # Serializa por seguranca de memoria
        with _dashboard_semaphore:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = pathlib.Path(tmp)
                sales_path = tmp_path / "vendas.xlsx"
                ads_path = tmp_path / "ads.xlsx" if "ads" in files else None
                sales_path.write_bytes(files["sales"])
                if ads_path is not None:
                    ads_path.write_bytes(files["ads"])
                try:
                    dashboard_data = build_data(sales_path, ads_path)
                    link = db.get_active_ml_link_for_user(user["id"])
                    if ads_path is not None and not _offline_only_user(user) and link and (link["client_id"] or "").strip():
                        dashboard_data["onlineBeta"] = _build_online_beta_payload(
                            dashboard_data,
                            client=(link["client_id"] or "").strip(),
                            advertiser_id=(link["advertiser_id"] or "").strip(),
                        )
                    dashboard = render_dashboard(dashboard_data)
                except Exception as exc:
                    tb = traceback.format_exc()
                    db.log_audit(user["id"], "dashboard.fail", str(exc)[:300], _client_ip(self))
                    _send_html(self, templates.render_error_page(str(exc), tb), 500)
                    return
        db.log_audit(user["id"], "dashboard.ok", "", _client_ip(self))
        _send_html(self, dashboard)
        db.record_user_usage(user["id"], "offline", token)

    def _post_internal_ml_link_attach(self):
        if not ML_LINK_ATTACH_SECRET:
            _send_json(self, {"ok": False, "message": "Segredo interno nao configurado"}, 500)
            return
        supplied = (
            self.headers.get("X-Internal-Secret")
            or self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        )
        if not supplied or not secrets.compare_digest(ML_LINK_ATTACH_SECRET, supplied):
            _read_and_discard_body(self)
            _send_json(self, {"ok": False, "message": "Nao autorizado"}, 401)
            return
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0 or length > 50_000:
            _send_json(self, {"ok": False, "message": "Body invalido"}, 400)
            return
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            _send_json(self, {"ok": False, "message": "JSON invalido"}, 400)
            return
        bridge_state = str(payload.get("bridge_state") or "").strip()
        if not bridge_state:
            _send_json(self, {"ok": False, "message": "bridge_state obrigatorio"}, 400)
            return
        client_id = str(payload.get("client_id") or "").strip()
        ml_user_id = str(payload.get("ml_user_id") or "").strip()
        if not client_id or not ml_user_id:
            _send_json(self, {"ok": False, "message": "identidade ML obrigatoria"}, 400)
            return
        try:
            account_id, state_row = db.attach_ml_link_from_state(
                bridge_state, client_id=client_id, ml_user_id=ml_user_id,
                nickname=str(payload.get("nickname") or "").strip(),
                official_store=str(payload.get("official_store") or "").strip(),
                advertiser_id=str(payload.get("advertiser_id") or "").strip(),
                seller_id=str(payload.get("seller_id") or "").strip(),
                site_id=str(payload.get("site_id") or "").strip(), status="active",
            )
        except ValueError as exc:
            _send_json(self, {"ok": False, "message": str(exc)}, 409)
            return
        db.log_audit(state_row["user_id"], "ml_link.ok", str(payload.get("client_id") or ""), _client_ip(self))
        beta_synced = _sync_beta_user_if_enabled(state_row["user_id"])
        _send_json(self, {
            "ok": True,
            "account_id": account_id,
            "slot": state_row["slot_number"],
            "beta_synced": beta_synced,
        }, 200)

    def _post_webhook(self):
        if beta_config.BETA_MODE and beta_config.BETA_REJECT_BILLING_WEBHOOKS:
            _read_and_discard_body(self)
            _send_json(self, {
                "ok": False,
                "message": "Webhooks de cobranca ficam desativados no ambiente beta.",
                "beta": True,
            }, 404)
            return
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0 or length > 2_000_000:
            _send_json(self, {"ok": False, "message": "Body invalido"}, 400)
            return
        raw = self.rfile.read(length)
        signature = self.headers.get("X-Signature") or self.headers.get("x-signature") or ""
        result = eduzz_webhook.process_event(raw, signature)
        _send_json(self, {"ok": result["ok"], "message": result["message"]}, result["status"])

    def _eduzz_oauth_callback(self, url):
        query = parse_qs(url.query or "")
        error = (query.get("error", [""])[0] or "").strip()
        if error:
            detail = (query.get("error_description", [""])[0] or error).strip()
            _redirect(self, f"/admin?info={quote('Eduzz recusou a conexao: ' + detail)}")
            return
        code = (query.get("code", [""])[0] or "").strip()
        state = (query.get("state", [""])[0] or "").strip()
        try:
            eduzz_api.exchange_code(code, state)
            _redirect(self, f"/admin?info={quote('API Eduzz conectada com sucesso')}")
        except eduzz_api.EduzzAPIError as exc:
            _send_html(self, templates.render_error_page(str(exc)), 400)

    def _post_eduzz_reconcile(self):
        expected = os.environ.get("EDUZZ_RECONCILE_SECRET", "")
        supplied = (
            self.headers.get("X-Internal-Secret")
            or self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        )
        if not expected or not supplied or not secrets.compare_digest(expected, supplied):
            _send_json(self, {"ok": False, "message": "Nao autorizado"}, 401)
            return
        try:
            result = eduzz_api.reconcile_subscriptions()
            _send_json(self, {"ok": True, "result": result})
        except eduzz_api.EduzzAPIError as exc:
            _send_json(self, {"ok": False, "message": str(exc)}, 503)

    def _internal_dash_ads_diagnostico(self, path: str, url):
        expected = os.environ.get("DASH_ADS_INTERNAL_SECRET") or os.environ.get("COMPETITIVE_WORKER_SECRET", "")
        supplied = (
            self.headers.get("X-COMPETITIVE-WORKER-SECRET")
            or self.headers.get("X-Internal-Secret")
            or self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        )
        if not expected or not supplied or not secrets.compare_digest(expected, supplied):
            _send_json(self, {"ok": False, "message": "Nao autorizado"}, 401)
            return

        route_map = {
            "/internal/dash-ads/ml-context": "/internal/dash-ads/ml-context",
            "/internal/dash-ads/ads-api-reconciliacao": "/internal/dash-ads/ads-api-reconciliacao",
            "/internal/dash-ads/vendas-items-reconciliacao": "/internal/dash-ads/vendas-items-reconciliacao",
            "/internal/dash-ads/item-change-probe": "/internal/dash-ads/item-change-probe",
            "/internal/dash-ads/online-cache-refresh": "/internal/dash-ads/online-cache-refresh",
            "/internal/dash-ads/online-cache-status": "/internal/dash-ads/online-cache-status",
            "/internal/dash-ads/online-cache-latest": "/internal/dash-ads/online-cache-latest",
        }
        upstream_path = route_map.get(path)
        if not upstream_path:
            _send_json(self, {"ok": False, "message": "Rota diagnostica nao permitida"}, 404)
            return

        allowed_params = {
            "client", "client_id", "site_id", "advertiser_id", "seller_id",
            "campaign_id", "item_id", "items", "date_from", "date_to",
            "include_mcp", "max_items",
            "refresh_metadata",
        }
        query = parse_qs(url.query or "", keep_blank_values=True)
        clean_query = {
            key: values[-1]
            for key, values in query.items()
            if key in allowed_params and values
        }
        upstream_url = f"{AGENTE_ML_BASE_URL}{upstream_path}"
        if clean_query:
            upstream_url = f"{upstream_url}?{urlencode(clean_query)}"

        req = Request(
            upstream_url,
            headers={
                "Accept": "application/json",
                "Accept-Encoding": "identity",
                "X-COMPETITIVE-WORKER-SECRET": expected,
            },
            method="GET",
        )
        try:
            with urlopen(req, timeout=45) as response:
                raw = response.read(8_000_000)
                status = response.status
        except HTTPError as exc:
            raw = exc.read(8_000_000)
            status = exc.code
        except (URLError, TimeoutError) as exc:
            _send_json(self, {
                "ok": False,
                "source": "dash-ads",
                "upstream": "agente-ml",
                "message": "Falha ao consultar agente-ml.",
                "error": exc.__class__.__name__,
                "token_exposed": False,
            }, 502)
            return

        try:
            payload = json.loads(raw.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            payload = {
                "ok": False,
                "error": "agent_response_not_json",
                "message": "O agente de promoções respondeu em formato inválido. A consulta pode ser repetida com segurança.",
                "http_status": status,
                "upstream_status": status,
                "upstream_content_type": "indisponível",
            }
        if isinstance(payload, dict):
            payload.pop("access_token", None)
            payload.pop("refresh_token", None)
            payload.pop("client_secret", None)
            payload.setdefault("token_exposed", False)
            payload.setdefault("diagnostic_source", "agente-ml")
            payload.setdefault("dash_proxy", True)
        _send_json(self, payload if isinstance(payload, dict) else {"ok": False, "payload": payload}, status)

    def _eduzz_custom_delivery(self):
        # A entrega customizada da Eduzz faz um envio de teste para validar a URL.
        # Nao persistimos o payload aqui: o webhook assinado em /webhook/eduzz e
        # quem ativa ou suspende acesso com seguranca.
        if beta_config.BETA_MODE and beta_config.BETA_REJECT_BILLING_WEBHOOKS:
            _read_and_discard_body(self)
            _send_json(self, {
                "success": False,
                "message": "Entrega Eduzz fica desativada no ambiente beta.",
                "beta": True,
            }, 404)
            return
        _read_and_discard_body(self)
        _send_json(self, {
            "success": True,
            "message": "Entrega Eduzz recebida com sucesso.",
            "access_url": APP_PUBLIC_URL,
            "app": "Dashboard ADS Mercado Livre - Un Clic Marketplace",
        })

    def _beta_entry(self):
        user, _ = _current_user(self)
        if not beta_config.route_enabled():
            _send_html(self, templates.render_error_page("Ambiente beta nao esta habilitado neste servico."), 404)
            return
        if not user:
            if beta_config.BETA_SHARED_AUTH_URL and beta_config.BETA_PUBLIC_URL:
                target = f"{beta_config.BETA_SHARED_AUTH_URL}/beta/authorize?{urlencode({'return_to': beta_config.BETA_PUBLIC_URL + '/beta/callback'})}"
                _redirect(self, target)
            else:
                _redirect(self, "/login?return_to=/teste")
            return
        if not _beta_access_allowed(user):
            _send_html(self, templates.render_error_page("Este usuario nao esta autorizado para o ambiente beta."), 403)
            return
        link = db.get_active_ml_link_for_user(user["id"])
        linked_name = ""
        if link:
            linked_name = link["official_store"] or link["nickname"] or link["client_id"] or ""
        _send_html(self, templates.render_beta_entry(
            user["email"],
            linked_name,
            beta_config.shared_bridge_ready(),
            bool(link),
        ))

    def _agent_ml_accounts(self):
        user, _ = _current_user(self)
        if not user:
            _redirect(self, "/login?" + urlencode({"return_to": "/agent-ml/accounts"}))
            return
        if _offline_only_user(user):
            _send_html(self, templates.render_error_page("Acesso online indisponivel para esta conta."), 403)
            return
        if not os.environ.get("AGENTE_ML_OPERATOR_SSO_SECRET", "").strip():
            _send_html(self, templates.render_error_page("Ponte do Agente ML indisponivel."), 503)
            return
        entries = []
        for link in db.list_active_ml_links_for_user(user["id"]):
            client_id = str(link["client_id"] or "").strip()
            if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,79}", client_id):
                continue
            label = str(link["nickname"] or client_id) if "nickname" in link.keys() else client_id
            href = "/agent-ml/authorize?" + urlencode({"client": client_id, "view": "clientes"})
            entries.append(f'<li><a href="{_html.escape(href, quote=True)}">{_html.escape(label)}</a></li>')
        listing = "<ul>" + "".join(entries) + "</ul>" if entries else "<p>Nenhuma conta ativa vinculada.</p>"
        _send_html(self, (
            "<!doctype html><html lang=\"pt-BR\"><meta charset=\"utf-8\">"
            "<title>Contas do Agente ML</title><h1>Escolha a conta</h1>" + listing + "</html>"
        ))

    def _agent_ml_authorize(self, url):
        secret = os.environ.get("AGENTE_ML_OPERATOR_SSO_SECRET", "").strip()
        if not secret or not AGENTE_ML_BASE_URL.startswith("https://"):
            _send_html(self, templates.render_error_page("Ponte do Agente ML indisponivel."), 503)
            return
        params = parse_qs(url.query or "", keep_blank_values=True)
        client_values = params.get("client", [])
        view_values = params.get("view", ["serp-dashboard"])
        client_id = client_values[0].strip() if len(client_values) == 1 else ""
        view = view_values[0].strip() if len(view_values) == 1 else ""
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,79}", client_id) or view not in {"serp-dashboard", "client-updates", "relatorio", "reconectar-conta", "clientes"}:
            _send_html(self, templates.render_error_page("Cliente ou destino invalido."), 400)
            return
        user, _ = _current_user(self)
        if not user:
            login_return = "/agent-ml/authorize?" + urlencode({"client": client_id, "view": view})
            _redirect(self, "/login?" + urlencode({"return_to": login_return}))
            return
        if _offline_only_user(user):
            _send_html(self, templates.render_error_page("Acesso online indisponivel para esta conta."), 403)
            return
        link = next((account for account in db.list_active_ml_links_for_user(user["id"])
                     if str(account["client_id"] or "").strip() == client_id), None)
        if link is None:
            _send_html(self, templates.render_error_page("Conta nao vinculada ao operador."), 403)
            return
        callback = f"{AGENTE_ML_BASE_URL}/operator/callback"
        assertion = beta_bridge.create_assertion(secret, user, link, callback)
        destination = "/" + view + "?" + urlencode({"client": client_id})
        _send_html(self, (
            "<!doctype html><html lang=\"pt-BR\"><meta charset=\"utf-8\">"
            "<title>Abrindo Agente ML</title>"
            f"<form id=\"handoff\" method=\"post\" action=\"{_html.escape(callback, quote=True)}\">"
            f"<input type=\"hidden\" name=\"assertion\" value=\"{_html.escape(assertion, quote=True)}\">"
            f"<input type=\"hidden\" name=\"next\" value=\"{_html.escape(destination, quote=True)}\">"
            "<button type=\"submit\">Abrir Agente ML</button></form>"
            "<script>document.getElementById('handoff').submit()</script></html>"
        ))

    def _beta_authorize(self, url):
        if not beta_config.bridge_enabled() or not beta_config.BETA_PUBLIC_URL:
            _send_html(self, templates.render_error_page("Ponte beta nao configurada neste servico."), 404)
            return
        qs = parse_qs(url.query or "")
        return_to = (qs.get("return_to", [""])[0] or "").strip().rstrip("/")
        expected = f"{beta_config.BETA_PUBLIC_URL}/beta/callback"
        if return_to != expected:
            _send_html(self, templates.render_error_page("Destino beta nao autorizado."), 400)
            return
        user, _ = _current_user(self)
        if not user:
            login_return = "/beta/authorize?" + urlencode({"return_to": expected})
            _redirect(self, "/login?" + urlencode({"return_to": login_return}))
            return
        if not _beta_access_allowed(user):
            _send_html(self, templates.render_error_page("Este usuario nao esta autorizado para o ambiente beta."), 403)
            return
        ml_accounts = db.list_active_ml_links_for_user(user["id"])
        assertion = beta_bridge.create_assertion(
            beta_config.BETA_SHARED_AUTH_SECRET,
            user,
            ml_accounts[0] if ml_accounts else None,
            expected,
            ml_accounts=ml_accounts,
        )
        _redirect(self, f"{expected}?{urlencode({'assertion': assertion})}")

    def _beta_callback(self, url):
        if not beta_config.route_enabled() or not beta_config.bridge_enabled():
            _send_html(self, templates.render_error_page("Ambiente beta nao esta habilitado."), 404)
            return
        qs = parse_qs(url.query or "")
        token = (qs.get("assertion", [""])[0] or "").strip()
        expected = f"{beta_config.BETA_PUBLIC_URL}/beta/callback"
        try:
            payload = beta_bridge.verify_assertion(token, beta_config.BETA_SHARED_AUTH_SECRET, expected)
            beta_enabled = payload["user"].get("beta_enabled")
            if beta_enabled is False or (
                beta_enabled is None and not beta_config.email_allowed(payload["user"]["email"])
            ):
                raise ValueError("usuario fora da lista beta")
            if not db.claim_beta_handoff(payload["nonce"], payload["exp"]):
                raise ValueError("assertion beta ja utilizada ou expirada")
            user_id = db.upsert_beta_identity(payload["user"])
            if "ml_accounts" in payload:
                db.sync_beta_ml_accounts(user_id, payload.get("ml_accounts") or [])
            else:
                ml_link = payload.get("ml") or {}
                if ml_link.get("client_id"):
                    db.upsert_user_ml_link(user_id, **ml_link)
            session_token = auth.new_session_token()
            db.create_session(user_id, session_token, _client_ip(self), self.headers.get("User-Agent", "")[:200])
            db.log_audit(user_id, "beta.bridge.login", "identity-only", _client_ip(self))
            _redirect(self, "/teste", set_cookie=auth.make_set_cookie(session_token))
        except (ValueError, KeyError, TypeError) as exc:
            _send_html(self, templates.render_error_page(f"Nao foi possivel abrir o beta: {exc}"), 400)

    def _post_admin_demo_activate(self):
        admin, _ = _current_admin(self)
        if not admin:
            _redirect(self, "/admin/login")
            return
        form = _parse_form(self)
        try:
            account_id = int((form.get("account_id", "") or "").strip())
        except (TypeError, ValueError):
            _redirect(self, "/admin?info=Selecione%20uma%20conta%20valida%20para%20o%20Modo%20Demo")
            return
        if not db.get_active_ml_account_by_id(account_id):
            _redirect(self, "/admin?info=A%20conta%20selecionada%20nao%20esta%20ativa")
            return
        try:
            cookie = auth.make_demo_set_cookie(account_id)
        except RuntimeError as exc:
            _send_html(self, templates.render_error_page(str(exc)), 503)
            return
        # No audit/session record is created: this switch is only presentation state.
        _redirect(self, "/online?confirmed=1", set_cookie=cookie)

    def _post_admin_demo_deactivate(self):
        admin, _ = _current_admin(self)
        if not admin:
            _redirect(self, "/admin/login")
            return
        _read_and_discard_body(self)
        _redirect(self, "/admin?info=Modo%20Demo%20desativado", set_cookie=auth.make_demo_clear_cookie())

    def _post_admin_login(self):
        form = _parse_form(self)
        email = (form.get("email", "") or "").strip().lower()
        password = form.get("password", "") or ""
        admin = db.get_admin(email)
        if not admin or not auth.verify_password(password, admin["password_hash"]):
            _send_html(self, templates.render_admin_login("Credenciais invalidas."), 401)
            return
        token = auth.create_admin_session(email)
        _redirect(self, "/admin", set_cookie=auth.make_admin_set_cookie(token))

    def _post_admin_impersonate(self, path: str):
        admin, _ = _current_admin(self)
        if not admin:
            _redirect(self, "/admin/login")
            return
        try:
            user_id = int(path.split("/")[3])
        except (ValueError, IndexError):
            _send_html(self, templates.render_error_page("ID invalido."), 400)
            return
        user = db.get_user_by_id(user_id)
        if not user:
            _send_html(self, templates.render_error_page("Usuario nao encontrado."), 404)
            return
        form = _parse_form(self)
        destination = _safe_return_to(form.get("return_to", "/online?confirmed=1"), "/online?confirmed=1")
        if urlparse(destination).path not in ("/online", "/online/consolidado", "/inteligencia-vendas", "/"):
            destination = "/online?confirmed=1"
        links = db.list_active_ml_links_for_user(user_id)
        if not links:
            _send_html(self, templates.render_error_page("Este cliente ainda nao possui conta Mercado Livre vinculada."), 400)
            return
        requested_account = None
        raw_account_id = (form.get("account_id", "") or "").strip()
        if raw_account_id:
            try:
                requested_account = db.get_ml_account_for_user(user_id, int(raw_account_id))
            except ValueError:
                requested_account = None
            if not requested_account or requested_account["status"] != "active":
                _send_html(self, templates.render_error_page("Esta conta Mercado Livre nao pertence ao cliente selecionado."), 403)
                return
        session_token = auth.new_session_token()
        db.create_session(
            user_id,
            session_token,
            _client_ip(self),
            self.headers.get("User-Agent", "")[:200],
            replace_existing=False,
            impersonated_by_admin=admin["email"],
        )
        if requested_account:
            db.set_session_selected_ml_account(session_token, user_id, requested_account["id"])
        elif len(links) == 1:
            db.set_session_selected_ml_account(session_token, user_id, links[0]["id"])
        elif destination != "/online/consolidado":
            destination = "/contas?" + urlencode({"return_to": destination})
        db.log_audit(
            user_id,
            "admin.impersonate.start",
            f"admin={admin['email']}; destination={destination}",
            _client_ip(self),
        )
        _redirect(self, destination, set_cookie=auth.make_set_cookie(session_token))

    def _post_admin_stop_impersonation(self):
        cookies = _get_cookies(self)
        token = cookies.get(auth.SESSION_COOKIE)
        session = db.get_session(token) if token else None
        if session and session["impersonated_by_admin"]:
            db.log_audit(
                session["user_id"],
                "admin.impersonate.stop",
                f"admin={session['impersonated_by_admin']}",
                _client_ip(self),
            )
            db.delete_session(token)
        admin, _ = _current_admin(self)
        target = "/admin" if admin else "/admin/login"
        _redirect(self, target, set_cookie=auth.make_clear_cookie())

    def _post_admin_reset_password(self, path: str):
        admin, _ = _current_admin(self)
        if not admin:
            _redirect(self, "/admin/login")
            return
        try:
            user_id = int(path.split("/")[3])
        except (ValueError, IndexError):
            _send_html(self, templates.render_error_page("ID invalido."), 400)
            return
        user = db.get_user_by_id(user_id)
        if not user or not user["email"]:
            _send_html(self, templates.render_error_page("Cliente ou email cadastrado nao encontrado."), 404)
            return
        token = secrets.token_urlsafe(32)
        if not db.save_password_reset_token(user_id, token):
            _send_html(self, templates.render_error_page("Limite de solicitacoes atingido. Nenhuma senha foi alterada."), 429)
            return
        if not _send_password_reset_email(user["email"], token):
            db.cancel_password_reset_token(token)
            db.log_audit(user_id, "admin.password_reset.send_failed", "", _client_ip(self))
            _send_html(self, templates.render_error_page("O provedor de email nao aceitou a mensagem. Nenhuma senha foi alterada."), 503)
            return
        db.log_audit(user_id, "admin.password_reset.accepted_by_provider", "", _client_ip(self))
        _redirect(self, "/admin?info=Link%20solicitado%20ao%20provedor%20de%20email%3B%20confirme%20a%20entrega")

    def _post_admin_manual_access(self):
        admin, _ = _current_admin(self)
        if not admin:
            _redirect(self, "/admin/login")
            return
        form = _parse_form(self)
        email = (form.get("email", "") or "").strip().lower()
        name = (form.get("name", "") or "").strip()
        plan = (form.get("plan", "") or "").strip() or "cortesia"
        raw_days = (form.get("days", "") or "").strip()
        if not email:
            _send_html(self, templates.render_error_page("Informe um email valido."), 400)
            return
        try:
            days = int(raw_days or "7")
        except ValueError:
            _send_html(self, templates.render_error_page("Dias invalidos."), 400)
            return
        if days < 1 or days > 365:
            _send_html(self, templates.render_error_page("Dias devem ficar entre 1 e 365."), 400)
            return
        expires_at = int(time.time()) + (days * 86400)
        user_id = db.upsert_manual_user(
            email=email,
            name=name,
            plan=plan,
            status="active",
            expires_at=expires_at,
        )
        db.log_audit(user_id, f"admin.manual_access:{days}d", admin["email"], _client_ip(self))
        _sync_beta_user_if_enabled(user_id)
        _redirect(self, f"/admin?info=Acesso%20manual%20liberado%20por%20{days}%20dias")

    def _post_admin_bind_ml_link(self):
        admin, _ = _current_admin(self)
        if not admin:
            _redirect(self, "/admin/login")
            return
        form = _parse_form(self)
        email = (form.get("email", "") or "").strip().lower()
        client_id = (form.get("client_id", "") or "").strip()
        ml_user_id = (form.get("ml_user_id", "") or "").strip()
        nickname = (form.get("nickname", "") or "").strip()
        official_store = (form.get("official_store", "") or "").strip()
        advertiser_id = (form.get("advertiser_id", "") or "").strip()
        seller_id = (form.get("seller_id", "") or "").strip()
        site_id = ((form.get("site_id", "") or "MLB").strip() or "MLB").upper()
        try:
            slot_number = int((form.get("slot_number", "1") or "1").strip())
        except ValueError:
            _send_html(self, templates.render_error_page("Slot invalido."), 400)
            return
        if not email or not client_id:
            _send_html(self, templates.render_error_page("Informe o email e o client_id da conta ML."), 400)
            return
        user = db.get_user_by_email(email)
        if not user:
            _send_html(self, templates.render_error_page("Usuario nao encontrado para este email."), 404)
            return
        db.upsert_user_ml_link(
            user["id"],
            client_id=client_id,
            ml_user_id=ml_user_id,
            nickname=nickname,
            official_store=official_store,
            advertiser_id=advertiser_id,
            seller_id=seller_id,
            site_id=site_id,
            status="active",
            slot_number=slot_number,
            admin_granted=True,
            allow_replacement=True,
        )
        db.log_audit(user["id"], f"admin.bind_ml_link:{client_id}", admin["email"], _client_ip(self))
        _sync_beta_user_if_enabled(user["id"])
        _redirect(self, f"/admin?info=Conta%20ML%20vinculada%20com%20sucesso%20para%20{quote(email)}")

    def _post_admin_set_ml_slot_limit(self, path: str):
        admin, _ = _current_admin(self)
        if not admin:
            _redirect(self, "/admin/login")
            return
        try:
            user_id = int(path.split("/")[3])
        except (ValueError, IndexError):
            _send_html(self, templates.render_error_page("ID invalido."), 400)
            return
        form = _parse_form(self)
        try:
            slot_limit = int((form.get("slot_limit", "") or "").strip())
            db.set_user_ml_slot_limit(user_id, slot_limit)
        except ValueError as exc:
            _send_html(self, templates.render_error_page(str(exc)), 400)
            return
        db.log_audit(user_id, f"admin.ml_slot_limit:{slot_limit}", admin["email"], _client_ip(self))
        _sync_beta_user_if_enabled(user_id)
        _redirect(self, f"/admin?info=Limite%20de%20contas%20alterado%20para%20{slot_limit}")

    def _post_admin_grant_access(self, path: str):
        admin, _ = _current_admin(self)
        if not admin:
            _redirect(self, "/admin/login")
            return
        try:
            user_id = int(path.split("/")[3])
        except (ValueError, IndexError):
            _send_html(self, templates.render_error_page("ID invalido."), 400)
            return
        form = _parse_form(self)
        try:
            days = int((form.get("days", "") or "").strip())
        except ValueError:
            _send_html(self, templates.render_error_page("Dias invalidos."), 400)
            return
        if days < 1 or days > 365:
            _send_html(self, templates.render_error_page("Dias devem ficar entre 1 e 365."), 400)
            return
        expires_at = int(time.time()) + (days * 86400)
        db.set_user_access_window(user_id, status="active", expires_at=expires_at)
        db.log_audit(user_id, f"admin.grant_access:{days}d", admin["email"], _client_ip(self))
        _sync_beta_user_if_enabled(user_id)
        _redirect(self, f"/admin?info=Acesso%20renovado%20por%20{days}%20dias")

    def _post_admin_set_status(self, path: str):
        admin, _ = _current_admin(self)
        if not admin:
            _redirect(self, "/admin/login")
            return
        try:
            user_id = int(path.split("/")[3])
        except (ValueError, IndexError):
            _send_html(self, templates.render_error_page("ID invalido."), 400)
            return
        form = _parse_form(self)
        new_status = (form.get("status", "") or "").strip()
        if new_status not in ("active", "suspended", "expired", "refunded", "pending"):
            _send_html(self, templates.render_error_page("Status invalido."), 400)
            return
        if new_status == "active":
            # Ativacao manual via admin precisa realmente destravar o acesso.
            # Se o usuario estava vencido, manter expires_at antigo continua bloqueando no login.
            db.set_user_access_window(user_id, status="active", expires_at=None)
        else:
            db.set_user_admin_status(user_id, new_status)
        db.log_audit(user_id, f"admin.set_status:{new_status}", admin["email"], _client_ip(self))
        _sync_beta_user_if_enabled(user_id)
        _redirect(self, f"/admin?info=Status%20alterado%20para%20{new_status}")

    def _post_admin_set_beta_access(self, path: str):
        admin, _ = _current_admin(self)
        if not admin:
            _redirect(self, "/admin/login")
            return
        try:
            user_id = int(path.split("/")[3])
        except (ValueError, IndexError):
            _send_html(self, templates.render_error_page("ID invalido."), 400)
            return
        form = _parse_form(self)
        enabled_raw = (form.get("enabled", "") or "").strip()
        if enabled_raw not in ("0", "1"):
            _send_html(self, templates.render_error_page("Acesso beta invalido."), 400)
            return
        enabled = enabled_raw == "1"
        db.set_user_beta_access(user_id, enabled)
        user = db.get_user_by_id(user_id)
        if not user:
            _send_html(self, templates.render_error_page("Usuario nao encontrado."), 404)
            return
        if beta_config.BETA_MODE and not enabled:
            db.delete_user_sessions(user_id)
        synced = _sync_beta_access(user)
        action = "liberado" if enabled else "bloqueado"
        db.log_audit(user_id, f"admin.beta_access:{action}", admin["email"], _client_ip(self))
        if synced:
            info = f"Acesso beta {action} com sucesso"
        else:
            info = f"Acesso beta {action}; sincronizacao com o beta pendente"
        _redirect(self, "/admin?" + urlencode({"info": info}))

    def _post_admin_beta_sync_all(self):
        admin, _ = _current_admin(self)
        if not admin:
            _redirect(self, "/admin/login")
            return
        synced = 0
        failed = 0
        skipped = 0
        for user in db.list_all_users():
            if user["beta_enabled"] is None:
                skipped += 1
                continue
            ok = _sync_beta_access(user)
            if ok:
                synced += 1
            else:
                failed += 1
            db.log_audit(
                user["id"],
                "admin.beta_resync",
                f"admin={admin['email']}; result={'ok' if ok else 'failed'}",
                _client_ip(self),
            )
        info = (
            f"Sincronizacao beta concluida: {synced} usuario(s) sincronizado(s), "
            f"{failed} falha(s), {skipped} sem regra beta explicita."
        )
        _redirect(self, "/admin?" + urlencode({"info": info}))

    def _post_admin_set_sales_access(self, path: str):
        admin, _ = _current_admin(self)
        if not admin:
            _redirect(self, "/admin/login")
            return
        try:
            user_id = int(path.split("/")[3])
        except (ValueError, IndexError):
            _send_html(self, templates.render_error_page("ID invalido."), 400)
            return
        form = _parse_form(self)
        enabled_raw = (form.get("enabled", "") or "").strip()
        if enabled_raw not in ("0", "1"):
            _send_html(self, templates.render_error_page("Acesso da Inteligencia de Vendas invalido."), 400)
            return
        enabled = enabled_raw == "1"
        db.set_user_sales_access(user_id, enabled)
        action = "liberada" if enabled else "bloqueada"
        db.log_audit(user_id, f"admin.sales_access:{action}", admin["email"], _client_ip(self))
        _sync_beta_user_if_enabled(user_id)
        _redirect(self, "/admin?" + urlencode({"info": f"Inteligencia de Vendas {action} com sucesso"}))

    def _post_internal_beta_access_sync(self):
        if not beta_config.BETA_MODE or not beta_config.bridge_enabled():
            _send_json(self, {"ok": False, "message": "Sincronizacao beta indisponivel"}, 404)
            return
        form = _parse_form(self)
        token = (form.get("assertion", "") or "").strip()
        audience = f"{beta_config.BETA_PUBLIC_URL}/internal/beta/access-sync"
        try:
            payload = beta_bridge.verify_assertion(
                token,
                beta_config.BETA_SHARED_AUTH_SECRET,
                audience,
            )
            beta_enabled = payload["user"].get("beta_enabled")
            if beta_enabled is None:
                raise ValueError("permissao beta ausente")
            if not db.claim_beta_handoff(payload["nonce"], payload["exp"]):
                raise ValueError("sincronizacao beta repetida ou expirada")
            user_id = db.upsert_beta_identity(payload["user"])
            account_count = 0
            if "ml_accounts" in payload:
                account_count = db.sync_beta_ml_accounts(user_id, payload.get("ml_accounts") or [])
            else:
                ml_link = payload.get("ml") or {}
                if ml_link.get("client_id"):
                    db.upsert_user_ml_link(user_id, **ml_link)
                    account_count = 1
            if not beta_enabled:
                db.delete_user_sessions(user_id)
            action = "liberado" if beta_enabled else "bloqueado"
            db.log_audit(user_id, f"beta.access_sync:{action}", "signed-bridge", _client_ip(self))
            _send_json(self, {
                "ok": True,
                "beta_enabled": bool(beta_enabled),
                "account_count": account_count,
            })
        except (ValueError, KeyError, TypeError) as exc:
            _send_json(self, {"ok": False, "message": str(exc)}, 400)

# ------------------ Bootstrap ------------------

def bootstrap():
    """Inicializa banco e admin a partir de variaveis de ambiente."""
    db.init_db()
    admin_email = os.environ.get("ADMIN_EMAIL", "").strip().lower()
    admin_password = os.environ.get("ADMIN_PASSWORD", "")
    if admin_email and admin_password:
        try:
            pwd_hash = auth.hash_password(admin_password)
            db.ensure_admin(admin_email, pwd_hash)
            print(f"[bootstrap] admin pronto: {admin_email}")
        except ValueError as exc:
            print(f"[bootstrap] admin nao configurado: {exc}")
    else:
        print("[bootstrap] ADMIN_EMAIL/ADMIN_PASSWORD nao definidos - painel admin ficara inacessivel ate definir.")
    if not os.environ.get("EDUZZ_WEBHOOK_SECRET"):
        print("[bootstrap] AVISO: EDUZZ_WEBHOOK_SECRET nao definido - webhook rejeitara tudo.")


def main():
    bootstrap()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"[app] ouvindo em http://{HOST}:{PORT}  (versao: {APP_VERSION})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[app] encerrando...")
        server.shutdown()


if __name__ == "__main__":
    main()
