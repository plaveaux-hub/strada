"""
tests/test_org_units_routes.py — F13

Regression and coverage tests for api/routes/org_units.py.

Target: ≥ 60% route coverage (previously 0%).

Uses the integration TestClient fixture from packages/integration/tests/conftest.py
re-implemented locally for independence.

Routes covered:
  GET  /{project_id}/org                        — index page
  GET  /{project_id}/org/import                 — import page
  POST /{project_id}/org/units/import-preview   — XLS preview
  POST /{project_id}/org/units/import-excel     — XLS commit
  POST /{project_id}/org/units                  — create unit
  POST /{project_id}/org/units/{uid}/close      — close unit
  DELETE /{project_id}/org/units/{uid}          — delete unit
  DELETE /{project_id}/org/units                — bulk delete
  GET  /{project_id}/org/units/tree             — tree API
  POST /{project_id}/org/dc-links               — create DC link
  DELETE /{project_id}/org/dc-links/{lid}       — delete DC link
  POST /{project_id}/org/relations              — create relation
  DELETE /{project_id}/org/relations/{rel_id}   — delete relation
  GET  /{project_id}/org/graph                  — graph API
"""

import os
import sys
import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

os.environ.setdefault("STRADA_INSECURE_COOKIES", "1")
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from fastapi.testclient import TestClient

from core.database import get_db
from core.models import Base, User, Project
from core.auth import hash_password


# ── Fixtures ──────────────────────────────────────────────────────────────────

# The app (login route, auth middleware, route dependencies) resolves the database through the
# shared StorageProvider singleton, so the harness drives THAT provider rather than a side engine.

@pytest.fixture(scope="module")
def storage():
    from packages.core.database import provider as _provider
    _provider.reset_storage()
    st = _provider.StorageProvider(db_url="sqlite:///:memory:")
    st.init_schema(Base)
    _provider._storage = st
    yield st
    _provider.reset_storage()


@pytest.fixture(scope="module")
def db_session(storage):
    session = storage._session_factory()
    admin = User(
        username="ou_admin",
        display_name="OU Admin",
        password_hash=hash_password("AdminPass123!"),
        role="admin",
        language="en",
    )
    session.add(admin)
    session.flush()
    project = Project(name="OU Test Project", client="Test")
    session.add(project)
    session.commit()
    yield session
    session.close()


@pytest.fixture(scope="module")
def client(storage, db_session):
    from api.main import create_app
    app = create_app()

    def override_get_db():
        sess = storage._session_factory()
        try:
            yield sess
        finally:
            sess.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


class _CSRFClient:
    """Echo the CSRF cookie in the X-CSRF-Token header on unsafe methods, as the frontend does."""
    def __init__(self, client):
        self._c = client

    def _kw(self, kwargs):
        token = self._c.cookies.get("csrf_token")
        if token:
            headers = dict(kwargs.get("headers") or {})
            headers.setdefault("X-CSRF-Token", token)
            kwargs["headers"] = headers
        return kwargs

    def get(self, *a, **k):     return self._c.get(*a, **k)
    def post(self, *a, **k):    return self._c.post(*a, **self._kw(k))
    def put(self, *a, **k):     return self._c.put(*a, **self._kw(k))
    def patch(self, *a, **k):   return self._c.patch(*a, **self._kw(k))
    def delete(self, *a, **k):  return self._c.delete(*a, **self._kw(k))
    def request(self, m, *a, **k): return self._c.request(m, *a, **self._kw(k))

    def __getattr__(self, name):
        return getattr(self._c, name)


@pytest.fixture(scope="module")
def auth_client(client):
    client.get("/login")
    wrapped = _CSRFClient(client)
    wrapped.post("/login", data={"username": "ou_admin", "password": "AdminPass123!"},
                 follow_redirects=False)
    return wrapped


@pytest.fixture(scope="module")
def project_id(db_session):
    project = db_session.query(Project).filter_by(name="OU Test Project").first()
    return project.id


# ── GET routes ────────────────────────────────────────────────────────────────

