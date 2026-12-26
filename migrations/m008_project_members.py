"""
m008 — Project members table.

Role-based project membership (admin, analyst).
"""

from sqlalchemy import text


def run(engine):
    with engine.connect() as conn:
        tables = engine.dialect.get_table_names(conn)
        if "project_members" in tables:
            return "already exists"

        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS project_members (
                project_id INTEGER NOT NULL REFERENCES projects(id),
                user_id INTEGER NOT NULL REFERENCES users(id),
                role VARCHAR(20) NOT NULL DEFAULT 'analyst',
                granted_by INTEGER REFERENCES users(id),
                granted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                notes TEXT,
                PRIMARY KEY (project_id, user_id)
            )
        """))
        conn.commit()

    return "created project_members table"
