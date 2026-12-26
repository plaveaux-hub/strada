"""Safety net: no GET route of the application may answer 5xx on a small seeded project.

Every registered GET route is called once with plausible path parameters. A 4xx is acceptable (an id
that does not exist); a 5xx is a crash. This is breadth, not depth: it catches the undefined names,
missing imports and broken templates that unit tests on services cannot see.
"""
import re

import pytest

from core.models import DecisionCase, ImpactTriage, Project, ProjectNode, Stakeholder

# Streaming / long-running / external endpoints that are not meaningful in a unit run.
SKIP = ("/stream", "/events", "/sse", "/export", "/download", "/backup", "/ollama", "/health", "/logout",
        "/openapi", "/docs", "/redoc", "/static", "/pull", "/warm")
PARAMS = {"level": "business_target", "matrix_key": "bt_cc", "lang": "en", "tab": "detail", "domain": "DOM",
          "name": "x", "dom_node_id": "GOV.L2.1", "dc_id": "GOV.L2.1", "dc_node_id": "GOV.L2.1", "node_code": "GOV.L2.1"}


def _routes(app):
    out = set()

    def walk(rs, prefix=""):
        for r in rs:
            ctx = getattr(r, "include_context", None)
            if ctx is not None:
                walk(ctx.included_router.routes, prefix + (ctx.prefix or ""))
                continue
            if "GET" in (getattr(r, "methods", None) or set()):
                out.add(prefix + r.path)
    walk(app.routes)
    return sorted(p for p in out if not any(s in p for s in SKIP))


@pytest.fixture(scope="module")
def seeded(client, db_session):
    client.get("/login")
    tok = client.cookies.get("csrf_token")
    client.post("/login", data={"username": "admin", "password": "password123"}, headers={"X-CSRF-Token": tok},
                follow_redirects=False)
    client.post("/projects/new", data={"name": "Sweep", "client": "A", "description": "d", "version_label": "v"},
                headers={"X-CSRF-Token": client.cookies.get("csrf_token")}, follow_redirects=False)
    db_session.expire_all()
    pid = db_session.query(Project).order_by(Project.id.desc()).first().id
    node = ProjectNode(project_id=pid, level="business_target", name="BT")
    re_ = ProjectNode(project_id=pid, level="realization", name="RE")
    case = DecisionCase(project_id=pid, title="Case", status="options_ready")
    db_session.add_all([node, re_, case, Stakeholder(project_id=pid, full_name="Ann Example", data_role="Other", status="active")])
    db_session.commit()
    db_session.add(ImpactTriage(case_id=case.id, authority_level="level_2"))
    db_session.commit()
    return {"project_id": str(pid), "node_id": str(node.id), "re_node_id": str(re_.id), "case_id": str(case.id)}


def test_no_get_route_answers_5xx(client, seeded):
    crashes, called = [], 0
    for path in _routes(client.app):
        url = re.sub(r"\{(\w+)(?::\w+)?\}", lambda m: seeded.get(m.group(1), PARAMS.get(m.group(1), "1")), path)
        r = client.get(url, headers={"X-Requested-With": "XMLHttpRequest"}, follow_redirects=False)
        called += 1
        if r.status_code >= 500:
            crashes.append(f"{r.status_code} {path}")
    assert called > 200
    assert crashes == [], "\n".join(crashes)
