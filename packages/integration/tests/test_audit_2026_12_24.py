"""Full review of 24 December 2026 — one test per class of defect found: calls with the wrong arguments, fields that do
not exist, addresses that do not exist, swallowed closing tags, tables missing on a fresh database."""
import glob
import json
import os
import re
from unittest.mock import patch

import pytest

from core.auth import hash_password
from core.models import (
    AuditLog, CollectionRun, DCPerformanceWindow, DOMActivation, DOMNode, DocumentTypeCatalog, ProjectMember, ProjectNotification,
    Signal, User,
)
from core.models.decisions import (
    CausalEdge, CausalNode, CausalTree, ConsequenceProjection, DecisionCase, DecisionOption, DriftEvent,
    OptionLeverAction,
)
from packages.integration.tests.test_semantic_journey import _login, _post
from packages.integration.tests.test_temporality import _signal, _world

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
DC = "AU.L3.X"


@pytest.fixture
def w(client, db_session):
    if db_session.get(DOMNode, DC) is None:
        db_session.add(DOMNode(id=DC, level="l3_sub_capability", label_en="Audit DC", label_fr="Audit DC"))
        db_session.commit()
    p, passage, run, admin = _world(db_session, "Audit world", coverage_start="2025")
    if not db_session.query(DOMActivation).filter_by(project_id=p.id, dom_node_id=DC).first():
        db_session.add(DOMActivation(project_id=p.id, dom_node_id=DC, active=True))
    if not db_session.query(ProjectMember).filter_by(project_id=p.id, user_id=admin.id).first():
        db_session.add(ProjectMember(project_id=p.id, user_id=admin.id, role="admin", is_cdo=True))
    db_session.commit()
    _login(client, "admin")
    return {"p": p, "pid": p.id, "passage": passage, "run": run, "admin": admin}


def _case(db, w, **kw):
    s = _signal(db, w["p"], w["passage"], w["run"], dc_anchor_id=DC, status="validated", direction="degradation")
    c = DecisionCase(project_id=w["pid"], title="Audit case", signal_id=s.id, trigger_type="signal", severity="high",
                     created_by=w["admin"].id, owner_id=w["admin"].id, **{"status": "executing", **kw})
    db.add(c)
    db.commit()
    return c, s


def test_document_types_are_created_changed_and_deleted(client, db_session, w):
    r = _post(client, "/document-types/create", data={"label": "Audit note", "slug": "audit_note"})
    assert r.status_code == 303, r.text[:300]
    t = db_session.query(DocumentTypeCatalog).filter_by(label="Audit note").one()
    for path, data in (("update", {"label": "Audit memo"}), ("toggle", {}), ("delete", {})):
        assert _post(client, f"/document-types/{t.id}/{path}", data=data).status_code == 303, path
    assert db_session.query(AuditLog).filter(AuditLog.entity_type == "document_type").count() >= 3


def test_a_user_is_deactivated_from_the_screen(client, db_session, w):
    u = User(username="au_user", display_name="Au", password_hash=hash_password("password123"), role="analyst")
    db_session.add(u)
    db_session.commit()
    page = client.get("/admin/users").text
    url = re.search(rf'action="(/admin/users/[^"]*{u.id}[^"]*toggle|/admin/users/toggle/{u.id})"', page).group(1)
    assert _post(client, url).status_code == 303
    db_session.expire_all()
    assert db_session.get(User, u.id).active is False


def test_the_decision_record_the_trace_and_the_tension_read_real_fields(client, db_session, w):
    c, s = _case(db_session, w)
    tree = CausalTree(case_id=c.id, version=1, is_current=True)
    db_session.add(tree)
    db_session.flush()
    a = CausalNode(tree_id=tree.id, node_type="symptom", label="A", ref_dc_anchor_id=DC)
    b = CausalNode(tree_id=tree.id, node_type="cause", label="B", is_root_cause=True)
    db_session.add_all([a, b])
    db_session.flush()
    db_session.add(CausalEdge(tree_id=tree.id, source_node_id=a.id, target_node_id=b.id, edge_type="causes"))
    o = DecisionOption(case_id=c.id, title="Build it", variant="short", status="selected")
    db_session.add(o)
    db_session.flush()
    db_session.add(OptionLeverAction(option_id=o.id, lever_name="data", action_label="Create the capability"))
    db_session.commit()
    base = f"/api/v1/projects/{w['pid']}/decisions/{c.id}"
    for path in ("record", "trace", "trace/reverse"):
        r = client.get(f"{base}/{path}")
        assert r.status_code == 200, (path, r.text[:300])
    rec = client.get(f"{base}/record").json()["data"]
    assert rec["causal_tree"]["nodes"][0]["dc_anchor_id"] == DC and rec["selected_option"]["title"] == "Build it"
    from packages.decisions.services.conflict_service import _get_case_dc_actions
    assert _get_case_dc_actions(db_session, c.id) == {DC: ["creation"]}


