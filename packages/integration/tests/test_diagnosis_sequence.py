"""Expert diagnosis X-4: start thresholds, increments, staircase waves (no tunnel effect) and rule D-08."""
import json
from datetime import date, timedelta

import pytest

from core.models import DiagFinding, DOMNode, Project, ProjectNode, REEffect, REPlan, User
from packages.diagnosis.services import diagnosis_service as dsv
from packages.diagnosis.services import intake_service as intake
from packages.diagnosis.services import sequence_service as seq
from packages.readiness.services import relations_service as rel


@pytest.fixture
def world(client, db_session):
    admin = db_session.query(User).filter(User.username == "admin").first()
    p = Project(name="Sequencing", client="ACME", description="", owner_id=admin.id)
    db_session.add(p)
    db_session.commit()
    t, e1, e2 = [n.id for n in db_session.query(DOMNode).filter(DOMNode.level == "l3_sub_capability")
                 .order_by(DOMNode.id).offset(10).limit(3)]
    for src, tgt, pct in ((e1, t, 80), (e2, t, 65)):
        rel.save_refinement(db_session, p.id, source=src, target=tgt, relation_type="enabled_by", action="add",
                            weight=pct, why="test")
    pat = intake.save_pattern(db_session, p.id, kind="external_change", name="DORA", source_note="Regulation")
    intake.save_obligation(db_session, p.id, pat.id, obligation="ICT risk register", target_anchors=[t],
                           required_level="on_par", due_date=date.today() + timedelta(days=200))
    a = intake.new_assessment(db_session, p.id, name="2026")
    intake.select_pattern(db_session, p.id, a.id, pat.id, "Financial entity")
    return {"pid": p.id, "t": t, "e1": e1, "e2": e2, "admin": admin}


def _incs(db, s):
    return {(i["dc"], i["to"]): w["number"] for w in seq.waves(db, s.id) for i in w["increments"]}


def test_staircase_without_tunnel(db_session, world):
    s = seq.sequence(db_session, world["pid"], user_id=world["admin"].id)
    t, e1, e2 = world["t"], world["e1"], world["e2"]
    inc = _incs(db_session, s)
    # the enablers only need Basic for the target to start toward On Par: they never climb to On Par
    assert (e1, "on_par") not in inc and (e2, "on_par") not in inc
    assert inc[(e1, "basic")] < inc[(t, "on_par")] and inc[(e2, "basic")] < inc[(t, "on_par")]
    assert inc[(t, "basic")] < inc[(t, "on_par")]
    summary = json.loads(s.summary)
    assert summary["increments"] == len(inc) and "reversibility" in summary["not_applied"][0]
    w = {i["dc"] + i["to"]: i for x in seq.waves(db_session, s.id) for i in x["increments"]}
    assert "start threshold" in w[e1 + "basic"]["reason"].lower()
    assert seq.latest(db_session, world["pid"]).id == s.id


def test_mutual_enablers_climb_as_a_staircase(db_session, world):
    rel.save_refinement(db_session, world["pid"], source=world["t"], target=world["e1"], relation_type="enabled_by",
                        action="add", weight=90, why="mutual")
    db_session.commit()
    inc = _incs(db_session, seq.sequence(db_session, world["pid"]))
    assert inc[(world["e1"], "basic")] < inc[(world["t"], "on_par")]         # one step ahead, never level


def test_refined_cycle_is_built_together_and_capacity_defers(db_session, world):
    pid, t, e1 = world["pid"], world["t"], world["e1"]
    for src, tgt in ((e1, t), (t, e1)):
        rel.save_refinement(db_session, pid, source=tgt, target=src, relation_type="depends_on", action="add",
                            for_level="basic", min_source_level="basic", why="each needs the other")
    db_session.commit()
    s = seq.sequence(db_session, pid)
    inc = _incs(db_session, s)
    assert inc[(t, "basic")] == inc[(e1, "basic")]                             # they wait for one another
    assert json.loads(s.summary)["groups"] == 1
    s1 = seq.sequence(db_session, pid, capacity=1)
    assert json.loads(s1.summary)["waves"] > json.loads(s.summary)["waves"]
    assert any("capacity" in c.lower() for w in seq.waves(db_session, s1.id) for c in w["constraints"])
    with pytest.raises(ValueError):
        seq.sequence(db_session, pid, capacity=0)


