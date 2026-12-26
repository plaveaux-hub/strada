"""Times of a signal (decisions of 17 November 2026, see core/temporal.py).

* knowledge (loaded), statement (the document's date), validity (what the signal is about: an
  event or a period) and position (past / present / future, computed) are distinct;
* an undated signal cannot be validated nor enter the TIF; setting it aside is final and shows
  what rests on it first;
* a promise whose period is over becomes a tension when its realization relies on a DC, else it is
  proposed as "expired without effect";
* the TIF places signals and DC history on the organisation's timeline, not the loading order.
"""
from datetime import date, datetime, timedelta

import pytest

from core import temporal
from core.models import (
    DOMNode, AnalysisRun, CausalNode, CausalTree, ConsequenceProjection, DCRELink, DCStateHistory,
    DecisionCase, DocumentPassage, DriftEvent, Project, ProjectDocument, ProjectNode, Signal,
    SignalRevision, SignalTension, User,
)
from core.pipeline.signal_service import (
    NODE_DETECTION_USER_PROMPT, _doc_dating, extract_validity, signal_times,
)
from packages.documents.services import temporal_service as ts

X = {"X-Requested-With": "XMLHttpRequest"}


# ── core/temporal.py ─────────────────────────────────────────────────────────

def test_dates_keep_their_precision_and_become_intervals():
    assert temporal.period_bounds("2025") == (date(2025, 1, 1), date(2025, 12, 31), "year")
    assert temporal.period_bounds("2025-Q2") == (date(2025, 4, 1), date(2025, 6, 30), "quarter")
    assert temporal.period_bounds("2024-H2") == (date(2024, 7, 1), date(2024, 12, 31), "half")
    assert temporal.period_bounds("2024-02")[1] == date(2024, 2, 29)
    assert temporal.normalize("2025q3") == "2025-Q3" and temporal.normalize("2025-S1") == "2025-H1"
    assert temporal.normalize("2025-03-04T10:00:00") == "2025-03-04"
    for bad in ("", None, "soon", "2025-13", "2025-Q5", "25"):
        assert temporal.normalize(bad) is None
    assert temporal.interval("2026", "2023") == (date(2023, 1, 1), date(2026, 12, 31))   # swapped bounds
    assert temporal.label("2023", "2026") == "2023 → 2026" and temporal.label("2025-Q3", "2025-Q3") == "2025-Q3"
    assert temporal.label(None, "2026") == "→ 2026"


def test_position_is_computed_against_a_reference_day():
    ref = date(2026, 11, 17)
    assert temporal.position("2023", "2025", ref) == "past"
    assert temporal.position("2026-Q4", "2026-Q4", ref) == "present"
    assert temporal.position("2027", None, ref) == "future"
    assert temporal.position(None, None, ref) is None
    # the author's view ("planned" in 2023) differs from today's (past): the interval decides
    assert temporal.position("2025", "2025", ref) == "past"


# ── extraction: stated, else inherited from the document, else undated ─────

class _Doc:
    def __init__(self, document_date=None, coverage_start=None, coverage_end=None):
        self.document_date, self.coverage_start, self.coverage_end = document_date, coverage_start, coverage_end


def test_a_signal_takes_the_date_its_passage_states_else_its_document_period_else_none():
    doc = _Doc("2025-03", "2023", "2026")
    assert signal_times({"valid_from": "2024-Q3", "valid_to": None}, doc) == {
        "valid_from": "2024-Q3", "valid_to": None, "valid_source": "stated", "stated_on": "2025-03"}
    assert signal_times({}, doc) == {"valid_from": "2023", "valid_to": "2026",
                                     "valid_source": "document_coverage", "stated_on": "2025-03"}
    assert signal_times({}, _Doc("2025-03")) == {"valid_from": "2025-03", "valid_to": "2025-03",
                                                 "valid_source": "document_date", "stated_on": "2025-03"}
    assert signal_times({"valid_from": "next year"}, _Doc()) == {}          # undated
    assert extract_validity({"valid_from": "someday", "valid_to": "later"}) == {}


def test_the_prompt_tells_the_model_the_document_dating_and_not_to_copy_it():
    assert "{doc_dating}" in NODE_DETECTION_USER_PROMPT and "valid_from" in NODE_DETECTION_USER_PROMPT
    assert "never copy the" in NODE_DETECTION_USER_PROMPT
    assert _doc_dating(_Doc("2025-03", "2023", "2026")) == "written 2025-03, covers 2023 → 2026"
    assert _doc_dating(_Doc()) == "date unknown"


# ── world ────────────────────────────────────────────────────────────────────

