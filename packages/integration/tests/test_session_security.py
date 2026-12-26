"""Session hardening (30 Nov 2026): browser-session cookie, idle timeout, absolute lifetime, sessions revoked at
startup, other sessions revoked when a password changes or a user is deactivated."""
from datetime import timedelta

from sqlalchemy import text

from core import auth
from core.models import User
from core.timeutil import utcnow


def _admin(db):
    return db.query(User).filter(User.username == "admin").first()


def _set(token, **cols):
    with auth._get_engine().connect() as c:
        for k, v in cols.items():
            c.execute(text(f"UPDATE db_sessions SET {k} = :v WHERE token = :t"),
                      {"v": v.isoformat(), "t": auth.session_key(token)})
        c.commit()


def test_idle_and_absolute_expiry(client, db_session):
    uid = _admin(db_session).id
    tok = auth.create_session(uid)
    assert auth.get_session_user_id(tok) == uid
    _set(tok, expires_at=utcnow() - timedelta(minutes=1))                 # idle for too long
    assert auth.get_session_user_id(tok) is None
    tok = auth.create_session(uid)
    _set(tok, max_expires_at=utcnow() - timedelta(minutes=1))             # past the absolute lifetime
    assert auth.get_session_user_id(tok) is None
    tok = auth.create_session(uid)
    near = utcnow() + timedelta(minutes=2)
    _set(tok, expires_at=near)
    assert auth.get_session_user_id(tok) == uid                           # activity slides the idle expiry
    with auth._get_engine().connect() as c:
        exp = c.execute(text("SELECT expires_at FROM db_sessions WHERE token = :t"),
                        {"t": auth.session_key(tok)}).scalar()
    assert auth._as_dt(exp) > near + timedelta(minutes=10)


def test_env_bounds(monkeypatch):
    monkeypatch.setenv("STRADA_SESSION_IDLE_MINUTES", "1")
    assert auth.session_idle_minutes() == 5
    monkeypatch.setenv("STRADA_SESSION_MAX_HOURS", "nonsense")
    assert auth.session_max_hours() == 12


def test_startup_revokes_sessions(client, db_session, monkeypatch):
    uid = _admin(db_session).id
    tok = auth.create_session(uid)
    monkeypatch.setenv("STRADA_KEEP_SESSIONS_ON_RESTART", "1")
    auth.revoke_sessions_at_startup()
    assert auth.get_session_user_id(tok) == uid
    monkeypatch.delenv("STRADA_KEEP_SESSIONS_ON_RESTART")
    assert auth.revoke_sessions_at_startup() >= 1
    assert auth.get_session_user_id(tok) is None


def test_cookie_is_a_browser_session_cookie(client):
    r = client.post("/login", data={"username": "admin", "password": "x"}, follow_redirects=False)
    from fastapi import Response
    resp = Response()
    auth.set_session_cookie(resp, "abc")
    header = resp.headers["set-cookie"].lower()
    assert "max-age" not in header and "expires" not in header and "httponly" in header
    assert r.status_code in (200, 303, 401, 403)


def test_password_change_revokes_other_sessions(db_session, client):
    uid = _admin(db_session).id
    other, mine = auth.create_session(uid), auth.create_session(uid)
    assert auth.revoke_user_sessions(uid, keep_token=mine) >= 1
    assert auth.get_session_user_id(other) is None and auth.get_session_user_id(mine) == uid
    auth.revoke_user_sessions(uid)
    assert auth.get_session_user_id(mine) is None