def test_a_conflict_and_a_ticket_leave_a_dated_signal(db_session, w):
    from packages.decisions.services.conflict_service import _create_conflict_signal
    from packages.ticket_ingestion.services.signal_extractor import _get_or_create_sentinel_run
    _create_conflict_signal(db_session, project_id=w["pid"], case_id_a=1, case_id_b=2, dc_anchor_id=DC,
                            conflict_type="option_overlap")
    s = db_session.query(Signal).filter_by(project_id=w["pid"], signal_class="decision_conflict").one()
    assert s.valid_from and s.analysis_run_id
    run = _get_or_create_sentinel_run(db_session, w["pid"])
    assert run and run == _get_or_create_sentinel_run(db_session, w["pid"])


def test_a_degradation_checks_the_projection_and_tells_the_owner(db_session, w):
    from api.routes import signal_routes
    from packages.decisions.services import consequence_service
    from packages.decisions.services.drift_scheduler import _notify_drift
    c, s = _case(db_session, w)
    proj = ConsequenceProjection(case_id=c.id, is_active=True, created_by=w["admin"].id)
    db_session.add(proj)
    db_session.commit()
    with patch.object(consequence_service, "check_drift", return_value=[]) as chk:
        signal_routes._trigger_drift_check_on_signal(db_session, s, w["pid"], w["admin"].id)
    assert chk.call_args[0][1] == proj.id and len(chk.call_args[0]) == 4
    _notify_drift(db_session, proj, [DriftEvent(drift_type="type_1")])
    db_session.flush()
    assert db_session.query(ProjectNotification).filter_by(project_id=w["pid"], type="drift_detected").count() == 1


def test_the_digest_reads_the_preference_of_the_user(db_session, w):
    from packages.notifications.services import email_digest_service as d
    w["admin"].email = "admin@example.org"
    db_session.add(ProjectNotification(project_id=w["pid"], recipient_id=w["admin"].id, type="x", message="m"))
    db_session.commit()
    db_session.query(ProjectNotification).update({"created_at": __import__("datetime").datetime(2026, 1, 1)})
    db_session.commit()
    with patch.object(d, "_get_smtp_config", return_value={"host": "h"}), \
            patch.object(d, "_send_smtp", return_value=True) as send:
        assert d.send_digests(db_session)["sent"] >= 1
        n = send.call_count
        w["admin"].email_digest_enabled = False
        db_session.commit()
        d.send_digests(db_session)
        assert send.call_count == n
    w["admin"].email_digest_enabled, w["admin"].email = True, None
    db_session.commit()


def test_the_tif_reads_a_past_profile_and_the_collection_runs(db_session, w):
    from datetime import datetime
    from packages.tif.services.tif_service import compute_dm_performance_profile
    for y, v in ((2025, 0.2), (2026, 0.8)):
        db_session.add(DCPerformanceWindow(project_id=w["pid"], dc_anchor_id=DC, window_n=3, predictive_accuracy=v,
                                           computed_at=datetime(y, 6, 1)))
    db_session.commit()
    now = compute_dm_performance_profile(db_session, project_id=w["pid"])
    past = compute_dm_performance_profile(db_session, project_id=w["pid"], until=datetime(2025, 12, 31))
    assert "0.8" in json.dumps(now) and "0.2" in json.dumps(past)
    assert not hasattr(CollectionRun, "label") and hasattr(CollectionRun, "period_label")


def test_the_excom_powerpoint_accepts_a_capability_without_a_risk(client, w):
    r = client.get(f"/projects/{w['pid']}/excom/export/pptx")
    assert r.status_code == 200 and r.content[:2] == b"PK"


def test_annotations_of_a_document_and_a_passage_merge(db_session, w):
    from core.pipeline import annotation_prompt_injector as inj
    from packages.documents.services import annotation_service, corpus_service
    from types import SimpleNamespace as N
    chunk = N(annotation_id=1, marker="critical", weight=1.0, content="Read with care", role="analyst",
              created_at=None, author="A", text="Read with care")
    corpus = N(total_count=1, has_expired=False, is_empty=False, eligible=[chunk])
    with patch.object(annotation_service, "get_annotation_corpus", return_value=corpus), \
            patch.object(inj, "_format_chunk", return_value="- Read with care"):
        out = corpus_service._get_passage_annotation_injection(db_session, w["pid"], 1, 1)
    assert out is not None and "Read with care" in out.section


