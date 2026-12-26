"""24 December 2026 — re-run through the right engine, AI Policy Profile reserved to the CDO, set-up of the project,
holders in bulk and per native, CDO queue, landing pages (journey reviews of 19 December)."""
import json
from unittest.mock import patch


from core.auth import hash_password
from core.models import (
    AnalysisRun, AnalysisRunManifest, CitizenshipRaci, CollectionRun, DCMapping, DCNative, DOMActivation,
    ProjectMember, ProjectNotification, Stakeholder, User,
)
from packages.documents.services import analyst_service, corpus_service, replay_service
from packages.documents.services import run_context_service as rcs
from packages.integration.tests.test_run_replay import _fake, _project
from packages.integration.tests.test_semantic_journey import _login, _post, w  # noqa: F401 — fixture
from packages.integration.tests.test_temporality import _signal
from packages.projects.services import setup_service

DQ, MD = "SJ.L3.DQ", "SJ.L3.MD"


def _user(db, name, display, role="viewer"):
    u = db.query(User).filter_by(username=name).first()
    if u is None:
        u = User(username=name, display_name=display, password_hash=hash_password("password123"), role=role,
                 language="en")
        db.add(u)
        db.commit()
    return u


def _member(db, pid, u, role, cdo=False):
    db.add(ProjectMember(project_id=pid, user_id=u.id, role=role, is_cdo=cdo))
    db.commit()


# ── re-run ───────────────────────────────────────────────────────────────────

def test_a_corpus_run_is_rerun_by_the_corpus_engine(auth_client, db_session):
    p, _docs, run_id, user = _project(db_session, "Rerun corpus")
    src = db_session.get(AnalysisRun, run_id)
    src.analysis_mode, src.target_entities = "baselining", json.dumps(["SJ.X"])
    db_session.commit()
    run, corpus = replay_service.create_rerun(db_session, source=src, user_id=user.id)
    db_session.commit()
    assert corpus and run.status == "pending" and run.analysis_mode == "baselining"
    assert corpus_service.target_dc_of(run) == "SJ.X"
    run.target_entities = None                                  # the target only matters to the prompt
    db_session.commit()
    with patch("core.inference.detect_node_signals", side_effect=_fake()), patch("time.sleep"):
        out = replay_service.execute_rerun(db_session, run_id=run.id, corpus=corpus, api_key="k")
    assert out["status"] == "completed", out
    assert replay_service.plan(db_session, project_id=p.id, run_id=run.id)["replayable"] is True
    again, corpus2 = replay_service.create_rerun(db_session, source=run, user_id=user.id)
    assert corpus2 and again.analysis_mode == "baselining"


def test_an_old_rerun_is_traced_back_to_its_origin(auth_client, db_session):
    p, _docs, run_id, user = _project(db_session, "Rerun chain")
    src = db_session.get(AnalysisRun, run_id)
    src.analysis_mode = "signal_detection"
    old = AnalysisRun(project_id=p.id, launched_by=user.id, run_number=src.run_number + 1,
                      label=f"Re-run of #{src.run_number}", document_ids=src.document_ids, status="completed")
    db_session.add(old)
    db_session.commit()
    assert replay_service.origin_of(db_session, old).id == src.id
    assert replay_service.create_rerun(db_session, source=old, user_id=user.id)[1] is True


def test_a_single_pass_run_records_its_manifest_and_stays_on_its_engine(auth_client, db_session):
    p, docs, _run_id, user = _project(db_session, "Single pass")
    run = AnalysisRun(project_id=p.id, launched_by=user.id, run_number=77, label="Matrix run",
                      document_ids=json.dumps([d.id for d in docs]), status="completed")
    db_session.add(run)
    db_session.commit()
    passages = [x for d in docs for x in d.passages]
    rcs.record_analysis_manifest(db_session, run, passages)
    m = db_session.get(AnalysisRunManifest, run.id)
    assert rcs.engine_of(m) == "analysis" and len(rcs.manifest_passages(m)) == 6
    plan = replay_service.plan(db_session, project_id=p.id, run_id=run.id)
    assert plan["replayable"] is True and plan["resumable"] is False
    assert replay_service.create_rerun(db_session, source=run, user_id=user.id)[1] is False


def test_a_refused_run_does_not_stay_pending(auth_client, db_session):
    p, _docs, run_id, user = _project(db_session, "Refused")
    run, corpus = replay_service.create_rerun(db_session, source=db_session.get(AnalysisRun, run_id),
                                              user_id=user.id)
    db_session.commit()
    with patch("packages.documents.services.corpus_service.execute_corpus_run", return_value={"error": "pinned"}):
        replay_service.execute_rerun(db_session, run_id=run.id, corpus=True, api_key="k")
    assert run.status == "failed" and "pinned" in run.error_message


