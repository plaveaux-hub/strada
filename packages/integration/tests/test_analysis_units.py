"""V75-7 — analyses read the natives (SPEC-native-dc-review §6, decided 14 December 2026: per native, no aggregate).
An anchor with natives is replaced by its natives in the analyses: each native has its own line, read on its own
levels and signals; a signal still on the anchor counts for each native; two natives of one anchor never
contradict each other."""
import pytest

from core.models import (
    DCMapping, DCNative, DCRELink, DCStateIndicator, DOMActivation, DOMNode, ProjectNode, SignalTension,
)
from packages.dc_dashboard.services import unit_service as us
from packages.documents.services import signal_targets_service as sts
from packages.documents.services import tension_service as ts
from packages.integration.tests.test_temporality import _signal, _world

DQ, MD = "UNIT.L3.DQ", "UNIT.L3.MD"


@pytest.fixture
def w(auth_client, db_session):
    for i, label in ((DQ, "Data Quality Management"), (MD, "Master Data Management")):
        if db_session.get(DOMNode, i) is None:
            db_session.add(DOMNode(id=i, level="l3_sub_capability", label_en=label, label_fr=label))
    db_session.commit()
    p, passage, run, _ = _world(db_session, "Units")
    for i in (DQ, MD):
        db_session.add(DOMActivation(project_id=p.id, dom_node_id=i, active=True))
    nat = {}
    for name, lv, status in (("Third-party DQ", "basic", "not_met"), ("Product DQ", "leading", "met")):
        n = DCNative(project_id=p.id, name=name)
        db_session.add(n)
        db_session.flush()
        db_session.add(DCMapping(project_id=p.id, ou_name=name, dom_dc_id=DQ, native_id=n.id, coverage="full"))
        for d in ("people", "process", "system", "data"):
            db_session.add(DCStateIndicator(project_id=p.id, native_id=n.id, dimension="ppsd", ppsd_sub=d,
                                            current_value=status, current_level=lv, commitment_level="on_par"))
        nat[name] = n
    for d in ("people", "process", "system", "data"):
        db_session.add(DCStateIndicator(project_id=p.id, dc_anchor_id=MD, dimension="ppsd", ppsd_sub=d,
                                        current_value="met", current_level="on_par"))
    db_session.commit()
    return {"p": p, "pid": p.id, "passage": passage, "run": run, "nat": nat,
            "tp": us.native_key(nat["Third-party DQ"].id), "pr": us.native_key(nat["Product DQ"].id)}


def _sig(db, w, direction, natives=None, anchor=DQ):
    s = _signal(db, w["p"], w["passage"], w["run"], dc_anchor_id=anchor, status="validated", direction=direction)
    if natives:
        assert sts.attach_to_natives(db, s, [w["nat"][n].id for n in natives]) is None
    db.commit()
    return s


def test_units_replace_an_anchor_by_its_natives(db_session, w):
    units = us.units(db_session, w["pid"], [DQ, MD])
    assert [u["key"] for u in units] == [w["pr"], w["tp"], MD]           # natives sorted by name, then MD
    assert all(u["anchor_ids"] == [DQ] for u in units[:2])
    rows = us.unit_indicators(db_session, w["pid"], units, ["ppsd"])
    assert {r.current_level for r in rows[w["tp"]]} == {"basic"} and len(rows[MD]) == 4


def test_a_signal_on_the_anchor_counts_for_each_native(db_session, w):
    on_anchor = _sig(db_session, w, "degradation")
    on_tp = _sig(db_session, w, "degradation", natives=["Third-party DQ"])
    groups = us.signals_by_unit(db_session, w["pid"], [on_anchor, on_tp])
    assert {s.id for s in groups[w["tp"]]} == {on_anchor.id, on_tp.id}
    assert [s.id for s in groups[w["pr"]]] == [on_anchor.id] and DQ not in groups


def test_sdri_counts_each_native(db_session, w):
    from packages.dc_dashboard.services.state_service import compute_sdri
    out = compute_sdri(db_session, project_id=w["pid"])
    assert out["dc_count"] == 3                                          # two natives + MD, not two anchors