def _dcs(db, n=1):
    """Real DC anchors of the DOM taxonomy (foreign keys are enforced)."""
    ids = [d.id for d in db.query(DOMNode).filter(DOMNode.level == "l2_capability").order_by(DOMNode.id).limit(n)]
    assert len(ids) == n
    return ids


def _world(db, name, **doc_dates):
    user = db.query(User).first()
    p = Project(name=name)
    db.add(p)
    db.commit()
    doc = ProjectDocument(project_id=p.id, uploaded_by=user.id, filename="plan.pdf", title="Plan", status="analysed",
                          **doc_dates)
    db.add(doc)
    db.commit()
    passage = DocumentPassage(document_id=doc.id, content="...", page_number=1)
    run = AnalysisRun(project_id=p.id, launched_by=user.id, run_number=1)
    db.add_all([passage, run])
    db.commit()
    return p, passage, run, user


def _signal(db, p, passage, run, **kw):
    kw.setdefault("description", "Data quality controls")
    kw.setdefault("status", "proposed")
    kw.setdefault("dc_anchor_id", _dcs(db)[0])
    sig = Signal(project_id=p.id, analysis_run_id=run.id, source_passage_id=passage.id,
                 ppsd_dimension="process", **kw)
    db.add(sig)
    db.commit()
    return sig


# ── an undated signal cannot be validated ────────────────────────────────────

def test_an_undated_signal_is_not_validated_until_dated(auth_client, db_session):
    p, passage, run, _ = _world(db_session, "Undated validation")
    sig = _signal(db_session, p, passage, run)
    url = f"/projects/{p.id}/documents/signals/{sig.id}/validate"

    r = auth_client.post(url, headers=X)
    assert r.status_code == 400 and r.json()["undated"] is True
    r = auth_client.post(url, follow_redirects=False)
    assert r.status_code == 303 and f"undated={sig.id}" in r.headers["location"]
    page = auth_client.get(r.headers["location"].split("#")[0], headers=X)
    assert "has no date" in page.text and "⚠ Undated" in page.text and '"openSetAside"' in page.text
    db_session.expire_all()
    assert db_session.get(Signal, sig.id).status == "proposed"

    r = auth_client.post(url, data={"valid_from": "nonsense"}, headers=X)
    assert r.status_code == 400
    r = auth_client.post(url, data={"valid_from": "2025-q3"}, headers=X)
    assert r.status_code in (200, 303)
    db_session.expire_all()
    sig = db_session.get(Signal, sig.id)
    assert (sig.status, sig.valid_from, sig.valid_to, sig.valid_source) == ("validated", "2025-Q3", "2025-Q3", "analyst")


def test_dating_a_validated_signal_is_journalled(auth_client, db_session):
    p, passage, run, _ = _world(db_session, "Re-dating", coverage_start="2023", coverage_end="2026")
    sig = _signal(db_session, p, passage, run, status="validated", valid_from="2023", valid_to="2026",
                  valid_source="document_coverage")
    r = auth_client.post(f"/projects/{p.id}/documents/signals/{sig.id}/validity",
                         data={"valid_from": "2024-03", "valid_to": ""}, headers={**X, "Accept": "application/json"})
    assert r.json() == {"ok": True, "valid_from": "2024-03", "valid_to": "2024-03", "label": "2024-03"}
    rev = db_session.query(SignalRevision).filter_by(signal_id=sig.id, field_changed="validity").one()
    assert (rev.old_value, rev.new_value) == ("2023 → 2026", "2024-03")
    r = auth_client.post(f"/projects/{p.id}/documents/signals/{sig.id}/validity",
                         data={"valid_from": "", "valid_to": ""}, headers={**X, "Accept": "application/json"})
    assert r.status_code == 400


# ── setting an undated signal aside: final, and knowingly ───────────────────

