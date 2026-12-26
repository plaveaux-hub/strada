"""
Migration v0.15 — Phase 1a: Signal & Passage extensions for Document Analysis v2.

Changes:
  project_documents  → + document_maturity (VARCHAR 20), corpus_order (INTEGER)
  document_passages  → + content_type (VARCHAR 30), content_quality (VARCHAR 20),
                         speaker_notes (TEXT), slide_group_id (INTEGER),
                         slide_group_role (VARCHAR 20)
  signals            → + signal_class (VARCHAR 20), temporal_status (VARCHAR 20),
                         frequency (INTEGER), source_document_ids (TEXT),
                         canonical_signal_id (INTEGER FK),
                         tension_with_signal_ids (TEXT)

All changes are ADDITIVE — no existing columns are removed or renamed.
Safe to run on an existing database; columns are added with ALTER TABLE.
"""

import logging
from sqlalchemy import text
from sqlalchemy.engine import Engine

logger = logging.getLogger("strada.migrations.v015")


def _column_exists(conn, table: str, column: str) -> bool:
    from sqlalchemy import inspect as _si
    return any(c["name"] == column for c in _si(conn).get_columns(table))


def run(engine: Engine) -> dict:
    """
    Apply migration. Returns dict with counts of columns added.
    Idempotent — safe to call multiple times.
    """
    added = []

    with engine.connect() as conn:

        # ── project_documents ────────────────────────────────────────────
        if not _column_exists(conn, "project_documents", "document_maturity"):
            conn.execute(text(
                "ALTER TABLE project_documents ADD COLUMN document_maturity VARCHAR(20)"
            ))
            added.append("project_documents.document_maturity")

        if not _column_exists(conn, "project_documents", "corpus_order"):
            conn.execute(text(
                "ALTER TABLE project_documents ADD COLUMN corpus_order INTEGER"
            ))
            added.append("project_documents.corpus_order")

        # ── document_passages ────────────────────────────────────────────
        passage_columns = [
            ("content_type",    "VARCHAR(30)"),
            ("content_quality", "VARCHAR(20)"),
            ("speaker_notes",   "TEXT"),
            ("slide_group_id",  "INTEGER"),
            ("slide_group_role","VARCHAR(20)"),
        ]
        for col, typ in passage_columns:
            if not _column_exists(conn, "document_passages", col):
                conn.execute(text(
                    f"ALTER TABLE document_passages ADD COLUMN {col} {typ}"
                ))
                added.append(f"document_passages.{col}")

        # ── signals ──────────────────────────────────────────────────────
        signal_columns = [
            ("signal_class",            "VARCHAR(20)"),
            ("temporal_status",         "VARCHAR(20) DEFAULT 'active'"),
            ("frequency",               "INTEGER DEFAULT 1"),
            ("source_document_ids",     "TEXT"),
            ("canonical_signal_id",     "INTEGER REFERENCES signals(id)"),
            ("tension_with_signal_ids", "TEXT"),
        ]
        for col, typ in signal_columns:
            if not _column_exists(conn, "signals", col):
                conn.execute(text(
                    f"ALTER TABLE signals ADD COLUMN {col} {typ}"
                ))
                added.append(f"signals.{col}")

        conn.commit()

    if added:
        logger.info(f"v015 migration: added {len(added)} columns: {added}")
    else:
        logger.info("v015 migration: already up to date, nothing added")

    return {"columns_added": len(added), "details": added}


if __name__ == "__main__":
    import sys
    import os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
    from packages.core.database.provider import StorageProvider

    provider = StorageProvider()
    result = run(provider.get_engine())
    print(f"Migration result: {result}")