def test_the_diagram_the_signals_and_the_terms_are_served(client, w):
    p = w["pid"]
    r = client.get(f"/api/v1/projects/{p}/nodes/catalogue")
    assert r.status_code == 200 and any(n["level"] == "dc" for n in r.json()["nodes"])
    assert client.get(f"/api/v1/projects/{p}/documents/signals").status_code == 200
    assert client.get("/api/v1/glossary/cross-domain-search?term=x&exclude_domains=y").status_code == 200
    assert client.get("/api/v1/admin/tasks?active_only=true").status_code == 200       # table on a fresh database


# ── the screens themselves ───────────────────────────────────────────────────

def _templates():
    return sorted(glob.glob(os.path.join(ROOT, "web", "templates", "**", "*.html"), recursive=True))


def test_no_swallowed_closing_tag():
    """'{{ _("Text") }}<' at the end of a text: a translation pass had eaten the closing tags of 212 elements."""
    bad = [f"{os.path.relpath(f, ROOT)}:{n}" for f in _templates()
           for n, line in enumerate(open(f, encoding="utf-8"), 1) if re.search(r"\}\}<(<|\{%|\s*$)", line)]
    assert not bad, bad


def test_headings_links_and_labels_are_closed():
    bad = []
    for f in _templates():
        s = open(f, encoding="utf-8").read()
        s = re.sub(r"<script.*?</script>|<style.*?</style>|<!--.*?-->|\{#.*?#\}|\{\{.*?\}\}", "", s, flags=re.S)
        for t in ("h1", "h2", "h3", "a", "strong"):
            a, b = len(re.findall(rf"<{t}(?=[\s>])", s)), len(re.findall(rf"</{t}>", s))
            if a > b:
                bad.append(f"{os.path.relpath(f, ROOT)}: <{t}> {a} opened, {b} closed")
    assert not bad, bad


def test_the_title_block_holds_only_a_title():
    for f in _templates():
        m = re.search(r"\{% block title %\}(.*?)\{% endblock", open(f, encoding="utf-8").read(), re.S)
        assert not m or "<" not in m.group(1), f


def test_no_inline_event_handler():
    """The Content-Security-Policy blocks them: the element looks live and does nothing."""
    bad = [f"{os.path.relpath(f, ROOT)}:{n}" for f in _templates()
           for n, line in enumerate(open(f, encoding="utf-8"), 1)
           if re.search(r"""(?<![\w-])on(click|change|input|submit|load|key\w+|mouse\w+|focus|blur)=["']""", line)]
    assert not bad, bad


def test_every_address_of_the_screens_exists(client):
    """Links, forms and calls written in the templates and scripts match a route with that method."""
    def pattern(path):
        path = re.sub(r"\{[^}]+:path\}", "\0", path)
        return re.compile("^" + re.sub(r"\{[^}]+\}", "[^/]+", path).replace("\0", ".+") + "/?$")
    routes = [(m.upper(), pattern(p)) for p, d in client.app.openapi()["paths"].items() for m in d]
    hidden = {"/docs", "/source", "/projects"}               # not in the OpenAPI schema

    def clean(u):
        u = re.sub(r"\{\{.*?\}\}", "1", u, flags=re.S)
        u = re.sub(r"\{%.*?%\}", "", u, flags=re.S)
        u = re.sub(r"\$\{[^{}]*(\{[^{}]*\}[^{}]*)*\}", "1", u)
        return u.split("?")[0].split("#")[0]
    calls = []
    for f in _templates() + glob.glob(os.path.join(ROOT, "web", "static", "js", "*.js")):
        s = open(f, encoding="utf-8").read()
        calls += [(f, "GET", u) for u in re.findall(r'href="(/[^"\']*)"', s)]
        for t in re.findall(r"<form\b[^>]*>", s, re.S):
            a, m = re.search(r'action="([^"]+)"', t), re.search(r'method="(\w+)"', t, re.I)
            if a and "{% " not in a.group(1):
                calls.append((f, (m.group(1) if m else "GET").upper(), a.group(1)))
        for m in re.finditer(r"apiFetch\(\s*(`[^`]*`|'[^'\n]*')\s*(,\s*\{[^}]*?method:\s*'(\w+)'|\))", s):
            calls.append((f, m.group(3) or "GET", m.group(1)[1:-1]))
    bad = set()
    for f, method, url in calls:
        u = clean(url)
        if not u.startswith("/") or u.startswith("/static") or u in hidden or re.search(r"/1/1$|/1/1/1$|\w1$", u):
            continue                                            # a verb or a path chosen at run time
        if not any(m == method and r.match(u) for m, r in routes):
            bad.add(f"{os.path.relpath(f, ROOT)}: {method} {u}")
    assert not bad, sorted(bad)


