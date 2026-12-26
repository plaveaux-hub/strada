"""
m116_start_arbitrations.py
==========================
`diag_start_arbitrations`: the analyst's arbitration of a start condition (necessary and sufficient), per enabler,
target and step. Author decision of 30 November 2026.

Idempotent.
"""
from migrations._dialect import table_exists

MIGRATION_ID = "m116_start_arbitrations"
DEPENDS_ON = ["m115_session_max_expiry"]


def run(engine) -> dict:
    from core.models.diagnosis import DiagStartArbitration
    done = []
    with engine.begin() as conn:
        if not table_exists(conn, "projects"):
            return {"migration": MIGRATION_ID, "done": done}
        if not table_exists(conn, DiagStartArbitration.__tablename__):
            DiagStartArbitration.__table__.create(conn, checkfirst=True)
            done.append(DiagStartArbitration.__tablename__)
    return {"migration": MIGRATION_ID, "done": done}


upgrade = run
