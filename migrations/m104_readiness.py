"""
m104_readiness.py
=================
DC readiness and accepted risk (F-06, SPEC-dc-readiness.md).

readiness_profiles   project refinement of the readiness profiles (taxonomy defaults live in the OWL)
risk_acceptances     acceptance of the risk of using a DC below its required readiness

Idempotent.
"""
import logging

from migrations._dialect import table_exists

MIGRATION_ID = "m104_readiness"
DEPENDS_ON = ["m103_partial_structure"]
log = logging.getLogger("strada.migrations")


def run(engine) -> dict:
    from core.models.readiness import ReadinessProfile, RiskAcceptance
    done = []
    with engine.begin() as conn:
        if not table_exists(conn, "projects"):
            return {"migration": MIGRATION_ID, "done": done}
        for model in (ReadinessProfile, RiskAcceptance):
            if not table_exists(conn, model.__tablename__):
                model.__table__.create(conn, checkfirst=True)
                done.append(model.__tablename__)
    return {"migration": MIGRATION_ID, "done": done}


upgrade = run
