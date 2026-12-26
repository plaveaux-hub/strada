"""Bulk acceptance of the AI's proposals of a corpus run (30 Nov 2026)."""
from core.models import AuditLog, Signal
from packages.documents.services import bulk_review_service as brs
from packages.integration.tests.test_temporality import _signal, _world

X = {"X-Requested-With": "XMLHttpRequest"}


def _run_with_signals(db):
    p, passage, run, user = _world(db, "Bulk review", coverage_start="2025", coverage_end="2026")
    mk = lambda **kw: _signal(db, p, passage, run, **kw)  # noqa: E731
    sigs = {
        "high": mk(ai_confidence="high", description="Lineage documented"),
        "high2": mk(ai_confidence="high", description="Quality rules in place", frequency=2),
        "medium": mk(ai_confidence="medium"),
        "low": mk(ai_confidence="low"),
        "structural": mk(ai_confidence="high", action_type="create", target_level="BP", proposed_name="Close"),
        "strong": mk(ai_confidence="high", assertion_type="declarative", signal_class="decision"),
        "done": mk(ai_confidence="high", status="validated"),
        "merged": mk(ai_confidence="high", temporal_status="superseded"),
    }
    db.query(Signal).filter(Signal.id == sigs["high2"].id).update({"ppsd_dimension": "data"})
    db.commit()
    return p, run, sigs


def test_the_criteria_select_and_count_what_they_leave_out(client, db_session):  # client: loads the taxonomy:
    p, run, s = _run_with_signals(db_session)
    # by default: every signal of the run still waiting for review
    found = brs.candidates(db_session, p.id, run.id, brs.criteria({}))
    assert {x.id for x in found["selected"]} == {s[k].id for k in ("high", "high2", "medium", "low", "structural",
                                                                    "strong", "merged")} - {s["merged"].id}
    assert found["excluded"] == {"merged": 1, "reviewed": 1} and found["pending"] == 7

    # narrowed by the analyst
    c = brs.criteria({"criteria": "1", "min_conf": "high", "dims": ["process", "data"]})
    found = brs.candidates(db_session, p.id, run.id, c)
    assert {x.id for x in found["selected"]} == {s["high"].id, s["high2"].id}
    assert found["excluded"] == {"confidence": 2, "structural": 1, "strong": 1, "reviewed": 1, "merged": 1}

    c = brs.criteria({"criteria": "1", "min_conf": "medium", "structural": "1", "strong": "1", "dims": ["process"]})
    found = brs.candidates(db_session, p.id, run.id, c)
    assert {x.id for x in found["selected"]} == {s["high"].id, s["medium"].id, s["structural"].id, s["strong"].id}
    assert found["excluded"]["dimension"] == 1

    c = brs.criteria({"criteria": "1", "min_conf": "high", "min_docs": "2", "dims": ["process", "data"]})
    assert [x.id for x in brs.candidates(db_session, p.id, run.id, c)["selected"]] == [s["high2"].id]


def test_an_undated_signal_is_never_accepted_in_bulk(client, db_session):
    p, passage, run, _ = _world(db_session, "Bulk undated")
    _signal(db_session, p, passage, run, ai_confidence="high")
    found = brs.candidates(db_session, p.id, run.id, brs.criteria({}))
    assert found["selected"] == [] and found["excluded"] == {"undated": 1}


def test_bulk_validation_validates_the_ticked_ones_only_and_traces_it(auth_client, db_session):
    p, run, s = _run_with_signals(db_session)
    page = auth_client.get(f"/projects/{p.id}/documents/analysis/{run.id}/bulk", headers=X)
    assert page.status_code == 200 and "6 signal(s) selected" in page.text and "Lineage documented" in page.text

    url = f"/projects/{p.id}/documents/analysis/{run.id}/bulk-validate"
    # without confirmation: back to the preview, nothing changes
    r = auth_client.post(url, data={"sig_ids": [s["high"].id]}, follow_redirects=False)
    assert r.status_code == 303 and "/bulk?" in r.headers["location"]
    db_session.expire_all()
    assert db_session.get(Signal, s["high"].id).status == "proposed"

    # the low-confidence one is ticked by hand but no longer matches: it is skipped
    r = auth_client.post(url, data={"confirm": "1", "criteria": "1", "min_conf": "high", "dims": ["process", "data"],
                                    "sig_ids": [s["high"].id, s["low"].id]}, follow_redirects=False)
    assert r.status_code == 303 and "done=1" in r.headers["location"] and "skipped=1" in r.headers["location"]
    db_session.expire_all()
    ok = db_session.get(Signal, s["high"].id)
    assert (ok.status, ok.application_action, ok.valid_source) == ("validated", "validated_bulk", "document_coverage")
    assert ok.reviewed_by and ok.applied_at
    assert db_session.get(Signal, s["high2"].id).status == "proposed"      # not ticked
    assert db_session.get(Signal, s["low"].id).status == "proposed"
    log = db_session.query(AuditLog).filter(AuditLog.entity_type == "analysis_run",
                                            AuditLog.entity_id == str(run.id)).one()
    assert "Bulk acceptance of 1" in log.description

    review = auth_client.get(r.headers["location"], headers=X)
    assert "1 signal(s) validated in bulk." in review.text and "Accept in bulk" in review.text


def test_a_reader_cannot_accept_in_bulk(auth_client, db_session):
    from core.auth import hash_password
    from core.models import ProjectMember, User
    p, run, s = _run_with_signals(db_session)
    u = User(username="bulk_reader", display_name="Reader", password_hash=hash_password("password123"),
             role="viewer", language="en")
    db_session.add(u)
    db_session.commit()
    db_session.add(ProjectMember(project_id=p.id, user_id=u.id, role="readonly"))
    db_session.commit()
    c = auth_client._c
    c.cookies.clear()
    c.get("/login")
    tok = c.cookies.get("csrf_token")
    c.post("/login", data={"username": "bulk_reader", "password": "password123"},
           headers={"X-CSRF-Token": tok} if tok else {}, follow_redirects=False)
    H = {"X-CSRF-Token": c.cookies.get("csrf_token")}
    review = c.get(f"/projects/{p.id}/documents/analysis/{run.id}/review")
    assert "Accept in bulk" not in review.text
    r = c.post(f"/projects/{p.id}/documents/analysis/{run.id}/bulk-validate", headers=H,
               data={"confirm": "1", "sig_ids": [s["high"].id]}, follow_redirects=False)
    assert r.status_code in (303, 403)
    db_session.expire_all()
    assert db_session.get(Signal, s["high"].id).status == "proposed"