def test_d08_tunnel_effect(db_session, world):
    t, e1 = world["t"], world["e1"]
    today = date.today()
    ids = {}
    for name, start, end in (("Enabler RE", today, today + timedelta(days=300)),
                             ("Target RE", today + timedelta(days=301), today + timedelta(days=500))):
        node = ProjectNode(project_id=world["pid"], level="realization", name=name)
        db_session.add(node)
        db_session.flush()
        ids[name] = node.id
        db_session.add(REPlan(project_id=world["pid"], re_node_id=node.id, lifecycle="approved",
                              forecast_start=start, forecast_end=end))
    db_session.add(REEffect(project_id=world["pid"], re_node_id=ids["Enabler RE"], dom_node_id=e1,
                            dimension="people", from_level="absent", to_level="basic",
                            effect_date=today + timedelta(days=60)))
    db_session.add(REEffect(project_id=world["pid"], re_node_id=ids["Target RE"], dom_node_id=t,
                            dimension="people", from_level="absent", to_level="on_par",
                            effect_date=today + timedelta(days=500)))
    db_session.commit()
    run = dsv.run(db_session, world["pid"])
    f = db_session.query(DiagFinding).filter_by(run_id=run.id, key=f"D-08|{t}|{e1}").one()
    facts = json.loads(f.facts)
    assert facts["start_threshold"] == "basic" and facts["days_lost"] == 241
    assert "could start" in f.message


def test_sequence_page(auth_client, db_session, world):
    pid = world["pid"]
    r = auth_client.post(f"/projects/{pid}/diagnosis/sequence", data={"capacity": "3"}, follow_redirects=False)
    assert r.status_code == 303
    page = auth_client.get(f"/projects/{pid}/diagnosis/sequence")
    assert page.status_code == 200 and "Wave 1" in page.text
    sid = seq.latest(db_session, pid).id
    r = auth_client.post(f"/projects/{pid}/diagnosis/sequence/{sid}/propose", data={"start": "2027-01", "wave_months": "2"},
                         follow_redirects=False)
    assert r.status_code == 303 and "error" not in r.headers["location"]
    assert "Open in What-If" in auth_client.get(f"/projects/{pid}/diagnosis/sequence").text


def test_roadmap_proposal_overlaps_and_has_no_tunnel(db_session, world):
    from core.models import DiagFinding, WhatIfScenario
    from packages.diagnosis.services import roadmap_service as rm
    pid, t, e1 = world["pid"], world["t"], world["e1"]
    s = seq.sequence(db_session, pid)
    res = rm.propose(db_session, pid, s.id, start=date(2027, 1, 1), wave_months=3)
    plans = {p.re_node_id: p for p in db_session.query(REPlan).filter_by(project_id=pid)}
    assert set(res["realizations"]) <= set(plans) and all(plans[i].lifecycle == "proposed" for i in res["realizations"])
    effects = db_session.query(REEffect).filter(REEffect.re_node_id.in_(res["realizations"])).all()
    t_onpar = min(plans[e.re_node_id].forecast_start for e in effects if e.dom_node_id == t and e.to_level == "on_par")
    e1_basic = min(e.effect_date for e in effects if e.dom_node_id == e1 and e.to_level == "basic")
    assert t_onpar > e1_basic and (t_onpar - e1_basic).days <= 1           # starts when the threshold is reached
    assert all(e.to_level in ("basic", "on_par") for e in effects)          # one level per increment
    assert db_session.get(WhatIfScenario, res["whatif_scenario"]) is not None
    with pytest.raises(ValueError):
        rm.propose(db_session, pid, s.id)                                     # once per sequence
    run = dsv.run(db_session, pid)
    assert db_session.query(DiagFinding).filter(DiagFinding.run_id == run.id,
                                                DiagFinding.rule_id == "D-08").count() == 0


# ── necessary and sufficient, critical path, possible paths (30 Nov 2026) ─────

