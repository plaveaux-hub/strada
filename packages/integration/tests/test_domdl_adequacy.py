"""25 December 2026 — DOM-DL adequacy (REVIEW-dom-dl-adequacy-2026-12-25): options from a library, evaluation on facts,
signature at the right level, consequences approved with it, drift once, contingency."""
import json
from datetime import timedelta

import pytest

from core.models import (
    AIPolicyProfile, AnalysisRun, DCRelationRefinement, DCStateIndicator, DecisionCase, DecisionOption, DOMActivation, DOMNode,
    DriftEvent, LeverActionTemplate, Project, ProjectEdge, ProjectMember, ProjectNode, Signal, Stakeholder,
)
from core.timeutil import utcnow
from packages.decisions.services import action_library_service as lib
from packages.decisions.services import case_preparation_service as prep
from packages.decisions.services import consequence_service as cons
from packages.decisions.services import contingency_service as cont
from packages.decisions.services import evaluation_service as ev
from packages.decisions.services import option_generator_service as gen
from packages.decisions.services import propagation_service as prop
from packages.decisions.services import selection_service as sel
from packages.decisions.services import validation_service as val
from packages.decisions.services.ai_policy_service import create_or_revise_profile
from packages.decisions.services.auto_triage_service import apply_answers, compute_auto_triage, refresh_triage, set_level
from packages.integration.tests.test_semantic_journey import _login, _post
from packages.integration.tests.test_setup_and_cdo import _member, _user

A, B_, C_ = "ADQ.L2.1.L3.A", "ADQ.L2.1.L3.B", "ADQ.L2.1.L3.C"


@pytest.fixture
def w(client, db_session):
    db = db_session
    for i in (A, B_, C_):
        if db.get(DOMNode, i) is None:
            db.add(DOMNode(id=i, level="l3_sub_capability", label_en=i[-1], label_fr=i[-1]))
    p = Project(name="Adequacy")
    db.add(p)
    db.commit()
    analyst, cdo = _user(db, "adq_analyst", "Ana", "analyst"), _user(db, "adq_cdo", "Chloe", "analyst")
    _member(db, p.id, analyst, "analyst")
    _member(db, p.id, cdo, "analyst", cdo=True)
    for i in (A, B_, C_):
        db.add(DOMActivation(project_id=p.id, dom_node_id=i, active=True))
    bp = ProjectNode(project_id=p.id, level="business_process", name="Billing", status="validated")
    db.add(bp)
    db.flush()
    db.add(ProjectEdge(project_id=p.id, matrix_type="ICT", source_type="project_node", source_id=str(bp.id),
                       target_type="dom_node", target_id=A, impact="critical"))
    run = AnalysisRun(project_id=p.id, status="completed", launched_by=analyst.id, run_number=1)
    db.add(run)
    db.flush()
    s = Signal(project_id=p.id, analysis_run_id=run.id, description="Duplicate customers in the billing file", signal_class="fact",
               ppsd_dimension="data", direction="degradation", intensity="strong", dc_anchor_id=A, status="validated")
    db.add(s)
    db.commit()
    return {"db": db, "p": p, "pid": p.id, "analyst": analyst, "cdo": cdo, "signal": s, "client": client}


def _case(w, status="qualified"):
    c = DecisionCase(project_id=w["pid"], title="Duplicate customers", signal_id=w["signal"].id, status=status,
                     created_by=w["analyst"].id, owner_id=w["analyst"].id)
    w["db"].add(c)
    w["db"].commit()
    return c


def _generated(w):
    c = _case(w)
    gen.generate_options(w["db"], c.id, w["analyst"].id)
    w["db"].commit()
    return c, _options(w, c)


def _options(w, c):
    return w["db"].query(DecisionOption).filter(DecisionOption.case_id == c.id, DecisionOption.status.notin_(
        ["rejected", "no_option"])).order_by(DecisionOption.id).all()


def _assess_all(w, o, value=0.75):
    for name in ev.CRITERIA:
        ev.assess(w["db"], o, name, 1 if name in ev.ELIGIBILITY else value, "checked", w["analyst"])
    w["db"].flush()
    ev.rerun_case(w["db"], o.case_id, w["analyst"].id)


