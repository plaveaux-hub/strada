"""Secrets at rest (REC-03 of the ISO 25010 audit): hashed session tokens, encrypted credentials."""
from sqlalchemy import text

from core.crypto_store import PREFIX, decrypt, encrypt


def test_session_table_holds_a_hash_not_the_cookie(client, db_session):
    from core.auth import create_session, destroy_session, get_session_user_id, session_key
    from core.models import User
    admin = db_session.query(User).filter(User.username == "admin").first()
    token = create_session(admin.id)
    rows = [r[0] for r in db_session.execute(text("SELECT token FROM db_sessions")).fetchall()]
    assert token not in rows and session_key(token) in rows
    assert get_session_user_id(token) == admin.id
    assert get_session_user_id(session_key(token)) is None        # the stored value is not a key
    destroy_session(token)
    assert get_session_user_id(token) is None


def test_credential_setting_is_encrypted_in_the_database(client, db_session):
    from core.models import get_setting, set_setting
    set_setting(db_session, "anthropic_api_key", "sk-ant-secret-value")
    set_setting(db_session, "ui.theme_default", "dark")
    db_session.commit()
    raw = dict(db_session.execute(text("SELECT key, value FROM app_settings WHERE key IN "
                                       "('anthropic_api_key', 'ui.theme_default')")).fetchall())
    assert raw["anthropic_api_key"].startswith(PREFIX) and "sk-ant" not in raw["anthropic_api_key"]
    assert raw["ui.theme_default"] == "dark"
    db_session.expire_all()
    assert get_setting(db_session, "anthropic_api_key") == "sk-ant-secret-value"
    log = db_session.execute(text("SELECT new_value FROM appsetting_log WHERE key = 'anthropic_api_key'")).fetchall()
    assert all("sk-ant" not in (r[0] or "") for r in log)


def test_credential_column_is_encrypted(client, db_session):
    from core.models import Project, User
    admin = db_session.query(User).filter(User.username == "admin").first()
    p = Project(name="Crypto col", client="X", description="", owner_id=admin.id, jira_token="jira-123")
    db_session.add(p)
    db_session.commit()
    raw = db_session.execute(text("SELECT jira_token FROM projects WHERE id = :i"), {"i": p.id}).scalar()
    assert raw.startswith(PREFIX)
    db_session.expire_all()
    assert db_session.get(Project, p.id).jira_token == "jira-123"


def test_plain_values_written_before_still_read_and_round_trip():
    assert decrypt("legacy plain") == "legacy plain"
    assert decrypt(encrypt("x")) == "x" and encrypt(encrypt("x")).count(PREFIX) == 1


def test_migration_hashes_tokens_and_encrypts_settings(tmp_path):
    import hashlib
    import importlib
    from sqlalchemy import create_engine
    eng = create_engine(f"sqlite:///{tmp_path / 'm112.db'}")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE db_sessions (token TEXT PRIMARY KEY, user_id INTEGER, expires_at TEXT)"))
        c.execute(text("INSERT INTO db_sessions VALUES ('raw-legacy-token', 1, '2099-01-01')"))
        c.execute(text("CREATE TABLE app_settings (key TEXT, tenant_id TEXT, value TEXT)"))
        c.execute(text("INSERT INTO app_settings VALUES ('anthropic_api_key', 'default', 'sk-ant-x'), "
                       "('ui.theme', 'default', 'dark')"))
    m = importlib.import_module("migrations.m112_secrets_at_rest")
    m.run(eng)
    m.run(eng)                                        # idempotent
    with eng.connect() as c:
        toks = [r[0] for r in c.execute(text("SELECT token FROM db_sessions"))]
        vals = dict(c.execute(text("SELECT key, value FROM app_settings")).fetchall())
    assert toks == [hashlib.sha256(b"raw-legacy-token").hexdigest()]
    assert vals["anthropic_api_key"].startswith(PREFIX) and decrypt(vals["anthropic_api_key"]) == "sk-ant-x"
    assert vals["ui.theme"] == "dark"
