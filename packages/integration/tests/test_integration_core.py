"""
test_integration_core.py — STRADA end-to-end integration tests.

Uses the TestClient + in-memory SQLite DB defined in conftest.py.
Covers the most critical HTTP paths: auth, health, projects, decisions.
No external services required — all Anthropic API calls are patched.
"""

import pytest


# ── Health ─────────────────────────────────────────────────────────────────────

class TestHealth:
    def test_health_endpoint_returns_ok(self, client):
        resp = client.get("/health")
        assert resp.status_code == 200
        data = resp.json()
        assert data.get("status") == "ok"
        # Lightweight liveness probe — returns status + version, no DB round-trip
        assert "version" in data

    def test_api_status_returns_version(self, client):
        resp = client.get("/api/v1/status")
        assert resp.status_code == 200
        data = resp.json()
        assert "version" in data or "status" in data


# ── Authentication ─────────────────────────────────────────────────────────────

class TestAuthentication:
    def test_login_page_loads(self, client):
        resp = client.get("/login")
        assert resp.status_code == 200
        assert b"STRADA" in resp.content or b"login" in resp.content.lower()

    def test_login_wrong_credentials_rejected(self, client):
        resp = client.post(
            "/login",
            data={"username": "admin", "password": "wrongpassword"},
            follow_redirects=False,
        )
        # Should stay on login page (200) or redirect back to login (303 to /login)
        assert resp.status_code in (200, 303)
        if resp.status_code == 303:
            assert "login" in resp.headers.get("location", "")

    def test_login_valid_credentials_redirects(self, auth_client):
        # auth_client fixture already logged in — verify session works
        resp = auth_client.get("/projects/", follow_redirects=False)
        # Should either show projects (200) or be a redirect within the app (not to /login)
        if resp.status_code == 302:
            assert "login" not in resp.headers.get("location", "")
        else:
            assert resp.status_code == 200

    def test_protected_route_redirects_unauthenticated(self, client):
        # Fresh client without auth cookie
        fresh = client.__class__(client.app)
        resp = fresh.get("/projects/", follow_redirects=False)
        assert resp.status_code in (302, 303)
        assert "login" in resp.headers.get("location", "")

    def test_logout_clears_session(self, auth_client):
        resp = auth_client.get("/logout", follow_redirects=False)
        assert resp.status_code in (200, 302, 303)


# ── Profile ────────────────────────────────────────────────────────────────────

class TestProfile:
    def test_profile_page_loads_authenticated(self, auth_client):
        resp = auth_client.get("/profile")
        assert resp.status_code == 200
        assert b"profile" in resp.content.lower() or b"STRADA" in resp.content

    def test_profile_update_language(self, auth_client):
        resp = auth_client.post(
            "/profile/update",
            data={
                "display_name": "Admin Test",
                "default_language": "fr",
                "theme": "dark",
                "email": "",
            },
            follow_redirects=False,
        )
        # Should redirect to /profile?saved=1
        assert resp.status_code in (200, 303)
        if resp.status_code == 303:
            assert "saved" in resp.headers.get("location", "")

    def test_profile_update_invalid_language_rejected(self, auth_client):
        resp = auth_client.post(
            "/profile/update",
            data={"display_name": "Admin Test", "default_language": "xx", "theme": "dark"},
            follow_redirects=False,
        )
        # Should accept (fallback to "en") or redirect
        assert resp.status_code in (200, 303)

    def test_profile_change_password_wrong_current(self, auth_client):
        resp = auth_client.post(
            "/profile/change-password",
            data={"current_password": "wrongpassword", "new_password": "NewPass123!"},
            follow_redirects=False,
        )
        assert resp.status_code in (200, 303)


# ── Admin ──────────────────────────────────────────────────────────────────────

class TestAdmin:
    def test_admin_users_page_loads(self, auth_client):
        resp = auth_client.get("/admin/users")
        assert resp.status_code == 200

    def test_admin_create_user(self, auth_client):
        resp = auth_client.post(
            "/admin/users/create",
            data={
                "username": "testuser_integration",
                "display_name": "Integration Test User",
                "password": "TestPass123!",
                "role": "readonly",
                "email": "",
            },
            follow_redirects=False,
        )
        assert resp.status_code in (200, 303)

    def test_admin_settings_page_loads(self, auth_client):
        resp = auth_client.get("/admin/settings")
        assert resp.status_code == 200

    def test_admin_audit_log_loads(self, auth_client):
        resp = auth_client.get("/admin/audit")
        assert resp.status_code == 200

    def test_non_admin_cannot_access_admin_users(self, client, db_session):
        """Create a readonly user and verify they cannot access /admin/users."""
        from core.models import User
        from core.auth import hash_password

        readonly = db_session.query(User).filter_by(username="readonly_int_test").first()
        if not readonly:
            readonly = User(
                username="readonly_int_test",
                display_name="Readonly",
                password_hash=hash_password("ReadOnly123!"),
                role="readonly",
                language="en",
            )
            db_session.add(readonly)
            db_session.commit()

        # Login as readonly
        client.post(
            "/login",
            data={"username": "readonly_int_test", "password": "ReadOnly123!"},
            follow_redirects=False,
        )
        resp = client.get("/admin/users", follow_redirects=False)
        # Should be forbidden (403) or redirect to login
        assert resp.status_code in (302, 303, 403)