def _relation(w, source, target, weight=5, kind="depends_on"):
    w["db"].add(DCRelationRefinement(project_id=w["pid"], source_dc_id=source, target_dc_id=target, relation_type=kind,
                                     weight=weight, status="accepted", why="test", origin="analyst"))
    w["db"].commit()


# ── library and generation ───────────────────────────────────────────────────

def test_a_new_project_gets_a_library_and_different_options_each_time(w):
    db = w["db"]
    c, first = _generated(w)
    assert db.query(LeverActionTemplate).filter_by(project_id=w["pid"]).count() == sum(map(len, lib.STARTER.values()))
    assert len(first) == 4 and c.status == "options_ready" and not c.no_option_detected
    assert all("Data" in {a.lever_name for a in o.lever_actions} for o in first)    # the signal is about data
    again = gen.generate_options(db, c.id, w["analyst"].id)
    assert again.options_created == 4
    sets = [frozenset(a.template_id for a in o.lever_actions) for o in _options(w, c)]
    assert len(sets) == len(set(sets)) == 8


def test_the_library_is_edited_imported_and_never_rewrites_an_option(w):
    db = w["db"]
    _c, options = _generated(w)
    action = options[0].lever_actions[0]
    before = action.effort_days
    lib.save_action(db, w["pid"], {"lever": action.lever_name, "label": action.template.label, "effort_days": "99",
                                   "reversible": False}, w["analyst"].id, template_id=action.template_id)
    db.commit()
    assert action.effort_days == before and ev.effort_of(options[0]) < 99
    text = lib.export_csv(db, w["pid"])
    assert text.splitlines()[0].startswith("lever;category;label")
    out = lib.import_csv(db, w["pid"], "lever;label;effort_days\nData;My own action;4,5\nNope;x;1\n", w["analyst"].id)
    assert out["saved"] == 1 and "line 3" in out["errors"][0]
    assert db.query(LeverActionTemplate).filter_by(project_id=w["pid"], label="My own action").one().effort_days == 4.5


def test_an_option_is_written_by_hand(w):
    c, _ = _generated(w)
    o = sel.write_option(w["db"], c, {"title": "Mine", "variant": "short", "features": ["One view"], "actions": [
        {"lever": "Data", "label": "Merge by hand", "effort_days": "3", "cost": "100", "reversible": False}]},
        w["analyst"].id)
    ev.rerun_case(w["db"], c.id, w["analyst"].id)
    assert ev.effort_of(o) == 3 and ev.cost_of(o) == 100 and o.reversibility_score == 0.5 and not o.auto_generated
    with pytest.raises(ValueError, match="at least one action"):
        sel.write_option(w["db"], c, {"title": "Empty"}, w["analyst"].id)


# ── evaluation ───────────────────────────────────────────────────────────────

def test_a_criterion_nobody_knows_has_no_value_and_the_option_is_not_sufficient(w):
    c, options = _generated(w)
    o = options[0]
    found = ev.of(o)
    assert found["compliance_ok"]["basis"] == "not_assessed" and found["compliance_ok"]["value"] is None
    assert found["strategic_criticality_ok"]["basis"] == "derived" and found["dependencies_bound"]["value"] == 1.0
    assert o.feasibility.budget_available is None and not sel.is_sufficient(w["db"], o)
    assert c.no_option_detected is False                      # an open question is not a "no option"


