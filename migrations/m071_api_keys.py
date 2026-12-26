"""
m071_api_keys.py

AUTH-01: Personal API Key support.

Adds the `api_keys` table. Each key belongs to one user, has a
prefix visible in the UI (e.g. "sk-Abc12...") and a bcrypt-hashed
secret stored server-side. The raw key is shown only once at creation.

Table schema:
    id           SERIAL PK
    user_id      FK → users.id  ON DELETE CASCADE
    name         VARCHAR(100)   human label ("My laptop", "CI pipeline")
    prefix       VARCHAR(12)    first 8 chars of raw key — for identification
    key_hash     VARCHAR(256)   Argon2id hash of the full raw key
    created_at   TIMESTAMP
    last_used_at TIMESTAMP      NULL until first use
    expires_at   TIMESTAMP      NULL = never expires
    is_active    BOOLEAN        soft-revoke without delete
    tenant_id    VARCHAR(50)    default 'default'
"""
from sqlalchemy import text
from migrations._dialect import pk_col


def run(engine):
    with engine.begin() as conn:
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS api_keys (
                id           {pk_col(engine)},
                user_id      INTEGER      NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                name         VARCHAR(100) NOT NULL DEFAULT 'API Key',
                prefix       VARCHAR(12)  NOT NULL,
                key_hash     VARCHAR(256) NOT NULL,
                created_at   TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
                last_used_at TIMESTAMP,
                expires_at   TIMESTAMP,
                is_active    BOOLEAN      NOT NULL DEFAULT true,
                tenant_id    VARCHAR(50)  NOT NULL DEFAULT 'default'
            )
        """))
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_api_keys_user
                ON api_keys(user_id)
        """))
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_api_keys_prefix
                ON api_keys(prefix)
        """))
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_api_keys_active
                ON api_keys(user_id, is_active)
        """))


def downgrade(engine) -> str:
    with engine.connect() as conn:
        conn.execute(text("DROP INDEX IF EXISTS ix_api_keys_active"))
        conn.execute(text("DROP INDEX IF EXISTS ix_api_keys_prefix"))
        conn.execute(text("DROP INDEX IF EXISTS ix_api_keys_user"))
        conn.execute(text("DROP TABLE IF EXISTS api_keys"))
        conn.commit()
    return "m071_api_keys: rolled back"
