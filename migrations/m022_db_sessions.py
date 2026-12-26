"""
m022 — Persistent session store.

Replaces the in-memory dict with a SQLite table so sessions survive
server restarts. Each row holds a token → user_id mapping with an
expiry timestamp; a cleanup pass removes expired rows on startup.
"""
from sqlalchemy import text
from sqlalchemy.engine import Engine


def run(engine: Engine) -> str:
    with engine.connect() as conn:
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS db_sessions (
                token      TEXT    PRIMARY KEY,
                user_id    INTEGER NOT NULL,
                expires_at TIMESTAMP NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """))
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS idx_db_sessions_user
            ON db_sessions(user_id)
        """))
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS idx_db_sessions_expires
            ON db_sessions(expires_at)
        """))
        conn.commit()
    return "created db_sessions table"