def test_facts_are_used_and_a_person_comes_first(w):
    db = w["db"]
    _relation(w, A, B_)                                       # A depends on B
    db.add(DCStateIndicator(project_id=w["pid"], dc_anchor_id=B_, dimension="ppsd", ppsd_sub="data",
                            current_value="not_met"))
    db.add(DCStateIndicator(project_id=w["pid"], dc_anchor_id=A, dimension="budget", current_value="partial"))
    lib.set_means(db, w["pid"], w["analyst"].id, capacity_days="10")
    db.commit()
    _c, options = _generated(w)
    o = options[0]
    found = ev.of(o)
    assert found["dependencies_bound"]["value"] == 0 and o.status == "infeasible"
    assert found["budget_available"]["value"] == 0.5
    assert found["effort_absorbable"]["value"] == round(min(1, 10 / ev.effort_of(o)), 3)
    ev.assess(db, o, "dependencies_bound", "0.5", "B is replaced for this case", w["analyst"])
    ev.rerun_case(db, o.case_id, w["analyst"].id)
    assert ev.of(o)["dependencies_bound"]["basis"] == "assessed" and o.status == "feasible"
    with pytest.raises(ValueError, match="Say why"):
        ev.assess(db, o, "compliance_ok", 0, "", w["analyst"])


def test_a_refused_eligibility_eliminates_and_a_condition_does_not(w):
    _c, options = _generated(w)
    a, b = options[:2]
    ev.assess(w["db"], a, "compliance_ok", 0, "forbidden by the GDPR", w["analyst"])
    ev.assess(w["db"], b, "risk_tolerance_ok", 0.5, "if the CISO agrees", w["analyst"])
    ev.rerun_case(w["db"], a.case_id, w["analyst"].id)
    assert a.status == "ineligible" and b.status == "feasible" and b.eligibility.result == "conditioned"
    assert "CISO" in b.eligibility.conditions


def test_a_risk_signal_no_longer_makes_every_option_ineligible(w):
    w["signal"].motivation = "risk"
    w["db"].commit()
    _c, options = _generated(w)
    assert all(o.status == "feasible" for o in options)


def test_ai_speeds_up_the_authorised_effort_only(w):
    db = w["db"]
    lib.set_means(db, w["pid"], w["analyst"].id, capacity_days="10")
    c = _case(w)
    o = sel.write_option(db, c, {"title": "AI", "actions": [{"lever": "Data", "label": "x", "effort_days": 20}]},
                         w["analyst"].id)
    o.lever_actions[0].ai_ability = "acceleration"
    ev.rerun_case(db, c.id, w["analyst"].id)
    assert ev.of(o)["effort_absorbable"]["value"] == 0.5                       # no policy: AI counts for nothing
    kw = dict(project_id=w["pid"], authorized_by_user_id=w["cdo"].id, authorized_by_name="Chloe",
              deployability_threshold=0.5)
    profile = create_or_revise_profile(db, global_multiplier=1.4, **kw)
    assert ev.of(o)["effort_absorbable"]["value"] == 0.7 and o.feasibility.effort_absorbable == 0.7
    assert o.id in profile.options_needing_review
    create_or_revise_profile(db, global_multiplier=1.4, component_deployability={"data": 0}, **kw)
    assert ev.of(o)["effort_absorbable"]["value"] == 0.5 and "excluded" in ev.of(o)["ai"]["conditions"][0]
    assert db.query(AIPolicyProfile).filter_by(project_id=w["pid"], is_active=True).count() == 1


# ── cascade and triage ───────────────────────────────────────────────────────

def test_the_cascade_follows_the_strong_typed_relations_only(w):
    _relation(w, B_, A)                                       # B depends on A: a trouble of A reaches B
    _relation(w, C_, A, weight=2)                             # too weak
    c = _case(w)
    assert [d["dc"] for d in prop.dependents(w["db"], w["pid"], [A])] == [B_]
    assert prep.prepare_case(w["db"], c, w["analyst"].id) == []
    assert set(prop.tree_dcs(w["db"], c)) == {A, B_}
    t = compute_auto_triage(w["db"], c.id)
    assert t.affected_capabilities_count == 2                 # capabilities; the process is evidence only
    assert any("process" in e for e in t.evidence["affected_capabilities_count"])
    assert c.status == "options_ready" and c.brief and json.loads(c.brief.sections)["candidate_options"]