def test_two_natives_of_one_anchor_never_contradict(db_session, w):
    a = _sig(db_session, w, "degradation", natives=["Third-party DQ"])
    b = _sig(db_session, w, "reinforcement", natives=["Product DQ"])
    assert ts.detect_tensions_for_signal(db_session, signal=b, project_id=w["pid"]) == []
    c = _sig(db_session, w, "reinforcement")                             # still on the anchor: both natives
    created = ts.detect_tensions_for_signal(db_session, signal=c, project_id=w["pid"])
    db_session.commit()
    (t,) = db_session.query(SignalTension).filter(SignalTension.project_id == w["pid"]).all()
    assert len(created) == 1 and {t.signal_a_id, t.signal_b_id} == {a.id, c.id}
    assert t.dc_anchor_id == DQ and t.native_id == w["nat"]["Third-party DQ"].id
    assert ts.detect_tensions_for_anchor(db_session, dc_anchor_id=DQ, project_id=w["pid"]) == []   # idempotent


def test_critical_path_reads_natives(db_session, w):
    from packages.matrices.services.critical_path_service import _to_units
    re_ = ProjectNode(project_id=w["pid"], level="realization", name="Supplier data cleanup", node_subtype="programme")
    db_session.add(re_)
    db_session.flush()
    db_session.add(DCRELink(project_id=w["pid"], native_id=w["nat"]["Third-party DQ"].id, re_node_id=re_.id,
                            reliance="required", required_level="on_par", dc_action="improve"))
    db_session.commit()
    planned = {re_.id: {"id": re_.id, "s": 1, "e": 5}}
    effects = [{"re": re_.id, "dc": DQ, "dim": "data", "lvl": 2, "m": 3}]
    links = [{"re": re_.id, "dc": DQ, "rel": "useful", "crit": None, "lvl": 1, "lvl_default": True, "idf": 4}]
    current = {}
    eff, lks, prec, anchor_of, names = _to_units(db_session, w["pid"], planned, effects, links, current,
                                                 [{"a": MD, "b": DQ, "for_level": None, "min": None, "w": 5}])
    assert [e["dc"] for e in eff] == [w["tp"]]                           # the effect reaches the native it changes
    assert {(l["dc"], l["rel"]) for l in lks} == {(w["tp"], "required"), (w["pr"], "useful")}
    assert next(l for l in lks if l["dc"] == w["tp"])["idf"] == 4      # the anchor's IDF score
    assert {p["b"] for p in prec} == {w["tp"], w["pr"]} and anchor_of[w["pr"]] == DQ
    assert current[w["tp"]] == {d: "basic" for d in ("people", "process", "system", "data")}


def test_excom_reads_each_native(db_session, w):
    from packages.excom.services.excom_service import _get_ppsd_health, _unit_edges
    health = {h["unit"]: h for h in _get_ppsd_health(db_session, project_id=w["pid"])}
    assert set(health) == {w["tp"], w["pr"], MD}
    assert health[w["tp"]]["dc_name"] == "Third-party DQ (Data Quality Management)"
    assert health[w["tp"]]["ppsd"]["data"] == "not_met" and health[w["tp"]]["dc_id"] == DQ
    labels = {DQ: "Data Quality Management"}
    edges = _unit_edges([{"dc_id": DQ, "bp_id": "1", "impact": "critical"}],
                        us.natives_by_anchor(db_session, w["pid"]), labels)
    assert {e["dc_id"] for e in edges} == {w["tp"], w["pr"]} and labels[w["pr"]].startswith("Product DQ")


# ── V75-7b — the remaining analyses read the natives ────────────────────────

def test_executive_summary_portfolio_counts_each_native(db_session, w):
    from packages.excom.services.executive_summary_service import get_executive_summary
    out = get_executive_summary(db_session, project_id=w["pid"])
    assert out["dc_portfolio"]["total"] == 3                             # two natives + MD
    labels = {h["dc_label"] for h in out["health_scores"]["worst_5"]}
    assert "Third-party DQ (Data Quality Management)" in labels
    by_label = {h["dc_label"]: h for h in out["health_scores"]["worst_5"]}
    tp, pr = by_label["Third-party DQ (Data Quality Management)"], by_label["Product DQ (Data Quality Management)"]
    assert tp["score"] < pr["score"] and tp["unit_key"] == w["tp"] and tp["dc_id"] == DQ


def test_native_trends_read_the_natives_own_history(db_session, w):
    from core.models import DCStateHistory
    from packages.dc_dashboard.services.state_service import get_native_trends_batch
    nid = w["nat"]["Third-party DQ"].id
    for v, val in ((1, "not_met"), (2, "partially_met")):
        db_session.add(DCStateHistory(project_id=w["pid"], native_id=nid, dimension="ppsd", ppsd_sub="data",
                                      previous_value=None, new_value=val, version=v, changed_by="t"))
    db_session.commit()
    tr = get_native_trends_batch(db_session, project_id=w["pid"], native_ids=[nid])
    assert tr[w["tp"]]["data"] == "up" and tr[w["tp"]]["people"] == "unknown"


