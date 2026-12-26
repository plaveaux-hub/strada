"""V75-4 — anchor check (SPEC-native-dc-review §7): the nature and intent of a signal against the specification of
its DC anchor, never its name. People signals are decided without the LLM (a role, the DC's own work, another DC's
label, a team); Data / Process / System signals go to the judge only when another DC ranks above the anchor. Nothing
is re-anchored automatically: the analyst moves the signal or keeps the anchor."""
import json

import pytest

from core import auth
from core.models import DCMapping, DCNative, DOMNode, Signal, SignalAnchorCheck, SignalDCTarget
from core.models.dom import DOMSection, DOMSectionItem
from packages.documents.services import anchor_check_service as acs
from packages.integration.tests.test_temporality import _world

RET, MDM, INC, PORT = "ACT.L2.1.L3.1", "ACT.L2.1.L3.2", "ACT.L2.1.L3.3", "ACT.L2.1.L3.4"
X = {"X-Requested-With": "XMLHttpRequest"}

SPECS = {
    RET: ("Data Retention, Archival & Deletion", {
        1: ["Keeps records for the legally required period, archives them and deletes them at the end of their "
            "retention schedule."],
        7: ["IN-SCOPE: retention schedules, archival tiers, legal hold, deletion certificates.",
            "OUT-OF-SCOPE: identifiers of employees, master records, workforce retention."],
        9: ["Records Manager — owns the retention schedule", "Archivist Lead — runs archival tiers"],
        10: ["Apply retention schedules", "Certify deletion of expired records"]}),
    MDM: ("Master & Reference Data Management", {
        1: ["Maintains one golden record per business entity and reconciles identifiers across systems."],
        7: ["IN-SCOPE: cross-system identifiers including Employee and supplier identifiers, golden records, "
            "survivorship rules.", "OUT-OF-SCOPE: archival and deletion."],
        9: ["Master Data Steward — curates golden records"],
        10: ["Reconcile duplicate identifiers", "Publish golden records"]}),
    INC: ("Pipeline Breakage Response", {
        1: ["Detects, triages and resolves data incidents such as broken pipelines and corrupted loads."],
        7: ["IN-SCOPE: incident tickets, root cause analysis, post-mortems."],
        9: ["Incident Commander — leads data incident triage"],
        10: ["Triage data incidents", "Run post-mortems"]}),
    PORT: ("Portfolio Management & Demand Prioritization", {
        1: ["Evaluates and sequences investment requests by strategic value."],
        7: ["IN-SCOPE: demand intake, portfolio boards."],
        9: ["Portfolio Board Chair — arbitrates demand"],
        10: ["Score demand requests", "Sequence the investment portfolio"]}),
}


@pytest.fixture
def w(client, db_session, monkeypatch):
    monkeypatch.setattr(acs, "_active_model", lambda db: None)      # lexical retrieval, with or without a local model
    db_session.expire_all()          # the app's start-up taxonomy sync may have removed nodes of earlier tests
    for dom_id, (label, sections) in SPECS.items():
        if db_session.query(DOMNode).filter(DOMNode.id == dom_id).first() is None:
            db_session.query(DOMSection).filter(DOMSection.dom_node_id == dom_id).delete()
            db_session.add(DOMNode(id=dom_id, level="l3_sub_capability", label_en=label, label_fr=label,
                                   definition_en=sections[1][0]))
            db_session.flush()
            for number, items in sections.items():
                sec = DOMSection(dom_node_id=dom_id, section_number=number, section_label=f"S{number}")
                db_session.add(sec)
                db_session.flush()
                for i, text in enumerate(items):
                    db_session.add(DOMSectionItem(section_id=sec.id, item_order=i, item_text=text))
    db_session.commit()
    p, passage, run, admin = _world(db_session, "Anchor check")
    return {"p": p, "pid": p.id, "passage": passage, "run": run, "admin": admin}


def _sig(db, w, dimension, anchor, description, name="", **kw):
    kw.setdefault("status", "proposed")
    s = Signal(project_id=w["pid"], analysis_run_id=w["run"].id, source_passage_id=w["passage"].id,
               ppsd_dimension=dimension, dc_anchor_id=anchor, description=description, proposed_name=name, **kw)
    db.add(s)
    db.commit()
    return s


