"""
m115_session_max_expiry.py
==========================
Session hardening (30 Nov 2026): `db_sessions.max_expires_at`, the absolute end of a session; `expires_at` becomes
the sliding idle expiry. Existing sessions are deleted (they had a 7-day lifetime): everyone logs in again.

Idempotent.
"""
from sqlalchemy import text

from migrations._dialect import column_exists, table_exists

MIGRATION_ID = "m115_session_max_expiry"
DEPENDS_ON = ["m114_re_milestones"]


def run(engine) -> dict:
    done = []
    with engine.begin() as conn:
        if not table_exists(conn, "db_sessions"):
            return {"migration": MIGRATION_ID, "done": done}
        if not column_exists(conn, "db_sessions", "max_expires_at"):
            conn.execute(text("ALTER TABLE db_sessions ADD COLUMN max_expires_at TIMESTAMP"))
            conn.execute(text("DELETE FROM db_sessions"))
            done.append("db_sessions.max_expires_at")
    return {"migration": MIGRATION_ID, "done": done}


upgrade = run