def test_only_the_cdo_goes_under_the_computed_level(w):
    db = w["db"]
    db.add(DCStateIndicator(project_id=w["pid"], dc_anchor_id=A, dimension="budget", current_value="unfunded"))
    c = _case(w)
    refresh_triage(db, c, w["analyst"].id)
    assert c.impact_triage.authority_level == "level_2"
    with pytest.raises(PermissionError):
        set_level(db, c, "level_1", "small", w["analyst"])
    t = apply_answers(db, c, w["analyst"], {"has_budget_consequence": False})
    assert t.authority_level == "level_2" and "only the CDO" in t.justification
    assert set_level(db, c, "level_3", "sensitive", w["analyst"]).authority_level == "level_3"
    assert set_level(db, c, "level_1", "local", w["cdo"]).authority_level == "level_1"
    refresh_triage(db, c, w["analyst"].id)
    assert c.impact_triage.authority_level == "level_1" and c.impact_triage.computed_level == "level_2"


# ── choice and signature ─────────────────────────────────────────────────────

def test_a_choice_is_a_proposal_and_the_signature_decides(w):
    db = w["db"]
    c, options = _generated(w)
    sel.select_option(db, c, options[0], w["analyst"].id)
    sel.select_option(db, c, options[1], w["analyst"].id)
    assert c.status == "options_ready" and [o.status for o in options[:2]] == ["feasible", "selected"]
    proj = db.query(cons.ConsequenceProjection).filter_by(case_id=c.id).one()
    assert not proj.is_active and proj.approved_at is None
    db.commit()
    with pytest.raises(ValueError, match="Criteria nobody assessed"):
        val.validate_case(db, c.id, w["analyst"].id, "approve", "ok")
    db.rollback()
    _assess_all(w, options[1])
    r = val.validate_case(db, c.id, w["analyst"].id, "approve", "ok", authority_level="analyst")
    db.commit()
    assert r.new_case_status == "validated" and proj.is_active and proj.approved_by == w["analyst"].id
    assert options[1].status == "selected" and {o.status for o in options if o is not options[1]} == {"rejected"}
    assert c.hitl_validated_by == w["analyst"].id
    with pytest.raises(PermissionError, match="already validated"):
        val.validate_case(db, c.id, w["analyst"].id, "approve", "again")
    with pytest.raises(ValueError, match="approved with the decision"):
        cons.create_projection(db, c.id, w["analyst"].id, {})
    prep_brief = c.brief
    line = next(x for x in json.loads(prep_brief.sections)["candidate_options"] if x["id"] == options[1].id)
    assert prep_brief.status == "frozen" and line["not_assessed"] == [] and "proposed" in line["label"]   # figures of the day
    val.validate_case(db, c.id, w["analyst"].id, "reject", "a new fact")
    assert prep_brief.status != "frozen"
    assert c.status == "options_ready" and not proj.is_active and len(_options(w, c)) == 4


def test_declaring_a_lower_authority_does_not_lower_the_level(w):
    db = w["db"]
    c, options = _generated(w)
    sel.select_option(db, c, options[0], w["analyst"].id)
    _assess_all(w, options[0])
    set_level(db, c, "level_2", "touches the budget", w["analyst"])
    with pytest.raises(PermissionError):
        val.validate_case(db, c.id, w["analyst"].id, "approve", "ok", authority_level="analyst")
    assert val.validate_case(db, c.id, w["cdo"].id, "approve", "ok", authority_level="analyst").authority_level == "cdo"


def test_escalation_moves_the_level(w):
    c, options = _generated(w)
    sel.select_option(w["db"], c, options[0], w["analyst"].id)
    val.validate_case(w["db"], c.id, w["analyst"].id, "escalate", "too big for me")
    assert c.impact_triage.authority_level == "level_2"
    with pytest.raises(PermissionError):
        val.validate_case(w["db"], c.id, w["analyst"].id, "approve", "ok")


def test_an_irreversible_option_goes_to_level_3_and_needs_a_justification(w):
    db = w["db"]
    c, _ = _generated(w)
    o = sel.write_option(db, c, {"title": "No way back", "actions": [
        {"lever": "System", "label": "Switch off", "effort_days": 5, "reversible": False}]}, w["analyst"].id)
    c.impact_triage.reversibility_flag = False
    _assess_all(w, o)
    assert sel.is_irreversible(o)
    sel.select_option(db, c, o, w["analyst"].id)
    assert c.impact_triage.authority_level == "level_3"
    assert "irreversible" in [b["code"] for b in sel.signature_blockers(db, c)]
    o.reversibility_justification = "The supplier stops the service"
    assert sel.signature_blockers(db, c) == []


