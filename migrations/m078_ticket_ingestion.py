"""
m078 — Ticket ingestion: log table + app_settings keys for Jira/ServiceNow connectors.

Adds:
  ticket_ingestion_log : tracks every ticket received from external systems
  DCStateIndicator     : field_signal_pending BOOL, field_signal_since DATETIME
"""
from sqlalchemy import text


def upgrade(engine) -> str:
    from migrations._dialect import is_sqlite
    ts  = "DATETIME"   if is_sqlite(engine) else "TIMESTAMP"
    pk  = "INTEGER PRIMARY KEY AUTOINCREMENT" if is_sqlite(engine) else "SERIAL PRIMARY KEY"
    bool_t = "BOOLEAN" if is_sqlite(engine) else "BOOLEAN"

    with engine.begin() as conn:
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS ticket_ingestion_log (
                id              {pk},
                project_id      INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                ticket_id       VARCHAR(100) NOT NULL,
                ticket_system   VARCHAR(20)  NOT NULL,
                title           VARCHAR(500),
                description     TEXT,
                dc_anchor_id    VARCHAR(100),
                ppsd_dimension  VARCHAR(10),
                signal_id       INTEGER REFERENCES signals(id),
                status          VARCHAR(20) DEFAULT 'received',
                received_at     {ts} DEFAULT CURRENT_TIMESTAMP,
                processed_at    {ts}
            )
        """))
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_ticket_ingestion_project
            ON ticket_ingestion_log (project_id, status)
        """))
        conn.execute(text("""
            CREATE UNIQUE INDEX IF NOT EXISTS ix_ticket_ingestion_unique
            ON ticket_ingestion_log (project_id, ticket_system, ticket_id)
        """))

        # DCStateIndicator additions for field signal flagging
        for col, typ in [
            ("field_signal_pending", bool_t),
            ("field_signal_since",   ts),
        ]:
            try:
                if is_sqlite(engine):
                    conn.execute(text(
                        f"ALTER TABLE dc_state_indicators ADD COLUMN {col} {typ}"
                    ))
                else:
                    conn.execute(text(
                        f"ALTER TABLE dc_state_indicators ADD COLUMN IF NOT EXISTS {col} {typ}"
                    ))
            except Exception:
                pass  # column already exists

    return "m078 upgrade: ticket_ingestion_log + dc_state_indicators field_signal columns"


def downgrade(engine) -> str:
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS ticket_ingestion_log"))
    return "m078 downgrade: ticket_ingestion_log dropped"


run = upgrade
