"""
m077 — Matrix AI calibration log.

Tracks every analyst accept/reject/skip of an AI scoring suggestion.
Used by the calibration service to compute acceptance rates by
(matrix_type, dc_level, ai_confidence) and adjust llm_weight.
"""
from sqlalchemy import text


def upgrade(engine) -> str:
    from migrations._dialect import is_sqlite
    ts = "DATETIME" if is_sqlite(engine) else "TIMESTAMP"
    pk = "INTEGER PRIMARY KEY AUTOINCREMENT" if is_sqlite(engine) else "SERIAL PRIMARY KEY"

    with engine.begin() as conn:
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS matrix_ai_calibration_log (
                id              {pk},
                project_id      INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                matrix_key      VARCHAR(20) NOT NULL,
                source_id       VARCHAR(100) NOT NULL,
                target_id       VARCHAR(100) NOT NULL,
                ai_confidence   VARCHAR(10) NOT NULL,  -- low | medium | high
                proposed_score  INTEGER,
                analyst_action  VARCHAR(10) NOT NULL,  -- accept | skip | amend
                analyst_score   INTEGER,               -- set when action=amend
                analyst_id      INTEGER REFERENCES users(id),
                recorded_at     {ts} DEFAULT CURRENT_TIMESTAMP
            )
        """))
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_matrix_ai_cal_project
            ON matrix_ai_calibration_log (project_id, matrix_key, ai_confidence)
        """))
    return "m077 upgrade: matrix_ai_calibration_log created"


def downgrade(engine) -> str:
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS matrix_ai_calibration_log"))
    return "m077 downgrade: OK"


run = upgrade