# ── AI Policy Profile and CDO rights ─────────────────────────────────────────

def test_only_a_designated_cdo_authorises_the_ai_policy(client, db_session, w):  # noqa: F811
    pid = w["pid"]
    url = f"/api/v1/projects/{pid}/decisions/admin/ai-policy"
    body = {"ai_posture": "low", "revision_reason": "First profile", "authorization_role": "cdo"}
    analyst = _user(db_session, "sc_analyst", "Paul Analyst", "analyst")
    _member(db_session, pid, analyst, "analyst")
    _login(client, "sc_analyst")
    assert _post(client, url, json=body).status_code == 403
    one, two = _user(db_session, "sc_cdo1", "Cleo One"), _user(db_session, "sc_cdo2", "Cleo Two")
    _member(db_session, pid, one, "readonly", cdo=True)
    _member(db_session, pid, two, "readonly", cdo=True)
    for name in ("sc_cdo1", "sc_cdo2"):                          # several CDOs are possible, each may sign
        _login(client, name)
        r = _post(client, url, json=body)
        assert r.status_code in (200, 201), r.text
    active = client.get(url).json()
    assert active["can_authorise"] is True and active["active"]["authorization_role"] == "cdo"


def test_a_reader_cdo_runs_reviews_but_writes_nothing_else(client, db_session, w):  # noqa: F811
    pid = w["pid"]
    _member(db_session, pid, _user(db_session, "sc_cdo1", "Cleo One"), "readonly", cdo=True)
    _login(client, "sc_cdo1")
    r = _post(client, f"/api/v1/projects/{pid}/reviews", json={"review_label": "Q4"})
    assert r.status_code in (200, 201), r.text
    assert _post(client, f"/projects/{pid}/documents/signals/1/validate").status_code == 403
    r = _post(client, f"/api/v1/projects/{pid}/decisions/999999/validate", json={})
    assert r.status_code != 403                                  # the route guard lets a CDO through
    r = client.get(f"/projects/{pid}", follow_redirects=False)
    assert r.headers["location"].endswith("/my-workspace")
    page = client.get(f"/projects/{pid}/my-workspace")
    assert page.status_code == 200 and "cdo-queue" in page.text


def test_the_queue_offers_the_first_review_after_a_closed_period(db_session, w):  # noqa: F811
    from packages.decisions.services.cdo_queue_service import queue
    assert queue(db_session, w["pid"])["first_review"] is None
    db_session.add(CollectionRun(project_id=w["pid"], period_label="Q3 2026", status="closed",
                                 run_type="period", created_by=w["admin"].id))
    db_session.commit()
    q = queue(db_session, w["pid"])
    assert q["first_review"]["label"].endswith("Q3 2026") and q["policy_missing"] is True


# ── holders ──────────────────────────────────────────────────────────────────

def test_holders_are_set_in_bulk_with_one_notification_and_an_undo(client, db_session, w):  # noqa: F811
    pid = w["pid"]
    padmin = _user(db_session, "sc_padmin", "Ada Admin", "analyst")
    analyst = _user(db_session, "sc_analyst", "Paul Analyst", "analyst")
    _member(db_session, pid, padmin, "admin")
    _member(db_session, pid, analyst, "analyst")
    url = f"/api/v1/projects/{pid}/dc-dashboard/assign-many"
    _login(client, "sc_analyst")
    assert _post(client, url, json={"assignments": {DQ: analyst.id}}).status_code == 403
    _login(client, "sc_padmin")
    assert client.get(f"/projects/{pid}", follow_redirects=False).headers["location"].endswith("/admin-workspace")
    page = client.get(f"/projects/{pid}/admin-workspace")
    assert page.status_code == 200 and "aw-bulk" in page.text
    assert _post(client, url, json={"assignments": {DQ: 999999}}).status_code == 400
    r = _post(client, url, json={"assignments": {DQ: analyst.id, MD: analyst.id}})
    assert r.status_code == 200, r.text
    assert r.json()["data"] == {"changed": 2, "previous": {DQ: None, MD: None}}
    n = db_session.query(ProjectNotification).filter(ProjectNotification.project_id == pid,
                                                     ProjectNotification.recipient_id == analyst.id).all()
    assert len(n) == 1 and "2 data capabilities" in n[0].message
    _post(client, url, json={"assignments": r.json()["data"]["previous"]})
    db_session.expire_all()
    assert not db_session.query(DOMActivation).filter(DOMActivation.project_id == pid,
                                                      DOMActivation.assigned_to.isnot(None)).count()


