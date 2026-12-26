from migrations._dialect import pk_col
"""
m024 — Login attempt tracking table.

Persists brute-force rate-limit state across server restarts.
Replaces the in-memory defaultdict in api/routes/auth.py.
"""
from sqlalchemy import text
from sqlalchemy.engine import Engine


def run(engine: Engine) -> str:
    with engine.connect() as conn:
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS login_attempts (
                id         {pk_col(engine)},
                ip_address TEXT     NOT NULL,
                attempted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """))
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS idx_login_attempts_ip
            ON login_attempts(ip_address)
        """))
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS idx_login_attempts_time
            ON login_attempts(attempted_at)
        """))
        conn.commit()
    return "created login_attempts table"
