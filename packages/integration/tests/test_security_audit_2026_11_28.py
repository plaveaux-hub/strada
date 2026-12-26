"""Regression tests for the security fixes of the ISO 25010 audit of 28 November 2026."""
import io
import json
import zipfile

import pytest

from core.auth import hash_password
from core.models import Project, ProjectMember, User


# ── fixtures ─────────────────────────────────────────────────────────────────

@pytest.fixture
def two_projects(client, db_session):
    s = db_session
    admin = s.query(User).filter(User.username == "admin").first()
    a = Project(name="SecA", client="A", description="", owner_id=admin.id)
    b = Project(name="SecB", client="B", description="", owner_id=admin.id)
    s.add_all([a, b])
    s.commit()
    u = s.query(User).filter(User.username == "sec_analyst").first()
    if u is None:
        u = User(username="sec_analyst", display_name="Sec", password_hash=hash_password("password123"),
                 role="analyst", language="en")
        s.add(u)
        s.commit()
    s.add(ProjectMember(project_id=a.id, user_id=u.id, role="analyst"))
    s.commit()
    return a.id, b.id, u


def _login(client, username):
    client.get("/logout")
    client.get("/login")
    tok = client.cookies.get("csrf_token")
    client.post("/login", data={"username": username, "password": "password123"},
                headers={"X-CSRF-Token": tok}, follow_redirects=False)
    return client.cookies.get("csrf_token")


# ── cross-project object access (object_scope_guard) ────────────────────────

def test_object_of_another_project_is_not_reachable(client, db_session, two_projects):
    from packages.decisions.services.cadenced_review_service import create_review
    a_id, b_id, u = two_projects
    admin = db_session.query(User).filter(User.username == "admin").first()
    rb = create_review(db_session, b_id, admin.id, {"review_label": "B review"})
    ra = create_review(db_session, a_id, admin.id, {"review_label": "A review"})
    db_session.commit()
    tok = _login(client, "sec_analyst")
    h = {"X-CSRF-Token": tok}
    assert client.get(f"/api/v1/projects/{a_id}/reviews/{rb.id}/decision-pack").status_code == 404
    assert client.post(f"/api/v1/projects/{a_id}/reviews/{rb.id}/publish", json={}, headers=h).status_code == 404
    db_session.refresh(rb)
    assert rb.status != "published"
    # the same route on an object of the user's own project still works
    assert client.get(f"/api/v1/projects/{a_id}/reviews/{ra.id}/decision-pack").status_code == 200


def test_every_project_object_parameter_has_a_rule(client):
    """A new kind of object id under /projects/{project_id}/ must get an ownership rule."""
    import re
    from fastapi.routing import APIRoute
    from core.object_scope import NOT_PROJECT_OBJECTS, _rules_for

    def flat(routes, prefix=""):
        for r in routes:
            if type(r).__name__ == "_IncludedRouter":
                yield from flat(r.original_router.routes, prefix + (r.include_context.prefix or ""))
            elif isinstance(r, APIRoute):
                yield prefix + r.path, r

    missing = set()
    for full, route in flat(client.app.routes):
        if "{project_id}" not in route.path:
            continue
        covered = {name for name, _ in _rules_for(route.path)}
        for name in re.findall(r"\{(\w+)(?::\w+)?\}", route.path):
            if name != "project_id" and name not in NOT_PROJECT_OBJECTS and name not in covered:
                missing.add((name, full))
    assert not missing, f"object ids without an ownership rule in core/object_scope.py: {sorted(missing)}"


def test_task_poll_is_limited_to_its_project(client, db_session, two_projects):
    from packages.task_manager.services.task_service import create_task
    a_id, b_id, u = two_projects
    admin = db_session.query(User).filter(User.username == "admin").first()
    t = create_task(db_session, task_type="matrix_batch", payload={}, project_id=b_id, launched_by=admin.id)
    db_session.commit()
    _login(client, "sec_analyst")
    tid = t if isinstance(t, int) else t.id
    assert client.get(f"/api/v1/admin/tasks/{tid}/poll").status_code == 404


