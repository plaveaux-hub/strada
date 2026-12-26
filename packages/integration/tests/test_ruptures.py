"""Ruptures, exposures and recoveries (V75-3, SPEC-rupture-tensions-and-levers): a justified drop that lowers the DC
level or breaks a commitment is a rupture, exposing the running realizations whose required level is no longer
reached; a drop without effect is only recorded; a rise is a recovery that resolves the ruptures it compensates and
lists the realizations it enables; an expected recovery that does not come raises an expired promise; Budget and
Roadmap are levers, not components."""
import datetime

import pytest

from core.models import DCRELink, DOMNode, ProjectNode, SignalTension
from packages.dc_dashboard.services.state_service import set_ppsd_level
from packages.documents.services import rupture_service as rs
from packages.integration.tests.test_temporality import _signal, _world

DQ = "RUP.L3.DQ"


@pytest.fixture
def w(auth_client, db_session):
    if db_session.get(DOMNode, DQ) is None:
        db_session.add(DOMNode(id=DQ, level="l3_sub_capability", label_en="Data Quality Management",
                               label_fr="Data Quality Management"))
        db_session.commit()
    p, passage, run, _ = _world(db_session, "Ruptures", coverage_start="2025")
    sig = _signal(db_session, p, passage, run, dc_anchor_id=DQ)
    res = {}
    for name, need, crit in (("Golden record", "on_par", "critical_path"), ("Basic reporting", "basic", None)):
        re_ = ProjectNode(project_id=p.id, level="realization", name=name, node_subtype="programme")
        db_session.add(re_)
        db_session.flush()
        db_session.add(DCRELink(project_id=p.id, dc_node_id=DQ, re_node_id=re_.id, reliance="required",
                                criticality=crit or "standard", required_level=need))
        res[name] = re_
    db_session.commit()
    for d in ("people", "process", "system", "data"):
        set_ppsd_level(db_session, project_id=p.id, dc_anchor_id=DQ, ppsd_sub=d, which="target", level="on_par")
        set_ppsd_level(db_session, project_id=p.id, dc_anchor_id=DQ, ppsd_sub=d, which="current", level="on_par")
    db_session.commit()
    return {"pid": p.id, "sig": sig, "res": res, "passage": passage, "run": run, "p": p}


def _move(db, w, dim, level, sig=None):
    out = set_ppsd_level(db, project_id=w["pid"], dc_anchor_id=DQ, ppsd_sub=dim, which="current", level=level,
                         signal_ids=[(sig or w["sig"]).id], changed_by="Ana")
    db.commit()
    return out


def _kinds(db, pid, *kinds):
    return db.query(SignalTension).filter(SignalTension.project_id == pid, SignalTension.kind.in_(kinds)).all()


def test_a_drop_is_a_rupture_exposing_the_realizations_that_need_more(db_session, w):
    _move(db_session, w, "people", "basic")
    (r,) = _kinds(db_session, w["pid"], "rupture")
    assert (r.level_before, r.level_after, r.effective_before, r.effective_after) == ("on_par", "basic", "on_par", "basic")
    assert r.status == "active" and r.signal_a_id == w["sig"].id
    exposures = _kinds(db_session, w["pid"], "rupture_exposure")
    assert [e.re_node_id for e in exposures] == [w["res"]["Golden record"].id]      # 'basic reporting' still served
    assert exposures[0].parent_tension_id == r.id and exposures[0].severity == "critical"


def test_a_drop_without_effect_is_only_recorded(db_session, w):
    _move(db_session, w, "system", "basic")             # first drop: a rupture
    n = len(_kinds(db_session, w["pid"], "rupture"))
    # people on_par -> basic while system is already basic: the DC level does not move... but the commitment
    # of people (on_par) breaks: that is a rupture too
    _move(db_session, w, "people", "basic")
    assert len(_kinds(db_session, w["pid"], "rupture")) == n + 1
    # data leading would be a rise; a second drop of people basic -> absent lowers the DC level: rupture
    set_ppsd_level(db_session, project_id=w["pid"], dc_anchor_id=DQ, ppsd_sub="data", which="target", level="basic")
    db_session.commit()
    _move(db_session, w, "data", "basic")               # on target 'basic', DC already basic: no effect
    assert len(_kinds(db_session, w["pid"], "rupture")) == n + 1


def test_no_signal_no_rupture(db_session, w):
    set_ppsd_level(db_session, project_id=w["pid"], dc_anchor_id=DQ, ppsd_sub="people", which="current",
                   level="absent")
    db_session.commit()
    assert _kinds(db_session, w["pid"], "rupture") == []