@pytest.fixture
def no_llm(monkeypatch):
    def _fail(*a, **k):
        raise AssertionError("the LLM must not be called")
    monkeypatch.setattr(acs, "_ask", _fail)


# ── People: no LLM ─────────────────────────────────────────────────────────────────────────────────────────

def test_staff_retention_is_not_data_retention(db_session, w, no_llm):
    """Run #21, signal 775: a staffing gap names no work — DC to identify, never a move to data retention."""
    s = _sig(db_session, w, "people", PORT, "The departure of two data professionals and an alert on retention "
             "indicate a critical staffing gap in the data function.", "Data Talent Acquisition & Retention")
    r = acs.check_signal(acs.Context(db_session, w["pid"]), s)
    assert r["verdict"] == "to_identify" and r["candidates"] == []


def test_a_role_of_the_anchor_confirms_it(db_session, w, no_llm):
    s = _sig(db_session, w, "people", MDM, "Two master data stewards left; golden records are no longer curated.")
    r = acs.check_signal(acs.Context(db_session, w["pid"]), s)
    assert r["verdict"] == "confirmed" and "master data steward" in r["reason"]


def test_another_dcs_work_named_in_the_text_points_to_it(db_session, w, no_llm):
    """Run #21, signals 672 / 752: named after a DC, anchored to another."""
    s = _sig(db_session, w, "people", RET, "The departure of the engineers puts pipeline breakage response at risk.")
    r = acs.check_signal(acs.Context(db_session, w["pid"]), s)
    assert r["verdict"] == "to_check" and r["candidates"][0]["id"] == INC
    assert "Pipeline Breakage Response" in r["reason"]


def test_a_team_that_runs_a_native_points_to_it(db_session, w, no_llm):
    from core.models.citizenship.org_units import OrgUnit
    ou = OrgUnit(project_id=w["pid"], name="Golden Record Squad")
    db_session.add(ou)
    db_session.flush()
    n = DCNative(project_id=w["pid"], name="Employee master", owner_ou_id=ou.id)
    db_session.add(n)
    db_session.flush()
    db_session.add(DCMapping(project_id=w["pid"], native_id=n.id, dom_dc_id=MDM, ou_name="Employee master"))
    db_session.commit()
    s = _sig(db_session, w, "people", RET, "The Golden Record Squad lost its lead engineer.")
    r = acs.check_signal(acs.Context(db_session, w["pid"]), s)
    assert r["verdict"] == "to_check" and r["candidates"][0] == {"id": f"n:{n.id}", "label": "Employee master",
                                                                 "section": ""}
    assert MDM in [c["id"] for c in r["candidates"]]


# ── Data / Process / System: retrieval, then the judge ─────────────────────────────────────────────────────

def test_an_anchor_that_ranks_first_is_confirmed_without_the_llm(db_session, w, no_llm):
    s = _sig(db_session, w, "process", INC, "Data incidents on broken pipelines are triaged without post-mortems "
             "or root cause analysis.", "Incident triage")
    r = acs.check_signal(acs.Context(db_session, w["pid"]), s)
    assert r["verdict"] == "confirmed" and r["method"] == "lexical"


def test_the_judge_flags_a_better_fitting_anchor_quoting_its_section(db_session, w, monkeypatch):
    """Run #21, signal 779: fragmented HR identifiers anchored to retention; S7 of master data covers them."""
    seen = {}

    def _judge(db, sig, candidates, caps):
        seen["candidates"] = candidates
        return {"best": MDM, "section": "S7", "reason": "S7 covers cross-system Employee identifiers"}
    monkeypatch.setattr(acs, "judge", _judge)
    s = _sig(db_session, w, "data", RET, "Employee identifiers are fragmented across HR systems; duplicate "
             "identifiers cannot be reconciled.", "HR identifiers")
    r = acs.check_signal(acs.Context(db_session, w["pid"]), s)
    assert MDM in seen["candidates"] and RET in seen["candidates"]
    assert r["verdict"] == "to_check" and r["candidates"][0] == {"id": MDM, "label": SPECS[MDM][0], "section": "S7"}
    assert r["reason"].startswith("S7 of Master & Reference Data Management")


