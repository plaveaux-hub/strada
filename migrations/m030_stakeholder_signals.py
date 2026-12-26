"""
m030 — signal_stakeholder_links: junction table Signal x OrgUnit(person).

Note: m035 later rebuilds this table replacing org_unit_id with stakeholder_id.
The org_unit_id index is therefore omitted here (m035 creates the final indexes).
"""

from sqlalchemy import text
from sqlalchemy.engine import Engine
from migrations._dialect import pk_col


def run(engine: Engine) -> str:
    pk = pk_col(engine)

    with engine.begin() as conn:
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS signal_stakeholder_links (
                id            {pk},
                project_id    INTEGER NOT NULL REFERENCES projects(id),
                signal_id     INTEGER NOT NULL REFERENCES signals(id),
                org_unit_id   INTEGER NOT NULL REFERENCES org_units(id),
                inferred_role TEXT,
                confidence    REAL    DEFAULT 0.8,
                source        TEXT    DEFAULT 'ai_extracted',
                tenant_id     TEXT    DEFAULT 'default',
                created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (signal_id, org_unit_id)
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_ssl_project "
            "ON signal_stakeholder_links(project_id)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_ssl_signal "
            "ON signal_stakeholder_links(signal_id)"
        ))
        # Note: ix_ssl_org_unit skipped — m035 rebuilds this table with stakeholder_id

    return "created signal_stakeholder_links (2 indexes)"