def test_required_critical_path_and_late_targets(db_session, world):
    pid, t, e1, e2 = world["pid"], world["t"], world["e1"], world["e2"]
    res = seq.compute(db_session, pid)
    incs = {(i["dc"], i["to"]): i for w in res["waves"] for i in w["increments"]}
    assert incs[(t, "on_par")]["required"] and incs[(t, "on_par")]["critical"]
    assert incs[(t, "on_par")]["slack"] == 0
    chain = [(c["dc"], c["to"]) for c in res["summary"]["critical_path"]]
    assert chain[-1] == (t, "on_par") and len(chain) >= 2
    s = res["summary"]
    assert s["required"] + s["deferrable"] == s["increments"] and s["required_end"]
    # a due date the waves cannot meet is reported, with the months of delay
    res2 = seq.compute(db_session, pid, options={"wave_months": 12})
    late = res2["summary"]["late"]
    assert late and late[0]["dc"] == t and late[0]["months_late"] > 0
    assert any(i["late"] for w in res2["waves"] for i in w["increments"])
    with pytest.raises(ValueError):
        seq.compute(db_session, pid, options={"wave_months": 0})


def test_watch_band_does_not_gate(db_session, world):
    pid, t = world["pid"], world["t"]
    e3 = [n.id for n in db_session.query(DOMNode).filter(DOMNode.level == "l3_sub_capability")
          .order_by(DOMNode.id).offset(20).limit(1)][0]
    rel.save_refinement(db_session, pid, source=e3, target=t, relation_type="enabled_by", action="add",
                        weight=55, why="partial contribution")
    db_session.commit()
    res = seq.compute(db_session, pid)
    incs = [i for w in res["waves"] for i in w["increments"]]
    assert not any(i["dc"] == e3 for i in incs)                           # 55 % < 60 %: does not hold the start
    target = next(i for i in incs if i["dc"] == t and i["to"] == "on_par")
    assert any(w["enabler"] == e3 and w["kind"] == "watch" for w in target["watch"])
    res2 = seq.compute(db_session, pid, options={"watch_from_pct": 60})
    target2 = next(i for w in res2["waves"] for i in w["increments"] if i["dc"] == t and i["to"] == "on_par")
    assert not any(w["enabler"] == e3 for w in target2["watch"])
    res3 = seq.compute(db_session, pid, threshold_pct=50)                 # the variant lowers the threshold
    assert any(i["dc"] == e3 for w in res3["waves"] for i in w["increments"])


def test_variants_and_stored_options(db_session, world):
    pid = world["pid"]
    vs = seq.variants(db_session, pid)
    assert [v["key"] for v in vs] == list(seq.VARIANTS)
    assert all(v["required"] <= v["increments"] for v in vs)
    by = {v["key"]: v for v in vs}
    assert by["threshold_50"]["capabilities"] >= by["chosen"]["capabilities"]
    assert by["without_extensions"]["deferrable"] == 0
    s = seq.sequence(db_session, pid, options={"feeds_blocking": "1", "watch_from_pct": "40"})
    params = json.loads(s.params)
    assert params["options"]["feeds_blocking"] is True and params["options"]["watch_from_pct"] == 40
    w = seq.waves(db_session, s.id)
    assert w[0]["start"] and w[0]["end"]
    with pytest.raises(ValueError):
        seq.clean_options({"extension_level": "huge"})


def test_sequence_page_options_and_variants(auth_client, db_session, world):
    client, pid = auth_client, world["pid"]
    r = client.post(f"/projects/{pid}/diagnosis/sequence",
                    data={"capacity": "", "wave_months": "6", "watch_from_pct": "50", "extensions": "1",
                          "extension_level": "basic"}, follow_redirects=False)
    assert r.status_code == 303 and "error" not in r.headers["location"]
    assert json.loads(seq.latest(db_session, pid).params)["options"]["wave_months"] == 6
    r = client.get(f"/projects/{pid}/diagnosis/sequence")
    assert r.status_code == 200 and "Critical path" in r.text
    r = client.get(f"/projects/{pid}/diagnosis/sequence?variants=1")
    assert r.status_code == 200 and "Possible paths" in r.text and "Data flows hold the start" in r.text


# ── analyst arbitration of the necessary and sufficient (author, 30 Nov 2026) ─