def test_a_judge_answer_outside_the_candidates_is_no_proposal(db_session, w, monkeypatch):
    monkeypatch.setattr(acs, "_ask", lambda *a, **k: {"best": "INVENTED.L9", "section": "S1", "reason": "x"})
    s = _sig(db_session, w, "data", PORT, "Employee identifiers are fragmented across HR systems.")
    assert acs.check_signal(acs.Context(db_session, w["pid"]), s)["verdict"] == "undecided"


def test_the_llm_calls_of_a_run_are_capped(db_session, w, monkeypatch):
    monkeypatch.setattr(acs, "judge", lambda *a, **k: {"best": "none"})
    ctx = acs.Context(db_session, w["pid"])
    ctx.judged = acs.MAX_JUDGED_PER_RUN
    s = _sig(db_session, w, "data", PORT, "Employee identifiers are fragmented across HR systems.")
    r = acs.check_signal(ctx, s)
    assert r["verdict"] == "undecided" and "budget" in r["reason"]


# ── The run ────────────────────────────────────────────────────────────────────────────────────────────────

def test_check_run_stores_flags_and_feeds_the_new_dc_candidates(db_session, w, monkeypatch):
    monkeypatch.setattr(acs, "judge", lambda *a, **k: {"best": "none"})
    flagged = _sig(db_session, w, "people", PORT, "A data professional left the data function.")
    new_dc = _sig(db_session, w, "process", None, "Broken pipelines and corrupted loads are triaged by hand, "
                  "with no post-mortem.", "Pipeline breakdown handling", target_level="DC", action_type="create",
                  dc_candidates=json.dumps([PORT]))
    lever = _sig(db_session, w, None, PORT, "Budget cut", lever="budget")
    native = _sig(db_session, w, "people", PORT, "Staff left.")
    db_session.add(SignalDCTarget(signal_id=native.id, target_type="native", target_id="1"))
    validated = _sig(db_session, w, "people", PORT, "Staff left.", status="validated")
    db_session.commit()
    counts = acs.check_run(db_session, w["pid"], w["run"].id)
    db_session.commit()
    assert counts["to_identify"] == 1 and counts["candidates"] == 1
    rows = {r.signal_id: r for r in db_session.query(SignalAnchorCheck).all()}
    assert flagged.id in rows and rows[flagged.id].verdict == "to_identify" and rows[flagged.id].anchor_id == PORT
    assert not {lever.id, native.id, validated.id, new_dc.id} & set(rows)
    cands = json.loads(db_session.get(Signal, new_dc.id).dc_candidates)
    assert cands[0] == INC and PORT in cands and len(cands) <= 5      # Data Incident Management now suggested


# ── Review: keep or re-anchor ──────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def flagged(db_session, w):
    s = _sig(db_session, w, "people", RET, "The departure of the engineers puts pipeline breakage response at risk.")
    acs.check_run(db_session, w["pid"], w["run"].id)
    db_session.commit()
    return s


def test_the_review_shows_the_flag_and_the_candidates(auth_client, db_session, w, flagged):
    page = auth_client.get(f"/projects/{w['pid']}/documents/analysis/{w['run'].id}/review").text
    assert 'data-anchor-check="to_check"' in page and "Anchor to check" in page
    assert f'name="anchor_ids" value="{INC}"' in page and f"Keep {RET}" in page
    assert "1 anchor to check" in page and "/anchor-check\"" in page


def test_keeping_the_anchor_closes_the_flag(auth_client, db_session, w, flagged):
    tok = auth_client.cookies.get("csrf_token")
    r = auth_client.post(f"/projects/{w['pid']}/documents/signals/{flagged.id}/anchor-check/keep",
                         data={"_csrf_token": tok}, headers={"X-CSRF-Token": tok, **X})
    assert r.status_code == 200 and r.json()["ok"]
    db_session.expire_all()
    row = db_session.query(SignalAnchorCheck).filter_by(signal_id=flagged.id).one()
    assert row.resolution == "kept" and row.resolved_by is not None
    assert acs.open_checks(db_session, [flagged.id]) == {}
    assert db_session.get(Signal, flagged.id).dc_anchor_id == RET


