"""
m079 — Decision conflicts: inter-case conflict tracking table.

Adds:
  decision_conflicts : tracks detected conflicts between two Decision Cases
"""
from sqlalchemy import text


def upgrade(engine) -> str:
    from migrations._dialect import is_sqlite
    pk = "INTEGER PRIMARY KEY AUTOINCREMENT" if is_sqlite(engine) else "SERIAL PRIMARY KEY"
    ts = "DATETIME" if is_sqlite(engine) else "TIMESTAMP"

    with engine.begin() as conn:
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS decision_conflicts (
                id              {pk},
                project_id      INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                case_id_a       INTEGER NOT NULL REFERENCES decision_cases(id) ON DELETE CASCADE,
                case_id_b       INTEGER NOT NULL REFERENCES decision_cases(id) ON DELETE CASCADE,
                conflict_type   VARCHAR(30) NOT NULL,
                dc_anchor_id    VARCHAR(100),
                description     TEXT,
                status          VARCHAR(20) DEFAULT 'open',
                resolution      TEXT,
                detected_at     {ts} DEFAULT CURRENT_TIMESTAMP,
                resolved_at     {ts},
                resolved_by     INTEGER REFERENCES users(id)
            )
        """))
        conn.execute(text("""
            CREATE UNIQUE INDEX IF NOT EXISTS ix_decision_conflicts_pair
            ON decision_conflicts (project_id, case_id_a, case_id_b, conflict_type)
        """))
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_decision_conflicts_project
            ON decision_conflicts (project_id, status)
        """))
    return "m079 upgrade: decision_conflicts table created"


def downgrade(engine) -> str:
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS decision_conflicts"))
    return "m079 downgrade: OK"


run = upgrade