def test_a_rise_recovers_and_enables(db_session, w):
    _move(db_session, w, "people", "basic")
    _move(db_session, w, "people", "on_par")
    (r,) = _kinds(db_session, w["pid"], "rupture")
    (rec,) = _kinds(db_session, w["pid"], "recovery")
    assert r.status == "resolved" and "Recovered" in r.resolution_note and rec.status == "recorded"
    assert all(e.status == "resolved" for e in _kinds(db_session, w["pid"], "rupture_exposure"))
    assert _kinds(db_session, w["pid"], "enablement") == []          # restored, not newly enabled
    # a realization that needs 'leading' is enabled by a rise to leading on every component
    re_ = ProjectNode(project_id=w["pid"], level="realization", name="AI quality", node_subtype="programme")
    db_session.add(re_)
    db_session.flush()
    db_session.add(DCRELink(project_id=w["pid"], dc_node_id=DQ, re_node_id=re_.id, reliance="helpful",
                            required_level="leading"))
    db_session.commit()
    for d in ("process", "system", "data"):
        _move(db_session, w, d, "leading")
    _move(db_session, w, "people", "leading")
    assert [e.re_node_id for e in _kinds(db_session, w["pid"], "enablement")] == [re_.id]


def test_an_expected_recovery_that_does_not_come(db_session, w):
    _move(db_session, w, "people", "basic")
    (r,) = _kinds(db_session, w["pid"], "rupture")
    rs.set_expected_recovery(db_session, w["pid"], r.id, "2026-03-31")
    db_session.commit()
    assert rs.check_overdue_recoveries(db_session, w["pid"], datetime.date(2026, 4, 1)) == 1
    assert rs.check_overdue_recoveries(db_session, w["pid"], datetime.date(2026, 4, 2)) == 0      # once
    (e,) = _kinds(db_session, w["pid"], "expired_promise")
    assert e.parent_tension_id == r.id and "2026-03-31" in e.reason
    with pytest.raises(ValueError):
        rs.set_expected_recovery(db_session, w["pid"], r.id, "soon")


def test_ruptures_follow_a_native(db_session, w):
    from packages.dc_dashboard.services import native_service as ns
    from packages.whatif.services import scenario_service as svc
    n = svc.save_native(db_session, w["pid"], native_id=None, name="Third-Party DQ", description=None,
                        owner_ou_id=None, user_id=None)
    svc.map_native(db_session, w["pid"], n, dc_id=DQ, components=["people", "process", "system", "data"])
    db_session.flush()
    ns.upsert_native_link(db_session, project_id=w["pid"], native_id=n.id, re_node_id=w["res"]["Golden record"].id,
                          reliance="required", required_level="on_par")
    for d in ("people", "process", "system", "data"):
        set_ppsd_level(db_session, project_id=w["pid"], dc_anchor_id=None, native_id=n.id, ppsd_sub=d,
                       which="current", level="on_par")
    db_session.commit()
    set_ppsd_level(db_session, project_id=w["pid"], dc_anchor_id=None, native_id=n.id, ppsd_sub="people",
                   which="current", level="basic", signal_ids=[w["sig"].id])
    db_session.commit()
    (r,) = [t for t in _kinds(db_session, w["pid"], "rupture") if t.native_id == n.id]
    assert r.dc_anchor_id == DQ                            # shown under the native's anchor
    ex = [t for t in _kinds(db_session, w["pid"], "rupture_exposure") if t.native_id == n.id]
    assert [e.re_node_id for e in ex] == [w["res"]["Golden record"].id]


def test_levers_are_not_components():
    from core.pipeline.signal_service import component_and_lever
    assert component_and_lever("budget") == (None, "budget") and component_and_lever("roadmap") == (None, "roadmap")
    assert component_and_lever("people") == ("people", None) and component_and_lever(None) == (None, None)


def test_pages(auth_client, db_session, w):
    _move(db_session, w, "people", "basic")
    pid = w["pid"]
    t = auth_client.get(f"/projects/{pid}/documents/tensions")
    assert t.status_code == 200 and "Rupture" in t.text
    d = auth_client.get(f"/projects/{pid}/dc-dashboard/{DQ}")
    assert d.status_code == 200 and "Ruptures and recoveries" in d.text and "Recovery expected by" in d.text
    re_id = w["res"]["Golden record"].id
    page = auth_client.get(f"/projects/{pid}/nodes/realization/{re_id}")
    assert page.status_code == 200 and "Exposed by" in page.text
    (r,) = _kinds(db_session, pid, "rupture")
    resp = auth_client.post(f"/projects/{pid}/documents/tensions/{r.id}/expected-recovery",
                            data={"expected_recovery_on": "2027-01-31", "back": "https://evil.example/x"},
                            follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"] == f"/projects/{pid}/documents/tensions"
    db_session.expire_all()
    assert db_session.get(SignalTension, r.id).expected_recovery_on == "2027-01-31"
