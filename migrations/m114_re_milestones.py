"""
m114_re_milestones.py
=====================
Major milestones of a Realization (start, gate, delivery, go-live, other), with a baseline frozen at approval
and an actual date. Shown on the trajectory, the critical path and the timelines.

Idempotent.
"""
from migrations._dialect import table_exists

MIGRATION_ID = "m114_re_milestones"
DEPENDS_ON = ["m113_diagnosis_sequence_risk_ai"]


def run(engine) -> dict:
    from core.models.dom import REMilestone
    done = []
    with engine.begin() as conn:
        if not table_exists(conn, "projects"):
            return {"migration": MIGRATION_ID, "done": done}
        if not table_exists(conn, REMilestone.__tablename__):
            REMilestone.__table__.create(conn, checkfirst=True)
            done.append(REMilestone.__tablename__)
    return {"migration": MIGRATION_ID, "done": done}


upgrade = run