def test_setting_aside_shows_what_rests_on_the_signal_and_warns_the_cases(auth_client, db_session):
    p, passage, run, user = _world(db_session, "Set aside")
    sig = _signal(db_session, p, passage, run, status="validated", direction="degradation")
    other = _signal(db_session, p, passage, run, status="validated", direction="reinforcement",
                    valid_from="2025", valid_to="2025")
    dc = _dcs(db_session)[0]
    tension = SignalTension(project_id=p.id, signal_a_id=sig.id, signal_b_id=other.id, dc_anchor_id=dc,
                            status="active", severity="medium")
    case = DecisionCase(project_id=p.id, title="Fix data quality", signal_id=sig.id, status="monitoring")
    db_session.add_all([tension, case])
    db_session.commit()
    tree = CausalTree(case_id=case.id, version=1, is_current=True)
    db_session.add(tree)
    db_session.commit()
    node = CausalNode(tree_id=tree.id, node_type="signal", label="Controls missing", ref_signal_id=sig.id,
                      is_root_cause=True)
    proj = ConsequenceProjection(case_id=case.id, is_active=True)
    db_session.add_all([node, proj])
    db_session.add(DCStateHistory(project_id=p.id, dc_anchor_id=dc, dimension="ppsd", ppsd_sub="process",
                                  new_value="not_met", signal_ids=f"[{sig.id}]"))
    db_session.commit()

    impact = auth_client.get(f"/projects/{p.id}/documents/signals/{sig.id}/set-aside-impact", headers=X).json()
    assert [c["id"] for c in impact["cases"]] == [case.id]
    assert set(impact["cases"][0]["via"]) == {"trigger", "causal_tree"}
    assert impact["causal_nodes"][0]["is_root_cause"] is True
    assert [t["id"] for t in impact["tensions"]] == [tension.id] and impact["dc_history_entries"] == 1
    assert impact["nothing_depends_on_it"] is False

    url = f"/projects/{p.id}/documents/signals/{sig.id}/set-aside"
    assert auth_client.post(url, data={"reason": "No date anywhere"}, headers=X).status_code == 400   # not acknowledged
    assert auth_client.post(url, data={"acknowledged": "1"}, headers=X).status_code == 400              # no reason
    assert auth_client.post(f"/projects/{p.id}/documents/signals/{other.id}/set-aside",
                            data={"acknowledged": "1", "reason": "x"}, headers=X).status_code == 400    # dated
    r = auth_client.post(url, data={"acknowledged": "1", "reason": "No date anywhere"},
                         headers={**X, "Accept": "application/json"})
    assert r.json()["ok"] is True

    db_session.expire_all()
    sig = db_session.get(Signal, sig.id)
    assert (sig.status, sig.set_aside_reason) == ("set_aside", "No date anywhere") and sig.set_aside_by
    assert db_session.get(SignalTension, tension.id).status == "superseded"
    assert "Evidence withdrawn: signal #%d" % sig.id in db_session.get(CausalNode, node.id).analyst_note
    drift = db_session.query(DriftEvent).filter_by(case_id=case.id).one()
    assert (drift.drift_type, drift.severity, drift.affected_entity_id) == ("discovery", "high", str(sig.id))
    assert db_session.query(SignalRevision).filter_by(signal_id=sig.id, field_changed="status").one().new_value == "set_aside"


def test_validated_undated_signals_wait_on_the_tif_dashboard(auth_client, db_session):
    p, passage, run, _ = _world(db_session, "TIF follow-up")
    sig = _signal(db_session, p, passage, run, status="validated", description="Legacy undated signal")
    assert [s.id for s in ts.undated_signals(db_session, p.id)] == [sig.id]
    page = auth_client.get(f"/projects/{p.id}/tif")
    assert page.status_code == 200
    assert "Temporal follow-up" in page.text and "Legacy undated signal" in page.text
    assert f"/documents/signals/{sig.id}/validity" in page.text and 'id="set-aside-dialog"' in page.text


# ── expired promises ─────────────────────────────────────────────────────────

def _promise(db, p, passage, run, re_node=None, **kw):
    kw.setdefault("valid_from", "2025")
    kw.setdefault("valid_to", "2025")
    if re_node is not None:
        kw.update(target_level="RE", created_node_id=str(re_node.id), created_node_type="project_node")
    return _signal(db, p, passage, run, status="validated", temporality="planned", stated_on="2024-01", **kw)


