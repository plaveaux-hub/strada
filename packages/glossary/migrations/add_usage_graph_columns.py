"""
Migration: Add Semantic Usage Graph columns.

Adds new columns to glossary_relations and creates term_mentions table.
Safe to run multiple times — idempotent.
"""

import logging
from sqlalchemy import text, inspect as _insp

log = logging.getLogger(__name__)


def migrate(engine):
    """Apply semantic usage graph schema changes."""

    with engine.connect() as conn:
        insp = _insp(conn)

        # 1. Add columns to glossary_relations
        existing = {c["name"] for c in insp.get_columns("glossary_relations")}

        for col_name, col_type in [
            ("source",         "VARCHAR(20) DEFAULT 'manual'"),
            ("confidence",     "FLOAT"),
            ("match_context",  "TEXT"),
            ("needs_rescan",   "BOOLEAN DEFAULT false"),
            ("last_scanned_at", "TIMESTAMP"),
        ]:
            if col_name not in existing:
                conn.execute(text(
                    f"ALTER TABLE glossary_relations ADD COLUMN {col_name} {col_type}"
                ))

        conn.execute(text(
            "UPDATE glossary_relations SET source = 'manual' WHERE source IS NULL"
        ))

        # 2. Create term_mentions table
        is_pg = engine.dialect.name == "postgresql"
        pk = "SERIAL PRIMARY KEY" if is_pg else "INTEGER PRIMARY KEY AUTOINCREMENT"

        if "term_mentions" not in insp.get_table_names():
            conn.execute(text(f"""
                CREATE TABLE term_mentions (
                    id         {pk},
                    term_id    INTEGER NOT NULL REFERENCES glossary_terms(id),
                    passage_id INTEGER NOT NULL REFERENCES document_passages(id),
                    match_text VARCHAR(500),
                    confidence FLOAT DEFAULT 1.0,
                    source     VARCHAR(20) DEFAULT 'auto_scan',
                    needs_rescan BOOLEAN DEFAULT false,
                    created_at TIMESTAMP,
                    UNIQUE (term_id, passage_id)
                )
            """))

        conn.commit()

    log.info("Migration complete: semantic usage graph schema applied.")
