"""
m074 — Notification channels: email digest + webhook support.

Adds:
  users            : email_digest_enabled BOOL, email_digest_frequency VARCHAR(20)
  app_settings     : smtp_* and webhook_* settings (stored as key/value — no schema change)
  project_webhook_configs : new table for per-project webhook endpoints
"""
from sqlalchemy import text


def upgrade(engine) -> str:
    from migrations._dialect import is_sqlite

    with engine.begin() as conn:
        # User email digest preferences
        from migrations._dialect import add_column
        add_column(conn, "users", "email_digest_enabled", "BOOLEAN DEFAULT 1" if is_sqlite(engine) else "BOOLEAN DEFAULT TRUE")
        add_column(conn, "users", "email_digest_frequency", "VARCHAR(20) DEFAULT 'daily'")

        # Webhook configs table
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS project_webhook_configs (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id  INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                name        VARCHAR(100) NOT NULL,
                url         VARCHAR(500) NOT NULL,
                secret      VARCHAR(200),
                platform    VARCHAR(20) DEFAULT 'generic',
                events      TEXT DEFAULT '[]',
                enabled     BOOLEAN DEFAULT 1,
                created_at  DATETIME DEFAULT CURRENT_TIMESTAMP,
                last_fired_at DATETIME,
                last_status   VARCHAR(20)
            )
        """ if is_sqlite(engine) else """
            CREATE TABLE IF NOT EXISTS project_webhook_configs (
                id          SERIAL PRIMARY KEY,
                project_id  INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                name        VARCHAR(100) NOT NULL,
                url         VARCHAR(500) NOT NULL,
                secret      VARCHAR(200),
                platform    VARCHAR(20) DEFAULT 'generic',
                events      TEXT DEFAULT '[]',
                enabled     BOOLEAN DEFAULT TRUE,
                created_at  TIMESTAMP DEFAULT NOW(),
                last_fired_at TIMESTAMP,
                last_status   VARCHAR(20)
            )
        """))

        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_project_webhook_configs_project
            ON project_webhook_configs (project_id)
        """))

        # Webhook delivery log
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS webhook_delivery_log (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                webhook_id   INTEGER NOT NULL REFERENCES project_webhook_configs(id)
                             ON DELETE CASCADE,
                event_type   VARCHAR(50) NOT NULL,
                payload_hash VARCHAR(64),
                http_status  INTEGER,
                attempt      INTEGER DEFAULT 1,
                success      BOOLEAN DEFAULT 0,
                fired_at     DATETIME DEFAULT CURRENT_TIMESTAMP,
                error_msg    VARCHAR(500)
            )
        """ if is_sqlite(engine) else """
            CREATE TABLE IF NOT EXISTS webhook_delivery_log (
                id           SERIAL PRIMARY KEY,
                webhook_id   INTEGER NOT NULL REFERENCES project_webhook_configs(id)
                             ON DELETE CASCADE,
                event_type   VARCHAR(50) NOT NULL,
                payload_hash VARCHAR(64),
                http_status  INTEGER,
                attempt      INTEGER DEFAULT 1,
                success      BOOLEAN DEFAULT FALSE,
                fired_at     TIMESTAMP DEFAULT NOW(),
                error_msg    VARCHAR(500)
            )
        """))

    return "m074 upgrade: notification channels (email digest + webhooks)"


def downgrade(engine) -> str:
    from migrations._dialect import is_sqlite
    if is_sqlite(engine):
        return "m074 downgrade: SQLite — drop tables/columns manually if needed"
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS webhook_delivery_log CASCADE"))
        conn.execute(text("DROP TABLE IF EXISTS project_webhook_configs CASCADE"))
        for col in ("email_digest_enabled", "email_digest_frequency"):
            conn.execute(text(f"ALTER TABLE users DROP COLUMN IF EXISTS {col}"))
    return "m074 downgrade: OK"


run = upgrade
