"""
m112_secrets_at_rest.py
=======================
ISO 25010 audit, REC-03 (29 November 2026).

1. Sessions: db_sessions.token keeps the SHA-256 of the cookie value from now on. Existing rows
   (raw tokens) are replaced by their hash, so signed-in users stay signed in.
2. Credentials: Anthropic key and other credential settings, Jira / ServiceNow tokens, IMAP
   passwords, OAuth tokens and webhook signing keys are encrypted (core/crypto_store.py).
   On PostgreSQL the short VARCHAR columns are widened to TEXT first (the cipher text is longer).

Idempotent: hashed tokens (64 hex characters) and values already prefixed "enc:v1:" are skipped.
"""
import hashlib
import re

from sqlalchemy import inspect, text

MIGRATION_ID = "m112_secrets_at_rest"
DEPENDS_ON = ["m111_audit_fk_indexes"]

_HEX64 = re.compile(r"^[0-9a-f]{64}$")

COLUMNS = [
    ("projects", "id", "jira_token"),
    ("projects", "id", "servicenow_token"),
    ("email_ingestion_system_config", "id", "imap_password"),
    ("email_ingestion_system_config", "id", "gmail_token"),
    ("email_ingestion_system_config", "id", "outlook_token"),
    ("email_ingestion_system_config", "id", "webhook_secret"),
    ("project_webhook_configs", "id", "secret"),
]


def run(engine) -> dict:
    from core.crypto_store import encrypt, is_encrypted, is_secret_name
    done = []
    insp = inspect(engine)
    tables = set(insp.get_table_names())
    pg = engine.dialect.name == "postgresql"
    with engine.begin() as conn:
        if "db_sessions" in tables:
            n = 0
            for (tok,) in conn.execute(text("SELECT token FROM db_sessions")).fetchall():
                if tok and not _HEX64.match(tok):
                    conn.execute(text("UPDATE db_sessions SET token = :h WHERE token = :t"),
                                 {"h": hashlib.sha256(tok.encode()).hexdigest(), "t": tok})
                    n += 1
            done.append(f"sessions hashed: {n}")

        for table, pk, col in COLUMNS:
            if table not in tables or col not in {c["name"] for c in insp.get_columns(table)}:
                continue
            if pg:
                conn.execute(text(f'ALTER TABLE "{table}" ALTER COLUMN "{col}" TYPE TEXT'))
            n = 0
            for key, value in conn.execute(text(f'SELECT "{pk}", "{col}" FROM "{table}" WHERE "{col}" IS NOT NULL')).fetchall():
                if value and not is_encrypted(value):
                    conn.execute(text(f'UPDATE "{table}" SET "{col}" = :v WHERE "{pk}" = :k'),
                                 {"v": encrypt(value), "k": key})
                    n += 1
            if n:
                done.append(f"{table}.{col}: {n}")

        if "app_settings" in tables:
            n = 0
            rows = conn.execute(text("SELECT key, tenant_id, value FROM app_settings")).fetchall()
            for key, tenant, value in rows:
                if value and is_secret_name(key) and not is_encrypted(value):
                    conn.execute(text("UPDATE app_settings SET value = :v WHERE key = :k AND tenant_id = :t"),
                                 {"v": encrypt(value), "k": key, "t": tenant})
                    n += 1
            if n:
                done.append(f"app_settings: {n}")
        if "appsetting_log" in tables:
            r = 0
            for (key,) in conn.execute(text("SELECT DISTINCT key FROM appsetting_log")).fetchall():
                if is_secret_name(key):
                    res = conn.execute(text("UPDATE appsetting_log SET old_value = CASE WHEN old_value IS NULL "
                                            "THEN NULL ELSE '*** REDACTED ***' END, new_value = CASE WHEN "
                                            "new_value IS NULL THEN NULL ELSE '*** REDACTED ***' END WHERE key = :k"),
                                       {"k": key})
                    r += res.rowcount or 0
            if r:
                done.append(f"appsetting_log redacted: {r}")
    return {"migration": MIGRATION_ID, "done": done}


upgrade = run