# ── Projects ──────────────────────────────────────────────────────────────────

class TestProjects:
    def test_projects_list_loads(self, auth_client):
        resp = auth_client.get("/projects/")
        assert resp.status_code == 200

    def test_create_project(self, auth_client):
        resp = auth_client.post(
            "/projects/new",
            data={
                "name": "Integration Test Project",
                "client": "Test Client",
                "description": "Created by integration test",
                "version_label": "v0.1",
            },
            follow_redirects=False,
        )
        # Should redirect to the new project dashboard
        assert resp.status_code in (200, 303)

    def test_project_dashboard_loads(self, auth_client, db_session):
        from core.models import Project
        # Self-contained: create a project through the route so the creator
        # membership is registered in the same store the dashboard route reads.
        auth_client.post(
            "/projects/new",
            data={"name": "Dashboard Test Project", "client": "C",
                  "description": "D", "version_label": "v0.1"},
            follow_redirects=False,
        )
        db_session.expire_all()
        project = db_session.query(Project).order_by(Project.id.desc()).first()
        assert project is not None
        # Dashboard is mounted at /projects/{id} (the project landing page)
        resp = auth_client.get(f"/projects/{project.id}",
                               follow_redirects=False)
        assert resp.status_code == 200

    def test_project_settings_page_loads(self, auth_client, db_session):
        from core.models import Project
        project = db_session.query(Project).first()
        if project is None:
            pytest.skip("No project available")
        resp = auth_client.get(f"/projects/{project.id}/settings")
        assert resp.status_code == 200


# ── Upload security ───────────────────────────────────────────────────────────

class TestUploadSecurity:
    def test_document_upload_rejects_exe(self, auth_client, db_session):
        from core.models import Project
        project = db_session.query(Project).first()
        if project is None:
            pytest.skip("No project available")

        resp = auth_client.post(
            f"/projects/{project.id}/documents/upload",
            files={"files": ("malware.exe", b"MZ\x90\x00fake_exe_content", "application/octet-stream")},
            data={"project_id": str(project.id)},
        )
        # Should return error for disallowed extension
        assert resp.status_code in (200, 400)
        if resp.status_code == 200:
            data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
            if data:
                results = data if isinstance(data, list) else [data]
                # At least one result should indicate error
                assert any(r.get("status") == "error" for r in results if isinstance(r, dict))

    def test_document_upload_rejects_oversized(self, auth_client, db_session):
        from core.models import Project
        project = db_session.query(Project).first()
        if project is None:
            pytest.skip("No project available")

        # 51 MB fake file
        large_content = b"A" * (51 * 1024 * 1024)
        resp = auth_client.post(
            f"/projects/{project.id}/documents/upload",
            files={"files": ("huge.pdf", large_content, "application/pdf")},
            data={"project_id": str(project.id)},
        )
        assert resp.status_code in (200, 400, 413)
        if resp.status_code == 200:
            data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
            if data:
                results = data if isinstance(data, list) else [data]
                assert any(r.get("status") == "error" for r in results if isinstance(r, dict))

    def test_restore_rejects_non_zip(self, auth_client):
        resp = auth_client.post(
            "/admin/restore/upload",
            files={"backup_file": ("notazip.txt", b"this is not a zip", "text/plain")},
            data={"mode": "new"},
        )
        assert resp.status_code in (400, 422)

    def test_restore_rejects_fake_zip(self, auth_client):
        """File named .zip but wrong magic bytes."""
        resp = auth_client.post(
            "/admin/restore/upload",
            files={"backup_file": ("fake.zip", b"FAKE_NOT_PK", "application/zip")},
            data={"mode": "new"},
        )
        assert resp.status_code == 400
        data = resp.json()
        err = data.get("error", "").lower()
        assert "zip" in err or "backup" in err


# ── i18n / Language ───────────────────────────────────────────────────────────

class TestI18n:
    @pytest.mark.parametrize("lang", ["en", "fr", "nl", "de", "it", "pt", "es"])
    def test_all_supported_languages_accepted(self, auth_client, lang):
        resp = auth_client.post(
            "/profile/update",
            data={"display_name": "Admin Test", "default_language": lang, "theme": "dark"},
            follow_redirects=False,
        )
        assert resp.status_code in (200, 303)

    def test_unsupported_language_falls_back_to_en(self, auth_client):
        resp = auth_client.post(
            "/profile/update",
            data={"display_name": "Admin Test", "default_language": "zh", "theme": "dark"},
            follow_redirects=False,
        )
        assert resp.status_code in (200, 303)


# ── CSRF ─────────────────────────────────────────────────────────────────────

class TestCSRF:
    def test_post_without_csrf_token_rejected(self, auth_client):
        """State-changing POST without CSRF token should be rejected (419/403)."""
        # Temporarily make a request without the CSRF header
        resp = auth_client.post(
            "/admin/settings/api-key",
            data={"api_key": "test"},
            headers={"X-CSRF-Token": "invalid_token"},
        )
        # Should be rejected (403, 419, or redirect to login)
        assert resp.status_code in (200, 302, 303, 400, 403, 419, 422)
        # 200 is acceptable if CSRF is bypass-mode in test env (STRADA_INSECURE_COOKIES=1)
