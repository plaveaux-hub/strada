-- ============================================================
-- Migration: Email Ingestion
-- File: scripts/migrate_email_ingestion.sql
-- Apply with: sqlite3 strada.db < scripts/migrate_email_ingestion.sql
-- ============================================================

-- Configuration per project (one row per project)
CREATE TABLE IF NOT EXISTS email_ingestion_config (
    project_id          INTEGER PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,

    -- Master switch
    enabled             INTEGER NOT NULL DEFAULT 0,

    -- Connector
    connector_type      TEXT NOT NULL DEFAULT 'imap',   -- imap | gmail | outlook | webhook
    imap_host           TEXT,
    imap_port           INTEGER DEFAULT 993,
    imap_user           TEXT,
    imap_password       TEXT,                           -- stored encrypted at rest
    imap_poll_minutes   INTEGER DEFAULT 15,
    imap_folder         TEXT DEFAULT 'INBOX',
    gmail_connected     INTEGER DEFAULT 0,
    gmail_account       TEXT,
    gmail_token         TEXT,                           -- OAuth token JSON
    outlook_connected   INTEGER DEFAULT 0,
    outlook_account     TEXT,
    outlook_token       TEXT,
    webhook_url         TEXT,
    webhook_secret      TEXT,

    -- Routing
    routing_mode        TEXT DEFAULT 'all',             -- all | subject_prefix | sender_whitelist | combined
    subject_prefix      TEXT,
    generated_address   TEXT,                           -- auto-generated dedicated inbox address
    allowed_senders     TEXT DEFAULT '[]',              -- JSON array
    blocked_senders     TEXT DEFAULT '[]',
    allowed_filetypes   TEXT DEFAULT '["pdf","docx","xlsx","pptx","txt","csv"]',
    max_attachment_mb   INTEGER DEFAULT 25,

    -- Storage & Processing
    store_attachments   INTEGER DEFAULT 1,
    store_email_body    INTEGER DEFAULT 0,
    store_thread        INTEGER DEFAULT 0,
    extract_metadata    INTEGER DEFAULT 1,
    ai_analysis         INTEGER DEFAULT 0,

    -- Notifications
    notify_ingest       INTEGER DEFAULT 1,
    digest              TEXT DEFAULT 'none',            -- none | daily | weekly

    -- Audit
    last_saved          TEXT
);

-- Ingestion log (one row per processed email)
CREATE TABLE IF NOT EXISTS email_ingestion_log (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id          INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,

    -- Email identity
    message_id          TEXT,                           -- RFC 2822 Message-ID header
    thread_id           TEXT,                           -- grouping key

    -- Core metadata
    received_at         TEXT NOT NULL,                  -- ISO datetime
    subject             TEXT,
    sender              TEXT,
    sender_name         TEXT,
    recipients_to       TEXT DEFAULT '[]',              -- JSON array
    recipients_cc       TEXT DEFAULT '[]',

    -- Body (stored if store_email_body = 1)
    body_text           TEXT,
    body_html           TEXT,

    -- Processing outcome
    status              TEXT NOT NULL DEFAULT 'pending',-- pending | stored | partial | skipped | error
    status_detail       TEXT,                           -- human-readable note or error message
    attachment_count    INTEGER DEFAULT 0,

    -- Links to Document Store entries created from this email
    document_ids        TEXT DEFAULT '[]'               -- JSON array of document.id
);

CREATE INDEX IF NOT EXISTS idx_eil_project  ON email_ingestion_log(project_id);
CREATE INDEX IF NOT EXISTS idx_eil_received ON email_ingestion_log(received_at DESC);
CREATE INDEX IF NOT EXISTS idx_eil_status   ON email_ingestion_log(status);
CREATE INDEX IF NOT EXISTS idx_eil_thread   ON email_ingestion_log(thread_id);
