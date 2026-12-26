"""
m093_must_change_password.py
============================
users.must_change_password: set for an account that still uses the built-in default password
(see core.auth.ensure_admin_exists). Idempotent.
"""
from migrations._dialect import add_column, is_sqlite

MIGRATION_ID = "m093_must_change_password"
DEPENDS_ON = ["m092_re_actors"]


def run(engine) -> dict:
    with engine.begin() as conn:
        added = add_column(conn, "users", "must_change_password",
                           "BOOLEAN NOT NULL DEFAULT 0" if is_sqlite(engine) else "BOOLEAN NOT NULL DEFAULT FALSE")
    return {"migration": MIGRATION_ID, "done": ["users.must_change_password"] if added else []}


upgrade = run
