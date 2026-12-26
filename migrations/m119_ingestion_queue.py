"""
m119_ingestion_queue.py
=======================
Background ingestion and e-mail threads (1 December 2026): `project_documents` gains the e-mail Message-ID and
In-Reply-To (to recognise a reply whose quoted history is already in the corpus), and the ingestion state and order
of a document queued for background triage. Idempotent.
"""
from sqlalchemy import text

from migrations._dialect import add_column, table_exists

MIGRATION_ID = "m119_ingestion_queue"
DEPENDS_ON = ["m118_signal_dc_anchor_repair"]

COLUMNS = [("email_message_id", "VARCHAR(300)"), ("email_in_reply_to", "VARCHAR(300)"),
           ("ingest_state", "VARCHAR(20)"), ("ingest_key", "VARCHAR(40)")]


def run(engine) -> dict:
    added = []
    with engine.begin() as conn:
        if not table_exists(conn, "project_documents"):
            return {"migration": MIGRATION_ID, "added": added}
        for name, ddl in COLUMNS:
            if add_column(conn, "project_documents", name, ddl):
                added.append(name)
        for name in ("email_message_id", "email_in_reply_to", "ingest_state"):
            conn.execute(text(f"CREATE INDEX IF NOT EXISTS ix_project_documents_{name} ON project_documents ({name})"))
    return {"migration": MIGRATION_ID, "added": added}


upgrade = run