# ── authentication ───────────────────────────────────────────────────────────

def test_jwt_signed_with_the_old_public_secret_is_refused(monkeypatch):
    from packages.core.auth import jwt_service as js
    monkeypatch.delenv("STRADA_JWT_SECRET", raising=False)
    header = js._b64url_encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    payload = js._b64url_encode(json.dumps({"sub": "1", "exp": 4102444800}).encode())
    forged = f"{header}.{payload}.{js._hs256_sign(header, payload, js._legacy_secret())}"
    assert js.validate_jwt(forged) is None
    assert len(js._jwt_secret()) >= 32 and js._jwt_secret() != js._legacy_secret()


def test_login_throttle_ignores_forwarded_for(client, db_session, monkeypatch):
    from api.routes import auth as auth_routes
    monkeypatch.delenv("STRADA_TRUST_PROXY", raising=False)

    class _Req:
        headers = {"X-Forwarded-For": "1.2.3.4"}
        client = type("C", (), {"host": "10.0.0.9"})()
    assert auth_routes._get_client_ip(_Req()) == "10.0.0.9"
    monkeypatch.setenv("STRADA_TRUST_PROXY", "1")
    assert auth_routes._get_client_ip(_Req()) == "1.2.3.4"


# ── glossary API ─────────────────────────────────────────────────────────────

def test_glossary_api_lifecycle_rules(client, db_session, two_projects):
    from core.models import GlossaryTerm
    admin = db_session.query(User).filter(User.username == "admin").first()
    term = GlossaryTerm(term="Audit term", status="draft", owner_id=admin.id, created_by=admin.id)
    db_session.add(term)
    db_session.commit()
    tok = _login(client, "sec_analyst")
    h = {"X-CSRF-Token": tok}
    assert client.post(f"/api/v1/glossary/terms/{term.id}/validate", headers=h).status_code == 403
    assert client.delete(f"/api/v1/glossary/terms/{term.id}", headers=h).status_code == 403
    assert client.post("/api/v1/glossary/ontology/inspect", json={"source": "file:///etc/passwd"},
                       headers=h).status_code == 403
    r = client.post(f"/api/v1/glossary/terms/{term.id}/submit", headers=h)
    assert r.status_code == 200, r.text            # used to fail with a TypeError (500)


def test_ontology_source_must_be_http_or_data_folder():
    from fastapi import HTTPException
    from packages.glossary.api.v1 import _check_ontology_source
    for bad in ("file:///etc/passwd", "/etc/passwd", "../../etc/passwd", "ftp://x/y.owl"):
        with pytest.raises(HTTPException):
            _check_ontology_source(bad)
    assert _check_ontology_source("https://example.org/x.owl") == "https://example.org/x.owl"


# ── output encoding ──────────────────────────────────────────────────────────

def test_rich_text_is_sanitized():
    from core.html_sanitize import sanitize_html
    out = sanitize_html('<p onclick="x()">Hi <b>there</b><script>alert(1)</script>'
                        '<img src=x onerror=alert(2)><a href="javascript:alert(3)">l</a>'
                        '<a href="https://ok.example">ok</a></p>')
    assert "script" not in out and "onerror" not in out and "onclick" not in out
    assert "javascript:" not in out and "<img" not in out
    assert "<b>there</b>" in out and 'href="https://ok.example"' in out


def test_json_in_script_cannot_close_the_script():
    from core.html_sanitize import json_for_script
    raw = json.dumps({"name": "</script><script>alert(1)</script>"})
    safe = json_for_script(raw)
    assert "</script>" not in safe and json.loads(safe) == json.loads(raw)


