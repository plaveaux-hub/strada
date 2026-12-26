from sqlalchemy import inspect as _sa_inspect
"""
m051 — DocumentPassage semantic segmentation fields (v0.44).

Adds email support and OU/anchor candidate fields for the semantic
segmentation pipeline introduced in SPEC-semantic-segmentation.

Non-destructive. All columns nullable. Idempotent.

New columns on document_passages:
    ou_mentions          TEXT    — JSON list[OUMention]
    anchor_candidates    TEXT    — JSON list[AnchorCandidate]
    anchor_annotation    TEXT    — JSON AnchorAnnotation (primary_entity, dimension, signals)
    attachment_parent_id INTEGER — FK to document_passages.id (email attachments)
    email_chain_position INTEGER — position within an email chain (0 = main)
    email_meta           TEXT    — JSON {from, to, date, subject, ...}
"""

from sqlalchemy import text
import logging

logger = logging.getLogger("strada.migrations")


def run(engine) -> str:
    additions = []

    with engine.connect() as conn:
        existing = [c["name"] for c in _sa_inspect(conn).get_columns("document_passages")]

        _add_column(conn, existing, "ou_mentions",          "TEXT",    additions)
        _add_column(conn, existing, "anchor_candidates",    "TEXT",    additions)
        _add_column(conn, existing, "anchor_annotation",    "TEXT",    additions)
        _add_column(conn, existing, "attachment_parent_id", "INTEGER", additions)
        _add_column(conn, existing, "email_chain_position", "INTEGER", additions)
        _add_column(conn, existing, "email_meta",           "TEXT",    additions)

        # Index on attachment_parent_id for JOIN performance
        if "attachment_parent_id" in additions:
            try:
                conn.execute(text(
                    "CREATE INDEX ix_doc_passages_att_parent "
                    "ON document_passages(attachment_parent_id)"
                ))
            except Exception:
                pass  # index may already exist on retry

        # Index on email_chain_position for chain filtering
        if "email_chain_position" in additions:
            try:
                conn.execute(text(
                    "CREATE INDEX ix_doc_passages_email_chain "
                    "ON document_passages(email_chain_position)"
                ))
            except Exception:
                pass

        conn.commit()

    if additions:
        logger.info("m051: added columns %s to document_passages", additions)
        return f"m051: added {', '.join(additions)} to document_passages"

    return "m051: passage semantic fields already present — skipped"


def _add_column(conn, existing: list, name: str, col_type: str, additions: list) -> None:
    if name not in existing:
        conn.execute(text(
            f"ALTER TABLE document_passages ADD COLUMN {name} {col_type}"
        ))
        additions.append(name)
