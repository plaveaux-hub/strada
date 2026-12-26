"""25 December 2026 — the functional journeys: what comes next is said on every page of a case, the next person is told,
a notification opens the page it speaks of, and no profile is offered a door that is closed to them."""
from core.auth import get_unread_notification_count
from core.models import ConsequenceProjection, DecisionOption, ProjectNotification, Signal, SignalAnchorCheck
from packages.decisions.services import case_journey_service as journey
from packages.decisions.services import consequence_service as cons
from packages.decisions.services import selection_service as sel
from packages.decisions.services import validation_service as val
from packages.decisions.services.auto_triage_service import set_level
from packages.decisions.services.cdo_queue_service import queue
from packages.documents.services import anchor_check_service, run_handover_service
from packages.integration.tests.test_domdl_adequacy import _assess_all, _case, _generated, _signed, w  # noqa: F401 — fixture
from packages.integration.tests.test_semantic_journey import _login, _post
from packages.integration.tests.test_setup_and_cdo import _member, _user


def _told(w, user, kind="decision_case"):  # noqa: F811
    return (w["db"].query(ProjectNotification).filter_by(project_id=w["pid"], recipient_id=user.id, type=kind)
            .order_by(ProjectNotification.id).all())


def _ready_for_the_cdo(w):  # noqa: F811
    """A level-2 case, complete: it waits for the CDO's signature."""
    db = w["db"]
    c, options = _generated(w)
    sel.select_option(db, c, options[0], w["analyst"].id)
    set_level(db, c, "level_2", "touches two teams", w["cdo"])
    db.commit()
    assert journey.next_step(db, c)["code"] == "complete" and _told(w, w["cdo"]) == []
    _assess_all(w, options[0])
    set_level(db, c, "level_2", "touches two teams", w["cdo"])
    journey.hand_over(db, c, w["analyst"].id)
    db.commit()
    return c, options


def test_the_next_step_follows_the_life_of_a_case(w):  # noqa: F811
    db = w["db"]
    c = _case(w, "draft")
    seen = []
    for status in ("draft", "qualified", "validated", "executing", "closed", "abandoned"):
        c.status = status
        db.flush()
        seen.append(journey.next_step(db, c)["code"])
    assert seen == ["qualify", "compare", "start", "follow", "closed", "abandoned"]


def test_the_cdo_is_told_once_and_signs_only_what_is_complete(w):  # noqa: F811
    db = w["db"]
    c, options = _generated(w)
    set_level(db, c, "level_2", "touches two teams", w["cdo"])
    db.commit()
    q = queue(db, w["pid"])
    assert q["to_sign"] == [] and [x["id"] for x in q["preparing"]] == [c.id]
    c.status = "abandoned"
    db.commit()
    c, _ = _ready_for_the_cdo(w)
    step = journey.next_step(db, c)
    assert (step["code"], step["actor"]) == ("sign", "cdo")
    assert journey.is_my_turn(db, c, step, w["cdo"]) and not journey.is_my_turn(db, c, step, w["analyst"])
    assert len(_told(w, w["cdo"])) == 1 and _told(w, w["analyst"]) == []
    journey.hand_over(db, c, w["analyst"].id)
    assert len(_told(w, w["cdo"])) == 1
    assert [x["id"] for x in queue(db, w["pid"])["to_sign"]] == [c.id]


def test_a_case_sent_back_reaches_its_author_with_the_reason(w):  # noqa: F811
    db, cl, pid = w["db"], w["client"], w["pid"]
    c, _ = _ready_for_the_cdo(w)
    val.validate_case(db, c.id, w["cdo"].id, "request_rework", "The cost is missing")
    db.commit()
    (n,) = _told(w, w["analyst"])
    assert "The cost is missing" in n.message
    mine = journey.my_cases(db, pid, w["analyst"])
    assert [(m["id"], m["code"], m["sent_back"]["reason"]) for m in mine] == [(c.id, "compare", "The cost is missing")]
    _login(cl, "adq_analyst")
    text = cl.get(f"/projects/{pid}/my-workspace").text
    assert 'id="my-cases"' in text and "The cost is missing" in text and "sidebar-unread" in text
    for page in ("", "/evaluation", "/commitment", "/brief"):
        assert "The cost is missing" in cl.get(f"/projects/{pid}/decisions/{c.id}{page}").text, page
    r = _post(cl, f"/notifications/{n.id}/open", json={})
    assert r.json()["url"] == f"/projects/{pid}/decisions/{c.id}"
    db.expire_all()
    assert n.read_at is not None and get_unread_notification_count(db, w["analyst"].id, f"/projects/{pid}/x") == 0