def test_htmlattr_json_escapes_entities(client):
    f = client.app.state.templates.env.filters["htmlattr_json"]
    out = str(f('x&quot;);alert(1);//'))
    assert "&quot;);" not in out.replace("&amp;quot;", "")
    import html
    assert json.loads(html.unescape(out)) == 'x&quot;);alert(1);//'


# ── outbound requests ────────────────────────────────────────────────────────

def test_outbound_url_checks():
    from core.net_safety import UnsafeURL, check_outbound_url
    for bad in ("file:///etc/passwd", "http://169.254.169.254/latest/meta-data", "http://127.0.0.1:8000/x",
                "gopher://x"):
        with pytest.raises(UnsafeURL):
            check_outbound_url(bad)
    assert check_outbound_url("http://127.0.0.1:8080/jira", allow_loopback=True)
    assert check_outbound_url("http://10.1.2.3/hook")


# ── backup restore ───────────────────────────────────────────────────────────

def _backup(name, extra=None, users=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"export_type": "strada_project_backup", "project_name": name}))
        zf.writestr("project.json", json.dumps({"project": {"name": name}}))
        if users is not None:
            zf.writestr("users.json", json.dumps(users))
        for path, rows in (extra or {}).items():
            zf.writestr(path, json.dumps(rows))
    return buf.getvalue()


def test_restore_cannot_write_users_or_create_admins(client, db_session):
    from packages.core.services.backup_service import restore_project
    data = _backup("Restore probe",
                   extra={"data/linked/users.json": [{"username": "evil", "password_hash": "x", "role": "admin"}]},
                   users=[{"username": "restored_boss", "role": "admin"}])
    res = restore_project(db_session, data, restore_files=False)
    assert db_session.query(User).filter(User.username == "evil").first() is None
    boss = db_session.query(User).filter(User.username == "restored_boss").first()
    assert boss is not None and boss.role != "admin" and boss.must_change_password
    assert any("Unexpected table 'users'" in w for w in res["warnings"])


def test_backup_redacts_credentials():
    from packages.core.services.backup_service import _is_secret_name
    assert _is_secret_name("jira_token") and _is_secret_name("llm.api_key") and _is_secret_name("imap_password")
    assert not _is_secret_name("input_tokens") and not _is_secret_name("token_count")


# ── routing ──────────────────────────────────────────────────────────────────

def test_sdri_history_route_is_reachable(auth_client, db_session):
    admin = db_session.query(User).filter(User.username == "admin").first()
    p = Project(name="SDRI route", client="X", description="", owner_id=admin.id)
    db_session.add(p)
    db_session.commit()
    r = auth_client.get(f"/api/v1/projects/{p.id}/dc-dashboard/sdri/history")
    assert r.status_code == 200 and "count" in r.json().get("meta", {})


# ── object ids in the query string or the body (REC-06) ─────────────────────

def test_body_and_query_ids_of_another_project_are_refused(client, db_session, two_projects):
    from core.models import AnalysisRun, ProjectDocument
    a_id, b_id, u = two_projects
    admin = db_session.query(User).filter(User.username == "admin").first()
    doc_b = ProjectDocument(project_id=b_id, uploaded_by=admin.id, filename="b.txt", file_hash="b" * 16)
    run_b = AnalysisRun(project_id=b_id, launched_by=admin.id, run_number=1, status="completed", document_ids="[]")
    db_session.add_all([doc_b, run_b])
    db_session.commit()
    tok = _login(client, "sec_analyst")
    h = {"X-CSRF-Token": tok}
    r = client.post(f"/api/v1/projects/{a_id}/documents/analysis/runs", json={"document_ids": [doc_b.id]}, headers=h)
    assert r.status_code == 404
    assert client.get(f"/api/v1/projects/{a_id}/documents/signals?run_id={run_b.id}").status_code == 404
    # a DOM anchor id (not a number) is never treated as a project object
    assert client.get(f"/api/v1/projects/{a_id}/tensions/?dc_anchor_id=BUILD.L2.1").status_code != 404
