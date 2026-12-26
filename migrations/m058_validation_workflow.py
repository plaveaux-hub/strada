"""
m058_validation_workflow — DOM-DL HITL Validation Workflow (WP9)

Creates:
  validation_records — one validation action per case per authority level

No existing tables are modified.
Idempotent: CREATE TABLE IF NOT EXISTS + IF NOT EXISTS indexes.
"""

from sqlalchemy import text
from sqlalchemy.engine import Engine
from migrations._dialect import pk_col


def run(engine: Engine) -> str:

    with engine.connect() as conn:

        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS validation_records (
                id                 {pk_col(engine)},
                case_id            INTEGER NOT NULL REFERENCES decision_cases(id),

                -- Authority and action
                authority_level    TEXT    NOT NULL,
                action             TEXT    NOT NULL,
                status             TEXT    NOT NULL DEFAULT 'complete',

                -- Who acted
                validator_id       INTEGER REFERENCES users(id),
                validator_name     TEXT,

                -- Justification
                reason             TEXT    NOT NULL,

                -- What was approved
                selected_option_id INTEGER REFERENCES decision_options(id),

                -- Timing
                snapshot_at        TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                sla_deadline       TIMESTAMP,

                -- Audit
                tenant_id          TEXT NOT NULL DEFAULT 'default',
                created_at         TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_validation_records_case "
            "ON validation_records(case_id)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_validation_records_validator "
            "ON validation_records(validator_id)"
        ))
        conn.commit()

    return (
        "m058_validation_workflow: created validation_records with indexes "
        "— no existing tables modified"
    )