def test_arbitration_waives_and_requires(db_session, world):
    pid, t, e1, e2 = world["pid"], world["t"], world["e1"], world["e2"]
    inc = {(i["dc"], i["to"]): i for w in seq.compute(db_session, pid)["waves"] for i in w["increments"]}
    assert {g["enabler"] for g in inc[(t, "on_par")]["gates"]} >= {e1, e2}          # all prerequisites hold (AND)
    with pytest.raises(ValueError):
        dsv.arbitrate(db_session, pid, enabler=e2, target=t, for_level="on_par", min_level=None, why=" ")
    a = dsv.arbitrate(db_session, pid, enabler=e2, target=t, for_level="on_par", min_level=None,
                      why="The glossary is not needed for the first data quality rules")
    inc = {(i["dc"], i["to"]): i for w in seq.compute(db_session, pid)["waves"] for i in w["increments"]}
    assert (e2, "basic") not in inc                                                  # waived: not built for it
    assert e2 in inc[(t, "on_par")]["arbitrated"] and e1 in {g["enabler"] for g in inc[(t, "on_par")]["gates"]}
    # D-02 no longer reports the waived enabler for that step
    dsv.run(db_session, pid)
    from core.models import DiagFinding
    keys = {f.key for f in db_session.query(DiagFinding).filter(DiagFinding.project_id == pid)}
    assert f"D-02|{t}|{e2}" not in keys and f"D-02|{t}|{e1}" in keys
    # an arbitration supersedes the previous one; a higher level than the default rule is applied as is
    dsv.arbitrate(db_session, pid, enabler=e2, target=t, for_level="on_par", min_level="on_par",
                  why="Business terms must be agreed first")
    db_session.refresh(a)
    assert a.superseded_at is not None
    inc = {(i["dc"], i["to"]): i for w in seq.compute(db_session, pid)["waves"] for i in w["increments"]}
    assert (e2, "on_par") in inc and inc[(e2, "on_par")]["wave"] < inc[(t, "on_par")]["wave"]
    # make necessary a relation the engine does not gate
    e3 = [n.id for n in db_session.query(DOMNode).filter(DOMNode.level == "l3_sub_capability")
          .order_by(DOMNode.id).offset(25).limit(1)][0]
    dsv.arbitrate(db_session, pid, enabler=e3, target=t, for_level="basic", min_level="basic",
                  why="Lineage first on this programme")
    inc = {(i["dc"], i["to"]): i for w in seq.compute(db_session, pid)["waves"] for i in w["increments"]}
    assert inc[(e3, "basic")]["wave"] < inc[(t, "basic")]["wave"]
    assert not any(g["enabler"] == e3 for g in inc[(t, "on_par")]["gates"])           # only for that step
    cur = dsv.arbitrations(db_session, pid)
    dsv.revoke_arbitration(db_session, pid, cur[(e3, t, "basic")]["id"])
    assert (e3, t, "basic") not in dsv.arbitrations(db_session, pid)


def test_arbitration_page(auth_client, db_session, world):
    pid, t, e2 = world["pid"], world["t"], world["e2"]
    seq.sequence(db_session, pid)
    page = auth_client.get(f"/projects/{pid}/diagnosis/sequence")
    assert page.status_code == 200 and "Arbitrations of start conditions" in page.text and "Arbitrate" in page.text
    r = auth_client.post(f"/projects/{pid}/diagnosis/sequence/arbitrate",
                         data={"enabler": e2, "target": t, "for_level": "on_par", "min_level": "", "why": "Not needed"},
                         follow_redirects=False)
    assert r.status_code == 303 and "error" not in r.headers["location"]
    aid = dsv.arbitrations(db_session, pid)[(e2, t, "on_par")]["id"]
    page = auth_client.get(f"/projects/{pid}/diagnosis/sequence")
    assert "Not needed" in page.text
    r = auth_client.post(f"/projects/{pid}/diagnosis/sequence/arbitrations/{aid}/revoke", follow_redirects=False)
    assert r.status_code == 303
    db_session.expire_all()
    assert (e2, t, "on_par") not in dsv.arbitrations(db_session, pid)


# ── increment estimates: months, cost, reversibility (30 Nov 2026) ────────────