def test_a_holder_is_proposed_from_the_raci_on_an_exact_name(db_session, w):  # noqa: F811
    pid = w["pid"]
    u = _user(db_session, "sc_raci", "Annie Lefèvre", "analyst")
    _member(db_session, pid, u, "analyst")
    s1 = Stakeholder(project_id=pid, full_name="LEFEVRE, Annie")
    s2 = Stakeholder(project_id=pid, full_name="Annie")
    db_session.add_all([s1, s2])
    db_session.flush()
    db_session.add_all([CitizenshipRaci(stakeholder_id=s1.id, dc_node_id=DQ, raci_value="A"),
                        CitizenshipRaci(stakeholder_id=s2.id, dc_node_id=MD, raci_value="A")])
    db_session.commit()
    assert [(x["dc"], x["user_id"]) for x in setup_service.holder_proposals(db_session, pid)] == [(DQ, u.id)]


def test_a_native_signal_goes_to_the_native_holder_else_to_the_anchor_holder(db_session, w):  # noqa: F811
    from core.models import SignalDCTarget
    pid = w["pid"]
    a, b = _user(db_session, "sc_analyst", "Paul Analyst"), _user(db_session, "sc_raci", "Annie Lefèvre")
    n = DCNative(project_id=pid, name="Tank quality")
    db_session.add(n)
    db_session.flush()
    db_session.add(DCMapping(project_id=pid, native_id=n.id, dom_dc_id=DQ, ou_name=n.name))
    s = _signal(db_session, w["p"], w["passage"], w["run"], dc_anchor_id=DQ)
    s.dc_anchor_id, s.status = None, "proposed"
    db_session.query(SignalDCTarget).filter_by(signal_id=s.id).delete()
    db_session.add(SignalDCTarget(signal_id=s.id, target_type="native", target_id=str(n.id)))
    db_session.query(DOMActivation).filter_by(project_id=pid, dom_node_id=DQ).first().assigned_to = a.id
    db_session.commit()
    assert setup_service.signal_holders(db_session, pid, [s.id])[s.id] == {a.id}
    n.assigned_to = b.id
    db_session.commit()
    assert setup_service.signal_holders(db_session, pid, [s.id])[s.id] == {b.id}
    assert b.id in {r["user_id"] for r in analyst_service.backlog_by_holder(db_session, pid)}


def test_checklist_and_reader_pages(client, db_session, w):  # noqa: F811
    pid = w["pid"]
    done = {c["key"]: c["done"] for c in setup_service.checklist(db_session, pid)}
    assert done["scope"] and done["semantic"] and not done["cdo"] and not done["holders"] and not done["mailbox"]
    _member(db_session, pid, _user(db_session, "sc_reader", "Rita Reader"), "readonly")
    _login(client, "sc_reader")
    page = client.get(f"/projects/{pid}")
    assert page.status_code == 200 and "/my-workspace" not in page.text and "/evidence-map" in page.text
    _member(db_session, pid, _user(db_session, "sc_padmin", "Ada Admin"), "admin")
    _login(client, "sc_padmin")
    for c in setup_service.checklist(db_session, pid):
        path = c["url"].split("#")[0]
        assert client.get(path, follow_redirects=False).status_code in (200, 302, 303), path
    for path in ("excom", "value", "evidence-map", "decisions/reviews", "documents/arrivals", "whatif/natives",
                 "dc-dashboard", "dc-matrix"):
        assert client.get(f"/projects/{pid}/{path}", follow_redirects=True).status_code == 200, path


def test_native_holder_is_set_by_the_project_admin_only(client, db_session, w):  # noqa: F811
    pid = w["pid"]
    n = DCNative(project_id=pid, name="Flare data")
    db_session.add(n)
    db_session.commit()
    padmin, analyst = _user(db_session, "sc_padmin", "Ada Admin"), _user(db_session, "sc_analyst", "Paul Analyst")
    _member(db_session, pid, padmin, "admin")
    _member(db_session, pid, analyst, "analyst")
    for who, expected in (("sc_analyst", None), ("sc_padmin", analyst.id)):
        _login(client, who)
        _post(client, f"/projects/{pid}/whatif/natives/{n.id}/holder", data={"user_id": str(analyst.id)})
        db_session.expire_all()
        assert db_session.get(DCNative, n.id).assigned_to == expected, who
    assert "Flare data" in client.get(f"/projects/{pid}/whatif/natives").text
