"""
m110_expert_diagnosis.py
========================
Expert diagnosis, lots X-2 and X-3 (SPEC-expert-diagnosis.md): pattern catalogue (empty per project),
assessments and hypotheses, versioned rule base, diagnosis runs and findings.

Idempotent.
"""
import logging

from migrations._dialect import table_exists

MIGRATION_ID = "m110_expert_diagnosis"
DEPENDS_ON = ["m109_re_plan_dates_any_spelling"]
log = logging.getLogger("strada.migrations")


def run(engine) -> dict:
    from core.models.diagnosis import (DiagAssessment, DiagFinding, DiagHypothesis, DiagPattern,
                                       DiagPatternObligation, DiagPatternSignature, DiagRule, DiagRun)
    done = []
    with engine.begin() as conn:
        if not table_exists(conn, "projects"):
            return {"migration": MIGRATION_ID, "done": done}
        for model in (DiagPattern, DiagPatternObligation, DiagPatternSignature, DiagAssessment, DiagHypothesis,
                      DiagRule, DiagRun, DiagFinding):
            if not table_exists(conn, model.__tablename__):
                model.__table__.create(conn, checkfirst=True)
                done.append(model.__tablename__)
    return {"migration": MIGRATION_ID, "done": done}


upgrade = run
