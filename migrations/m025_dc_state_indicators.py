"""
m025 — DC State Indicators & Accountability (v0.20 — GAP-01)

Creates three tables:
    dc_state_indicators  — current PPSD/Budget/Roadmap/DOCycle state per DC
    dc_state_history     — immutable journal of all state changes
    dc_accountability    — Accountable/Responsible party assignments per DC
"""

from sqlalchemy import text
from sqlalchemy.engine import Engine
from migrations._dialect import pk_col


def run(engine: Engine) -> str:
    pk = pk_col(engine)

    with engine.connect() as conn:

        # dc_state_indicators
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS dc_state_indicators (
                id              {pk},
                project_id      INTEGER NOT NULL REFERENCES projects(id),
                dc_anchor_id    TEXT    NOT NULL REFERENCES dom_nodes(id),
                dimension       TEXT    NOT NULL,
                ppsd_sub        TEXT,
                current_value   TEXT    NOT NULL DEFAULT 'unknown',
                budget_allocated  INTEGER,
                budget_consumed   INTEGER,
                budget_projected  INTEGER,
                budget_currency   TEXT DEFAULT 'EUR',
                analyst_note    TEXT,
                signal_ids      TEXT,
                tenant_id       TEXT DEFAULT 'default',
                updated_by      INTEGER REFERENCES users(id),
                updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (project_id, dc_anchor_id, dimension, ppsd_sub)
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_dc_state_indicators_project ON dc_state_indicators(project_id)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_dc_state_indicators_anchor ON dc_state_indicators(dc_anchor_id)"
        ))

        # dc_state_history
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS dc_state_history (
                id              {pk},
                project_id      INTEGER NOT NULL REFERENCES projects(id),
                dc_anchor_id    TEXT    NOT NULL REFERENCES dom_nodes(id),
                dimension       TEXT    NOT NULL,
                ppsd_sub        TEXT,
                version         INTEGER NOT NULL DEFAULT 1,
                previous_value  TEXT,
                new_value       TEXT    NOT NULL,
                budget_allocated  INTEGER,
                budget_consumed   INTEGER,
                budget_projected  INTEGER,
                change_reason   TEXT,
                changed_by      TEXT,
                changed_at      TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                signal_ids      TEXT,
                tenant_id       TEXT DEFAULT 'default',
                UNIQUE (project_id, dc_anchor_id, dimension, ppsd_sub, version)
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_dc_state_history_project ON dc_state_history(project_id)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_dc_state_history_anchor ON dc_state_history(dc_anchor_id)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_dc_state_history_changed_at ON dc_state_history(changed_at)"
        ))

        # dc_accountability
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS dc_accountability (
                id              {pk},
                project_id      INTEGER NOT NULL REFERENCES projects(id),
                dc_anchor_id    TEXT    NOT NULL REFERENCES dom_nodes(id),
                role            TEXT    NOT NULL,
                governance_model TEXT   DEFAULT 'centralized',
                party_type      TEXT    NOT NULL,
                user_id         INTEGER REFERENCES users(id),
                org_unit_id     INTEGER REFERENCES org_units(id),
                party_name      TEXT,
                valid_from      TEXT,
                valid_to        TEXT,
                notes           TEXT,
                tenant_id       TEXT    DEFAULT 'default',
                assigned_by     INTEGER REFERENCES users(id),
                assigned_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_dc_accountability_project ON dc_accountability(project_id)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_dc_accountability_anchor ON dc_accountability(dc_anchor_id)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_dc_accountability_user ON dc_accountability(user_id)"
        ))

        conn.commit()

    return "created dc_state_indicators, dc_state_history, dc_accountability (3 tables, 9 indexes)"
