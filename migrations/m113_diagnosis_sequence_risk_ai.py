"""
m113_diagnosis_sequence_risk_ai.py
==================================
Expert diagnosis, lots X-4 to X-7 (SPEC-expert-diagnosis.md): sequencing runs and their waves,
the project risk scale and risk register, and the AI suggestions (proposals, never verdicts).

Idempotent.
"""
from migrations._dialect import table_exists

MIGRATION_ID = "m113_diagnosis_sequence_risk_ai"
DEPENDS_ON = ["m112_secrets_at_rest"]


def run(engine) -> dict:
    from core.models.diagnosis import DiagAISuggestion, DiagRisk, DiagRiskScale, DiagSequence, DiagWave
    done = []
    with engine.begin() as conn:
        if not table_exists(conn, "projects"):
            return {"migration": MIGRATION_ID, "done": done}
        for model in (DiagSequence, DiagWave, DiagRiskScale, DiagRisk, DiagAISuggestion):
            if not table_exists(conn, model.__tablename__):
                model.__table__.create(conn, checkfirst=True)
                done.append(model.__tablename__)
    return {"migration": MIGRATION_ID, "done": done}


upgrade = run