def test_no_sufficient_option_is_said_only_once_everything_is_assessed(w):
    db = w["db"]
    c, options = _generated(w)
    for o in options:
        _assess_all(w, o, 0.25)
    assert sel.refresh_no_option(db, c)
    refresh_triage(db, c, w["analyst"].id)
    assert c.impact_triage.authority_level == "level_3"
    s = json.loads(prep.write_brief(db, c, w["analyst"].id).sections)
    assert s["no_option"]["gap"] and s["no_option"]["ways_out"] and s["no_option"]["holding_back"]
    _assess_all(w, options[0], 0.75)
    assert not sel.refresh_no_option(db, c)
    refresh_triage(db, c, w["analyst"].id)
    assert c.impact_triage.authority_level != "level_3"


# ── consequences, drift, contingency ─────────────────────────────────────────

def _signed(w):
    c, options = _generated(w)
    o = options[0]
    _assess_all(w, o)
    sel.select_option(w["db"], c, o, w["analyst"].id)
    cont.save_resources(o, [{"type": "people", "label": "Steward"}, {"type": "data", "label": "File", "substitute": "Copy"}])
    w["db"].flush()
    ev.rerun_case(w["db"], c.id, w["analyst"].id)
    val.validate_case(w["db"], c.id, w["analyst"].id, "approve", "ok")
    w["db"].commit()
    return c, o, w["db"].query(cons.ConsequenceProjection).filter_by(case_id=c.id).one()


def test_a_drift_is_recorded_once_and_resolved_ones_can_come_back(w):
    db = w["db"]
    db.add(DCStateIndicator(project_id=w["pid"], dc_anchor_id=A, dimension="ppsd", ppsd_sub="data",
                            current_value="partially_met"))
    c, _o, proj = _signed(w)
    assert cons.check_drift(db, proj.id, None, {}) == []
    worse = {"capability_maturity": {A: {"data": "not_met"}}}
    assert len(cons.check_drift(db, proj.id, None, worse)) == 1          # worse than before: at once
    assert cons.check_drift(db, proj.id, None, worse) == []
    drift = db.query(DriftEvent).filter_by(case_id=c.id).one()
    cons.assess_drift(db, drift.id, w["analyst"].id, {"root_cause": "x", "new_status": "resolved"})
    assert len(cons.check_drift(db, proj.id, None, worse)) == 1


def test_milestones_consumption_and_tension_drift(w):
    db = w["db"]
    _c, _o, proj = _signed(w)
    late = (utcnow() - timedelta(days=50)).date().isoformat()
    plan = json.loads(proj.timeline)
    proj.timeline = json.dumps({**plan, "milestones": [{"label": "Pilot", "expected_date": late}]})
    kinds = {e.affected_dimension for e in cons.record_actuals(db, proj, {"effort_days": "9999"}, {})}
    assert kinds == {"timeline", "resource_consumption"}
    proj.timeline = json.dumps({**plan, "milestones": {"Pilot": {"expected_date": late}}})     # older form
    assert cons.check_drift(db, proj.id, None, {"timeline": {"Pilot": {"actual_date": late}}}) == []


def test_losing_a_resource_reopens_a_decision_that_no_longer_holds(w):
    db = w["db"]
    c, o, _proj = _signed(w)
    brief = prep.write_brief(db, c, w["analyst"].id)
    signed = brief.sections
    brief.freeze()
    db.commit()
    assert o.contingency_score == 0.5                          # the file has a substitute
    assert cont.lose(db, o, 1, "deleted", w["analyst"].id)["viable"]
    out = cont.lose(db, o, 0, "left the company", w["analyst"].id)
    db.commit()
    assert out == {"viable": False, "sufficient": False, "reopened": True}
    assert c.status == "options_ready" and o.status == "infeasible"
    assert db.query(DriftEvent).filter_by(case_id=c.id, drift_type="contextual").count() == 2
    kept = [a for a in json.loads(prep.write_brief(db, c, w["analyst"].id).source_artefacts) if a["type"] == "signed_brief"]
    assert len(kept) == 1 and kept[0]["sections"] == json.loads(signed)     # the signed text is never lost
    cont.restore(db, o, 0, w["analyst"].id)
    assert o.status == "feasible"


