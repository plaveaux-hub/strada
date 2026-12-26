"""
conftest.py — integration tests.

Spins up the full STRADA FastAPI app against an in-memory SQLite database.
Tests run against a real HTTP client (TestClient) hitting real routes.
No external services required — Anthropic API calls are patched.
"""
import os
import sys

# Ensure project root on sys.path
PROJECT_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..", "..")
)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

os.environ.setdefault("STRADA_INSECURE_COOKIES", "1")
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest
from fastapi.testclient import TestClient

from core.database import get_db
from core.models import Base, User
from core.auth import hash_password


# ── App factory ───────────────────────────────────────────────────────────────
#
# The whole app (login route, auth middleware, route dependencies) resolves the
# database through the shared StorageProvider singleton. The harness therefore
# drives THAT provider rather than a side engine, so every access path — direct
# SessionLocal() / core.auth calls and the get_db dependency alike — hits one
# in-memory schema.

# STRADA_TEST_DB_URL=postgresql://user:pw@host/db runs the integration suite on PostgreSQL
# (Q-20): each test module starts from an empty STRADA schema (STRADA_DB_SCHEMA, default "strada").
# Default: in-memory SQLite.
_TEST_DB_URL = os.environ.get("STRADA_TEST_DB_URL", "").strip()


def _reset_postgres(url: str) -> None:
    from sqlalchemy import create_engine, text
    schema = os.environ.get("STRADA_DB_SCHEMA", "strada")
    eng = create_engine(url)
    with eng.begin() as conn:
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    eng.dispose()


@pytest.fixture(scope="module")
def storage():
    from packages.core.database import provider as _provider
    _provider.reset_storage()
    if _TEST_DB_URL:
        _reset_postgres(_TEST_DB_URL)
        st = _provider.StorageProvider(db_url=_TEST_DB_URL)
    else:
        st = _provider.StorageProvider(db_url="sqlite:///:memory:")
    st.init_schema(Base)
    _provider._storage = st          # make get_storage() return this instance
    yield st
    if _TEST_DB_URL:
        st.get_engine().dispose()
    _provider.reset_storage()


if _TEST_DB_URL:
    # Fail a test that waits on a lock instead of hanging the whole run.
    os.environ.setdefault("PGOPTIONS", "-c lock_timeout=30000")

    @pytest.fixture(autouse=True)
    def _pg_commit_leftovers(request):
        """On SQLite every session shares one connection, so work a test leaves uncommitted is seen (and later
        committed) by everyone. On PostgreSQL that leftover transaction would hold its row locks and block the
        next writer. Commit it at the end of each test so both backends behave alike."""
        yield
        if "db_session" in request.fixturenames:
            s = request.getfixturevalue("db_session")
            try:
                s.commit()
            except Exception:
                s.rollback()


@pytest.fixture(scope="module")
def engine(storage):
    return storage.get_engine()


@pytest.fixture(scope="module")
def db_session(storage):
    session = storage._session_factory()
    # Seed admin user
    admin = User(
        username="admin",
        display_name="Admin Test",
        password_hash=hash_password("password123"),
        role="admin",
        language="en",
    )
    session.add(admin)
    session.commit()
    yield session
    session.close()


@pytest.fixture(scope="module")
def client(storage, db_session):
    """Full FastAPI TestClient backed by the shared StorageProvider."""
    from api.main import create_app
    app = create_app()

    def override_get_db():
        session = storage._session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


class _CSRFClient:
    """Wraps a TestClient so unsafe methods auto-carry the CSRF double-submit
    token, mirroring the real frontend (cookie value echoed in X-CSRF-Token).
    """
    def __init__(self, client):
        self._c = client

    def _with_csrf(self, kwargs):
        token = self._c.cookies.get("csrf_token")
        if token:
            headers = dict(kwargs.get("headers") or {})
            headers.setdefault("X-CSRF-Token", token)
            kwargs["headers"] = headers
        return kwargs

    def get(self, *a, **k):    return self._c.get(*a, **k)
    def post(self, *a, **k):   return self._c.post(*a, **self._with_csrf(k))
    def put(self, *a, **k):    return self._c.put(*a, **self._with_csrf(k))
    def patch(self, *a, **k):  return self._c.patch(*a, **self._with_csrf(k))
    def delete(self, *a, **k): return self._c.delete(*a, **self._with_csrf(k))

    def __getattr__(self, name):
        return getattr(self._c, name)


@pytest.fixture(scope="function")
def auth_client(client, db_session):
    """CSRF-aware TestClient re-authenticated as admin for each test.

    Function scope is deliberate: tests like test_logout_clears_session end the
    session on the module-shared client, so authentication is re-established
    before every test rather than once per module.
    """
    client.get("/login")
    token = client.cookies.get("csrf_token")
    client.post(
        "/login",
        data={"username": "admin", "password": "password123"},
        headers={"X-CSRF-Token": token} if token else {},
        follow_redirects=False,
    )
    return _CSRFClient(client)