def test_tif_context_and_timeline_read_one_native(db_session, w):
    from core.models import DCStateHistory
    from packages.tif.services.tif_agent_service import build_dc_trajectory_context
    from packages.tif.services.timeline_service import build_dc_timeline, dcs_with_signals
    nid = w["nat"]["Third-party DQ"].id
    for v, val in ((1, "not_met"), (2, "partially_met")):
        db_session.add(DCStateHistory(project_id=w["pid"], native_id=nid, dimension="ppsd", ppsd_sub="data",
                                      previous_value=None, new_value=val, version=v, changed_by="t"))
    db_session.commit()
    ctx = build_dc_trajectory_context(db_session, project_id=w["pid"], dc_anchor_id=w["tp"])
    assert ctx["history_points"] == 2 and ctx["native_id"] == nid and ctx["anchor_ids"] == [DQ]
    assert ctx["dc_label"] == "Third-party DQ (Data Quality Management)"
    assert build_dc_trajectory_context(db_session, project_id=w["pid"], dc_anchor_id=DQ)["history_points"] == 0
    s = _sig(db_session, w, "degradation", natives=["Third-party DQ"])
    s.valid_from, s.valid_to = "2026-01-01", "2026-03-31"
    db_session.commit()
    keys = {k for k, _l, _n in dcs_with_signals(db_session, w["pid"])}
    assert keys == {w["tp"]}
    t = build_dc_timeline(db_session, w["pid"], w["tp"])
    assert t["counts"]["signals"] == 1 and t["native_id"] == nid


def test_need_and_effect_proposals_read_the_natives(db_session, w):
    from core.models import ProjectEdge, REAIProposal
    from packages.matrices.services import need_proposal_service as nps
    re_ = ProjectNode(project_id=w["pid"], level="realization", name="Supplier data cleanup", node_subtype="programme")
    db_session.add(re_)
    db_session.flush()
    db_session.add(DCRELink(project_id=w["pid"], native_id=w["nat"]["Third-party DQ"].id, re_node_id=re_.id,
                            reliance="required", required_level="on_par", dc_action="evolution"))
    db_session.add(ProjectEdge(project_id=w["pid"], matrix_type="IDF", source_type="dom_node", source_id=DQ,
                               target_type="project_node", target_id=str(re_.id), impact="critical"))
    db_session.commit()
    out = nps.propose(db_session, project_id=w["pid"])
    assert out["needs"] == 0 and out["skipped"]["already_qualified"] >= 1   # qualified on the native link
    effs = [p for p in db_session.query(REAIProposal).filter(REAIProposal.project_id == w["pid"],
                                                             REAIProposal.kind == "effects")]
    assert len(effs) == 4                                                # basic → on_par, per component
    assert all("Third-party DQ" in p.quote for p in effs)                # the native the realization changes


def test_effect_follow_up_and_roadmap_read_the_natives(db_session, w):
    from core.models import REEffect
    from packages.matrices.services import re_effect_service as res
    from packages.matrices.services import re_followup_service as fu
    re_ = ProjectNode(project_id=w["pid"], level="realization", name="Supplier data cleanup", node_subtype="programme")
    db_session.add(re_)
    db_session.flush()
    db_session.add(DCRELink(project_id=w["pid"], native_id=w["nat"]["Third-party DQ"].id, re_node_id=re_.id,
                            dc_action="evolution"))
    e = REEffect(project_id=w["pid"], re_node_id=re_.id, dom_node_id=DQ, dimension="data", to_level="on_par",
                 revision=1)
    db_session.add(e)
    db_session.commit()
    a = fu.assess_effect(db_session, e)
    assert a["observed"] == {"Third-party DQ": "basic"} and a["status"] == "not_met"
    rows = {r["dc_node_id"]: r for r in res.capability_roadmap(db_session, project_id=w["pid"])}
    nat = {n["name"]: n for n in rows[DQ]["natives"]}
    assert nat["Third-party DQ"]["changed"] and not nat["Product DQ"]["changed"]
    assert nat["Product DQ"]["ppsd_current"]["data"] == "leading"
