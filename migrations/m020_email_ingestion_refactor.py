"""
m020 — Email Ingestion refactor: split monolithic config into 3 tables.

  email_ingestion_system_config   — admin sys: connector, schedule, global limits
  email_ingestion_project_config  — admin projet: routing, storage, notifications
  email_ingestion_permissions     — droits par user/projet

The original email_ingestion_config table is preserved (renamed _legacy) so
no data is lost. The log table is untouched.
"""
import sqlalchemy as sa


def run(engine):
    with engine.connect() as conn:
        from migrations._dialect import table_names
        tables = table_names(conn)

        # ── 1. Rename legacy table if it still exists ─────────────────────────
        if "email_ingestion_config" in tables and "email_ingestion_config_legacy" not in tables:
            conn.execute(sa.text(
                "ALTER TABLE email_ingestion_config RENAME TO email_ingestion_config_legacy"
            ))

        # ── 2. System config (one row, singleton) ─────────────────────────────
        conn.execute(sa.text("""
            CREATE TABLE IF NOT EXISTS email_ingestion_system_config (
                id                  INTEGER PRIMARY KEY DEFAULT 1,  -- singleton
                connector_type      VARCHAR(20)  NOT NULL DEFAULT 'imap',
                imap_host           VARCHAR(300),
                imap_port           INTEGER      DEFAULT 993,
                imap_user           VARCHAR(300),
                imap_password       TEXT,
                imap_folder         VARCHAR(200) DEFAULT 'INBOX',
                gmail_connected     INTEGER      DEFAULT 0,
                gmail_account       VARCHAR(300),
                gmail_token         TEXT,
                outlook_connected   INTEGER      DEFAULT 0,
                outlook_account     VARCHAR(300),
                outlook_token       TEXT,
                webhook_secret      VARCHAR(64),
                poll_schedule_minutes INTEGER    DEFAULT 15,
                max_attachment_mb   INTEGER      DEFAULT 25,
                allowed_filetypes   TEXT         DEFAULT '["pdf","docx","xlsx","pptx","txt","csv"]',
                enabled_project_ids TEXT         DEFAULT '[]',  -- JSON array of project IDs
                last_saved          TIMESTAMP,
                CHECK (id = 1)      -- enforce singleton
            )
        """))

        # ── 3. Project config (one row per project) ───────────────────────────
        conn.execute(sa.text("""
            CREATE TABLE IF NOT EXISTS email_ingestion_project_config (
                project_id          INTEGER PRIMARY KEY
                                    REFERENCES projects(id) ON DELETE CASCADE,
                routing_mode        VARCHAR(30)  DEFAULT 'all',
                subject_prefix      VARCHAR(100),
                allowed_senders     TEXT         DEFAULT '[]',
                blocked_senders     TEXT         DEFAULT '[]',
                allowed_filetypes   TEXT         DEFAULT '[]',  -- empty = use system defaults
                store_attachments   INTEGER      DEFAULT 1,
                store_email_body    INTEGER      DEFAULT 0,
                store_thread        INTEGER      DEFAULT 0,
                extract_metadata    INTEGER      DEFAULT 1,
                ai_analysis         INTEGER      DEFAULT 0,
                notify_ingest       INTEGER      DEFAULT 1,
                digest              VARCHAR(10)  DEFAULT 'none',
                generated_address   VARCHAR(300),
                webhook_url         TEXT,
                last_saved          TIMESTAMP,
                last_poll_at        TIMESTAMP
            )
        """))

        # ── 4. Permissions (one row per user/project) ─────────────────────────
        conn.execute(sa.text("""
            CREATE TABLE IF NOT EXISTS email_ingestion_permissions (
                project_id      INTEGER NOT NULL REFERENCES projects(id)  ON DELETE CASCADE,
                user_id         INTEGER NOT NULL REFERENCES users(id)     ON DELETE CASCADE,
                can_view_log    INTEGER NOT NULL DEFAULT 1,
                can_trigger_run INTEGER NOT NULL DEFAULT 0,
                can_configure   INTEGER NOT NULL DEFAULT 0,  -- reserved for project admin
                granted_by      INTEGER REFERENCES users(id),
                granted_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (project_id, user_id)
            )
        """))

        conn.execute(sa.text(
            "CREATE INDEX IF NOT EXISTS idx_eip_project "
            "ON email_ingestion_permissions(project_id)"
        ))
        conn.execute(sa.text(
            "CREATE INDEX IF NOT EXISTS idx_eip_user "
            "ON email_ingestion_permissions(user_id)"
        ))

        conn.commit()

    return (
        "email_ingestion_system_config + email_ingestion_project_config "
        "+ email_ingestion_permissions created; legacy table preserved"
    )
