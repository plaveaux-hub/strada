"""Central project route guard: no route under /projects/{id} may be laxer than the member's role."""
from types import SimpleNamespace

import pytest

from core.auth import hash_password, project_route_guard
from core.models import Project, ProjectDocument, ProjectMember, ProjectNode, User


# ── unit: the rules ─────────────────────────────────────────────────────────────

@pytest.fixture()
def roles(monkeypatch):
    table = {}
    monkeypatch.setattr("core.auth.get_project_role", lambda db, user, pid: table.get(user.id))
    monkeypatch.setattr("core.auth._project_exists", lambda db, pid: pid != 404)
    return table


def _u(uid, role="viewer"):
    return SimpleNamespace(id=uid, role=role)


@pytest.mark.parametrize("method,path,role,global_role,allowed", [
    ("GET",  "/projects/7/decisions",                         None,                "viewer",  False),
    ("GET",  "/projects/7/decisions",                         "readonly",          "viewer",  True),
    ("POST", "/projects/7/nodes/business_target/3/delete",    "readonly",          "viewer",  False),
    ("POST", "/projects/7/nodes/business_target/3/delete",    "analyst",           "analyst", True),
    ("POST", "/projects/7/my-workspace/mark-read",            "readonly",          "viewer",  True),
    ("POST", "/api/v1/projects/7/skos-mappings/scaffold",     "semantic_engineer", "viewer",  True),
    ("POST", "/projects/7/matrix/bt_cc/batch-activations",    "semantic_engineer", "viewer",  False),
    ("POST", "/projects/7/clone",                             "analyst",           "analyst", False),
    ("POST", "/projects/7/archive",                           "admin",             "analyst", True),
    ("POST", "/projects/7/delete",                            "admin",             "analyst", False),
    ("POST", "/projects/7/delete",                            "admin",             "admin",   True),
    ("DELETE", "/api/v1/projects/7/realizations/1/actors/2",  "readonly",          "viewer",  False),
    ("POST", "/projects/api/v1/projects/7/settings/hs-weights", None,              "viewer",  False),
    ("GET",  "/projects/404/decisions",                       "admin",             "admin",   False),
    ("POST", "/projects/7/settings/analysis",                 "analyst",           "analyst", False),
    ("POST", "/projects/7/settings/analysis",                 "admin",             "analyst", True),
    # global areas
    ("POST", "/glossary/new",                                 None,                "viewer",  False),
    ("POST", "/glossary/new",                                 None,                "semantic_engineer", True),
    ("POST", "/glossary/term/3/comment",                      None,                "viewer",  True),
    ("POST", "/glossary/notifications/mark-all-read",         None,                "viewer",  True),
    ("POST", "/document-types/create",                        None,                "viewer",  False),
    ("POST", "/document-types/create",                        None,                "analyst", True),
    ("POST", "/projects/new",                                 None,                "viewer",  False),
    ("POST", "/projects/new",                                 None,                "analyst", True),
    ("POST", "/api/v1/onboarding/seed-demo",                  None,                "viewer",  False),
    ("POST", "/profile/update",                               None,                "viewer",  True),
    ("GET",  "/glossary",                                     None,                "viewer",  True),
])
def test_rules(roles, method, path, role, global_role, allowed):
    roles[1] = role
    verdict = project_route_guard(None, _u(1, global_role), method, path)
    assert (verdict is None) is allowed, verdict


# ── integration: state is unchanged for an outsider and for a read-only member ──

def _login(client, name):
    client.cookies.clear()
    client.get("/login")
    tok = client.cookies.get("csrf_token")
    client.post("/login", data={"username": name, "password": "password123"},
                headers={"X-CSRF-Token": tok} if tok else {}, follow_redirects=False)


@pytest.mark.parametrize("who,member_role,can_read", [("outsider", None, False), ("reader", "readonly", True)])
def test_destructive_routes_are_refused(auth_client, db_session, who, member_role, can_read):
    c = auth_client._c
    admin = db_session.query(User).filter(User.username == "admin").first()
    auth_client.post("/projects/new", data={"name": f"Guard {who}", "client": "A", "description": "d",
                                            "version_label": "v"}, follow_redirects=False)
    db_session.expire_all()
    pid = db_session.query(Project).order_by(Project.id.desc()).first().id
    name = f"guard_{who}"
    u = db_session.query(User).filter(User.username == name).first()
    if u is None:
        u = User(username=name, display_name=who, password_hash=hash_password("password123"), role="viewer", language="en")
        db_session.add(u)
        db_session.commit()
    if member_role:
        db_session.add(ProjectMember(project_id=pid, user_id=u.id, role=member_role))
    node = ProjectNode(project_id=pid, level="business_target", name="BT1")
    doc = ProjectDocument(project_id=pid, uploaded_by=admin.id, filename="a.txt")
    db_session.add_all([node, doc])
    db_session.commit()
    nid, did = node.id, doc.id
    projects_before = db_session.query(Project).count()

    _login(c, name)
    H = {"X-CSRF-Token": c.cookies.get("csrf_token")}
    try:
        assert (c.get(f"/projects/{pid}?overview=1", follow_redirects=False).status_code == 200) is can_read
        for path in (f"/projects/{pid}/nodes/business_target/{nid}/validate",
                     f"/projects/{pid}/nodes/business_target/{nid}/delete",
                     f"/projects/{pid}/documents/delete-all",
                     f"/projects/{pid}/clone", f"/projects/{pid}/archive", f"/projects/{pid}/delete"):
            assert c.post(path, headers=H, follow_redirects=False).status_code == 403, path
        assert c.post(f"/api/v1/projects/{pid}/realizations/1/actors", headers=H,
                      json={"role": "sponsor", "user_id": 1}).status_code in (401, 403)
        db_session.expire_all()
        assert db_session.get(ProjectNode, nid) is not None and db_session.get(ProjectNode, nid).status != "validated"
        assert db_session.get(ProjectDocument, did) is not None
        assert db_session.get(Project, pid) is not None
        assert db_session.query(Project).count() == projects_before
    finally:
        _login(c, "admin")


def test_project_admin_cannot_delete_but_strada_admin_can(auth_client, db_session):
    c = auth_client._c
    auth_client.post("/projects/new", data={"name": "Guard del", "client": "A", "description": "d",
                                            "version_label": "v"}, follow_redirects=False)
    db_session.expire_all()
    pid = db_session.query(Project).order_by(Project.id.desc()).first().id
    u = User(username="guard_padmin", display_name="pa", password_hash=hash_password("password123"),
             role="analyst", language="en")
    db_session.add(u)
    db_session.commit()
    db_session.add(ProjectMember(project_id=pid, user_id=u.id, role="admin"))
    db_session.commit()
    _login(c, "guard_padmin")
    try:
        r = c.post(f"/projects/{pid}/delete", headers={"X-CSRF-Token": c.cookies.get("csrf_token")}, follow_redirects=False)
        assert r.status_code == 403
    finally:
        _login(c, "admin")
    r = c.post(f"/projects/{pid}/delete", headers={"X-CSRF-Token": c.cookies.get("csrf_token")}, follow_redirects=False)
    assert r.status_code == 303
    db_session.expire_all()
    assert db_session.get(Project, pid) is None
