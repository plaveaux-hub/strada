"""Q-10: an account on the built-in default password can do nothing but change it."""
import uuid

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.auth import BUILTIN_ADMIN_PASSWORD, ensure_admin_exists, hash_password, password_change_required, verify_password
from core.models import Base, User


def _db():
    e = create_engine("sqlite://")
    Base.metadata.create_all(e)
    return sessionmaker(bind=e)()


def test_first_admin_on_builtin_password_is_flagged(monkeypatch):
    from packages.core.config import settings
    monkeypatch.setattr(settings.get_config(), "default_admin_password", "", raising=False)
    db = _db()
    ensure_admin_exists(db)
    admin = db.query(User).one()
    assert admin.must_change_password is True and verify_password(BUILTIN_ADMIN_PASSWORD, admin.password_hash)


def test_configured_password_is_not_flagged(monkeypatch):
    from packages.core.config import settings
    monkeypatch.setattr(settings.get_config(), "default_admin_password", "A-long-configured-secret", raising=False)
    db = _db()
    ensure_admin_exists(db)
    assert db.query(User).one().must_change_password is False


def test_existing_admin_still_on_builtin_password_is_flagged_at_start():
    db = _db()
    db.add(User(username="old", display_name="Old", password_hash=hash_password(BUILTIN_ADMIN_PASSWORD), role="admin"))
    db.add(User(username="ok", display_name="Ok", password_hash=hash_password("something-else-123"), role="admin"))
    db.commit()
    ensure_admin_exists(db)
    flags = {u.username: u.must_change_password for u in db.query(User)}
    assert flags == {"old": True, "ok": False}


def test_allowed_paths():
    class U: must_change_password = True
    assert password_change_required(U, "/projects/1") and password_change_required(U, "/api/v1/projects")
    assert not password_change_required(U, "/profile") and not password_change_required(U, "/profile/change-password")
    assert not password_change_required(U, "/static/css/app.css") and not password_change_required(U, "/logout")


def test_flagged_user_is_sent_to_profile_until_password_changed(auth_client, db_session):
    c = auth_client._c
    name = f"mcp_{uuid.uuid4().hex[:8]}"
    db_session.add(User(username=name, display_name="M", password_hash=hash_password("initial-pass-1"), role="analyst",
                        language="en", must_change_password=True))
    db_session.commit()
    c.cookies.clear(); c.get("/login"); tok = c.cookies.get("csrf_token")
    c.post("/login", data={"username": name, "password": "initial-pass-1"}, headers={"X-CSRF-Token": tok}, follow_redirects=False)
    H = {"X-CSRF-Token": c.cookies.get("csrf_token")}
    try:
        r = c.get("/projects/", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith("/profile")
        assert c.post("/projects/new", data={"name": "x"}, headers=H, follow_redirects=False).status_code == 403
        assert c.get("/profile", follow_redirects=False).status_code == 200
        weak = c.post("/profile/change-password", data={"current_password": "initial-pass-1", "new_password": "short"},
                      headers=H, follow_redirects=False)
        assert "weak_password" in weak.headers["location"]
        ok = c.post("/profile/change-password", data={"current_password": "initial-pass-1", "new_password": "a-much-better-one"},
                    headers=H, follow_redirects=False)
        assert "saved=1" in ok.headers["location"]
        assert c.get("/projects/", follow_redirects=False).status_code == 200
    finally:
        c.cookies.clear(); c.get("/login"); tok = c.cookies.get("csrf_token")
        c.post("/login", data={"username": "admin", "password": "password123"}, headers={"X-CSRF-Token": tok}, follow_redirects=False)