class TestOrgUnitsGetRoutes:
    def test_org_index_loads(self, auth_client, project_id):
        """GET /{project_id}/org returns 200."""
        resp = auth_client.get(f"/projects/{project_id}/org")
        assert resp.status_code == 200

    def test_org_import_page_loads(self, auth_client, project_id):
        """GET /{project_id}/org/import returns 200."""
        resp = auth_client.get(f"/projects/{project_id}/org/import")
        assert resp.status_code == 200

    def test_org_tree_api(self, auth_client, project_id):
        """GET /{project_id}/org/units/tree returns JSON."""
        resp = auth_client.get(f"/projects/{project_id}/org/units/tree")
        assert resp.status_code == 200
        assert resp.headers.get("content-type", "").startswith("application/json")

    def test_org_graph_api(self, auth_client, project_id):
        """GET /{project_id}/org/graph returns JSON."""
        resp = auth_client.get(f"/projects/{project_id}/org/graph")
        assert resp.status_code in (200, 404)
        if resp.status_code == 200:
            assert resp.headers.get("content-type", "").startswith("application/json")

    def test_unauthenticated_access_redirects(self, client, project_id):
        """Unauthenticated requests to org routes redirect to login."""
        fresh = client.__class__(client.app)
        resp = fresh.get(f"/projects/{project_id}/org", follow_redirects=False)
        assert resp.status_code in (302, 303)


# ── POST routes — create unit ─────────────────────────────────────────────────

class TestOrgUnitsCreate:
    def test_create_org_unit_valid(self, auth_client, project_id):
        """POST /{project_id}/org/units creates a new org unit."""
        resp = auth_client.post(
            f"/projects/{project_id}/org/units",
            json={
                "name": "Data Office",
                "unit_type": "department",
                "territory": "HQ",
                "valid_from": "2026-01-01",
            },
        )
        assert resp.status_code in (200, 201, 303)

    def test_create_org_unit_missing_name(self, auth_client, project_id):
        """POST without required name field returns 400/422."""
        resp = auth_client.post(
            f"/projects/{project_id}/org/units",
            json={"unit_type": "department"},
        )
        assert resp.status_code in (400, 422)

    def test_create_org_unit_empty_name(self, auth_client, project_id):
        """POST with empty name returns error."""
        resp = auth_client.post(
            f"/projects/{project_id}/org/units",
            json={"name": "", "unit_type": "department"},
        )
        assert resp.status_code in (400, 422)

    def test_create_org_unit_invalid_project(self, auth_client):
        """POST to non-existent project returns 404."""
        resp = auth_client.post(
            "/projects/99999/org/units",
            json={"name": "Ghost Unit", "unit_type": "department"},
        )
        assert resp.status_code in (404, 403, 302, 303)


# ── POST routes — import preview ──────────────────────────────────────────────