def test_estimates_drive_months_cost_and_reversibility(db_session, world):
    from packages.diagnosis.services import estimate_service as est
    pid, t, e1, e2 = world["pid"], world["t"], world["e1"], world["e2"]
    base = seq.compute(db_session, pid)["summary"]
    assert base["required_end_months"] == 3 * base["required_end_wave"]       # no estimate: one wave each
    assert base["cost"] == {} and base["not_estimated"] == base["increments"]
    with pytest.raises(ValueError):
        est.save(db_session, pid, dc=e1, to_level="basic", months=6, why="")
    with pytest.raises(ValueError):
        est.save(db_session, pid, dc=e1, to_level="basic", cost=1000, why="PMO")        # currency needed
    est.save(db_session, pid, dc=e1, to_level="basic", months=9, cost=120000, currency="eur", why="PMO estimate")
    est.save(db_session, pid, dc=t, to_level="on_par", months=4, cost=80000, currency="EUR", reversibility="hard",
             why="Charter")
    res = seq.compute(db_session, pid)
    s = res["summary"]
    assert s["required_end_months"] == 9 + 4                 # e1 → basic 9 months, then the target → on par 4 months
    assert s["cost"]["EUR"]["required"] == 200000 and s["estimated"] == 2
    inc = {(i["dc"], i["to"]): i for w in res["waves"] for i in w["increments"]}
    assert inc[(e1, "basic")]["months"] == 9 and inc[(e2, "basic")]["months"] == 3
    assert inc[(e2, "basic")]["slack"] == 6 and inc[(e1, "basic")]["critical"]
    assert inc[(t, "on_par")]["start"] > inc[(e1, "basic")]["end"]
    assert not s["not_applied"]                                                 # reversibility now estimated
    v = {x["key"]: x for x in seq.variants(db_session, pid)}
    assert v["chosen"]["cost"]["EUR"]["required"] == 200000 and v["chosen"]["months"] == s["required_end_months"]


def test_reversibility_orders_comparable_increments(db_session, world):
    from packages.diagnosis.services import estimate_service as est
    pid, e1, e2 = world["pid"], world["e1"], world["e2"]
    first = sorted([e1, e2])[0]
    est.save(db_session, pid, dc=first, to_level="basic", reversibility="hard", why="Contract with a vendor")
    res = seq.compute(db_session, pid, capacity=1)
    order = [i["dc"] for w in res["waves"] for i in w["increments"] if i["dc"] in (e1, e2) and i["to"] == "basic"]
    assert order[-1] == first                                                    # the easier to undo goes first
    assert any("reversible" in c for w in res["waves"] for c in w["constraints"])


def test_estimate_page(auth_client, db_session, world):
    from packages.diagnosis.services import estimate_service as est
    pid, e1 = world["pid"], world["e1"]
    seq.sequence(db_session, pid)
    page = auth_client.get(f"/projects/{pid}/diagnosis/sequence")
    assert "Record the estimate" in page.text
    r = auth_client.post(f"/projects/{pid}/diagnosis/sequence/estimate",
                         data={"dc": e1, "to_level": "basic", "months": "5", "cost": "", "currency": "EUR",
                               "reversibility": "easy", "why": "Team sizing"}, follow_redirects=False)
    assert r.status_code == 303 and "error" not in r.headers["location"]
    db_session.expire_all()
    assert est.current(db_session, pid)[(e1, "basic")]["months"] == 5
    r = auth_client.post(f"/projects/{pid}/diagnosis/sequence/estimate",
                         data={"dc": e1, "to_level": "basic", "months": "99", "why": "x"}, follow_redirects=False)
    assert "error" in r.headers["location"]


def test_partial_perimeter_lets_the_target_start(db_session, world):
    pid, t, e1 = world["pid"], world["t"], world["e1"]
    with pytest.raises(ValueError):
        dsv.arbitrate(db_session, pid, enabler=e1, target=t, for_level="on_par", min_level=None,
                      perimeter="Refining", why="x")
    dsv.arbitrate(db_session, pid, enabler=e1, target=t, for_level="on_par", min_level="basic",
                  perimeter="Refining", why="Deployed for refining first")
    inc = {(i["dc"], i["to"]): i for w in seq.compute(db_session, pid)["waves"] for i in w["increments"]}
    pm = inc[(t, "on_par")]["perimeters"]
    assert pm and pm[0]["perimeter"] == "Refining" and pm[0]["level"] == "basic"
    assert e1 not in {g["enabler"] for g in inc[(t, "on_par")]["gates"]}       # starts there without waiting
