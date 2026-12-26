"""
m070_appsetting_log — WP12 Threshold Configuration Console

Adds an audit log for AppSettings changes so every threshold or
policy modification is traceable to a user and timestamp.

Schema:
  appsetting_log(id, key, old_value, new_value, changed_by,
                 changed_at, reason, tenant_id)

Also adds a trigger hook: the application must call
log_setting_change(db, key, old, new, user_id, reason)
after every AppSettings.update().
"""
from sqlalchemy import text
from migrations._dialect import pk_col


def upgrade(engine) -> str:
    with engine.connect() as conn:
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS appsetting_log (
                id          {pk_col(engine)},
                key         TEXT NOT NULL,
                old_value   TEXT,
                new_value   TEXT,
                changed_by  INTEGER REFERENCES users(id),
                changed_at  TEXT DEFAULT CURRENT_TIMESTAMP,
                reason      TEXT,
                tenant_id   TEXT DEFAULT 'default'
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_asl_key ON appsetting_log(key)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_asl_changed_at ON appsetting_log(changed_at)"
        ))
        conn.commit()
    return "m070_appsetting_log: table + 2 indexes created"


def downgrade(engine) -> str:
    with engine.connect() as conn:
        conn.execute(text("DROP TABLE IF EXISTS appsetting_log"))
        conn.commit()
    return "m070_appsetting_log: rolled back"

# Runner alias — STRADA migration runner expects run(engine)
run = upgrade
