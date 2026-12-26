"""
m029 — ProjectMemberScope + PendingIndicatorUpdate (v0.21 — GAP-03)
"""

from sqlalchemy import text
from sqlalchemy.engine import Engine
from migrations._dialect import pk_col


def run(engine: Engine) -> str:
    pk = pk_col(engine)

    with engine.connect() as conn:

        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS project_member_scopes (
                id           {pk},
                project_id   INTEGER NOT NULL REFERENCES projects(id),
                user_id      INTEGER NOT NULL REFERENCES users(id),
                scope_type   TEXT    NOT NULL DEFAULT 'dc_anchor',
                scope_value  TEXT    NOT NULL,
                access_level TEXT    NOT NULL DEFAULT 'edit',
                granted_by   INTEGER REFERENCES users(id),
                granted_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                valid_until  TIMESTAMP,
                notes        TEXT,
                tenant_id    TEXT    DEFAULT 'default',
                UNIQUE (project_id, user_id, scope_type, scope_value)
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_member_scopes_project_user "
            "ON project_member_scopes(project_id, user_id)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_member_scopes_scope_value "
            "ON project_member_scopes(scope_type, scope_value)"
        ))

        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS pending_indicator_updates (
                id                   {pk},
                project_id           INTEGER NOT NULL REFERENCES projects(id),
                dc_anchor_id         TEXT    NOT NULL,
                proposed_by          INTEGER NOT NULL REFERENCES users(id),
                proposed_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                dimension            TEXT    NOT NULL,
                ppsd_sub             TEXT,
                proposed_value       TEXT    NOT NULL,
                current_value        TEXT,
                rationale            TEXT,
                status               TEXT    NOT NULL DEFAULT 'pending',
                reviewed_by          INTEGER REFERENCES users(id),
                reviewed_at          TIMESTAMP,
                review_note          TEXT,
                applied_indicator_id INTEGER REFERENCES dc_state_indicators(id),
                expires_at           TIMESTAMP,
                tenant_id            TEXT    DEFAULT 'default'
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_pending_updates_project ON pending_indicator_updates(project_id)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_pending_updates_dc_anchor ON pending_indicator_updates(dc_anchor_id)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_pending_updates_status ON pending_indicator_updates(status)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_pending_updates_proposed_by ON pending_indicator_updates(proposed_by)"
        ))

        conn.commit()

    return "created project_member_scopes + pending_indicator_updates (6 indexes)"
