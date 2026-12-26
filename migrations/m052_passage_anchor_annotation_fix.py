from sqlalchemy import inspect as _sa_inspect
"""
m052 — Fix: ensure anchor_annotation column exists on document_passages.

m051 may have been recorded as applied in _migration_history without
actually adding the anchor_annotation column (e.g. due to a prior partial
run or schema mismatch). This migration is idempotent and re-adds any
missing columns from m051.
"""

from sqlalchemy import text
import logging

logger = logging.getLogger("strada.migrations")

_COLUMNS = [
    ("ou_mentions",          "TEXT"),
    ("anchor_candidates",    "TEXT"),
    ("anchor_annotation",    "TEXT"),
    ("attachment_parent_id", "INTEGER"),
    ("email_chain_position", "INTEGER"),
    ("email_meta",           "TEXT"),
]


def run(engine) -> str:
    additions = []

    with engine.connect() as conn:
        existing = [c["name"] for c in _sa_inspect(conn).get_columns("document_passages")]

        for name, col_type in _COLUMNS:
            if name not in existing:
                try:
                    conn.execute(text(
                        f"ALTER TABLE document_passages ADD COLUMN {name} {col_type}"
                    ))
                    additions.append(name)
                    logger.info("m052: added column %s to document_passages", name)
                except Exception as e:
                    logger.warning("m052: could not add %s: %s", name, e)

        # Indexes — safe to retry
        for idx_name, col_name in [
            ("ix_doc_passages_att_parent",  "attachment_parent_id"),
            ("ix_doc_passages_email_chain", "email_chain_position"),
        ]:
            try:
                conn.execute(text(
                    f"CREATE INDEX IF NOT EXISTS {idx_name} "
                    f"ON document_passages({col_name})"
                ))
            except Exception:
                pass

        conn.commit()

    if additions:
        logger.info("m052: fixed missing columns: %s", additions)
        return f"m052: added missing columns {', '.join(additions)} to document_passages"

    return "m052: all passage semantic columns already present — skipped"
