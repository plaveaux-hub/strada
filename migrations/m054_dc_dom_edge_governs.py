from sqlalchemy import inspect as _sa_inspect
"""
m054 — DCDOMEdge: add min_cmmi_source column + governs relation_type.

ARCH-01 (XS) — Two additions to dc_dom_edges:

1. min_cmmi_source (INTEGER, nullable) — minimum CMMI level (1–5) required on
   the source DC before this edge has propagation effect. Enables governance
   rules such as "governs edge is only active if source DC is at CMMI ≥ 3".
   NULL means no minimum constraint (existing behaviour preserved).

2. Extends the allowed set of relation_type values to include 'governs'.
   SQLite does not enforce CHECK constraints on ALTER ADD COLUMN, so this is
   a documentation-level addition; the ORM model and UI enforce the vocabulary.

Idempotent — safe to run multiple times.
"""

from sqlalchemy import text
import logging

logger = logging.getLogger("strada.migrations")


def run(engine) -> str:
    messages: list[str] = []

    with engine.connect() as conn:
        # ── 1. Add min_cmmi_source column (idempotent) ────────────────────────
        existing_cols = {c["name"] for c in _sa_inspect(conn).get_columns("dc_dom_edges")}

        if "min_cmmi_source" not in existing_cols:
            conn.execute(text(
                "ALTER TABLE dc_dom_edges ADD COLUMN "
                "min_cmmi_source INTEGER"          # NULL = no minimum constraint
            ))
            messages.append("added min_cmmi_source")
        else:
            messages.append("min_cmmi_source already present")

        conn.commit()

    summary = "m054: dc_dom_edges — " + ", ".join(messages)
    logger.info(summary)
    return summary