def test_an_expired_promise_on_a_realization_relying_on_a_dc_becomes_a_tension(auth_client, db_session):
    p, passage, run, _ = _world(db_session, "Expired promise tension")
    re_node = ProjectNode(project_id=p.id, level="realization", name="MDM rollout", status="active")
    db_session.add(re_node)
    db_session.commit()
    mdm, qual, new = _dcs(db_session, 3)
    db_session.add_all([
        DCRELink(project_id=p.id, dc_node_id=mdm, re_node_id=re_node.id, reliance="required",
                 criticality="critical_path"),
        DCRELink(project_id=p.id, dc_node_id=qual, re_node_id=re_node.id, reliance="helpful"),
        DCRELink(project_id=p.id, dc_node_id=new, re_node_id=re_node.id, dc_action="creation"),  # no reliance
    ])
    db_session.commit()
    due = _promise(db_session, p, passage, run, re_node=re_node)
    later = _promise(db_session, p, passage, run, re_node=re_node, valid_from="2030", valid_to="2030")

    out = ts.scan_expired_promises(db_session, p.id, today=date(2026, 11, 17))
    db_session.commit()
    tensions = db_session.query(SignalTension).filter_by(project_id=p.id, kind="expired_promise").all()
    assert len(out["tensions"]) == 2 and {t.dc_anchor_id: t.severity for t in tensions} == {mdm: "high", qual: "low"}
    assert all(t.signal_a_id == due.id and t.signal_b_id is None and t.re_node_id == re_node.id for t in tensions)
    assert "MDM rollout" in tensions[0].reason
    db_session.expire_all()
    assert db_session.get(Signal, due.id).promise_state == "expired_tension"
    assert db_session.get(Signal, later.id).promise_state is None               # not due yet
    assert ts.scan_expired_promises(db_session, p.id, today=date(2026, 11, 17)) == {"tensions": [], "proposed_no_effect": []}

    page = auth_client.get(f"/projects/{p.id}/documents/tensions")
    assert page.status_code == 200 and "Expired promise" in page.text and "MDM rollout" in page.text
    excom = auth_client.get(f"/projects/{p.id}/excom")
    assert excom.status_code == 200


def test_an_expired_promise_with_nothing_depending_on_it_is_proposed_without_effect(auth_client, db_session):
    p, passage, run, _ = _world(db_session, "Expired promise no effect")
    sig = _promise(db_session, p, passage, run)
    page = auth_client.get(f"/projects/{p.id}/tif")                       # the dashboard scans
    assert "Expired promises without effect?" in page.text
    db_session.expire_all()
    assert db_session.get(Signal, sig.id).promise_state == "expired_no_effect_proposed"

    # re-dating it (it still runs) withdraws the proposal
    auth_client.post(f"/projects/{p.id}/documents/signals/{sig.id}/validity", data={"valid_from": "2030"}, headers=X)
    db_session.expire_all()
    assert db_session.get(Signal, sig.id).promise_state is None

    auth_client.post(f"/projects/{p.id}/documents/signals/{sig.id}/validity", data={"valid_from": "2025"}, headers=X)
    db_session.expire_all()
    assert ts.scan_expired_promises(db_session, p.id)["proposed_no_effect"] == [sig.id]
    db_session.commit()
    r = auth_client.post(f"/projects/{p.id}/documents/signals/{sig.id}/promise-no-effect",
                         data={"note": "Programme stopped"}, follow_redirects=False)
    assert r.status_code == 303
    db_session.expire_all()
    sig = db_session.get(Signal, sig.id)
    assert (sig.promise_state, sig.temporal_status) == ("expired_no_effect", "expired")
    assert "Programme stopped" in db_session.query(SignalRevision).filter_by(
        signal_id=sig.id, field_changed="temporal_status").one().revision_reason
    assert auth_client.post(f"/projects/{p.id}/documents/signals/{sig.id}/promise-no-effect", headers=X).status_code == 400


# ── the TIF reads the organisation's timeline ────────────────────────────────

def test_dc_history_is_effective_when_its_signals_say(auth_client, db_session):
    from packages.dc_dashboard.services.state_service import history_day, set_ppsd_level
    p, passage, run, _ = _world(db_session, "Effective on")
    sig = _signal(db_session, p, passage, run, status="validated", valid_from="2023", valid_to="2023-Q2")
    dc = _dcs(db_session)[0]
    res = set_ppsd_level(db_session, project_id=p.id, dc_anchor_id=dc, ppsd_sub="data", which="current",
                         level="basic", signal_ids=[sig.id])
    assert res["history"].effective_on == "2023-06-30"
    assert history_day(res["history"]) == datetime(2023, 6, 30)
    plain = set_ppsd_level(db_session, project_id=p.id, dc_anchor_id=dc, ppsd_sub="people", which="current",
                           level="basic")
    assert plain["history"].effective_on is None and history_day(plain["history"]) == plain["history"].changed_at


def test_response_velocity_places_signals_by_validity_not_by_loading(auth_client, db_session):
    from packages.tif.services.tif_service import compute_response_velocity
    p, passage, run, _ = _world(db_session, "Velocity")
    month_ago = (date.today() - timedelta(days=30))
    # loaded today, but about a moment one month ago
    _signal(db_session, p, passage, run, status="validated", direction="degradation",
            valid_from=month_ago.isoformat(), valid_to=month_ago.isoformat())
    # loaded today, about 2019: outside a 4-quarter window
    _signal(db_session, p, passage, run, status="validated", direction="degradation", valid_from="2019", valid_to="2019")
    # undated: never placed
    _signal(db_session, p, passage, run, status="validated", direction="degradation")
    db_session.add(DCStateHistory(project_id=p.id, dc_anchor_id=_dcs(db_session)[0], dimension="ppsd", ppsd_sub="data",
                                  previous_value="not_met", new_value="met",
                                  effective_on=(month_ago + timedelta(days=10)).isoformat()))
    db_session.commit()
    assert compute_response_velocity(db_session, project_id=p.id, dc_anchor_id=_dcs(db_session)[0], window_n=4) == 10.0


