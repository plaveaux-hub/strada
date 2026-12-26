"""The analyst's journey (REVIEW-analyst-journey-2026-12-14, R1–R10): the inbox across runs, what an arbitration
changed, the run closure report, the value ledger, the evidence map, the milestones, the landing page and the
daily navigation of an analyst, the deep links of the Next Best Actions."""
import datetime

import pytest

from core.auth import hash_password
from core.models import (
    DCMapping, DCNative, DCStateIndicator, DOMActivation, DOMNode, ProjectEdge, ProjectMember, ProjectNode,
    Signal, SignalTension, User,
)
from packages.dc_dashboard.services.state_service import set_ppsd_level
from packages.documents.services import analyst_service as svc
from packages.integration.tests.test_temporality import _signal, _world

DQ, MD = "AJ.L3.DQ", "AJ.L3.MD"
X = {"X-Requested-With": "XMLHttpRequest"}


@pytest.fixture
def w(auth_client, db_session):
    for i, label in ((DQ, "Data Quality Management"), (MD, "Master Data Management")):
        if db_session.get(DOMNode, i) is None:
            db_session.add(DOMNode(id=i, level="l3_sub_capability", label_en=label, label_fr=label))
    db_session.commit()
    p, passage, run, _ = _world(db_session, "Journey", coverage_start="2025")
    for i in (DQ, MD):
        db_session.add(DOMActivation(project_id=p.id, dom_node_id=i, active=True))
    # BT → CC → BP → DC so that business targets can be reached
    bt = ProjectNode(project_id=p.id, level="business_target", name="Grow supplier revenue")
    cc = ProjectNode(project_id=p.id, level="critical_capability", name="Supplier onboarding")
    bp = ProjectNode(project_id=p.id, level="business_process", name="Supplier data intake")
    db_session.add_all([bt, cc, bp])
    db_session.flush()
    db_session.add_all([
        ProjectEdge(project_id=p.id, matrix_type="IMP", source_type="project_node", source_id=str(bt.id),
                    target_type="project_node", target_id=str(cc.id), impact="critical"),
        ProjectEdge(project_id=p.id, matrix_type="ICT", source_type="project_node", source_id=str(cc.id),
                    target_type="project_node", target_id=str(bp.id), impact="critical"),
        ProjectEdge(project_id=p.id, matrix_type="ICT", source_type="project_node", source_id=str(bp.id),
                    target_type="dom_node", target_id=DQ, impact="critical"),
    ])
    db_session.commit()
    return {"p": p, "pid": p.id, "passage": passage, "run": run}


def _sig(db, w, **kw):
    kw.setdefault("dc_anchor_id", DQ)
    kw.setdefault("valid_from", "2025-01")
    return _signal(db, w["p"], w["passage"], w["run"], **kw)


def test_the_inbox_gathers_what_waits_across_runs(db_session, auth_client, w):
    s = _sig(db_session, w, description="Supplier records are duplicated", direction="degradation")
    a = _sig(db_session, w, status="validated", direction="degradation")
    b = _sig(db_session, w, status="validated", direction="reinforcement")
    db_session.add(SignalTension(project_id=w["pid"], signal_a_id=a.id, signal_b_id=b.id, dc_anchor_id=DQ,
                                 kind="contradiction", reason="charter vs practice", status="active"))
    db_session.add(SignalTension(project_id=w["pid"], signal_a_id=a.id, dc_anchor_id=DQ, kind="rupture",
                                 status="active", expected_recovery_on=datetime.date(2020, 1, 1)))
    db_session.commit()
    box = svc.inbox(db_session, w["pid"])
    assert [x["id"] for x in box["signals"]] == [s.id] and box["signals"][0]["units"] == ["Data Quality Management"]
    assert len(box["contradictions"]) == 1 and len(box["overdue"]) == 1 and box["total"] == 3
    page = auth_client.get(f"/projects/{w['pid']}/my-workspace")
    assert page.status_code == 200 and "Supplier records are duplicated" in page.text and "data-inbox-root" in page.text


def test_an_arbitration_says_what_it_changed(db_session, auth_client, w):
    for d in ("people", "process", "system", "data"):
        set_ppsd_level(db_session, project_id=w["pid"], dc_anchor_id=DQ, ppsd_sub=d, which="current", level="on_par")
    db_session.commit()
    other = _sig(db_session, w, status="validated", direction="reinforcement")
    s = _sig(db_session, w, direction="degradation", description="Quality checks were dropped")
    r = auth_client.post(f"/projects/{w['pid']}/documents/signals/{s.id}/validate", headers=X,
                         data={"ppsd_update_mode": "now", "ppsd_level": "basic"})
    assert r.status_code == 200
    d = r.json()
    kinds = [x["kind"] for x in d["lines"]]
    assert d["ok"] and d["status"] == "validated" and "contradiction" in kinds
    assert d["case"] and "/create-decision-case" in d["case"]["url"]
    assert d["run"]["closed"] and d["run"]["closure_url"].endswith(f"/analysis/{w['run'].id}/closure")
    assert other.id in {t.signal_a_id for t in db_session.query(SignalTension).all()} | \
           {t.signal_b_id for t in db_session.query(SignalTension).all()}
    # a classic form post is still redirected
    s2 = _sig(db_session, w, direction="degradation")
    r = auth_client.post(f"/projects/{w['pid']}/documents/signals/{s2.id}/reject", follow_redirects=False)
    assert r.status_code == 303
    s3 = _sig(db_session, w)
    r = auth_client.post(f"/projects/{w['pid']}/documents/signals/{s3.id}/defer", headers=X)
    assert r.json()["status"] == "deferred" and r.json()["run"]["left"] == 0


