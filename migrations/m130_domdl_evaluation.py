"""
m130_domdl_evaluation.py
========================
DOM-DL adequacy (REVIEW-dom-dl-adequacy-2026-12-25): what an option needs to be evaluated on facts and approved as a
theory of change. Idempotent.
  - action templates: indicative cost, AI-ability, skills;  actions of an option: their own effort, cost, reversibility
  - options: features unlocked, preconditions, assessments made by a person, evaluation (value, basis, evidence)
  - projections: who approved them;  triages: the computed level, kept when someone changes it
  - drift events written by the task board under another type name take the common one
"""
from sqlalchemy import text

from migrations._dialect import add_column

MIGRATION_ID = "m130_domdl_evaluation"
DEPENDS_ON = ["m129_proposal_exchange"]

COLUMNS = (
    ("lever_action_templates", "cost_estimate", "FLOAT"),
    ("lever_action_templates", "ai_ability", "VARCHAR(20)"),
    ("lever_action_templates", "skills", "TEXT"),
    ("option_lever_actions", "effort_days", "FLOAT"),
    ("option_lever_actions", "cost", "FLOAT"),
    ("option_lever_actions", "reversible", "BOOLEAN"),
    ("option_lever_actions", "ai_ability", "VARCHAR(20)"),
    ("decision_options", "features", "TEXT"),
    ("decision_options", "preconditions", "TEXT"),
    ("decision_options", "assessments", "TEXT"),
    ("decision_options", "evaluation", "TEXT"),
    ("consequence_projections", "approved_by", "INTEGER REFERENCES users(id)"),
    ("consequence_projections", "approved_at", "TIMESTAMP"),
    ("impact_triages", "computed_level", "VARCHAR(20)"),
)


def run(engine) -> dict:
    with engine.begin() as conn:
        done = [f"{t}.{c}" for t, c, ddl in COLUMNS if add_column(conn, t, c, ddl)]
        for old, new in (("type_1", "execution"), ("type_2", "contextual"), ("type_3", "discovery")):
            n = conn.execute(text("UPDATE drift_events SET drift_type = :n WHERE drift_type = :o"),
                             {"n": new, "o": old}).rowcount
            if n:
                done.append(f"{n} drift event(s) {old} -> {new}")
        conn.execute(text("UPDATE impact_triages SET computed_level = authority_level "
                          "WHERE computed_level IS NULL AND COALESCE(analyst_override, :f) = :f"), {"f": False})
    return {"migration": MIGRATION_ID, "done": done}


upgrade = run
