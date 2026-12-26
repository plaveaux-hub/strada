"""
Migration v0.15.5 — Multilingual glossary support.

Changes:
  glossary_definitions  → + auto_translated (BOOLEAN), translation_model (VARCHAR 100)
  project_documents     → + language (VARCHAR 10)

All changes are ADDITIVE — no existing columns are removed or renamed.
Safe to run on an existing database; columns are added with ALTER TABLE.
Idempotent — safe to call multiple times.
"""

import logging
from sqlalchemy import text
from sqlalchemy.engine import Engine

logger = logging.getLogger("strada.migrations.v0155")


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

        # ── glossary_definitions ──────────────────────────────────────────
        if not _column_exists(conn, "glossary_definitions", "auto_translated"):
            conn.execute(text(
                "ALTER TABLE glossary_definitions ADD COLUMN auto_translated BOOLEAN DEFAULT 0"
            ))
            added.append("glossary_definitions.auto_translated")

        if not _column_exists(conn, "glossary_definitions", "translation_model"):
            conn.execute(text(
                "ALTER TABLE glossary_definitions ADD COLUMN translation_model VARCHAR(100)"
            ))
            added.append("glossary_definitions.translation_model")

        # ── project_documents ─────────────────────────────────────────────
        if not _column_exists(conn, "project_documents", "language"):
            conn.execute(text(
                "ALTER TABLE project_documents ADD COLUMN language VARCHAR(10)"
            ))
            added.append("project_documents.language")

        conn.commit()

    if added:
        logger.info(f"v0155 migration: added {len(added)} columns: {added}")
    else:
        logger.info("v0155 migration: already up to date, nothing added")

    return {"columns_added": len(added), "details": added}


if __name__ == "__main__":
    import sys
    import os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
    from packages.core.database.provider import StorageProvider

    provider = StorageProvider()
    result = run(provider.get_engine())
    print(f"Migration result: {result}")
