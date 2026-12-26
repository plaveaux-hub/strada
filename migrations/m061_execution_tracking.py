"""
m061_execution_tracking — DOM-DL Execution Tracking (Module 4.2)

Creates:
  execution_tasks — granular action tracking for DecisionCases in
                    state "executing"

No existing tables modified. Idempotent (IF NOT EXISTS).
"""

from sqlalchemy import text
from sqlalchemy.engine import Engine
from migrations._dialect import pk_col


def run(engine: Engine) -> str:

    with engine.connect() as conn:

        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS execution_tasks (
                id                      {pk_col(engine)},

                -- Case / option context (denormalised for fast filtering)
                case_id                 INTEGER NOT NULL REFERENCES decision_cases(id),
                option_id               INTEGER REFERENCES decision_options(id),
                option_lever_action_id  INTEGER REFERENCES option_lever_actions(id),

                -- Content
                title                   TEXT    NOT NULL,
                description             TEXT,
                lever_name              TEXT,
                priority                TEXT    NOT NULL DEFAULT 'medium',

                -- Ownership & timing
                assignee_id             INTEGER REFERENCES users(id),
                due_date                TIMESTAMP,
                started_at              TIMESTAMP,
                completed_at            TIMESTAMP,

                -- Status & progress
                status                  TEXT    NOT NULL DEFAULT 'pending',
                completion_pct          INTEGER,

                -- Blockage
                blockage_reason         TEXT,
                blockage_reported_at    TIMESTAMP,

                -- Drift linkage
                drift_event_id          INTEGER REFERENCES drift_events(id),

                -- Completion
                completion_note         TEXT,

                -- Audit
                tenant_id               TEXT    NOT NULL DEFAULT 'default',
                created_by              INTEGER REFERENCES users(id),
                created_at              TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at              TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """))

        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_execution_tasks_case "
            "ON execution_tasks(case_id)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_execution_tasks_case_status "
            "ON execution_tasks(case_id, status)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_execution_tasks_assignee "
            "ON execution_tasks(assignee_id)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_execution_tasks_option "
            "ON execution_tasks(option_id)"
        ))
        conn.commit()

    return (
        "m061_execution_tracking: created execution_tasks with 4 indexes "
        "— no existing tables modified"
    )


def downgrade(engine) -> str:
    """
    Rollback: drop execution_tasks table and its indexes.
    Safe because the table was created entirely by this migration.
    """
    with engine.connect() as conn:
        conn.execute(text("DROP INDEX IF EXISTS ix_execution_tasks_option"))
        conn.execute(text("DROP INDEX IF EXISTS ix_execution_tasks_assignee"))
        conn.execute(text("DROP INDEX IF EXISTS ix_execution_tasks_case_status"))
        conn.execute(text("DROP INDEX IF EXISTS ix_execution_tasks_case"))
        conn.execute(text("DROP TABLE IF EXISTS execution_tasks"))
        conn.commit()
    return "m061_execution_tracking: rolled back — execution_tasks dropped"
