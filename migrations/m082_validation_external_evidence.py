"""
m082 — ValidationRecord.external_evidence_ref (HITL Level-3 boundary).

Adds to validation_records:
  external_evidence_ref  TEXT — reference to the externally-exercised
                                Level-3 validation (ExCom meeting date,
                                minutes reference, decision pack version).

Rationale
---------
STRADA records, it does not host, Level-3 authority. The Executive
Committee never accesses the instrument: it consumes the mediated
decision pack (PDF/PPTX) and its validation is exercised outside the
software, then traced back into the validation chain through this
field. This closes the Artefact Utility loop (DOM-DL Principle 2):
the decision pack is the artefact, the ExCom is its consumer, and the
consumption is traceable.

Idempotent: checks column existence before ALTER (F10 policy, m065+).
"""
from sqlalchemy import text

MIGRATION_ID = "m082_validation_external_evidence"
DEPENDS_ON   = ["m081_fk_indexes"]


def _column_exists(conn, table: str, column: str, sqlite: bool) -> bool:
    if sqlite:
        rows = conn.execute(text(f"PRAGMA table_info({table})")).fetchall()
        return any(r[1] == column for r in rows)
    rows = conn.execute(text(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name = :t AND column_name = :c"
    ), {"t": table, "c": column}).fetchall()
    return len(rows) > 0


def upgrade(engine) -> str:
    from migrations._dialect import is_sqlite
    sqlite = is_sqlite(engine)

    with engine.begin() as conn:
        if not _column_exists(conn, "validation_records",
                              "external_evidence_ref", sqlite):
            conn.execute(text(
                "ALTER TABLE validation_records "
                "ADD COLUMN external_evidence_ref TEXT"
            ))
            return ("m082 upgrade: external_evidence_ref added to "
                    "validation_records")
    return "m082 upgrade: external_evidence_ref already present — no-op"


def downgrade(engine) -> str:
    from migrations._dialect import is_sqlite
    if is_sqlite(engine):
        return "m082 downgrade: SQLite — drop column manually if needed"
    with engine.begin() as conn:
        conn.execute(text(
            "ALTER TABLE validation_records "
            "DROP COLUMN IF EXISTS external_evidence_ref"
        ))
    return "m082 downgrade: OK"


run = upgrade
