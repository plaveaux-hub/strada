"""
m120_ingestion_events.py
========================
Arrival journal (V75-1 step 1, 13 December 2026): table `ingestion_events`, append-only, and one back-filled
`received` event per existing document (from its upload time; channel `email_unknown` when the document has an
e-mail Message-ID, `unknown` otherwise; detail {"backfilled": true}). Idempotent: the back-fill only covers
documents that have no `received` event yet.
"""
from sqlalchemy import text

from migrations._dialect import table_exists

MIGRATION_ID = "m120_ingestion_events"
DEPENDS_ON = ["m119_ingestion_queue"]

BACKFILL = """
INSERT INTO ingestion_events (project_id, document_id, event, channel, source_ref, content_hash, written_at,
                              occurred_at, detail)
SELECT d.project_id, d.id, 'received',
       CASE WHEN d.email_message_id IS NOT NULL THEN 'email_unknown' ELSE 'unknown' END,
       d.email_message_id, d.file_hash, d.document_date, COALESCE(d.uploaded_at, CURRENT_TIMESTAMP),
       '{"backfilled": true}'
FROM project_documents d
WHERE NOT EXISTS (SELECT 1 FROM ingestion_events e WHERE e.document_id = d.id AND e.event = 'received')
"""


def run(engine) -> dict:
    from core.models import IngestionEvent
    done = []
    with engine.begin() as conn:
        if not table_exists(conn, "projects") or not table_exists(conn, "project_documents"):
            return {"migration": MIGRATION_ID, "done": done}
        if not table_exists(conn, IngestionEvent.__tablename__):
            IngestionEvent.__table__.create(conn, checkfirst=True)
            done.append(IngestionEvent.__tablename__)
        n = conn.execute(text(BACKFILL)).rowcount
        if n:
            done.append(f"backfilled {n}")
    return {"migration": MIGRATION_ID, "done": done}


upgrade = run