def test_the_sweep_sees_a_person_who_left(w):
    db = w["db"]
    c, o, _proj = _signed(w)
    s = Stakeholder(project_id=w["pid"], full_name="Paul", status="active")
    db.add(s)
    db.flush()
    rows = cont.resources(o)
    rows[0]["stakeholder_id"] = s.id
    cont.save_resources(o, rows)
    db.commit()
    assert cont.sweep(db) == 0
    s.status = "inactive"
    db.commit()
    assert cont.sweep(db) == 1 and cont.resources(o)[0]["lost"] and c.status == "options_ready"


# ── screens and API ──────────────────────────────────────────────────────────

def test_the_journey_through_the_screens(w):
    db, cl, pid = w["db"], w["client"], w["pid"]
    _login(cl, "adq_analyst")
    base, page = f"/api/v1/projects/{pid}/decisions", f"/projects/{pid}/decisions"
    r = _post(cl, base, json={"title": "Duplicates", "signal_id": w["signal"].id})
    cid = r.json()["id"]
    r = _post(cl, f"{base}/{cid}/transition", json={"to_status": "qualified"}).json()
    assert r["status"] == "options_ready" and r["not_prepared"] == []
    assert _post(cl, f"{base}/{cid}/transition", json={"to_status": "validated"}).status_code == 409
    for url in (f"{page}/action-library", f"{page}/{cid}/evaluation", f"{page}/{cid}/commitment", f"{page}/{cid}",
                f"{page}/{cid}/brief"):
        assert cl.get(url).status_code == 200, url
    oid = db.query(DecisionOption.id).filter_by(case_id=cid).order_by(DecisionOption.id).first()[0]
    form = {f"v_{c}": "1" for c in ev.CRITERIA} | {"option_id": oid, "do": "assess", "features": "One view\n", "share": "1"}
    assert "notice" in _post(cl, f"{page}/{cid}/evaluation", form).headers["location"]
    db.expire_all()
    others = db.query(DecisionOption).filter(DecisionOption.case_id == cid, DecisionOption.id != oid).all()
    assert all(ev.of(o)["compliance_ok"]["basis"] == "assessed" for o in others)
    r = _post(cl, f"{page}/{cid}/evaluation", {"option_id": oid, "do": "propose"})
    assert "/commitment" in r.headers["location"]
    text = cl.get(f"{page}/{cid}/commitment").text
    assert "Everything is ready" in text or "Executive Committee decides" in text
    r = _post(cl, f"{page}/{cid}/commitment", {"do": "plan", "dc": A, "projected": "met", "by": "2027-06-30",
                                               "milestones": "2027-03-01 Pilot", "horizon": "2027-06-30", "frequency": "7"})
    assert "notice" in r.headers["location"]
    bad = _post(cl, f"{page}/{cid}/commitment", {"do": "plan", "milestones": "soon Pilot"})
    assert "error" in bad.headers["location"]
    assert _post(cl, f"{base}/{cid}/tasks/seed", json={}).status_code == 409           # not signed yet
    r = _post(cl, f"{base}/{cid}/validate", json={"action": "approve", "reason": "ok"})
    assert r.json()["new_case_status"] == "validated", r.text
    db.expire_all()
    proj = db.query(cons.ConsequenceProjection).filter_by(case_id=cid).one()
    assert json.loads(proj.capability_maturity)[A] == {"before": "unknown", "projected": "met", "by": "2027-06-30",
                                                       "drift_threshold": 1}
    assert _post(cl, f"{base}/{cid}/tasks/seed", json={}).json()["created"]
    task = cl.get(f"{base}/{cid}/tasks").json()["items"][0]
    tok = cl.cookies.get("csrf_token")
    r = cl.patch(f"{base}/{cid}/tasks/{task['id']}", json={"status": "blocked", "blockage_reason": "no access"},
                 headers={"X-CSRF-Token": tok})
    assert r.json()["drift_event_id"]
    db.expire_all()
    assert db.query(DriftEvent).filter_by(case_id=cid).one().drift_type == "execution"
    assert db.get(DecisionCase, cid).downstream_action_id
    r = _post(cl, f"{page}/{cid}/commitment", {"do": "discovery", "description": "B needs A", "source": B_, "target": A,
                                               "relation_type": "depends_on", "weight": "4"})
    assert "proposed" in r.headers["location"]
    assert db.query(DCRelationRefinement).filter_by(project_id=pid, status="proposed").count() == 1