def test_the_closure_report_of_a_run(db_session, auth_client, w):
    _sig(db_session, w, status="validated", direction="degradation")
    _sig(db_session, w, status="rejected")
    rep = svc.closure(db_session, w["pid"], w["run"].id)
    assert rep["left"] == 0 and rep["counts"] == {"validated": 1, "rejected": 1}
    assert rep["bt_more_exposed"] == ["Grow supplier revenue"] and rep["units"][0]["label"] == "Data Quality Management"
    page = auth_client.get(f"/projects/{w['pid']}/documents/analysis/{w['run'].id}/closure")
    assert page.status_code == 200 and "Grow supplier revenue" in page.text
    review = auth_client.get(f"/projects/{w['pid']}/documents/analysis/{w['run'].id}/review")
    assert "See what the run changed" in review.text
    assert auth_client.get(f"/projects/{w['pid']}/documents/analysis/999999/closure").status_code == 404


def test_value_ledger_evidence_map_and_milestones(db_session, auth_client, w):
    n = DCNative(project_id=w["pid"], name="Third-party DQ")
    db_session.add(n)
    db_session.flush()
    db_session.add(DCMapping(project_id=w["pid"], ou_name=n.name, dom_dc_id=DQ, native_id=n.id, coverage="full"))
    db_session.commit()
    s = _sig(db_session, w, status="validated", direction="degradation")
    s.reviewed_at = datetime.datetime.utcnow()
    db_session.commit()
    set_ppsd_level(db_session, project_id=w["pid"], native_id=n.id, dc_anchor_id=None, ppsd_sub="data",
                   which="current", level="on_par")
    set_ppsd_level(db_session, project_id=w["pid"], native_id=n.id, dc_anchor_id=None, ppsd_sub="data",
                   which="current", level="basic", signal_ids=[s.id])
    db_session.commit()
    today = datetime.date.today()
    L = svc.value_ledger(db_session, w["pid"], today - datetime.timedelta(days=30), today)
    assert L["arbitrated"] == 1 and len(L["levels_down"]) == 1 and L["levels_down"][0]["unit"] == "Third-party DQ"
    assert L["early_warning_days"] is not None
    M = svc.evidence_map(db_session, w["pid"])
    cells = {c["key"]: c for g in M["groups"].values() for c in g}
    assert set(cells) == {f"n:{n.id}", MD} and cells[f"n:{n.id}"]["band"] == "fresh" and cells[MD]["band"] == "none"
    ms = {m["key"]: m for m in svc.milestones(db_session, w["pid"], M)}
    assert ms["first_run_closed"]["reached"] and ms["coverage_half"]["reached"] and not ms["coverage_most"]["reached"]
    assert ms["calibration"]["value"] is None                         # fewer than 30 arbitrations: not measured
    for path in ("value", "evidence-map"):
        page = auth_client.get(f"/projects/{w['pid']}/{path}")
        assert page.status_code == 200 and "Third-party DQ" in page.text


def test_an_analyst_lands_on_my_work_with_a_short_navigation(client, db_session, w):
    u = User(username="aj_analyst", display_name="Ana", password_hash=hash_password("password123"),
             role="analyst", language="en")
    db_session.add(u)
    db_session.commit()
    db_session.add(ProjectMember(project_id=w["pid"], user_id=u.id, role="analyst"))
    db_session.commit()
    client.get("/login")
    tok = client.cookies.get("csrf_token")
    client.post("/login", data={"username": "aj_analyst", "password": "password123"},
                headers={"X-CSRF-Token": tok}, follow_redirects=False)
    r = client.get(f"/projects/{w['pid']}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("/my-workspace")
    assert client.get(f"/projects/{w['pid']}?overview=1").status_code == 200
    page = client.get(f"/projects/{w['pid']}/my-workspace")
    assert page.status_code == 200 and 'class="sidebar-more"' in page.text and "Full journey" in page.text
    assert "Value of the work" in page.text


def test_next_best_actions_open_the_item(db_session, auth_client, w):
    s = _sig(db_session, w)
    page = auth_client.get(f"/projects/{w['pid']}")
    assert page.status_code == 200
    assert f'href="/projects/{w["pid"]}/my-workspace" class="nba-item"' in page.text
    assert s.id