def test_the_signature_reaches_the_author_and_opens_the_execution(w):  # noqa: F811
    db = w["db"]
    c, _ = _ready_for_the_cdo(w)
    val.validate_case(db, c.id, w["cdo"].id, "approve", "ok")
    db.commit()
    assert "signed" in _told(w, w["analyst"])[-1].message
    assert journey.my_cases(db, w["pid"], w["analyst"])[0]["code"] == "start"


def test_nobody_opens_the_notification_of_another(w):  # noqa: F811
    db, cl = w["db"], w["client"]
    n = ProjectNotification(project_id=w["pid"], recipient_id=w["cdo"].id, type="dc_modified", object_type="decision_case",
                            object_id="7", message="old row")
    db.add(n)
    db.commit()
    _login(cl, "adq_analyst")
    assert _post(cl, f"/notifications/{n.id}/open", json={}).status_code == 404
    _login(cl, "adq_cdo")
    assert _post(cl, f"/notifications/{n.id}/open", json={}).json()["url"].endswith("/decisions/7")


def test_a_run_passes_from_the_semantic_engineer_to_the_analyst(w):  # noqa: F811
    db, pid = w["db"], w["pid"]
    eng = _user(db, "adq_engineer", "Sem", "semantic_engineer")
    _member(db, pid, eng, "semantic_engineer")
    run_id = w["signal"].analysis_run_id
    s = Signal(project_id=pid, analysis_run_id=run_id, description="Late deliveries", signal_class="fact", ppsd_dimension="data",
               direction="degradation", dc_anchor_id=w["signal"].dc_anchor_id, status="proposed")
    db.add(s)
    db.flush()
    db.add(SignalAnchorCheck(signal_id=s.id, project_id=pid, anchor_id=s.dc_anchor_id, verdict="to_check"))
    db.commit()
    assert run_handover_service.hand_over(db, pid, run_id) == 1
    assert run_handover_service.hand_over(db, pid, run_id) == 0
    assert _told(w, eng, "run_to_align") and not _told(w, w["analyst"], "run_to_arbitrate")
    anchor_check_service.resolve(db, s.id, "kept", eng.id)
    db.commit()
    (n,) = _told(w, w["analyst"], "run_to_arbitrate")
    from packages.notifications.services.link_service import url_of
    assert url_of(db, n) == f"/projects/{pid}/documents/analysis/{run_id}/review"


def test_the_history_of_a_case_is_its_own(w):  # noqa: F811
    db, cl, pid = w["db"], w["client"], w["pid"]
    _login(cl, "adq_analyst")
    base = f"/api/v1/projects/{pid}/decisions"
    ids = [_post(cl, base, json={"title": t}).json()["id"] for t in ("Alpha matter", "Beta matter")]
    for i in ids:
        _post(cl, f"{base}/{i}/transition", json={"to_status": "abandoned", "reason": f"reason-of-{i}"})
    text = cl.get(f"/projects/{pid}/decisions/{ids[0]}").text
    assert f"reason-of-{ids[0]}" in text and f"reason-of-{ids[1]}" not in text


