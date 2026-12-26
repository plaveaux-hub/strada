"""
m010 — Data Citizenship Matrix (v0.15.1)
Adds: data_citizenship_roles table
"""
from sqlalchemy import text
from migrations._dialect import pk_col


def run(engine):
    with engine.connect() as conn:
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS data_citizenship_roles (
                id                {pk_col(engine)},
                project_id        INTEGER NOT NULL REFERENCES projects(id),
                person_name       TEXT    NOT NULL,
                job_title         TEXT,
                data_role         TEXT    NOT NULL,
                department        TEXT,
                raci_governance   TEXT    NOT NULL DEFAULT '—',
                raci_quality      TEXT    NOT NULL DEFAULT '—',
                raci_architecture TEXT    NOT NULL DEFAULT '—',
                raci_integration  TEXT    NOT NULL DEFAULT '—',
                raci_analytics    TEXT    NOT NULL DEFAULT '—',
                raci_security     TEXT    NOT NULL DEFAULT '—',
                notes             TEXT,
                sort_order        INTEGER NOT NULL DEFAULT 0,
                created_at        TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """))
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_dcr_project
            ON data_citizenship_roles(project_id)
        """))
        conn.commit()
    return "data_citizenship_roles table created"