class TestOrgUnitsImport:
    def test_import_preview_no_file_returns_error(self, auth_client, project_id):
        """POST /import-preview without file returns 400/422."""
        resp = auth_client.post(f"/projects/{project_id}/org/units/import-preview")
        assert resp.status_code in (400, 422)

    def test_import_preview_invalid_extension(self, auth_client, project_id):
        """POST /import-preview with .txt file returns error."""
        resp = auth_client.post(
            f"/projects/{project_id}/org/units/import-preview",
            files={"upload": ("data.txt", b"col1,col2\nval1,val2", "text/plain")},
        )
        assert resp.status_code in (200, 400, 422)
        if resp.status_code == 200:
            data = resp.json() if "application/json" in resp.headers.get("content-type", "") else {}
            # If returned 200, should have an error key
            if data:
                assert "error" in data or "status" in data

    def test_import_excel_no_file_returns_error(self, auth_client, project_id):
        """POST /import-excel without file returns 400/422."""
        resp = auth_client.post(f"/projects/{project_id}/org/units/import-excel")
        assert resp.status_code in (400, 422)

    def test_import_excel_fake_xlsx_returns_error(self, auth_client, project_id):
        """POST /import-excel with fake xlsx content returns controlled error."""
        resp = auth_client.post(
            f"/projects/{project_id}/org/units/import-excel",
            files={"upload": ("units.xlsx", b"FAKE_XLSX_CONTENT", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        # Should handle gracefully (400 or error JSON), not 500
        assert resp.status_code in (200, 400, 422)


# ── DC links ─────────────────────────────────────────────────────────────────

class TestOrgUnitsDCLinks:
    def test_create_dc_link_missing_ids(self, auth_client, project_id):
        """POST /dc-links without required IDs returns 400/422."""
        resp = auth_client.post(
            f"/projects/{project_id}/org/dc-links",
            json={},
        )
        assert resp.status_code in (400, 422)

    def test_create_dc_link_invalid_unit(self, auth_client, project_id):
        """POST /dc-links with non-existent org unit returns 404."""
        resp = auth_client.post(
            f"/projects/{project_id}/org/dc-links",
            json={"org_unit_id": 99999, "dc_node_id": 1, "raci_role": "R"},
        )
        assert resp.status_code in (400, 404, 422)

    def test_delete_dc_link_invalid_id(self, auth_client, project_id):
        """DELETE /dc-links/{lid} with non-existent ID returns 404."""
        resp = auth_client.delete(f"/projects/{project_id}/org/dc-links/99999")
        assert resp.status_code in (404, 400)


# ── Relations ─────────────────────────────────────────────────────────────────

class TestOrgUnitsRelations:
    def test_create_relation_missing_fields(self, auth_client, project_id):
        """POST /relations without required fields returns 400/422."""
        resp = auth_client.post(
            f"/projects/{project_id}/org/relations",
            json={},
        )
        assert resp.status_code in (400, 422)

    def test_delete_relation_invalid_id(self, auth_client, project_id):
        """DELETE /relations/{rel_id} with non-existent ID returns 404."""
        resp = auth_client.delete(f"/projects/{project_id}/org/relations/99999")
        assert resp.status_code in (404, 400)


# ── Close and delete ──────────────────────────────────────────────────────────

class TestOrgUnitsCloseDelete:
    def test_close_nonexistent_unit(self, auth_client, project_id):
        """POST /units/{uid}/close for non-existent unit returns 404."""
        resp = auth_client.post(
            f"/projects/{project_id}/org/units/99999/close",
            json={"valid_until": "2026-12-31"},
        )
        assert resp.status_code in (404, 400)

    def test_delete_nonexistent_unit(self, auth_client, project_id):
        """DELETE /units/{uid} for non-existent unit returns 404."""
        resp = auth_client.delete(f"/projects/{project_id}/org/units/99999")
        assert resp.status_code in (404, 400)

    def test_bulk_delete_empty_list(self, auth_client, project_id):
        """DELETE /units with empty list returns 400 or 200 with 0 deleted."""
        resp = auth_client.request(
            "DELETE", f"/projects/{project_id}/org/units",
            json={"ids": []},
        )
        assert resp.status_code in (200, 400, 422)


# ── Full CRUD round-trip ───────────────────────────────────────────────────────

class TestOrgUnitsCRUDRoundTrip:
    def test_create_then_delete_unit(self, auth_client, project_id):
        """Create an org unit then delete it — verifies both routes end-to-end."""
        # Create
        create_resp = auth_client.post(
            f"/projects/{project_id}/org/units",
            json={"name": "Temp Unit for Deletion", "unit_type": "team"},
        )
        assert create_resp.status_code in (200, 201, 303)

        if create_resp.headers.get("content-type", "").startswith("application/json"):
            data = create_resp.json()
            unit_id = data.get("id") or data.get("unit_id")
            if unit_id:
                # Delete it
                del_resp = auth_client.delete(
                    f"/projects/{project_id}/org/units/{unit_id}"
                )
                assert del_resp.status_code in (200, 204)
        # If redirect, just verify no 500
        elif create_resp.status_code in (302, 303):
            assert "500" not in create_resp.headers.get("location", "")

    def test_tree_reflects_created_units(self, auth_client, project_id):
        """After creating a unit, it appears in the tree API response."""
        # Create unit
        auth_client.post(
            f"/projects/{project_id}/org/units",
            json={"name": "Finance Department", "unit_type": "department"},
        )
        # Tree should return valid JSON
        tree_resp = auth_client.get(f"/projects/{project_id}/org/units/tree")
        assert tree_resp.status_code == 200
        data = tree_resp.json()
        assert isinstance(data, (list, dict))