def test_model_fields_exist():
    """The fields read through a query result exist: 40 of them did not, most behind a silent except."""
    from core import models as M
    for model, fields in {"CausalTree": ("created_at",), "CausalNode": ("ref_dc_anchor_id",), "DecisionOption": (
            "usability", "feasibility"), "User": ("email_digest_enabled", "email_digest_frequency"),
            "AnalysisRun": ("label",), "DocumentPassage": ("content", "paragraph_index")}.items():
        cls = getattr(M, model, None) or globals()[model]
        assert all(hasattr(cls, f) for f in fields), model




def test_a_wrong_body_is_a_refused_request(client, db_session, w):
    """A body that is not JSON, or a field of the wrong type, gets a 4xx answer: never a server error."""
    h = {"X-CSRF-Token": client.cookies.get("csrf_token") or "", "Content-Type": "application/json"}
    base = f"/projects/{w['pid']}"
    for url in (f"{base}/org/units", f"{base}/capabilities/ajax-toggle", f"/api/v1{base}/stakeholders"):
        assert client.post(url, content=b"{not json", headers=h).status_code == 400, url
    for url, body in ((f"{base}/capabilities/ajax-toggle", {}), (f"{base}/capabilities/ajax-toggle", {"node_id": "NO.SUCH"}),
                      (f"{base}/nodes/roadmap/discover/apply", {"rows": "text"}),
                      (f"{base}/org/dc-links", {"dom_dc_id": 1}), (f"/api/v1{base}/stakeholders", {}),
                      (f"/api/v1{base}/webhooks", {}), ("/admin/audit/purge", {"ids": "abc"})):
        assert _post(client, url, json=body).status_code < 500, (url, body)
    r = client.post(f"/api/v1{base}/tif/projections", data={"x": "y"}, headers={"X-CSRF-Token": h["X-CSRF-Token"]})
    assert r.status_code == 422                                  # its own error report crashed on the raw bytes


def test_a_unit_never_sits_under_itself(client, db_session, w):
    from core.models import OrgUnit
    a, b = OrgUnit(project_id=w["pid"], name="Unit A"), OrgUnit(project_id=w["pid"], name="Unit B")
    db_session.add_all([a, b])
    db_session.flush()
    b.parent_id = a.id
    db_session.commit()
    from api.routes.org_units import _under
    assert _under(db_session, b.id, a.id) and _under(db_session, a.id, a.id) and not _under(db_session, a.id, b.id)
    r = _post(client, f"/projects/{w['pid']}/org/units", json={"name": "Unit C", "parent_id": 999999})
    assert r.status_code == 400


def test_a_term_is_not_its_own_alias(client, db_session, w):
    from core.models import GlossaryTerm
    t = GlossaryTerm(term="Audit self term", term_type="business", status="draft")
    db_session.add(t)
    db_session.commit()
    assert _post(client, f"/glossary/term/{t.id}/add-alias", data={"alias_term": "audit self term"}).status_code == 400
    db_session.refresh(t)
    assert t.principal_term_id is None


def test_the_api_key_and_the_scan_body_resolve(db_session):
    from packages.documents.services.triage_service import get_api_key
    from packages.glossary.api.schemas import ScanBody
    assert isinstance(get_api_key(db_session), str)              # called itself for ever
    assert ScanBody().dry_run is True and ScanBody(dry_run=False).dry_run is False


def test_the_scripts_start_from_the_project_folder():
    """reset_admin.py is the way back in after a lost password: it did not find the application."""
    import subprocess
    import sys
    r = subprocess.run([sys.executable, "scripts/reset_admin.py", "--help"], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-300:]


def test_a_busy_database_does_not_sign_the_user_out(client, db_session, w):
    """The idle expiry could not be moved while a run was writing, and the user was sent to the login page."""
    from core import auth
    token = auth.create_session(w["admin"].id)
    with patch.object(auth, "SLIDE_EVERY_SECONDS", -10**9), patch.object(auth, "_slide_session") as slide:
        assert auth.get_session_user_id(token) == w["admin"].id and slide.called

    class Busy:
        def execute(self, *a):
            raise RuntimeError("database is locked")
    from datetime import datetime
    auth._slide_session(Busy(), "k", datetime(2026, 1, 1), datetime(2026, 1, 1))
