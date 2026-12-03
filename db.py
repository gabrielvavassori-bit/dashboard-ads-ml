"""
Camada de banco de dados (SQLite) para o app.

Tabelas:
- users          : clientes do Gabriel (vindos do webhook Eduzz)
- sessions       : sessões ativas (1 por usuário, evita compartilhamento)
- webhook_events : log idempotente de eventos da Eduzz
- admins         : credenciais do painel admin
- audit_log      : log de acessos relevantes (login, troca de senha, etc.)
"""
import os
import pathlib
import sqlite3
import threading
import time
import hashlib
import json

# Em Render/Railway, monte um disco persistente apontando para /var/data.
# Localmente cai em ./data/app.db
_DEFAULT_DIR = pathlib.Path(os.environ.get("DATA_DIR", "./data"))
_DEFAULT_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = _DEFAULT_DIR / "app.db"

_lock = threading.Lock()


def get_conn():
    """Conexão nova por chamada. SQLite com WAL para concorrência saudável."""
    conn = sqlite3.connect(DB_PATH, timeout=15, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    email             TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name              TEXT,
    phone             TEXT,
    cnpj              TEXT,
    eduzz_buyer_id    TEXT,
    eduzz_contract_id TEXT,
    eduzz_event_at    INTEGER,                          -- ultimo evento de assinatura aplicado (epoch ms)
    access_origin     TEXT NOT NULL DEFAULT 'eduzz',
    plan              TEXT,
    status            TEXT NOT NULL DEFAULT 'pending',  -- pending | active | suspended | refunded | expired
    admin_access_blocked INTEGER NOT NULL DEFAULT 0,   -- bloqueio explicito; independe da Eduzz
    beta_enabled      INTEGER DEFAULT NULL,             -- NULL = allowlist, 1 = liberado, 0 = bloqueado
    sales_enabled     INTEGER NOT NULL DEFAULT 1,       -- 1 = inteligencia de vendas liberada, 0 = bloqueada
    expires_at        INTEGER,                          -- timestamp unix; NULL = sem expiração
    password_hash     TEXT,                             -- NULL ate o primeiro acesso
    created_at        INTEGER NOT NULL,
    updated_at        INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_users_email   ON users(email);
CREATE INDEX IF NOT EXISTS idx_users_status  ON users(status);

CREATE TABLE IF NOT EXISTS sessions (
    token       TEXT PRIMARY KEY,
    user_id     INTEGER NOT NULL,
    created_at  INTEGER NOT NULL,
    last_seen   INTEGER NOT NULL,
    ip          TEXT,
    user_agent  TEXT,
    impersonated_by_admin TEXT,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);

CREATE TABLE IF NOT EXISTS usage_events (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id        INTEGER NOT NULL,
    mode           TEXT NOT NULL CHECK(mode IN ('offline','online')),
    account_id     INTEGER,
    session_digest TEXT,
    utc_date       TEXT NOT NULL,
    occurred_at    INTEGER NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_usage_events_user_time ON usage_events(user_id, occurred_at);
CREATE UNIQUE INDEX IF NOT EXISTS idx_usage_online_once
    ON usage_events(user_id, account_id, session_digest, utc_date) WHERE mode='online';

CREATE TABLE IF NOT EXISTS webhook_events (
    event_id     TEXT PRIMARY KEY,
    event_name   TEXT NOT NULL,
    received_at  INTEGER NOT NULL,
    payload      TEXT NOT NULL,
    payload_hash TEXT,
    status       TEXT NOT NULL DEFAULT 'processed',
    processed_at INTEGER,
    error        TEXT
);

CREATE TABLE IF NOT EXISTS oauth_states (
    state_hash TEXT PRIMARY KEY,
    expires_at INTEGER NOT NULL,
    used_at    INTEGER
);

CREATE TABLE IF NOT EXISTS user_ml_links (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id          INTEGER NOT NULL,
    client_id        TEXT NOT NULL,
    ml_user_id       TEXT,
    nickname         TEXT,
    official_store   TEXT,
    advertiser_id    TEXT,
    seller_id        TEXT,
    site_id          TEXT,
    status           TEXT NOT NULL DEFAULT 'active',
    created_at       INTEGER NOT NULL,
    updated_at       INTEGER NOT NULL,
    last_verified_at INTEGER,
    UNIQUE(user_id),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_user_ml_links_client  ON user_ml_links(client_id);
CREATE INDEX IF NOT EXISTS idx_user_ml_links_status  ON user_ml_links(status);

CREATE TABLE IF NOT EXISTS user_ml_accounts (
    id                       INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id                  INTEGER NOT NULL,
    slot_number              INTEGER NOT NULL,
    client_id                TEXT NOT NULL,
    ml_user_id               TEXT,
    nickname                 TEXT,
    official_store           TEXT,
    advertiser_id            TEXT,
    seller_id                TEXT,
    site_id                  TEXT,
    status                   TEXT NOT NULL DEFAULT 'active',
    admin_granted            INTEGER NOT NULL DEFAULT 0,
    bound_at                 INTEGER NOT NULL,
    last_replaced_at         INTEGER,
    replacement_locked_until INTEGER,
    created_at               INTEGER NOT NULL,
    updated_at               INTEGER NOT NULL,
    last_verified_at         INTEGER,
    UNIQUE(user_id, slot_number),
    UNIQUE(user_id, client_id),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_user_ml_accounts_user_status
    ON user_ml_accounts(user_id, status);
CREATE INDEX IF NOT EXISTS idx_user_ml_accounts_client
    ON user_ml_accounts(client_id);

CREATE TABLE IF NOT EXISTS ml_link_states (
    state_hash  TEXT PRIMARY KEY,
    user_id     INTEGER NOT NULL,
    slot_number INTEGER NOT NULL DEFAULT 1,
    return_to   TEXT NOT NULL,
    expires_at  INTEGER NOT NULL,
    created_at  INTEGER NOT NULL,
    attached_at INTEGER,
    used_at     INTEGER,
    mode        TEXT NOT NULL DEFAULT 'new',
    expected_client_id TEXT NOT NULL DEFAULT '',
    expected_ml_user_id TEXT NOT NULL DEFAULT '',
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS password_reset_tokens (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    used_at INTEGER,
    attempts INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS self_signup_tokens (
    token_hash TEXT PRIMARY KEY,
    email TEXT NOT NULL COLLATE NOCASE,
    name TEXT NOT NULL,
    phone TEXT,
    cnpj TEXT,
    ip_hash TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    used_at INTEGER,
    attempts INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_self_signup_email_created
    ON self_signup_tokens(email, created_at);
CREATE INDEX IF NOT EXISTS idx_self_signup_ip_created
    ON self_signup_tokens(ip_hash, created_at);

CREATE TABLE IF NOT EXISTS admins (
    email         TEXT PRIMARY KEY COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    created_at    INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER,
    action     TEXT NOT NULL,
    detail     TEXT,
    ip         TEXT,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS promotion_action_audit (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id        INTEGER NOT NULL,
    client_id      TEXT NOT NULL,
    item_id        TEXT NOT NULL,
    status         TEXT NOT NULL,
    agent_audit_id TEXT,
    idempotent     INTEGER NOT NULL DEFAULT 0,
    response_json  TEXT NOT NULL DEFAULT '{}',
    created_at     INTEGER NOT NULL,
    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_promotion_action_audit_scope
    ON promotion_action_audit(user_id, client_id, created_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS promotion_bulk_jobs (
    id            TEXT PRIMARY KEY,
    user_id       INTEGER NOT NULL,
    client_id     TEXT NOT NULL,
    status        TEXT NOT NULL,
    total         INTEGER NOT NULL,
    completed     INTEGER NOT NULL DEFAULT 0,
    succeeded     INTEGER NOT NULL DEFAULT 0,
    failed        INTEGER NOT NULL DEFAULT 0,
    request_json  TEXT NOT NULL DEFAULT '[]',
    result_json   TEXT NOT NULL DEFAULT '[]',
    created_at    INTEGER NOT NULL,
    updated_at    INTEGER NOT NULL,
    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_promotion_bulk_jobs_scope
    ON promotion_bulk_jobs(user_id, client_id, created_at DESC);

CREATE TABLE IF NOT EXISTS beta_handoffs (
    nonce_hash TEXT PRIMARY KEY,
    expires_at INTEGER NOT NULL,
    used_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS intelligence_cost_profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    client_id TEXT NOT NULL,
    cost_by_sku_json TEXT NOT NULL DEFAULT '{}',
    cost_by_key_json TEXT NOT NULL DEFAULT '{}',
    profit_tax_rate REAL NOT NULL DEFAULT 0,
    flex_carrier_cost REAL NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL,
    UNIQUE(user_id, client_id),
    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_intelligence_cost_profiles_account
    ON intelligence_cost_profiles(user_id, client_id);

-- Perfil financeiro canonico da conta Mercado Livre. Diferentemente do perfil
-- legado acima, pertence ao client_id e pode ser lido pelo Dash Ads e pela
-- Inteligencia de Vendas independentemente do usuario que o atualizou.
CREATE TABLE IF NOT EXISTS ml_account_financial_profiles (
    client_id TEXT PRIMARY KEY,
    cost_by_sku_json TEXT NOT NULL DEFAULT '{}',
    cost_by_key_json TEXT NOT NULL DEFAULT '{}',
    profit_tax_rate REAL NOT NULL DEFAULT 0,
    flex_carrier_cost REAL NOT NULL DEFAULT 0,
    fiscal_mode TEXT NOT NULL DEFAULT 'simple',
    tax_regime TEXT NOT NULL DEFAULT 'simple',
    fiscal_profile_json TEXT NOT NULL DEFAULT '{}',
    fiscal_by_sku_json TEXT NOT NULL DEFAULT '{}',
    updated_by_user_id INTEGER,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS intelligence_sale_costs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    client_id TEXT NOT NULL,
    order_key TEXT NOT NULL,
    line_key TEXT NOT NULL,
    sale_number TEXT,
    sale_date TEXT,
    sku TEXT,
    mlb TEXT,
    mlbu TEXT,
    family TEXT,
    is_flex INTEGER NOT NULL DEFAULT 0,
    product_revenue REAL NOT NULL DEFAULT 0,
    buyer_price_increase REAL NOT NULL DEFAULT 0,
    shipping_revenue REAL NOT NULL DEFAULT 0,
    selling_fee REAL NOT NULL DEFAULT 0,
    installment_fee REAL NOT NULL DEFAULT 0,
    shipping_fee REAL NOT NULL DEFAULT 0,
    shipping_exchange_cost REAL NOT NULL DEFAULT 0,
    shipping_measurement_cost REAL NOT NULL DEFAULT 0,
    shipping_weight_difference_cost REAL NOT NULL DEFAULT 0,
    discounts REAL NOT NULL DEFAULT 0,
    refunds REAL NOT NULL DEFAULT 0,
    source TEXT,
    raw_json TEXT NOT NULL DEFAULT '{}',
    captured_at TEXT,
    updated_at INTEGER NOT NULL,
    UNIQUE(user_id, client_id, order_key, line_key),
    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_intelligence_sale_costs_account
    ON intelligence_sale_costs(user_id, client_id);
"""


def init_db():
    """Cria as tabelas se ainda não existirem. Idempotente."""
    with _lock:
        conn = get_conn()
        try:
            conn.executescript(SCHEMA)
            columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(webhook_events)")
            }
            migrations = {
                "payload_hash": "ALTER TABLE webhook_events ADD COLUMN payload_hash TEXT",
                "status": (
                    "ALTER TABLE webhook_events ADD COLUMN status "
                    "TEXT NOT NULL DEFAULT 'processed'"
                ),
                "processed_at": "ALTER TABLE webhook_events ADD COLUMN processed_at INTEGER",
                "error": "ALTER TABLE webhook_events ADD COLUMN error TEXT",
            }
            for column, statement in migrations.items():
                if column not in columns:
                    conn.execute(statement)
            conn.execute(
                """UPDATE webhook_events
                   SET status='processed',
                       processed_at=COALESCE(processed_at, received_at)
                   WHERE status IS NULL OR status=''"""
            )
            conn.execute(
                """CREATE INDEX IF NOT EXISTS idx_webhook_events_status
                   ON webhook_events(status)"""
            )
            user_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(users)")
            }
            if "access_origin" not in user_columns:
                conn.execute(
                    "ALTER TABLE users ADD COLUMN access_origin TEXT NOT NULL DEFAULT 'eduzz'"
                )
                conn.execute(
                    """UPDATE users
                       SET access_origin=CASE
                         WHEN COALESCE(eduzz_buyer_id,'')<>'' OR COALESCE(eduzz_contract_id,'')<>'' THEN 'eduzz'
                         ELSE 'manual'
                       END"""
                )
            if "phone" not in user_columns:
                conn.execute("ALTER TABLE users ADD COLUMN phone TEXT")
            if "cnpj" not in user_columns:
                conn.execute("ALTER TABLE users ADD COLUMN cnpj TEXT")
            if "eduzz_event_at" not in user_columns:
                conn.execute("ALTER TABLE users ADD COLUMN eduzz_event_at INTEGER")
            signup_columns = {row["name"] for row in conn.execute("PRAGMA table_info(self_signup_tokens)")}
            if "phone" not in signup_columns:
                conn.execute("ALTER TABLE self_signup_tokens ADD COLUMN phone TEXT")
            if "cnpj" not in signup_columns:
                conn.execute("ALTER TABLE self_signup_tokens ADD COLUMN cnpj TEXT")
            if "admin_access_blocked" not in user_columns:
                conn.execute("ALTER TABLE users ADD COLUMN admin_access_blocked INTEGER NOT NULL DEFAULT 0")
                # Preserve administratively suspended legacy accounts. Billing-only
                # suspensions have an explicit webhook/reconciliation audit trail.
                conn.execute("""UPDATE users SET admin_access_blocked=1
                    WHERE COALESCE((SELECT CASE WHEN action IN (
                        'admin.set_status:suspended', 'admin.set_status:expired',
                        'admin.set_status:refunded', 'admin.set_status:pending') THEN 1 ELSE 0 END
                        FROM audit_log WHERE user_id=users.id
                        AND (action LIKE 'admin.set_status:%' OR action LIKE 'admin.grant_access:%')
                        ORDER BY id DESC LIMIT 1), 0)=1
                      OR (status='suspended' AND NOT EXISTS (
                        SELECT 1 FROM audit_log WHERE user_id=users.id
                        AND (action='eduzz.reconcile_suspended'
                          OR action='webhook.contract_suspended'
                          OR (action LIKE 'webhook.%' AND detail='suspended'))))""")
            if "beta_enabled" not in user_columns:
                conn.execute("ALTER TABLE users ADD COLUMN beta_enabled INTEGER DEFAULT NULL")
            if "sales_enabled" not in user_columns:
                conn.execute("ALTER TABLE users ADD COLUMN sales_enabled INTEGER NOT NULL DEFAULT 1")
            if "ml_slot_limit" not in user_columns:
                conn.execute("ALTER TABLE users ADD COLUMN ml_slot_limit INTEGER NOT NULL DEFAULT 1")
            conn.execute(
                """UPDATE users
                   SET sales_enabled=1
                   WHERE status='active' AND (sales_enabled IS NULL OR sales_enabled NOT IN (0,1))"""
            )
            ml_link_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(user_ml_links)")
            }
            ml_link_migrations = {
                "ml_user_id": "ALTER TABLE user_ml_links ADD COLUMN ml_user_id TEXT",
                "nickname": "ALTER TABLE user_ml_links ADD COLUMN nickname TEXT",
                "official_store": "ALTER TABLE user_ml_links ADD COLUMN official_store TEXT",
                "advertiser_id": "ALTER TABLE user_ml_links ADD COLUMN advertiser_id TEXT",
                "seller_id": "ALTER TABLE user_ml_links ADD COLUMN seller_id TEXT",
                "site_id": "ALTER TABLE user_ml_links ADD COLUMN site_id TEXT",
                "last_verified_at": "ALTER TABLE user_ml_links ADD COLUMN last_verified_at INTEGER",
            }
            for column, statement in ml_link_migrations.items():
                if column not in ml_link_columns:
                    conn.execute(statement)
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_user_ml_links_user_unique ON user_ml_links(user_id)"
            )
            ml_state_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(ml_link_states)")
            }
            if "attached_at" not in ml_state_columns:
                conn.execute("ALTER TABLE ml_link_states ADD COLUMN attached_at INTEGER")
            if "slot_number" not in ml_state_columns:
                conn.execute("ALTER TABLE ml_link_states ADD COLUMN slot_number INTEGER NOT NULL DEFAULT 1")
            for column in ("mode", "expected_client_id", "expected_ml_user_id"):
                if column not in ml_state_columns:
                    default = "new" if column == "mode" else ""
                    conn.execute(
                        f"ALTER TABLE ml_link_states ADD COLUMN {column} TEXT NOT NULL DEFAULT '{default}'"
                    )
            session_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(sessions)")
            }
            if "selected_ml_account_id" not in session_columns:
                conn.execute("ALTER TABLE sessions ADD COLUMN selected_ml_account_id INTEGER")
            if "impersonated_by_admin" not in session_columns:
                conn.execute("ALTER TABLE sessions ADD COLUMN impersonated_by_admin TEXT")
            conn.execute(
                """INSERT OR IGNORE INTO user_ml_accounts
                   (user_id, slot_number, client_id, ml_user_id, nickname,
                    official_store, advertiser_id, seller_id, site_id, status,
                    admin_granted, bound_at, created_at, updated_at, last_verified_at)
                   SELECT user_id, 1, client_id, ml_user_id, nickname,
                          official_store, advertiser_id, seller_id, site_id, status,
                          0, created_at, created_at, updated_at, last_verified_at
                   FROM user_ml_links"""
            )
            finance_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(ml_account_financial_profiles)")
            }
            finance_migrations = {
                "cost_by_sku_json": "ALTER TABLE ml_account_financial_profiles ADD COLUMN cost_by_sku_json TEXT NOT NULL DEFAULT '{}'",
                "cost_by_key_json": "ALTER TABLE ml_account_financial_profiles ADD COLUMN cost_by_key_json TEXT NOT NULL DEFAULT '{}'",
                "profit_tax_rate": "ALTER TABLE ml_account_financial_profiles ADD COLUMN profit_tax_rate REAL NOT NULL DEFAULT 0",
                "flex_carrier_cost": "ALTER TABLE ml_account_financial_profiles ADD COLUMN flex_carrier_cost REAL NOT NULL DEFAULT 0",
                "fiscal_mode": "ALTER TABLE ml_account_financial_profiles ADD COLUMN fiscal_mode TEXT NOT NULL DEFAULT 'simple'",
                "tax_regime": "ALTER TABLE ml_account_financial_profiles ADD COLUMN tax_regime TEXT NOT NULL DEFAULT 'simple'",
                "fiscal_profile_json": "ALTER TABLE ml_account_financial_profiles ADD COLUMN fiscal_profile_json TEXT NOT NULL DEFAULT '{}'",
                "fiscal_by_sku_json": "ALTER TABLE ml_account_financial_profiles ADD COLUMN fiscal_by_sku_json TEXT NOT NULL DEFAULT '{}'",
                "updated_by_user_id": "ALTER TABLE ml_account_financial_profiles ADD COLUMN updated_by_user_id INTEGER",
                "updated_at": "ALTER TABLE ml_account_financial_profiles ADD COLUMN updated_at INTEGER NOT NULL DEFAULT 0",
            }
            for column, statement in finance_migrations.items():
                if column not in finance_columns:
                    conn.execute(statement)

            # Migra uma unica vez o perfil legado mais recente de cada conta.
            # INSERT OR IGNORE garante que uma configuracao canonica existente
            # nunca seja substituida por dados antigos durante um novo boot.
            legacy_profiles = conn.execute(
                """SELECT p.* FROM intelligence_cost_profiles p
                   INNER JOIN (
                     SELECT client_id, MAX(updated_at) AS updated_at
                     FROM intelligence_cost_profiles GROUP BY client_id
                   ) latest
                   ON latest.client_id=p.client_id AND latest.updated_at=p.updated_at
                   ORDER BY p.id DESC"""
            ).fetchall()
            migrated_clients = set()
            for profile in legacy_profiles:
                client_id = str(profile["client_id"] or "").strip()
                if not client_id or client_id in migrated_clients:
                    continue
                migrated_clients.add(client_id)
                conn.execute(
                    """INSERT OR IGNORE INTO ml_account_financial_profiles
                       (client_id, cost_by_sku_json, cost_by_key_json,
                        profit_tax_rate, flex_carrier_cost, updated_by_user_id, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (client_id, profile["cost_by_sku_json"], profile["cost_by_key_json"],
                     profile["profit_tax_rate"], profile["flex_carrier_cost"],
                     profile["user_id"], profile["updated_at"]),
                )
        finally:
            conn.close()


def now() -> int:
    return int(time.time())


def _json_object(value):
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(value or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}


def get_intelligence_finance_cache(user_id, client_id):
    client_id = str(client_id or "").strip()
    if not client_id:
        return {"profile": {}, "saleCosts": []}
    conn = get_conn()
    try:
        profile = conn.execute(
            "SELECT * FROM ml_account_financial_profiles WHERE client_id=?",
            (client_id,),
        ).fetchone()
        if not profile:
            profile = conn.execute(
                "SELECT * FROM intelligence_cost_profiles WHERE user_id=? AND client_id=?",
                (user_id, client_id),
            ).fetchone()
        rows = conn.execute(
            """SELECT * FROM intelligence_sale_costs
               WHERE user_id=? AND client_id=? ORDER BY sale_date, id""",
            (user_id, client_id),
        ).fetchall()
        result_profile = {}
        if profile:
            result_profile = {
                "costBySku": _json_object(profile["cost_by_sku_json"]),
                "costByKey": _json_object(profile["cost_by_key_json"]),
                "profitTaxRate": float(profile["profit_tax_rate"] or 0),
                "flexCarrierCost": float(profile["flex_carrier_cost"] or 0),
                "fiscalMode": profile["fiscal_mode"] if "fiscal_mode" in profile.keys() else "simple",
                "taxRegime": profile["tax_regime"] if "tax_regime" in profile.keys() else "simple",
                "fiscalProfile": _json_object(profile["fiscal_profile_json"]) if "fiscal_profile_json" in profile.keys() else {},
                "fiscalBySku": _json_object(profile["fiscal_by_sku_json"]) if "fiscal_by_sku_json" in profile.keys() else {},
                "updatedByUserId": profile["updated_by_user_id"] if "updated_by_user_id" in profile.keys() else user_id,
                "updatedAt": profile["updated_at"] or 0,
            }
        sale_costs = []
        for row in rows:
            sale_costs.append({
                "id": row["line_key"], "orderKey": row["order_key"], "lineKey": row["line_key"],
                "saleNumber": row["sale_number"] or "", "date": row["sale_date"] or "",
                "sku": row["sku"] or "", "mlb": row["mlb"] or "", "mlbu": row["mlbu"] or "",
                "family": row["family"] or "", "isFlex": bool(row["is_flex"]),
                "productRevenue": row["product_revenue"], "buyerPriceIncrease": row["buyer_price_increase"],
                "shippingRevenue": row["shipping_revenue"], "sellingFee": row["selling_fee"],
                "installmentFee": row["installment_fee"], "shippingFee": row["shipping_fee"],
                "shippingExchangeCost": row["shipping_exchange_cost"],
                "shippingMeasurementCost": row["shipping_measurement_cost"],
                "shippingWeightDifferenceCost": row["shipping_weight_difference_cost"],
                "discounts": row["discounts"], "refunds": row["refunds"],
                "source": row["source"] or "", "raw": _json_object(row["raw_json"]),
                "capturedAt": row["captured_at"] or "",
            })
        return {"profile": result_profile, "saleCosts": sale_costs}
    finally:
        conn.close()


def update_finance_skus(user_id, client_id, changes):
    """Apply selected SKU edits without replacing another tab's account-wide maps."""
    client_id = str(client_id or "").strip()
    if not client_id or not changes:
        raise ValueError("Conta ou SKUs invalidos.")
    conn = get_conn()
    try:
        with _lock:
            conn.execute("BEGIN IMMEDIATE")
            current = conn.execute(
                "SELECT cost_by_sku_json, fiscal_by_sku_json FROM ml_account_financial_profiles WHERE client_id=?",
                (client_id,),
            ).fetchone()
            costs = _json_object(current["cost_by_sku_json"]) if current else {}
            fiscal = _json_object(current["fiscal_by_sku_json"]) if current else {}
            for change in changes:
                sku = change["sku"]
                actual_cost = costs.get(sku)
                actual_fiscal = fiscal.get(sku)
                patch = change.get("fiscalPatch")
                expected_fiscal = change["expectedFiscal"] or {}
                conflict = ("cost" in change and actual_cost != change["expectedCost"])
                if patch is None:
                    conflict = conflict or actual_fiscal != change["expectedFiscal"]
                else:
                    conflict = conflict or any((actual_fiscal or {}).get(field) != expected_fiscal.get(field) for field in patch)
                if conflict:
                    conn.execute("ROLLBACK")
                    raise ValueError("Cadastro alterado em outra aba. Atualize a pagina antes de salvar.")
            for change in changes:
                sku = change["sku"]
                if "cost" in change:
                    if change["cost"] is None:
                        costs.pop(sku, None)
                    else:
                        costs[sku] = change["cost"]
                patch = change.get("fiscalPatch")
                if patch is None:
                    fiscal[sku] = change["fiscal"]
                elif patch:
                    fiscal[sku] = {**(fiscal.get(sku) or {}), **patch}
            ts = now()
            conn.execute(
                """INSERT INTO ml_account_financial_profiles
                   (client_id,cost_by_sku_json,fiscal_by_sku_json,updated_by_user_id,updated_at)
                   VALUES (?,?,?,?,?) ON CONFLICT(client_id) DO UPDATE SET
                   cost_by_sku_json=excluded.cost_by_sku_json,
                   fiscal_by_sku_json=excluded.fiscal_by_sku_json,
                   updated_by_user_id=excluded.updated_by_user_id,updated_at=excluded.updated_at""",
                (client_id, json.dumps(costs, ensure_ascii=True),
                 json.dumps(fiscal, ensure_ascii=True), user_id, ts),
            )
            conn.execute("COMMIT")
        return get_intelligence_finance_cache(user_id, client_id)["profile"]
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def upsert_intelligence_finance_cache(user_id, client_id, profile, rows):
    client_id = str(client_id or "").strip()
    if not client_id:
        raise ValueError("Conta Mercado Livre nao identificada.")
    profile = profile if isinstance(profile, dict) else {}
    rows = rows if isinstance(rows, list) else []
    ts = now()
    conn = get_conn()
    try:
        with _lock:
            conn.execute("BEGIN")
            current = conn.execute(
                "SELECT * FROM ml_account_financial_profiles WHERE client_id=?",
                (client_id,),
            ).fetchone()
            profile_columns = {
                "costBySku": "cost_by_sku_json",
                "costByKey": "cost_by_key_json",
                "profitTaxRate": "profit_tax_rate",
                "flexCarrierCost": "flex_carrier_cost",
                "fiscalMode": "fiscal_mode",
                "taxRegime": "tax_regime",
                "fiscalProfile": "fiscal_profile_json",
                "fiscalBySku": "fiscal_by_sku_json",
            }
            def retained(name, default):
                if name in profile:
                    if name in {"costBySku", "fiscalBySku"} and current:
                        prior = _json_object(current[profile_columns[name]])
                        return {**prior, **(profile[name] or {})}
                    return profile[name]
                column = profile_columns.get(name)
                if not current or not column or column not in current.keys():
                    return default
                value = current[column]
                if name in {"costBySku", "costByKey", "fiscalProfile", "fiscalBySku"}:
                    return _json_object(value)
                return value

            conn.execute(
                """INSERT INTO ml_account_financial_profiles
                   (client_id, cost_by_sku_json, cost_by_key_json,
                    profit_tax_rate, flex_carrier_cost, fiscal_mode, tax_regime,
                    fiscal_profile_json, fiscal_by_sku_json, updated_by_user_id, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(client_id) DO UPDATE SET
                    cost_by_sku_json=excluded.cost_by_sku_json,
                    cost_by_key_json=excluded.cost_by_key_json,
                    profit_tax_rate=excluded.profit_tax_rate,
                    flex_carrier_cost=excluded.flex_carrier_cost,
                    fiscal_mode=excluded.fiscal_mode,
                    tax_regime=excluded.tax_regime,
                    fiscal_profile_json=excluded.fiscal_profile_json,
                    fiscal_by_sku_json=excluded.fiscal_by_sku_json,
                    updated_by_user_id=excluded.updated_by_user_id,
                    updated_at=excluded.updated_at""",
                (client_id,
                 json.dumps(retained("costBySku", {}) or {}, ensure_ascii=True),
                 json.dumps(retained("costByKey", {}) or {}, ensure_ascii=True),
                 float(retained("profitTaxRate", 0) or 0),
                 float(retained("flexCarrierCost", 0) or 0),
                 str(retained("fiscalMode", "simple") or "simple"),
                 str(retained("taxRegime", "simple") or "simple"),
                 json.dumps(retained("fiscalProfile", {}) or {}, ensure_ascii=True),
                 json.dumps(retained("fiscalBySku", {}) or {}, ensure_ascii=True),
                 user_id, ts),
            )
            conn.execute(
                """INSERT INTO intelligence_cost_profiles
                   (user_id, client_id, cost_by_sku_json, cost_by_key_json,
                    profit_tax_rate, flex_carrier_cost, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(user_id, client_id) DO UPDATE SET
                    cost_by_sku_json=excluded.cost_by_sku_json,
                    cost_by_key_json=excluded.cost_by_key_json,
                    profit_tax_rate=excluded.profit_tax_rate,
                    flex_carrier_cost=excluded.flex_carrier_cost,
                    updated_at=excluded.updated_at""",
                (user_id, client_id, json.dumps(profile.get("costBySku") or {}, ensure_ascii=True),
                 json.dumps(profile.get("costByKey") or {}, ensure_ascii=True),
                 float(profile.get("profitTaxRate") or 0), float(profile.get("flexCarrierCost") or 0), ts),
            )
            for row in rows:
                conn.execute(
                    """INSERT INTO intelligence_sale_costs
                       (user_id, client_id, order_key, line_key, sale_number, sale_date,
                        sku, mlb, mlbu, family, is_flex, product_revenue, buyer_price_increase,
                        shipping_revenue, selling_fee, installment_fee, shipping_fee,
                        shipping_exchange_cost, shipping_measurement_cost,
                        shipping_weight_difference_cost, discounts, refunds, source, raw_json,
                        captured_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(user_id, client_id, order_key, line_key) DO UPDATE SET
                        sale_number=excluded.sale_number, sale_date=excluded.sale_date,
                        sku=excluded.sku, mlb=excluded.mlb, mlbu=excluded.mlbu, family=excluded.family,
                        is_flex=excluded.is_flex, product_revenue=excluded.product_revenue,
                        buyer_price_increase=excluded.buyer_price_increase, shipping_revenue=excluded.shipping_revenue,
                        selling_fee=excluded.selling_fee, installment_fee=excluded.installment_fee,
                        shipping_fee=excluded.shipping_fee, shipping_exchange_cost=excluded.shipping_exchange_cost,
                        shipping_measurement_cost=excluded.shipping_measurement_cost,
                        shipping_weight_difference_cost=excluded.shipping_weight_difference_cost,
                        discounts=excluded.discounts, refunds=excluded.refunds, source=excluded.source,
                        raw_json=excluded.raw_json, captured_at=excluded.captured_at, updated_at=excluded.updated_at""",
                    (user_id, client_id, row["orderKey"], row["lineKey"], row.get("saleNumber", ""), row.get("date", ""),
                     row.get("sku", ""), row.get("mlb", ""), row.get("mlbu", ""), row.get("family", ""),
                     1 if row.get("isFlex") else 0, row.get("productRevenue", 0), row.get("buyerPriceIncrease", 0),
                     row.get("shippingRevenue", 0), row.get("sellingFee", 0), row.get("installmentFee", 0),
                     row.get("shippingFee", 0), row.get("shippingExchangeCost", 0), row.get("shippingMeasurementCost", 0),
                     row.get("shippingWeightDifferenceCost", 0), row.get("discounts", 0), row.get("refunds", 0),
                     row.get("source", ""), json.dumps(row.get("raw") or {}, ensure_ascii=True), row.get("capturedAt", ""), ts),
                )
            conn.commit()
        return {"profile": 1, "saleCosts": len(rows)}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ---------- USERS ----------

class EduzzIdentityConflict(ValueError):
    """A identidade Eduzz recebida nao corresponde ao cadastro existente."""


class EduzzStaleEvent(ValueError):
    """Um evento antigo ou sem data nao pode substituir um estado datado."""


def _eduzz_identity_guard(conn, row, email, buyer_id, contract_id, *, allow_new_contract):
    """Confere IDs sem usar correspondencia aproximada de nome ou e-mail."""
    for field, incoming in (("eduzz_buyer_id", buyer_id), ("eduzz_contract_id", contract_id)):
        if incoming:
            other = conn.execute(
                f"SELECT id FROM users WHERE {field}=? AND id<>?",
                (incoming, row["id"] if row else -1),
            ).fetchone()
            if other:
                raise EduzzIdentityConflict("eduzz_id_owned_by_another_user")
    if row:
        if row["eduzz_buyer_id"] and buyer_id != row["eduzz_buyer_id"]:
            raise EduzzIdentityConflict("buyer_id_mismatch")
        if row["eduzz_contract_id"] and contract_id != row["eduzz_contract_id"]:
            if not allow_new_contract:
                raise EduzzIdentityConflict("contract_id_mismatch")


def _eduzz_event_guard(row, event_at):
    if row and row["eduzz_event_at"] is not None:
        if event_at is None or event_at <= row["eduzz_event_at"]:
            raise EduzzStaleEvent("older_or_undated_event")

def upsert_user_from_webhook(
    email: str,
    name: str,
    buyer_id: str,
    contract_id: str,
    plan: str,
    status: str,
    expires_at,
    event_at=None,
):
    """Cria ou atualiza um usuário a partir de um evento da Eduzz."""
    email = (email or "").strip().lower()
    if not email:
        return None
    buyer_id = str(buyer_id or "").strip()
    contract_id = str(contract_id or "").strip()
    if not buyer_id or not contract_id:
        raise EduzzIdentityConflict("missing_buyer_or_contract_id")
    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute("SELECT * FROM users WHERE email=?", (email,))
        row = cur.fetchone()
        _eduzz_identity_guard(conn, row, email, buyer_id, contract_id, allow_new_contract=True)
        if row and row["eduzz_contract_id"] and row["eduzz_contract_id"] != contract_id and event_at is None:
            raise EduzzStaleEvent("undated_contract_change")
        _eduzz_event_guard(row, event_at)
        ts = now()
        if row:
            access_origin = "manual_promoted_eduzz" if row["access_origin"] == "manual" else "eduzz"
            conn.execute(
                """UPDATE users
                   SET name=COALESCE(?, name),
                       eduzz_buyer_id=COALESCE(?, eduzz_buyer_id),
                       eduzz_contract_id=COALESCE(?, eduzz_contract_id),
                       eduzz_event_at=COALESCE(?, eduzz_event_at),
                       access_origin=?,
                       plan=COALESCE(?, plan),
                       status=?,
                       expires_at=?,
                       beta_enabled=CASE WHEN access_origin='self_service' THEN NULL ELSE beta_enabled END,
                       sales_enabled=CASE WHEN access_origin='self_service' THEN 1 ELSE sales_enabled END,
                       updated_at=?
                   WHERE id=?""",
                (name, buyer_id, contract_id, event_at, access_origin, plan, status, expires_at, ts, row["id"]),
            )
            user_id = row["id"]
        else:
            cur = conn.execute(
                """INSERT INTO users
                   (email, name, eduzz_buyer_id, eduzz_contract_id, eduzz_event_at, access_origin, plan, status, expires_at, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (email, name, buyer_id, contract_id, event_at, "eduzz", plan, status, expires_at, ts, ts),
            )
            user_id = cur.lastrowid
        conn.execute("COMMIT")
        return user_id
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def revoke_user_from_webhook(email, buyer_id, contract_id, status, event_at=None):
    """Revoga somente a assinatura atual, nunca outra conta ou contrato."""
    email = (email or "").strip().lower()
    buyer_id = str(buyer_id or "").strip()
    contract_id = str(contract_id or "").strip()
    if not email or not buyer_id or not contract_id:
        raise EduzzIdentityConflict("missing_buyer_or_contract_id")
    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        if not row:
            conn.execute("COMMIT")
            return None
        if not row["eduzz_buyer_id"] or not row["eduzz_contract_id"]:
            raise EduzzIdentityConflict("subscription_not_bound")
        _eduzz_identity_guard(conn, row, email, buyer_id, contract_id, allow_new_contract=False)
        _eduzz_event_guard(row, event_at)
        conn.execute(
            "UPDATE users SET status=?, eduzz_event_at=COALESCE(?, eduzz_event_at), updated_at=? WHERE id=?",
            (status, event_at, now(), row["id"]),
        )
        conn.execute("COMMIT")
        return row["id"]
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def upsert_manual_user(
    email: str,
    name: str = "",
    plan: str = "",
    status: str = "active",
    expires_at=None,
):
    """Cria ou atualiza um usuario manualmente pelo painel admin."""
    email = (email or "").strip().lower()
    if not email:
        return None
    name = (name or "").strip()
    plan = (plan or "").strip()
    conn = get_conn()
    try:
        cur = conn.execute("SELECT id FROM users WHERE email=?", (email,))
        row = cur.fetchone()
        ts = now()
        if row:
            conn.execute(
                """UPDATE users
                   SET name=?,
                       access_origin='manual',
                       plan=?,
                       status=?,
                       expires_at=?,
                       updated_at=?
                   WHERE id=?""",
                (name or None, plan or None, status, expires_at, ts, row["id"]),
            )
            return row["id"]
        cur = conn.execute(
            """INSERT INTO users
               (email, name, access_origin, plan, status, expires_at, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (email, name or None, "manual", plan or None, status, expires_at, ts, ts),
        )
        return cur.lastrowid
    finally:
        conn.close()


def _expire_overdue_active_users(conn, where_clause: str = "", params=()):
    """Normaliza usuarios ativos que ja passaram da data de expiracao."""
    sql = (
        "UPDATE users "
        "SET status='expired', updated_at=? "
        "WHERE status='active' "
        "AND expires_at IS NOT NULL "
        "AND expires_at > 0 "
        "AND expires_at < ?"
    )
    sql_params = [now(), now()]
    if where_clause:
        sql += f" AND {where_clause}"
        sql_params.extend(params)
    conn.execute(sql, tuple(sql_params))


def get_user_by_email(email: str):
    if not email:
        return None
    conn = get_conn()
    try:
        normalized_email = email.strip().lower()
        _expire_overdue_active_users(conn, "email=?", (normalized_email,))
        cur = conn.execute("SELECT * FROM users WHERE email=?", (normalized_email,))
        return cur.fetchone()
    finally:
        conn.close()


def get_user_by_id(user_id: int):
    conn = get_conn()
    try:
        _expire_overdue_active_users(conn, "id=?", (user_id,))
        cur = conn.execute("SELECT * FROM users WHERE id=?", (user_id,))
        return cur.fetchone()
    finally:
        conn.close()


def list_active_ml_links_for_user(user_id: int):
    conn = get_conn()
    try:
        return conn.execute(
            """SELECT * FROM user_ml_accounts
               WHERE user_id=? AND status='active'
               ORDER BY slot_number, id""",
            (user_id,),
        ).fetchall()
    finally:
        conn.close()


def get_ml_account_for_user(user_id: int, account_id: int):
    conn = get_conn()
    try:
        return conn.execute(
            """SELECT * FROM user_ml_accounts
               WHERE id=? AND user_id=? AND status='active'""",
            (account_id, user_id),
        ).fetchone()
    finally:
        conn.close()


def get_active_ml_account_by_id(account_id: int):
    """Read-only lookup used exclusively by the transient Admin Demo mode."""
    conn = get_conn()
    try:
        return conn.execute(
            "SELECT * FROM user_ml_accounts WHERE id=? AND status='active'",
            (int(account_id),),
        ).fetchone()
    finally:
        conn.close()


def list_active_ml_accounts_for_admin():
    """Lists existing active links for the Admin selector without changing them."""
    conn = get_conn()
    try:
        rows = conn.execute(
            """SELECT a.*, u.email AS user_email, u.name AS user_name
               FROM user_ml_accounts a
               JOIN users u ON u.id=a.user_id
               WHERE a.status='active'
               ORDER BY COALESCE(a.official_store, a.nickname, a.client_id), a.id"""
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def get_ml_account_by_slot(user_id: int, slot_number: int):
    conn = get_conn()
    try:
        return conn.execute(
            """SELECT * FROM user_ml_accounts
               WHERE user_id=? AND slot_number=? AND status='active'""",
            (user_id, int(slot_number)),
        ).fetchone()
    finally:
        conn.close()


def get_active_ml_link_for_user(user_id: int, selected_account_id=None):
    if selected_account_id is not None:
        return get_ml_account_for_user(user_id, int(selected_account_id))
    links = list_active_ml_links_for_user(user_id)
    return links[0] if len(links) == 1 else None


def claim_beta_handoff(nonce: str, expires_at: int) -> bool:
    """Consumes a bridge nonce exactly once in this environment."""
    if not nonce:
        return False
    nonce_hash = hashlib.sha256(nonce.encode("utf-8")).hexdigest()
    ts = now()
    with _lock:
        conn = get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM beta_handoffs WHERE expires_at<?", (ts,))
            existing = conn.execute(
                "SELECT nonce_hash FROM beta_handoffs WHERE nonce_hash=?",
                (nonce_hash,),
            ).fetchone()
            if existing or int(expires_at) <= ts:
                conn.execute("ROLLBACK")
                return False
            conn.execute(
                "INSERT INTO beta_handoffs (nonce_hash, expires_at, used_at) VALUES (?,?,?)",
                (nonce_hash, int(expires_at), ts),
            )
            conn.execute("COMMIT")
            return True
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()


def upsert_beta_identity(identity: dict) -> int:
    """Materializes a beta user without importing a password or credential."""
    email = (identity.get("email") or "").strip().lower()
    if not email:
        raise ValueError("email beta ausente")
    ts = now()
    conn = get_conn()
    try:
        existing = conn.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
        values = (
            identity.get("name") or "",
            identity.get("plan") or "beta",
            identity.get("status") or "active",
            identity.get("beta_enabled"),
            1 if identity.get("sales_enabled", True) else 0,
            max(1, min(5, int(identity.get("ml_slot_limit") or 1))),
            identity.get("expires_at"),
            ts,
        )
        if existing:
            conn.execute(
                """UPDATE users SET name=?, plan=?, status=?, beta_enabled=?, sales_enabled=?,
                   ml_slot_limit=?, expires_at=?,
                   access_origin='beta_bridge', updated_at=? WHERE id=?""",
                (*values, existing["id"]),
            )
            return int(existing["id"])
        cur = conn.execute(
            """INSERT INTO users
               (email, name, access_origin, plan, status, beta_enabled, sales_enabled,
                ml_slot_limit, expires_at, created_at, updated_at)
               VALUES (?,?, 'beta_bridge', ?,?,?,?,?,?,?,?)""",
            (email, values[0], values[1], values[2], values[3], values[4], values[5], values[6], ts, ts),
        )
        return int(cur.lastrowid)
    finally:
        conn.close()


def upsert_user_ml_link(
    user_id: int,
    client_id: str,
    ml_user_id: str = "",
    nickname: str = "",
    official_store: str = "",
    advertiser_id: str = "",
    seller_id: str = "",
    site_id: str = "",
    status: str = "active",
    slot_number: int = 1,
    admin_granted: bool = False,
    allow_replacement: bool = False,
    _conn=None,
):
    slot_number = int(slot_number or 1)
    if slot_number < 1 or slot_number > 5:
        raise ValueError("slot_number deve ficar entre 1 e 5")
    client_id = (client_id or "").strip()
    if not client_id:
        raise ValueError("client_id obrigatorio")
    conn = _conn or get_conn()
    try:
        ts = now()
        user = conn.execute(
            "SELECT ml_slot_limit FROM users WHERE id=?",
            (user_id,),
        ).fetchone()
        if not user:
            raise ValueError("usuario nao encontrado")
        if slot_number > int(user["ml_slot_limit"] or 1):
            raise ValueError("slot nao liberado para este usuario")
        existing = conn.execute(
            "SELECT * FROM user_ml_accounts WHERE user_id=? AND slot_number=?",
            (user_id, slot_number),
        ).fetchone()
        duplicate = conn.execute(
            "SELECT id, slot_number FROM user_ml_accounts WHERE user_id=? AND client_id=?",
            (user_id, client_id),
        ).fetchone()
        if duplicate and (not existing or duplicate["id"] != existing["id"]):
            raise ValueError(f"esta conta Mercado Livre ja ocupa o slot {duplicate['slot_number']}")
        if existing:
            replacing = existing["client_id"] != client_id
            locked_until = int(existing["replacement_locked_until"] or 0)
            if replacing and locked_until > ts and not allow_replacement:
                raise ValueError("este slot so podera trocar de conta apos o fim do ciclo de 30 dias")
            conn.execute(
                """UPDATE user_ml_accounts
                   SET client_id=?,
                       ml_user_id=?,
                       nickname=?,
                       official_store=?,
                       advertiser_id=?,
                       seller_id=?,
                       site_id=?,
                       status=?,
                       admin_granted=?,
                       bound_at=CASE WHEN client_id<>? THEN ? ELSE bound_at END,
                       last_replaced_at=CASE WHEN client_id<>? THEN ? ELSE last_replaced_at END,
                       replacement_locked_until=CASE WHEN client_id<>? THEN ? ELSE replacement_locked_until END,
                       updated_at=?,
                       last_verified_at=?
                   WHERE id=?""",
                (
                    client_id,
                    ml_user_id,
                    nickname,
                    official_store,
                    advertiser_id,
                    seller_id,
                    site_id,
                    status,
                    1 if admin_granted else int(existing["admin_granted"] or 0),
                    client_id,
                    ts,
                    client_id,
                    ts,
                    client_id,
                    ts + (30 * 86400),
                    ts,
                    ts,
                    existing["id"],
                ),
            )
            account_id = int(existing["id"])
        else:
            cur = conn.execute(
                """INSERT INTO user_ml_accounts
                   (user_id, slot_number, client_id, ml_user_id, nickname, official_store,
                    advertiser_id, seller_id, site_id, status, admin_granted, bound_at,
                    created_at, updated_at, last_verified_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    user_id,
                    slot_number,
                    client_id,
                    ml_user_id,
                    nickname,
                    official_store,
                    advertiser_id,
                    seller_id,
                    site_id,
                    status,
                    1 if admin_granted else 0,
                    ts,
                    ts,
                    ts,
                    ts,
                ),
            )
            account_id = int(cur.lastrowid)
        if slot_number == 1:
            legacy = conn.execute(
                "SELECT id FROM user_ml_links WHERE user_id=?",
                (user_id,),
            ).fetchone()
            values = (
                client_id, ml_user_id, nickname, official_store, advertiser_id,
                seller_id, site_id, status, ts, ts,
            )
            if legacy:
                conn.execute(
                    """UPDATE user_ml_links SET client_id=?, ml_user_id=?, nickname=?,
                       official_store=?, advertiser_id=?, seller_id=?, site_id=?, status=?,
                       updated_at=?, last_verified_at=? WHERE id=?""",
                    (*values, legacy["id"]),
                )
            else:
                conn.execute(
                    """INSERT INTO user_ml_links
                       (user_id, client_id, ml_user_id, nickname, official_store,
                        advertiser_id, seller_id, site_id, status, created_at,
                        updated_at, last_verified_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (user_id, client_id, ml_user_id, nickname, official_store,
                     advertiser_id, seller_id, site_id, status, ts, ts, ts),
                )
        return account_id
    finally:
        if _conn is None:
            conn.close()


def mark_user_ml_link_disconnected(user_id: int, account_id=None):
    conn = get_conn()
    try:
        if account_id is None:
            conn.execute(
                "UPDATE user_ml_accounts SET status='disconnected', updated_at=? WHERE user_id=?",
                (now(), user_id),
            )
        else:
            conn.execute(
                """UPDATE user_ml_accounts SET status='disconnected', updated_at=?
                   WHERE user_id=? AND id=?""",
                (now(), user_id, int(account_id)),
            )
    finally:
        conn.close()


def list_users(query: str = "", limit: int = 200):
    conn = get_conn()
    try:
        _expire_overdue_active_users(conn)
        if query:
            q = f"%{query.lower()}%"
            cur = conn.execute(
                """SELECT * FROM users
                   WHERE LOWER(email) LIKE ? OR LOWER(COALESCE(name,'')) LIKE ?
                   ORDER BY created_at DESC LIMIT ?""",
                (q, q, limit),
            )
        else:
            cur = conn.execute("SELECT * FROM users ORDER BY created_at DESC LIMIT ?", (limit,))
        return cur.fetchall()
    finally:
        conn.close()


def list_all_users():
    """Lista todos os usuarios para operacoes administrativas em lote."""
    conn = get_conn()
    try:
        _expire_overdue_active_users(conn)
        return conn.execute("SELECT * FROM users ORDER BY created_at DESC").fetchall()
    finally:
        conn.close()


def record_user_usage(user_id: int, mode: str, session_token: str, account_id=None, occurred_at=None) -> bool:
    """Registra somente uso real; online e unico por sessao/conta/dia UTC."""
    if mode not in ("offline", "online") or not session_token:
        return False
    if mode == "online" and not account_id:
        return False
    ts = now() if occurred_at is None else int(occurred_at)
    utc_date = time.strftime("%Y-%m-%d", time.gmtime(ts))
    digest = hashlib.sha256(session_token.encode("utf-8")).hexdigest() if mode == "online" else None
    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        session = conn.execute(
            "SELECT user_id, impersonated_by_admin FROM sessions WHERE token=?",
            (session_token,),
        ).fetchone()
        if not session or session["user_id"] != int(user_id) or session["impersonated_by_admin"]:
            conn.execute("COMMIT")
            return False
        if mode == "online" and not conn.execute(
            "SELECT 1 FROM user_ml_accounts WHERE id=? AND user_id=? AND status='active'",
            (int(account_id), int(user_id)),
        ).fetchone():
            conn.execute("COMMIT")
            return False
        cur = conn.execute(
            """INSERT OR IGNORE INTO usage_events
               (user_id, mode, account_id, session_digest, utc_date, occurred_at)
               VALUES (?,?,?,?,?,?)""",
            (int(user_id), mode, int(account_id) if mode == "online" else None, digest, utc_date, ts),
        )
        conn.execute("COMMIT")
        return cur.rowcount == 1
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def usage_stats_for_users(user_ids, *, as_of=None):
    """Janela movel de 30x24h UTC; ultimos usos sao all-time."""
    ids = sorted({int(value) for value in user_ids})
    if not ids:
        return {}
    cutoff = (now() if as_of is None else int(as_of)) - 30 * 86400
    placeholders = ",".join("?" for _ in ids)
    result = {user_id: {"offline_30d": 0, "online_30d": 0,
                        "last_offline_at": None, "last_online_at": None} for user_id in ids}
    conn = get_conn()
    try:
        rows = conn.execute(
            f"""SELECT user_id, mode,
                       SUM(CASE WHEN occurred_at>=? THEN 1 ELSE 0 END) AS count_30d,
                       MAX(occurred_at) AS last_at
                FROM usage_events WHERE user_id IN ({placeholders})
                GROUP BY user_id, mode""",
            (cutoff, *ids),
        ).fetchall()
        for row in rows:
            result[row["user_id"]][f'{row["mode"]}_30d'] = int(row["count_30d"] or 0)
            result[row["user_id"]][f'last_{row["mode"]}_at'] = row["last_at"]
        return result
    finally:
        conn.close()


def set_password(user_id: int, password_hash: str):
    conn = get_conn()
    try:
        conn.execute(
            "UPDATE users SET password_hash=?, updated_at=? WHERE id=?",
            (password_hash, now(), user_id),
        )
    finally:
        conn.close()


def set_user_status(user_id: int, status: str, expires_at=None):
    conn = get_conn()
    try:
        if expires_at is None:
            conn.execute(
                "UPDATE users SET status=?, updated_at=? WHERE id=?",
                (status, now(), user_id),
            )
        else:
            conn.execute(
                "UPDATE users SET status=?, expires_at=?, updated_at=? WHERE id=?",
                (status, expires_at, now(), user_id),
            )
    finally:
        conn.close()


def set_user_admin_status(user_id: int, status: str, expires_at=None):
    """Administrative suspension survives later billing callbacks until admin lifts it."""
    conn = get_conn()
    try:
        conn.execute(
            "UPDATE users SET status=?, expires_at=COALESCE(?, expires_at), "
            "admin_access_blocked=?, updated_at=? WHERE id=?",
            (status, expires_at, 1, now(), user_id),
        )
    finally:
        conn.close()


def set_user_beta_access(user_id: int, enabled: bool) -> None:
    conn = get_conn()
    try:
        conn.execute(
            "UPDATE users SET beta_enabled=?, updated_at=? WHERE id=?",
            (1 if enabled else 0, now(), user_id),
        )
    finally:
        conn.close()


def set_user_sales_access(user_id: int, enabled: bool) -> None:
    conn = get_conn()
    try:
        conn.execute(
            "UPDATE users SET sales_enabled=?, updated_at=? WHERE id=?",
            (1 if enabled else 0, now(), user_id),
        )
    finally:
        conn.close()


def set_user_ml_slot_limit(user_id: int, slot_limit: int) -> None:
    slot_limit = int(slot_limit)
    if slot_limit < 1 or slot_limit > 5:
        raise ValueError("o limite de contas deve ficar entre 1 e 5")
    conn = get_conn()
    try:
        highest = conn.execute(
            """SELECT COALESCE(MAX(slot_number), 0) AS highest
               FROM user_ml_accounts WHERE user_id=? AND status='active'""",
            (user_id,),
        ).fetchone()["highest"]
        if int(highest or 0) > slot_limit:
            raise ValueError("remova ou bloqueie as contas excedentes antes de reduzir o limite")
        conn.execute(
            "UPDATE users SET ml_slot_limit=?, updated_at=? WHERE id=?",
            (slot_limit, now(), user_id),
        )
    finally:
        conn.close()


def delete_user_sessions(user_id: int) -> None:
    conn = get_conn()
    try:
        conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
    finally:
        conn.close()
def reset_user_password(user_id: int):
    """Limpa a senha — força o cliente a cadastrar nova senha no próximo acesso."""
    conn = get_conn()
    try:
        conn.execute(
            "UPDATE users SET password_hash=NULL, updated_at=? WHERE id=?",
            (now(), user_id),
        )
        # também derruba todas as sessões ativas
        conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
    finally:
        conn.close()


def save_self_signup_token(email: str, name: str, token: str, ip: str, ttl_seconds: int = 1800,
                           phone: str = "", cnpj: str = "") -> bool:
    """Reserve an email-verification link without creating a login-capable user."""
    email = email.strip().lower()
    ip_hash = hashlib.sha256((ip or "unknown").encode("utf-8")).hexdigest()
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    ts = now()
    with _lock:
        conn = get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
                conn.execute("ROLLBACK")
                return False
            recent_email = conn.execute(
                "SELECT COUNT(*) FROM self_signup_tokens WHERE email=? AND created_at>?",
                (email, ts - 3600),
            ).fetchone()[0]
            # A forwarded IP may be caller-controlled or shared by a whole proxy/NAT.
            # Bound total provider sends without letting that header decide eligibility.
            recent_total = conn.execute(
                "SELECT COUNT(*) FROM self_signup_tokens WHERE created_at>?",
                (ts - 3600,),
            ).fetchone()[0]
            if recent_email >= 3 or recent_total >= 100:
                conn.execute("ROLLBACK")
                return False
            conn.execute(
                "INSERT INTO self_signup_tokens(token_hash,email,name,phone,cnpj,ip_hash,expires_at,created_at) VALUES (?,?,?,?,?,?,?,?)",
                (digest, email, name, phone or None, cnpj or None, ip_hash, ts + ttl_seconds, ts),
            )
            conn.execute("COMMIT")
            return True
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()


def cancel_self_signup_token(token: str) -> None:
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    conn = get_conn()
    try:
        conn.execute("UPDATE self_signup_tokens SET used_at=? WHERE token_hash=? AND used_at IS NULL", (now(), digest))
    finally:
        conn.close()


def self_signup_token_valid(token: str) -> bool:
    if not token:
        return False
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT expires_at,used_at,attempts FROM self_signup_tokens WHERE token_hash=?", (digest,)
        ).fetchone()
        return bool(row and row["used_at"] is None and row["expires_at"] >= now() and row["attempts"] < 5)
    finally:
        conn.close()


def record_self_signup_attempt(token: str) -> None:
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    conn = get_conn()
    try:
        conn.execute(
            """UPDATE self_signup_tokens SET attempts=attempts+1
               WHERE token_hash=? AND used_at IS NULL AND expires_at>=? AND attempts<5""",
            (digest, now()),
        )
    finally:
        conn.close()


def redeem_self_signup_token(token: str, password_hash: str) -> bool:
    """Atomically claim the verified address and activate an offline-only user."""
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with _lock:
        conn = get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM self_signup_tokens WHERE token_hash=?", (digest,)).fetchone()
            if not row or row["used_at"] is not None or row["expires_at"] < now() or row["attempts"] >= 5:
                conn.execute("ROLLBACK")
                return False
            if conn.execute("SELECT 1 FROM users WHERE email=?", (row["email"],)).fetchone():
                conn.execute("ROLLBACK")
                return False
            ts = now()
            cur = conn.execute(
                """INSERT INTO users
                   (email,name,phone,cnpj,access_origin,plan,status,beta_enabled,sales_enabled,expires_at,password_hash,created_at,updated_at)
                   VALUES (?,?,?,?,'self_service','offline_free','active',0,0,NULL,?,?,?)""",
                (row["email"], row["name"], row["phone"], row["cnpj"], password_hash, ts, ts),
            )
            conn.execute("UPDATE self_signup_tokens SET used_at=?,phone=NULL,cnpj=NULL WHERE email=? AND used_at IS NULL", (ts, row["email"]))
            conn.execute(
                "INSERT INTO audit_log (user_id,action,detail,ip,created_at) VALUES (?,?,?,?,?)",
                (cur.lastrowid, "self_signup.verified", "", "", ts),
            )
            conn.execute("COMMIT")
            return True
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()


def save_password_reset_token(user_id: int, token: str, ttl_seconds: int = 1800) -> bool:
    """Stores only a digest; at most three requests per account per hour."""
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    ts = now()
    with _lock:
        conn = get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            recent = conn.execute(
                "SELECT COUNT(*) FROM password_reset_tokens WHERE user_id=? AND created_at>?",
                (user_id, ts - 3600),
            ).fetchone()[0]
            if recent >= 3:
                conn.execute("ROLLBACK")
                return False
            conn.execute(
                "INSERT INTO password_reset_tokens(token_hash,user_id,expires_at,created_at) VALUES(?,?,?,?)",
                (digest, user_id, ts + ttl_seconds, ts),
            )
            conn.execute("COMMIT")
            return True
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()


def cancel_password_reset_token(token: str) -> None:
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    conn = get_conn()
    try:
        conn.execute("UPDATE password_reset_tokens SET used_at=? WHERE token_hash=? AND used_at IS NULL", (now(), digest))
    finally:
        conn.close()


def password_reset_token_valid(token: str) -> bool:
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT expires_at,used_at,attempts FROM password_reset_tokens WHERE token_hash=?", (digest,)
        ).fetchone()
        return bool(row and row["used_at"] is None and row["expires_at"] >= now() and row["attempts"] < 5)
    finally:
        conn.close()


def record_password_reset_attempt(token: str) -> None:
    """Count invalid form submissions without logging or storing the raw token."""
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    conn = get_conn()
    try:
        conn.execute(
            """UPDATE password_reset_tokens SET attempts=attempts+1
               WHERE token_hash=? AND used_at IS NULL AND expires_at>=? AND attempts<5""",
            (digest, now()),
        )
    finally:
        conn.close()


def redeem_password_reset_token(token: str, password_hash: str) -> bool:
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with _lock:
        conn = get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM password_reset_tokens WHERE token_hash=?", (digest,)).fetchone()
            if not row or row["used_at"] is not None or row["expires_at"] < now() or row["attempts"] >= 5:
                conn.execute("ROLLBACK")
                return False
            ts = now()
            conn.execute("UPDATE password_reset_tokens SET attempts=attempts+1,used_at=? WHERE token_hash=?", (ts, digest))
            conn.execute("UPDATE users SET password_hash=?,updated_at=? WHERE id=?", (password_hash, ts, row["user_id"]))
            conn.execute("DELETE FROM sessions WHERE user_id=?", (row["user_id"],))
            conn.execute("UPDATE password_reset_tokens SET used_at=? WHERE user_id=? AND used_at IS NULL", (ts, row["user_id"]))
            conn.execute(
                "INSERT INTO audit_log (user_id, action, detail, ip, created_at) VALUES (?,?,?,?,?)",
                (row["user_id"], "password_reset.redeemed", "", "", ts),
            )
            conn.execute("COMMIT")
            return True
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()


# ---------- SESSIONS ----------

def create_session(
    user_id: int,
    token: str,
    ip: str,
    user_agent: str,
    *,
    replace_existing: bool = True,
    impersonated_by_admin: str = "",
):
    """Cria sessão normal ou uma sessão administrativa temporária."""
    conn = get_conn()
    try:
        if replace_existing:
            conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        conn.execute(
            """INSERT INTO sessions
               (token, user_id, created_at, last_seen, ip, user_agent, impersonated_by_admin)
               VALUES (?,?,?,?,?,?,?)""",
            (
                token,
                user_id,
                now(),
                now(),
                ip,
                user_agent,
                (impersonated_by_admin or "").strip().lower() or None,
            ),
        )
    finally:
        conn.close()


def set_session_selected_ml_account(token: str, user_id: int, account_id: int) -> bool:
    account = get_ml_account_for_user(user_id, account_id)
    if not account:
        return False
    conn = get_conn()
    try:
        cur = conn.execute(
            """UPDATE sessions SET selected_ml_account_id=?, last_seen=?
               WHERE token=? AND user_id=?""",
            (account_id, now(), token, user_id),
        )
        return cur.rowcount == 1
    finally:
        conn.close()


def get_session(token: str):
    if not token:
        return None
    conn = get_conn()
    try:
        _expire_overdue_active_users(
            conn,
            "id IN (SELECT user_id FROM sessions WHERE token=?)",
            (token,),
        )
        cur = conn.execute(
            """SELECT s.*, u.email, u.name, u.status, u.expires_at, u.password_hash, u.admin_access_blocked
               FROM sessions s JOIN users u ON u.id = s.user_id
               WHERE s.token=?""",
            (token,),
        )
        return cur.fetchone()
    finally:
        conn.close()


def touch_session(token: str):
    conn = get_conn()
    try:
        conn.execute("UPDATE sessions SET last_seen=? WHERE token=?", (now(), token))
    finally:
        conn.close()


def delete_session(token: str):
    conn = get_conn()
    try:
        conn.execute("DELETE FROM sessions WHERE token=?", (token,))
    finally:
        conn.close()


# ---------- WEBHOOK EVENTS ----------

def webhook_event_seen(event_id: str) -> bool:
    conn = get_conn()
    try:
        cur = conn.execute(
            "SELECT status FROM webhook_events WHERE event_id=?",
            (event_id,),
        )
        row = cur.fetchone()
        return bool(row and row["status"] in ("processed", "ignored"))
    finally:
        conn.close()


def set_user_access_window(user_id: int, status: str = "active", expires_at=None, plan: str = ""):
    conn = get_conn()
    try:
        conn.execute(
            "UPDATE users SET status=?, expires_at=?, plan=COALESCE(?, plan), "
            "admin_access_blocked=0, updated_at=? WHERE id=?",
            (status, expires_at, plan or None, now(), user_id),
        )
    finally:
        conn.close()


def webhook_event_claim(
    event_id: str,
    event_name: str,
    payload_metadata: str,
    payload_hash: str,
) -> str:
    """
    Reserve an event for processing.

    Returns claimed, processed, or in_progress. Failed and ignored events can
    be claimed again so an Eduzz retry can be re-evaluated after a product
    filter is corrected.
    """
    with _lock:
        conn = get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT status FROM webhook_events WHERE event_id=?",
                (event_id,),
            ).fetchone()
            if row:
                if row["status"] == "processed":
                    conn.execute("COMMIT")
                    return "processed"
                if row["status"] == "processing":
                    conn.execute("COMMIT")
                    return "in_progress"
                conn.execute(
                    """UPDATE webhook_events
                       SET event_name=?, received_at=?, payload=?,
                           payload_hash=?, status='processing',
                           processed_at=NULL, error=NULL
                       WHERE event_id=?""",
                    (event_name, now(), payload_metadata, payload_hash, event_id),
                )
            else:
                conn.execute(
                    """INSERT INTO webhook_events
                       (event_id, event_name, received_at, payload,
                        payload_hash, status, processed_at, error)
                       VALUES (?,?,?,?,?,'processing',NULL,NULL)""",
                    (event_id, event_name, now(), payload_metadata, payload_hash),
                )
            conn.execute("COMMIT")
            return "claimed"
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()


def webhook_event_finish(event_id: str, status: str, error: str = ""):
    if status not in ("processed", "ignored", "failed"):
        raise ValueError("Invalid webhook status.")
    conn = get_conn()
    try:
        conn.execute(
            """UPDATE webhook_events
               SET status=?, processed_at=?, error=?
               WHERE event_id=?""",
            (status, now(), (error or "")[:500] or None, event_id),
        )
    finally:
        conn.close()


def webhook_event_save(event_id: str, event_name: str, payload: str):
    """Compatibility helper for older callers."""
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    state = webhook_event_claim(event_id, event_name, "{}", digest)
    if state == "claimed":
        webhook_event_finish(event_id, "processed")


def get_webhook_event(event_id: str):
    conn = get_conn()
    try:
        return conn.execute(
            "SELECT * FROM webhook_events WHERE event_id=?",
            (event_id,),
        ).fetchone()
    finally:
        conn.close()


# ---------- OAUTH STATES ----------

def save_oauth_state(state: str, ttl_seconds: int = 600):
    state_hash = hashlib.sha256(state.encode("utf-8")).hexdigest()
    conn = get_conn()
    try:
        conn.execute("DELETE FROM oauth_states WHERE expires_at < ?", (now(),))
        conn.execute(
            """INSERT OR REPLACE INTO oauth_states(state_hash, expires_at, used_at)
               VALUES (?,?,NULL)""",
            (state_hash, now() + ttl_seconds),
        )
    finally:
        conn.close()


def save_ml_link_state(
    state: str,
    user_id: int,
    return_to: str = "/online",
    ttl_seconds: int = 900,
    slot_number: int = 1,
    mode: str = "new",
    expected_client_id: str = "",
    expected_ml_user_id: str = "",
):
    if mode not in {"new", "reconnect", "replace"}:
        raise ValueError("modo de vinculo invalido")
    state_hash = hashlib.sha256(state.encode("utf-8")).hexdigest()
    conn = get_conn()
    try:
        ts = now()
        conn.execute("DELETE FROM ml_link_states WHERE expires_at < ?", (ts,))
        conn.execute(
            """INSERT OR REPLACE INTO ml_link_states
               (state_hash, user_id, slot_number, return_to, expires_at, created_at,
                attached_at, used_at, mode, expected_client_id, expected_ml_user_id)
               VALUES (?,?,?,?,?,?,NULL,NULL,?,?,?)""",
            (state_hash, user_id, int(slot_number), return_to or "/online", ts + ttl_seconds, ts,
             mode, expected_client_id, expected_ml_user_id),
        )
    finally:
        conn.close()


def get_ml_link_state(state: str):
    state_hash = hashlib.sha256(state.encode("utf-8")).hexdigest()
    conn = get_conn()
    try:
        cur = conn.execute(
            """SELECT * FROM ml_link_states
               WHERE state_hash=?""",
            (state_hash,),
        )
        return cur.fetchone()
    finally:
        conn.close()


def attach_ml_link_from_state(state: str, *, client_id: str, ml_user_id: str, **profile):
    """Vincula o slot e consome a autorizacao de ponte na mesma transacao."""
    state_hash = hashlib.sha256(state.encode("utf-8")).hexdigest()
    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM ml_link_states WHERE state_hash=?", (state_hash,)
        ).fetchone()
        if not row or row["expires_at"] < now() or row["used_at"] or row["attached_at"]:
            raise ValueError("bridge_state expirado ou inexistente")
        existing = conn.execute(
            "SELECT * FROM user_ml_accounts WHERE user_id=? AND slot_number=?",
            (row["user_id"], row["slot_number"]),
        ).fetchone()
        mode = row["mode"] or "new"
        if mode == "reconnect":
            expected_client = row["expected_client_id"] or ""
            expected_ml_user = row["expected_ml_user_id"] or ""
            if (not existing or not expected_client or not expected_ml_user
                    or existing["client_id"] != expected_client
                    or existing["ml_user_id"] != expected_ml_user
                    or client_id != expected_client or ml_user_id != expected_ml_user):
                raise ValueError("identidade da conta reconectada nao confere")
        elif mode == "new":
            if existing:
                raise ValueError("slot ja ocupado; use reconexao")
        elif mode != "replace" or not existing:
            raise ValueError("modo de vinculo invalido")
        account_id = upsert_user_ml_link(
            row["user_id"], client_id=client_id, ml_user_id=ml_user_id,
            slot_number=row["slot_number"], _conn=conn, **profile,
        )
        updated = conn.execute(
            "UPDATE ml_link_states SET attached_at=? WHERE state_hash=? AND attached_at IS NULL AND used_at IS NULL",
            (now(), state_hash),
        )
        if updated.rowcount != 1:
            raise ValueError("bridge_state ja utilizado")
        conn.execute("COMMIT")
        return account_id, row
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def mark_ml_link_state_attached(state: str):
    state_hash = hashlib.sha256(state.encode("utf-8")).hexdigest()
    conn = get_conn()
    try:
        conn.execute(
            "UPDATE ml_link_states SET attached_at=? WHERE state_hash=?",
            (now(), state_hash),
        )
    finally:
        conn.close()


def consume_ml_link_state(state: str):
    state_hash = hashlib.sha256(state.encode("utf-8")).hexdigest()
    with _lock:
        conn = get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """SELECT * FROM ml_link_states
                   WHERE state_hash=?""",
                (state_hash,),
            ).fetchone()
            valid = bool(
                row
                and not row["used_at"]
                and row["expires_at"] >= now()
                and row["attached_at"]
            )
            if valid:
                conn.execute(
                    "UPDATE ml_link_states SET used_at=? WHERE state_hash=?",
                    (now(), state_hash),
                )
            conn.execute("COMMIT")
            return row if valid else None
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()


def sync_beta_ml_accounts(user_id: int, accounts: list[dict]) -> int:
    """Mirrors non-secret account metadata from production into beta."""
    normalized = []
    seen_slots = set()
    seen_clients = set()
    for raw in accounts:
        account = dict(raw)
        slot_number = int(account.get("slot_number") or 0)
        client_id = (account.get("client_id") or "").strip()
        if slot_number < 1 or slot_number > 5 or not client_id:
            raise ValueError("conta Mercado Livre invalida para sincronizacao beta")
        if slot_number in seen_slots or client_id in seen_clients:
            raise ValueError("slots ou contas Mercado Livre duplicados")
        seen_slots.add(slot_number)
        seen_clients.add(client_id)
        normalized.append(account)

    with _lock:
        conn = get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            user = conn.execute(
                "SELECT ml_slot_limit FROM users WHERE id=?", (int(user_id),)
            ).fetchone()
            if not user:
                raise ValueError("usuario beta inexistente")
            slot_limit = max(1, min(5, int(user["ml_slot_limit"] or 1)))
            if any(int(account["slot_number"]) > slot_limit for account in normalized):
                raise ValueError("conta Mercado Livre excede o limite de slots")

            previous = {
                (int(row["slot_number"]), str(row["client_id"]))
                for row in conn.execute(
                    "SELECT slot_number, client_id FROM user_ml_accounts WHERE user_id=?",
                    (int(user_id),),
                ).fetchall()
            }
            current = {
                (int(account["slot_number"]), str(account["client_id"]))
                for account in normalized
            }
            ts = now()
            conn.execute("DELETE FROM user_ml_accounts WHERE user_id=?", (int(user_id),))
            for account in sorted(normalized, key=lambda item: int(item["slot_number"])):
                conn.execute(
                    """INSERT INTO user_ml_accounts
                       (user_id, slot_number, client_id, ml_user_id, nickname, official_store,
                        advertiser_id, seller_id, site_id, status, admin_granted, bound_at,
                        last_replaced_at, replacement_locked_until, created_at, updated_at,
                        last_verified_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        int(user_id), int(account["slot_number"]), str(account["client_id"]),
                        account.get("ml_user_id"), account.get("nickname"), account.get("official_store"),
                        account.get("advertiser_id"), account.get("seller_id"), account.get("site_id"),
                        account.get("status") or "active", 1 if account.get("admin_granted") else 0,
                        account.get("bound_at") or account.get("created_at") or ts,
                        account.get("last_replaced_at"),
                        account.get("replacement_locked_until"), account.get("created_at") or ts,
                        account.get("updated_at") or ts, account.get("last_verified_at"),
                    ),
                )

            conn.execute("DELETE FROM user_ml_links WHERE user_id=?", (int(user_id),))
            if normalized:
                legacy = sorted(normalized, key=lambda item: int(item["slot_number"]))[0]
                conn.execute(
                    """INSERT INTO user_ml_links
                       (user_id, client_id, ml_user_id, nickname, official_store, advertiser_id,
                        seller_id, site_id, status, created_at, updated_at, last_verified_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        int(user_id), str(legacy["client_id"]), legacy.get("ml_user_id"),
                        legacy.get("nickname"), legacy.get("official_store"), legacy.get("advertiser_id"),
                        legacy.get("seller_id"), legacy.get("site_id"), legacy.get("status") or "active",
                        legacy.get("created_at") or ts, legacy.get("updated_at") or ts,
                        legacy.get("last_verified_at"),
                    ),
                )
            if previous != current:
                conn.execute(
                    "UPDATE sessions SET selected_ml_account_id=NULL WHERE user_id=?",
                    (int(user_id),),
                )
            conn.execute("COMMIT")
            return len(normalized)
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()
def consume_oauth_state(state: str) -> bool:
    state_hash = hashlib.sha256(state.encode("utf-8")).hexdigest()
    with _lock:
        conn = get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """SELECT expires_at, used_at FROM oauth_states
                   WHERE state_hash=?""",
                (state_hash,),
            ).fetchone()
            valid = bool(row and not row["used_at"] and row["expires_at"] >= now())
            if valid:
                conn.execute(
                    "UPDATE oauth_states SET used_at=? WHERE state_hash=?",
                    (now(), state_hash),
                )
            conn.execute("COMMIT")
            return valid
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()


# ---------- ADMINS ----------

def ensure_admin(email: str, password_hash: str):
    """Cria o admin se ele ainda não existir; atualiza a senha caso já exista."""
    email = (email or "").strip().lower()
    if not email or not password_hash:
        return
    conn = get_conn()
    try:
        conn.execute(
            "INSERT INTO admins (email, password_hash, created_at) VALUES (?,?,?) "
            "ON CONFLICT(email) DO UPDATE SET password_hash=excluded.password_hash",
            (email, password_hash, now()),
        )
    finally:
        conn.close()


def get_admin(email: str):
    if not email:
        return None
    conn = get_conn()
    try:
        cur = conn.execute("SELECT * FROM admins WHERE email=?", (email.strip().lower(),))
        return cur.fetchone()
    finally:
        conn.close()


# ---------- AUDIT ----------

def log_audit(user_id, action: str, detail: str = "", ip: str = ""):
    conn = get_conn()
    try:
        conn.execute(
            "INSERT INTO audit_log (user_id, action, detail, ip, created_at) VALUES (?,?,?,?,?)",
            (user_id, action, detail, ip, now()),
        )
    finally:
        conn.close()


def list_recent_audit_for_user(user_id: int, limit: int = 10):
    conn = get_conn()
    try:
        cur = conn.execute(
            """SELECT * FROM audit_log
               WHERE user_id=?
               ORDER BY created_at DESC, id DESC
               LIMIT ?""",
            (user_id, limit),
        )
        return cur.fetchall()
    finally:
        conn.close()


def record_promotion_action(user_id: int, client_id: str, item_id: str, payload: dict):
    """Persiste somente o resultado seguro devolvido pelo agente, nunca o preview_token."""
    safe_payload = dict(payload or {})
    safe_payload.pop("preview_token", None)
    status = "success" if safe_payload.get("ok") is True else "failed"
    conn = get_conn()
    try:
        conn.execute(
            """INSERT INTO promotion_action_audit
               (user_id, client_id, item_id, status, agent_audit_id, idempotent, response_json, created_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (
                int(user_id), str(client_id or ""), str(item_id or ""), status,
                str(safe_payload.get("audit_id") or "") or None,
                1 if safe_payload.get("idempotent") is True else 0,
                json.dumps(safe_payload, ensure_ascii=False, separators=(",", ":")),
                now(),
            ),
        )
    finally:
        conn.close()


def list_promotion_action_audit(user_id: int, client_id: str, limit: int = 50):
    conn = get_conn()
    try:
        cur = conn.execute(
            """SELECT id, item_id, status, agent_audit_id, idempotent, created_at
               FROM promotion_action_audit
               WHERE user_id=? AND client_id=?
               ORDER BY created_at DESC, id DESC
               LIMIT ?""",
            (int(user_id), str(client_id or ""), max(1, min(int(limit or 50), 100))),
        )
        return cur.fetchall()
    finally:
        conn.close()


def create_promotion_bulk_job(job_id: str, user_id: int, client_id: str, items: list):
    ts = now()
    conn = get_conn()
    try:
        conn.execute(
            """INSERT INTO promotion_bulk_jobs
               (id,user_id,client_id,status,total,request_json,result_json,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (job_id, int(user_id), str(client_id or ""), "queued", len(items),
             json.dumps(items, ensure_ascii=False, separators=(",", ":")), "[]", ts, ts),
        )
    finally:
        conn.close()


def update_promotion_bulk_job(job_id: str, *, status: str, completed: int,
                              succeeded: int, failed: int, results: list,
                              clear_request: bool = False):
    conn = get_conn()
    try:
        conn.execute(
            """UPDATE promotion_bulk_jobs
               SET status=?,completed=?,succeeded=?,failed=?,result_json=?,
                   request_json=CASE WHEN ? THEN '[]' ELSE request_json END,updated_at=?
               WHERE id=?""",
            (status, completed, succeeded, failed,
             json.dumps(results, ensure_ascii=False, separators=(",", ":")),
             1 if clear_request else 0, now(), job_id),
        )
    finally:
        conn.close()


def get_promotion_bulk_job(job_id: str, user_id: int, client_id: str, include_request=False):
    conn = get_conn()
    try:
        row = conn.execute(
            """SELECT * FROM promotion_bulk_jobs
               WHERE id=? AND user_id=? AND client_id=?""",
            (job_id, int(user_id), str(client_id or "")),
        ).fetchone()
        if not row:
            return None
        result = {
            "id": row["id"], "status": row["status"], "total": row["total"],
            "completed": row["completed"], "succeeded": row["succeeded"],
            "failed": row["failed"], "results": json.loads(row["result_json"] or "[]"),
            "createdAt": row["created_at"], "updatedAt": row["updated_at"],
        }
        if include_request:
            result["items"] = json.loads(row["request_json"] or "[]")
        return result
    finally:
        conn.close()


def list_promotion_bulk_jobs(user_id: int, client_id: str, limit: int = 10):
    conn = get_conn()
    try:
        rows = conn.execute(
            """SELECT id,status,total,completed,succeeded,failed,result_json,created_at,updated_at
               FROM promotion_bulk_jobs
               WHERE user_id=? AND client_id=?
               ORDER BY created_at DESC
               LIMIT ?""",
            (int(user_id), str(client_id or ""), max(1, min(int(limit or 10), 25))),
        ).fetchall()
        return [{
            "id": row["id"], "status": row["status"], "total": row["total"],
            "completed": row["completed"], "succeeded": row["succeeded"],
            "failed": row["failed"], "results": json.loads(row["result_json"] or "[]"),
            "createdAt": row["created_at"], "updatedAt": row["updated_at"],
        } for row in rows]
    finally:
        conn.close()
