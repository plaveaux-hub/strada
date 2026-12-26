from migrations._dialect import pk_col
"""
m043 — Table project_notifications

Inter-analyst notifications for project events:
  - DC assigned to an analyst
  - DC modified by another analyst
  - Signal created on a DC I am responsible for
  - Member added to the project

Types : dc_assigned, dc_modified, signal_created, member_added
"""

from sqlalchemy import text


def run(engine) -> str:
    with engine.connect() as conn:
        from migrations._dialect import table_names
        tables = table_names(conn)

        if "project_notifications" not in tables:
            conn.execute(text(f"""
                CREATE TABLE project_notifications (
                    id              {pk_col(engine)},
                    project_id      INTEGER  NOT NULL REFERENCES projects(id),
                    recipient_id    INTEGER  NOT NULL REFERENCES users(id),
                    sender_id       INTEGER  REFERENCES users(id),
                    type            TEXT     NOT NULL,
                    -- dc_assigned | dc_modified | signal_created | member_added
                    object_type     TEXT,
                    -- dom_activation | signal | project_member
                    object_id       TEXT,
                    -- dc_anchor_id (string) or object PK (string)
                    message         TEXT,
                    read_at         TIMESTAMP,
                    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    tenant_id       TEXT     DEFAULT 'default'
                )
            """))

            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_pnotif_recipient_unread "
                "ON project_notifications(recipient_id, read_at)"
            ))
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_pnotif_project "
                "ON project_notifications(project_id)"
            ))
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_pnotif_created_at "
                "ON project_notifications(created_at)"
            ))

        conn.commit()
    return "m043: project_notifications table created (3 indexes)"
