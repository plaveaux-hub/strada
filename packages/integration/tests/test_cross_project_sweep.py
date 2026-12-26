"""Cross-project object access sweep (ISO 25010 audit, REC-06) — a permanent regression check.

User U is an analyst member of project A only. Every table is seeded with rows that
belong to project B. Each route /projects/{A}/.../{object of B} is called as U: a 2xx
answer means the route did not check that the object belongs to the project in the URL.
"""
import json
import re
import datetime as dt

import pytest

pytestmark = pytest.mark.slow
from sqlalchemy import Integer, String, Text, Boolean, Float, DateTime, Date, Numeric, JSON

from core.auth import hash_password
from core.models import Base, Project, ProjectMember, User

PARAM_TABLES = {
    "case_id": ["decision_cases"], "run_id": ["collection_runs", "analysis_runs", "diag_runs"],
    "doc_id": ["project_documents"], "node_id": ["project_nodes"], "re_node_id": ["project_nodes"],
    "dc_node_id": ["project_nodes"], "sig_id": ["signals"], "signal_id": ["signals"],
    "review_id": ["cadenced_reviews"], "tension_id": ["signal_tensions"],
    "scenario_id": ["whatif_scenarios"], "edge_id": ["project_edges", "dc_dom_edges"],
    "proposal_id": ["re_ai_proposals", "score_proposals", "node_proposals"],
    "np_id": ["node_proposals"], "pattern_id": ["diag_patterns"], "stakeholder_id": ["stakeholders"],
    "type_id": ["project_document_types"], "rule_id": ["diag_rules", "re_dispatch_rules"],
    "annotation_id": ["work_annotations"], "native_id": ["dc_natives"], "effect_id": ["re_effects"],
    "actor_id": ["re_actors"], "pending_id": ["pending_indicator_updates"],
    "webhook_id": ["project_webhook_configs"], "prereq_id": ["dc_prerequisites"],
    "profile_id": ["readiness_profiles", "ai_policy_profiles"], "acceptance_id": ["risk_acceptances"],
    "refinement_id": ["dc_relation_refinements"], "finding_id": ["diag_findings"],
    "hypothesis_id": ["diag_hypotheses"], "assessment_id": ["diag_profiles"],
    "framework_id": ["frameworks"], "batch_id": ["import_batches"], "item_id": ["legacy_items"],
    "mid": ["dc_mappings", "skos_inter_mappings", "project_members"], "option_id": ["decision_options"],
    "drift_id": ["decision_drifts", "drift_alerts"], "lid": ["dc_re_links"], "eid": ["project_edges"],
    "signature_id": ["diag_pattern_signatures"], "obligation_id": ["diag_pattern_obligations"],
    "rel_id": ["org_unit_relations"], "role_id": ["stakeholder_roles", "dc_accountability"],
    "conflict_id": ["signal_conflicts"], "entry_id": ["operating_model_epochs"], "task_id": ["tasks"],
    "job_id": ["corpus_jobs"], "user_id": ["users"], "uid": ["users"],
}
FILLERS = {"level": "l1", "matrix_key": "bt_cc", "name": "x", "domain": "x", "version": "1",
           "index": "0", "action": "accept", "token": "x", "dc_anchor_id": "x", "dom_node_id": "x",
           "dc_id": "x"}


def _value(col, b_ids):
    t = col.type
    for fk in col.foreign_keys:
        tgt = fk.column.table.name
        if tgt == "projects":
            return b_ids["project"]
        if tgt in b_ids:
            return b_ids[tgt]
    if isinstance(t, Boolean):
        return False
    if isinstance(t, (Integer,)):
        return 1
    if isinstance(t, (Float, Numeric)):
        return 1.0
    if isinstance(t, DateTime):
        return dt.datetime(2026, 1, 1)
    if isinstance(t, Date):
        return dt.date(2026, 1, 1)
    if isinstance(t, JSON):
        return {}
    n = getattr(t, "length", None) or 20
    return ("b" + col.name)[: max(1, min(n, 20))]


def _seed(session, table, b_ids, extra=None):
    vals = {}
    for col in table.columns:
        if col.primary_key and isinstance(col.type, Integer):
            continue
        if col.name == "project_id":
            vals[col.name] = b_ids["project"]
        elif any(fk.column.table.name in b_ids or fk.column.table.name == "projects" for fk in col.foreign_keys):
            vals[col.name] = _value(col, b_ids)
        elif not col.nullable and col.default is None and col.server_default is None:
            vals[col.name] = _value(col, b_ids)
        elif col.primary_key:
            vals[col.name] = _value(col, b_ids)
    vals.update(extra or {})
    res = session.execute(table.insert().values(**vals))
    session.commit()
    pk = res.inserted_primary_key
    return pk[0] if pk else None