def test_every_profile_keeps_its_menu_and_a_reader_meets_no_closed_door(w):  # noqa: F811
    db, cl, pid = w["db"], w["client"], w["pid"]
    reader = _user(db, "adq_reader2", "Rita")
    _member(db, pid, reader, "viewer")
    _login(cl, "adq_reader2")
    assert cl.get(f"/projects/{pid}", follow_redirects=False).headers["location"] == f"/projects/{pid}/excom"
    home = cl.get(f"/projects/{pid}?overview=1").text
    assert f"/projects/{pid}/settings" not in home.split('id="project-sidebar"')[1].split("</aside>")[0]
    assert f'href="/projects/{pid}/decisions/quality" class="quick-tile"' not in home and "api-usage-widget" not in home
    assert 'href="/projects/new"' not in cl.get("/projects/").text
    assert cl.get("/projects/new", follow_redirects=False).headers["location"] == "/projects/"
    assert _post(cl, "/projects/new", {"name": "Mine"}).status_code == 403
    for page in ("?overview=1", "/excom", "/dc-dashboard", "/decisions", "/readiness"):
        text = cl.get(f"/projects/{pid}{page}").text
        assert "Published cadenced reviews" in text and ">Reader</span>" in text, page


def test_a_case_sent_back_is_proposed_again_without_touching_its_status(w):  # noqa: F811
    db, cl, pid = w["db"], w["client"], w["pid"]
    c, options = _ready_for_the_cdo(w)
    val.validate_case(db, c.id, w["cdo"].id, "request_rework", "Compare again")
    db.commit()
    assert c.status == "qualified"
    _login(cl, "adq_analyst")
    page = f"/projects/{pid}/decisions/{c.id}/evaluation"
    assert 'value="propose"' in cl.get(page).text
    r = _post(cl, page, {"do": "propose", "option_id": options[0].id})
    assert "notice" in r.headers["location"], r.headers["location"]
    db.expire_all()
    assert c.status == "options_ready" and sel.selected_option(db, c.id).id == options[0].id


def test_more_options_are_asked_from_the_page_of_the_options(w):  # noqa: F811
    db, cl, pid = w["db"], w["client"], w["pid"]
    c, options = _generated(w)
    _login(cl, "adq_analyst")
    r = _post(cl, f"/projects/{pid}/decisions/{c.id}/evaluation", {"do": "generate"})
    assert "notice" in r.headers["location"]
    db.expire_all()
    assert db.query(DecisionOption).filter_by(case_id=c.id).count() > len(options)


def test_a_drift_is_answered_on_the_page_of_the_consequences(w):  # noqa: F811
    db, cl, pid = w["db"], w["client"], w["pid"]
    c = _signed(w)[0]
    proj = db.query(ConsequenceProjection).filter_by(case_id=c.id).one()
    ev = cons.raise_drift(db, proj, "discovery", "high", "assumption", "B", "B needs A")
    db.commit()
    _login(cl, "adq_analyst")
    page = f"/projects/{pid}/decisions/{c.id}/commitment"
    text = cl.get(page).text
    assert 'name="drift_id"' in text and "Approved on" in text              # signed consequences are not a draft
    assert "error" in _post(cl, page, {"do": "assessed", "drift_id": ev.id}).headers["location"]
    for do in ("assessed", "learn", "evaluate", "resolved"):
        r = _post(cl, page, {"do": do, "drift_id": ev.id, "cause": "Nobody asked the billing team", "action": "Ask"})
        assert "notice" in r.headers["location"], (do, r.headers["location"])
    db.expire_all()
    assert (ev.status, ev.root_cause, ev.re_evaluation_triggered) == ("resolved", "Nobody asked the billing team", True)
    assert "error" in _post(cl, page, {"do": "resolved", "drift_id": 999999, "cause": "x"}).headers["location"]


def test_the_case_page_no_longer_repeats_the_two_other_pages(w):  # noqa: F811
    cl, pid = w["client"], w["pid"]
    c, _ = _generated(w)
    _login(cl, "adq_analyst")
    text = cl.get(f"/projects/{pid}/decisions/{c.id}").text
    assert not [t for t in ("tab-options", "tab-projection", "tab-drift", "loadDrift", "loadProjection") if t in text]
    assert 'id="tab-execution"' in text and 'id="tab-history"' in text
