"""
m117_increment_estimates.py
===========================
`diag_increment_estimates` (duration, cost and reversibility of an increment, estimated by the analyst) and
`diag_start_arbitrations.perimeter` (a start condition sufficient on one perimeter only). 30 November 2026.

Idempotent.
"""
from sqlalchemy import text

from migrations._dialect import column_exists, table_exists

MIGRATION_ID = "m117_increment_estimates"
DEPENDS_ON = ["m116_start_arbitrations"]


def run(engine) -> dict:
    from core.models.diagnosis import DiagIncrementEstimate
    done = []
    with engine.begin() as conn:
        if not table_exists(conn, "projects"):
            return {"migration": MIGRATION_ID, "done": done}
        if not table_exists(conn, DiagIncrementEstimate.__tablename__):
            DiagIncrementEstimate.__table__.create(conn, checkfirst=True)
            done.append(DiagIncrementEstimate.__tablename__)
        if table_exists(conn, "diag_start_arbitrations") and not column_exists(conn, "diag_start_arbitrations",
                                                                                "perimeter"):
            conn.execute(text("ALTER TABLE diag_start_arbitrations ADD COLUMN perimeter VARCHAR(200)"))
            done.append("diag_start_arbitrations.perimeter")
    return {"migration": MIGRATION_ID, "done": done}


upgrade = run