# ── migration ────────────────────────────────────────────────────────────────

def test_m099_rebuilds_tensions_and_dates_signals_from_their_documents(tmp_path):
    from sqlalchemy import create_engine, text
    from migrations import m099_temporality
    eng = create_engine(f"sqlite:///{tmp_path / 'm099.db'}")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE projects (id INTEGER PRIMARY KEY)"))
        c.execute(text("CREATE TABLE project_documents (id INTEGER PRIMARY KEY, document_date VARCHAR(20), "
                       "coverage_start VARCHAR(20), coverage_end VARCHAR(20))"))
        c.execute(text("CREATE TABLE document_passages (id INTEGER PRIMARY KEY, document_id INTEGER)"))
        c.execute(text("CREATE TABLE signals (id INTEGER PRIMARY KEY, source_passage_id INTEGER, source_document_ids TEXT)"))
        c.execute(text("CREATE TABLE dc_state_history (id INTEGER PRIMARY KEY)"))
        c.execute(text("CREATE TABLE signal_tensions (\n\tid INTEGER NOT NULL, \n\tproject_id INTEGER NOT NULL, \n\t"
                       "signal_a_id INTEGER NOT NULL, \n\tsignal_b_id INTEGER NOT NULL, \n\tdc_anchor_id VARCHAR(50) NOT NULL, \n\t"
                       "status VARCHAR(20) NOT NULL, \n\tPRIMARY KEY (id), \n\t"
                       "CONSTRAINT uq_signal_tension_pair UNIQUE (project_id, signal_a_id, signal_b_id))"))
        c.execute(text("CREATE INDEX ix_signal_tensions_status ON signal_tensions (status)"))
        c.execute(text("CREATE TABLE decision_cases (id INTEGER PRIMARY KEY, tension_id INTEGER REFERENCES signal_tensions(id))"))
        c.execute(text("INSERT INTO signal_tensions VALUES (1, 1, 10, 11, 'DC-A', 'active')"))
        c.execute(text("INSERT INTO project_documents VALUES (1, '2025-03', '2023', '2026'), (2, '2024', NULL, NULL), (3, NULL, NULL, NULL)"))
        c.execute(text("INSERT INTO document_passages VALUES (1, 1), (2, 2), (3, 3)"))
        c.execute(text("INSERT INTO signals VALUES (10, 1, NULL), (11, 2, NULL), (12, 3, NULL), (13, NULL, '[1]')"))
    m099_temporality.run(eng)
    m099_temporality.run(eng)                                          # idempotent
    with eng.connect() as c:
        rows = {r[0]: tuple(r[1:]) for r in c.execute(text(
            "SELECT id, valid_from, valid_to, valid_source, stated_on FROM signals"))}
        assert rows[10] == ("2023", "2026", "document_coverage", "2025-03")
        assert rows[11] == ("2024", "2024", "document_date", "2024")
        assert rows[12] == (None, None, None, None)                    # undated: left to the analyst
        assert rows[13][:3] == ("2023", "2026", "document_coverage")   # through source_document_ids
        assert c.execute(text("SELECT signal_b_id, kind FROM signal_tensions")).fetchone() == (11, "contradiction")
        c.execute(text("INSERT INTO signal_tensions (id, project_id, signal_a_id, signal_b_id, dc_anchor_id, status, kind)"
                       " VALUES (2, 1, 10, NULL, 'DC-A', 'active', 'expired_promise')"))
        assert "signal_tensions" in c.execute(text("SELECT sql FROM sqlite_master WHERE name='decision_cases'")).scalar()
        idx = {r[0] for r in c.execute(text("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='signal_tensions'"))}
        assert {"ix_signal_tensions_status", "ix_signal_tensions_re_node"} <= idx
        assert "effective_on" in {r[1] for r in c.execute(text("PRAGMA table_info(dc_state_history)"))}


@pytest.mark.parametrize("value", ["2025", "2025-Q1", "2025-H2", "2025-07", "2025-07-14"])
def test_every_supported_form_round_trips(value):
    assert temporal.normalize(value) == value
