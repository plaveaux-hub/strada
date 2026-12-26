"""
m080 — DOM-DL Decision Layer: operationalisation of 5 principles.

Adds to decision_cases:
  hitl_validated_by       INTEGER  — user who gave explicit HITL validation
  hitl_validated_at       DATETIME
  satisficing_threshold   FLOAT    — minimum acceptability score [0,1]
  downstream_action_id    INTEGER  — link to execution_task confirming artefact utility

Adds to decision_options:
  reversibility_justification TEXT — required when reversibility_score < 0.3
  contingency_score           FLOAT — [0,1] how much the option depends on external means
"""
from sqlalchemy import text


def upgrade(engine) -> str:
    from migrations._dialect import is_sqlite
    ts   = "DATETIME"  if is_sqlite(engine) else "TIMESTAMP"
    int_ = "INTEGER"
    flt  = "FLOAT"

    with engine.begin() as conn:
        case_cols = [
            ("hitl_validated_by",    int_),
            ("hitl_validated_at",    ts),
            ("satisficing_threshold", flt),
            ("downstream_action_id", int_),
        ]
        opt_cols = [
            ("reversibility_justification", "TEXT"),
            ("contingency_score",           flt),
        ]
        from migrations._dialect import add_column
        for col, typ in case_cols:
            add_column(conn, "decision_cases", col, typ)
        for col, typ in opt_cols:
            add_column(conn, "decision_options", col, typ)

    return "m080 upgrade: DOM-DL principle fields on decision_cases and decision_options"


def downgrade(engine) -> str:
    from migrations._dialect import is_sqlite
    if is_sqlite(engine):
        return "m080 downgrade: SQLite — drop columns manually if needed"
    with engine.begin() as conn:
        for col in ("hitl_validated_by", "hitl_validated_at",
                    "satisficing_threshold", "downstream_action_id"):
            conn.execute(text(
                f"ALTER TABLE decision_cases DROP COLUMN IF EXISTS {col}"
            ))
        for col in ("reversibility_justification", "contingency_score"):
            conn.execute(text(
                f"ALTER TABLE decision_options DROP COLUMN IF EXISTS {col}"
            ))
    return "m080 downgrade: OK"


run = upgrade