def test_re_anchoring_closes_the_flag(auth_client, db_session, w, flagged):
    tok = auth_client.cookies.get("csrf_token")
    r = auth_client.post(f"/projects/{w['pid']}/documents/signals/{flagged.id}/re-anchor",
                         data={"_csrf_token": tok, "anchor_ids": INC}, headers={"X-CSRF-Token": tok, **X})
    assert r.status_code == 200, r.text
    db_session.expire_all()
    assert db_session.get(Signal, flagged.id).dc_anchor_id == INC
    assert db_session.query(SignalAnchorCheck).filter_by(signal_id=flagged.id).one().resolution == "re_anchored"
    assert acs.project_flags(db_session, w["pid"])[1] == 0


def test_the_vocabulary_work_lists_the_flags(auth_client, db_session, w, flagged):
    rows, total = acs.project_flags(db_session, w["pid"])
    assert total == 1 and rows[0]["candidates"][0]["id"] == INC
    page = auth_client.get(f"/projects/{w['pid']}/vocabulary-work").text
    assert "Anchors to check" in page and f"/signals/{flagged.id}/anchor-check/keep" in page


def test_a_check_can_be_started_from_the_review(auth_client, db_session, w, monkeypatch):
    calls = []
    monkeypatch.setattr(acs, "check_run_safely", lambda db, pid, rid: calls.append((pid, rid)) or {})
    tok = auth_client.cookies.get("csrf_token")
    r = auth_client.post(f"/projects/{w['pid']}/documents/analysis/{w['run'].id}/anchor-check",
                         data={"_csrf_token": tok}, headers={"X-CSRF-Token": tok}, follow_redirects=False)
    assert r.status_code == 303 and "anchor_check=started" in r.headers["location"]
    import time
    for _ in range(50):
        if calls:
            break
        time.sleep(0.02)
    assert calls == [(w["pid"], w["run"].id)]


def test_the_guard_opens_the_check_to_semantic_engineers(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(auth, "get_project_role", lambda db, u, p: "semantic_engineer")
    monkeypatch.setattr(auth, "_project_exists", lambda db, p: True)
    u = SimpleNamespace(role="semantic_engineer")
    for ok in ("/projects/1/documents/signals/5/anchor-check/keep", "/projects/1/documents/analysis/3/anchor-check"):
        assert auth.project_route_guard(None, u, "POST", ok) is None, ok


# ── Hand-over: a run is aligned before it is arbitrated ────────────────────────────────────────────────────

def test_a_run_is_to_align_until_its_flags_and_new_dc_proposals_are_settled(auth_client, db_session, w, flagged):
    from packages.documents.services import analyst_service, semantic_service
    rid = w["run"].id
    a = acs.alignment_by_run(db_session, w["pid"])[rid]
    assert (a["state"], a["flags"], a["new_dc"], a["to_align"]) == ("to_align", 1, 0, {flagged.id})
    new_dc = _sig(db_session, w, "process", None, "Pipelines break", "Pipeline care", target_level="DC",
                  action_type="create")
    assert acs.alignment_by_run(db_session, w["pid"])[rid]["left"] == 2
    box = analyst_service.inbox(db_session, w["pid"])
    assert box["alignment"][0]["state"] == "to_align"
    assert {s["id"] for s in box["signals"] if s["to_align"]} == {flagged.id, new_dc.id}
    assert [r["id"] for r in semantic_service.work(db_session, w["pid"])["runs"]] == [rid]
    page = auth_client.get(f"/projects/{w['pid']}/vocabulary-work").text
    assert "Runs to align before arbitration" in page
    acs.resolve(db_session, flagged.id, "kept", None)
    new_dc.dc_anchor_id, new_dc.action_type = INC, "enrich"
    db_session.commit()
    assert acs.alignment_by_run(db_session, w["pid"])[rid]["state"] in ("aligned", "not_checked")


def test_a_run_never_checked_is_not_called_aligned(db_session, w):
    _sig(db_session, w, "data", PORT, "Employee identifiers are fragmented.")
    assert acs.alignment_by_run(db_session, w["pid"])[w["run"].id]["state"] == "not_checked"
