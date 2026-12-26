"""m019 — Email Ingestion: email_ingestion_config + email_ingestion_log"""
import sqlalchemy as sa
from migrations._dialect import pk_col


def run(engine):
    with engine.connect() as conn:
        conn.execute(sa.text(f"""
            CREATE TABLE IF NOT EXISTS email_ingestion_config (
                project_id          INTEGER PRIMARY KEY
                                    REFERENCES projects(id) ON DELETE CASCADE,
                enabled             INTEGER NOT NULL DEFAULT 0,
                connector_type      VARCHAR(20) NOT NULL DEFAULT 'imap',
                imap_host           VARCHAR(300),
                imap_port           INTEGER DEFAULT 993,
                imap_user           VARCHAR(300),
                imap_password       TEXT,
                imap_poll_minutes   INTEGER DEFAULT 15,
                imap_folder         VARCHAR(200) DEFAULT 'INBOX',
                gmail_connected     INTEGER DEFAULT 0,
                gmail_account       VARCHAR(300),
                gmail_token         TEXT,
                outlook_connected   INTEGER DEFAULT 0,
                outlook_account     VARCHAR(300),
                outlook_token       TEXT,
                webhook_url         TEXT,
                webhook_secret      VARCHAR(64),
                generated_address   VARCHAR(300),
                routing_mode        VARCHAR(30) DEFAULT 'all',
                subject_prefix      VARCHAR(100),
                allowed_senders     TEXT DEFAULT '[]',
                blocked_senders     TEXT DEFAULT '[]',
                allowed_filetypes   TEXT DEFAULT '["pdf","docx","xlsx","pptx","txt","csv"]',
                max_attachment_mb   INTEGER DEFAULT 25,
                store_attachments   INTEGER DEFAULT 1,
                store_email_body    INTEGER DEFAULT 0,
                store_thread        INTEGER DEFAULT 0,
                extract_metadata    INTEGER DEFAULT 1,
                ai_analysis         INTEGER DEFAULT 0,
                notify_ingest       INTEGER DEFAULT 1,
                digest              VARCHAR(10) DEFAULT 'none',
                last_saved          TIMESTAMP,
                last_poll_at        TIMESTAMP
            )
        """))
        conn.execute(sa.text(f"""
            CREATE TABLE IF NOT EXISTS email_ingestion_log (
                id               {pk_col(engine)},
                project_id       INTEGER NOT NULL
                                 REFERENCES projects(id) ON DELETE CASCADE,
                message_id       VARCHAR(500),
                thread_id        VARCHAR(500),
                received_at      TIMESTAMP NOT NULL,
                subject          TEXT,
                sender           VARCHAR(500),
                sender_name      VARCHAR(300),
                recipients_to    TEXT DEFAULT '[]',
                recipients_cc    TEXT DEFAULT '[]',
                body_text        TEXT,
                body_html        TEXT,
                status           VARCHAR(20) NOT NULL DEFAULT 'pending',
                status_detail    TEXT,
                attachment_count INTEGER DEFAULT 0,
                document_ids     TEXT DEFAULT '[]'
            )
        """))
        conn.execute(sa.text("CREATE INDEX IF NOT EXISTS idx_eil_project  ON email_ingestion_log(project_id)"))
        conn.execute(sa.text("CREATE INDEX IF NOT EXISTS idx_eil_received ON email_ingestion_log(received_at DESC)"))
        conn.execute(sa.text("CREATE INDEX IF NOT EXISTS idx_eil_status   ON email_ingestion_log(status)"))
        conn.execute(sa.text("CREATE INDEX IF NOT EXISTS idx_eil_thread   ON email_ingestion_log(thread_id)"))
        conn.commit()
    return "email_ingestion_config + email_ingestion_log created"