def test_a_reader_sees_the_pages_and_changes_nothing(w):
    db, cl, pid = w["db"], w["client"], w["pid"]
    c, options = _generated(w)
    reader = _user(db, "adq_reader", "Rita")
    _member(db, pid, reader, "viewer")
    _login(cl, "adq_reader")
    page = f"/projects/{pid}/decisions"
    text = cl.get(f"{page}/{c.id}/evaluation").text
    assert "Write an option yourself" not in text and 'value="propose"' not in text
    assert cl.get(f"{page}/action-library").status_code == 200
    for url, data in ((f"{page}/action-library", {"do": "means"}), (f"{page}/{c.id}/commitment", {"do": "plan"}),
                      (f"{page}/{c.id}/evaluation", {"do": "propose", "option_id": options[0].id})):
        assert _post(cl, url, data).status_code == 403
    assert db.query(ProjectMember).filter_by(project_id=pid, user_id=reader.id).one().role == "viewer"


def test_the_policy_scope_and_the_thresholds_are_set_on_screen(w):
    db, cl, pid = w["db"], w["client"], w["pid"]
    c, options = _generated(w)
    o = options[0]
    _assess_all(w, o, 0.5)
    db.commit()
    assert sel.is_sufficient(db, o)
    _login(cl, "adq_cdo")
    base = f"/api/v1/projects/{pid}/decisions/admin"
    key = "dom_dl.euf.sufficiency.budget_available"
    try:
        r = _post(cl, f"{base}/euf-settings", json={"settings": [{"key": key, "value": "0.6"}]})
        assert r.status_code == 200, r.text
        db.expire_all()
        assert not sel.is_sufficient(db, o)
    finally:
        _post(cl, f"{base}/euf-settings/reset", json={})
    r = _post(cl, f"{base}/ai-policy", json={"ai_posture": "moderate", "global_multiplier": 1.3, "revision_reason": "start",
                                             "component_deployability": {"Data": {"pending_days": "30"}, "system": 0,
                                                                         "people": "yes"}})
    assert r.json()["data"]["component_deployability"] == {"data": {"pending_days": 30}, "system": 0.0}
    text = cl.get(f"/projects/{pid}/decisions/admin/euf-settings-ui").text
    assert 'data-lever="budget"' in text and "nothing to learn from" in text and key in text


def test_a_case_is_reached_only_through_its_own_project(w):
    db, cl = w["db"], w["client"]
    c, options = _generated(w)
    other = Project(name="Elsewhere")
    db.add(other)
    db.commit()
    _member(db, other.id, w["analyst"], "analyst")
    _login(cl, "adq_analyst")
    wrong, right = (f"/api/v1/projects/{p}/decisions/{c.id}" for p in (other.id, w["pid"]))
    for path in ("/record", "/domdl-checks", "/tasks", f"/options/{options[0].id}/eligibility/preview"):
        assert cl.get(wrong + path).status_code == 404, path
    assert _post(cl, f"{wrong}/options/{options[0].id}/eligibility/apply", json={}).status_code == 404
    assert _post(cl, f"{right}/options/{options[0].id}/eligibility/apply", json={"overrides": "x"}).status_code == 400
    assert _post(cl, f"{right}/downstream-action", json={"task_id": 999999}).status_code == 400