@pytest.fixture
def world(client, db_session):
    s = db_session
    admin = s.query(User).filter(User.username == "admin").first()
    a = Project(name="A", client="A", description="", owner_id=admin.id)
    b = Project(name="B", client="B", description="", owner_id=admin.id)
    s.add_all([a, b]); s.commit()
    u = User(username="u_sweep", display_name="U", password_hash=hash_password("password123"),
             role="analyst", language="en")
    s.add(u); s.commit()
    s.add(ProjectMember(project_id=a.id, user_id=u.id, role="analyst")); s.commit()
    b_ids = {"project": b.id, "users": admin.id}
    tables = [t for t in Base.metadata.sorted_tables if t.name not in ("users", "projects", "project_members")]
    for _ in range(3):
        for t in tables:
            if t.name in b_ids:
                continue
            try:
                pk = _seed(s, t, b_ids)
                if pk is not None:
                    b_ids[t.name] = pk
            except Exception:
                s.rollback()
    return a.id, b.id, b_ids


def test_no_route_reaches_another_projects_objects(client, world):
    a_id, b_id, b_ids = world
    client.get("/login")
    tok = client.cookies.get("csrf_token")
    client.post("/login", data={"username": "u_sweep", "password": "password123"},
                headers={"X-CSRF-Token": tok}, follow_redirects=False)
    tok = client.cookies.get("csrf_token")
    from fastapi.routing import APIRoute

    def flat(routes, prefix=""):
        for r in routes:
            if type(r).__name__ == "_IncludedRouter":
                yield from flat(r.original_router.routes, prefix + (r.include_context.prefix or ""))
            elif isinstance(r, APIRoute):
                yield prefix + r.path, r

    from sqlalchemy import text as _t
    eng = client.app.dependency_overrides  # noqa
    from packages.core.database import provider as _prov
    engine = _prov.get_storage().get_engine()
    NOISE = {"audit_log", "user_sessions", "sessions", "api_usage", "llm_usage", "login_attempts",
             "task_runs", "tasks", "app_logs", "csrf_tokens"}

    def fingerprint():
        fp = {}
        with engine.connect() as c:
            for t in Base.metadata.sorted_tables:
                if t.name in NOISE:
                    continue
                try:
                    rows = c.execute(_t(f'SELECT * FROM "{t.name}"')).fetchall()
                except Exception:
                    continue
                fp[t.name] = hash(tuple(map(tuple, rows)))
        return fp

    seeded = set()
    with engine.connect() as c:
        for t in Base.metadata.sorted_tables:
            for col in t.columns:
                seeded.add(("b" + col.name)[:20])
    seeded = {x for x in seeded if len(x) >= 6}

    out = []
    for path, r in flat(client.app.routes):
        params = re.findall(r"\{(\w+)(?::\w+)?\}", path)
        if not params or not re.search(r"/projects/\{", path):
            continue
        sec = params[1:]
        objs = [p for p in sec if p in PARAM_TABLES]
        if not objs:
            continue
        cand = {}
        ok = True
        for p in sec:
            if p in PARAM_TABLES:
                ids = [(t, b_ids[t]) for t in PARAM_TABLES[p] if t in b_ids]
                if not ids:
                    ok = False
                    break
                cand[p] = ids[0]
            else:
                cand[p] = (None, FILLERS.get(p, "1"))
        if not ok:
            out.append({"path": path, "skip": "no seeded object"})
            continue
        url = path
        url = re.sub(r"\{" + params[0] + r"(?::\w+)?\}", str(a_id), url, count=1)
        for p, (_, v) in cand.items():
            url = re.sub(r"\{" + p + r"(?::\w+)?\}", str(v), url, count=1)
        for m in sorted(r.methods - {"HEAD"}):
            hdr = {"X-CSRF-Token": tok}
            before = fingerprint() if m != "GET" else None
            try:
                if m == "GET":
                    resp = client.get(url, follow_redirects=False)
                else:
                    resp = client.request(m, url, json={}, headers=hdr, follow_redirects=False)
                st = resp.status_code
                body = resp.text[:160]
            except Exception as e:  # noqa
                st, body = -1, repr(e)[:160]
            changed = []
            if before is not None:
                after = fingerprint()
                changed = sorted(k for k in after if before.get(k) != after.get(k))
            leak = sorted(x for x in seeded if x in (resp.text if st != -1 else ""))[:5] if st != -1 else []
            out.append({"changed": changed, "leak": leak, "method": m, "path": path, "url": url, "status": st, "fn": f"{r.endpoint.__module__}.{r.endpoint.__name__}",
                        "objs": {p: cand[p][0] for p in objs}, "body": body})
    bad = [o for o in out if o.get("changed") or o.get("leak")]
    assert not bad, "routes reading or changing another project's objects:\n" + "\n".join(
        f"{o['method']} {o['path']} changed={o['changed']} leak={o['leak']}" for o in bad)
    assert len([o for o in out if "status" in o]) > 200          # the sweep really ran
