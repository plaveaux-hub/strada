"""DC readiness and accepted risk (F-06): profiles, attained / required readiness, acceptances,
inherited risk, pages."""
from datetime import date, timedelta

import pytest

from core.models import (
    DCDOMEdge, DOMNode, Project, ProjectEdge, ProjectNode, ReadinessProfile, RiskAcceptance, Stakeholder, User,
)
from packages.dc_dashboard.services.state_service import set_ppsd_level
from packages.readiness.services import readiness_service as svc

DQ, DG, MD = "TRD.L2.DQ", "TRD.L2.DG", "TRD.L2.MD"
TODAY = date(2027, 3, 1)


def _levels(db, pid, dc, current: dict, target: dict = None):
    for d, lv in current.items():
        set_ppsd_level(db, project_id=pid, dc_anchor_id=dc, ppsd_sub=d, which="current", level=lv)
    for d, lv in (target or {}).items():
        set_ppsd_level(db, project_id=pid, dc_anchor_id=dc, ppsd_sub=d, which="target", level=lv)


@pytest.fixture
def r(auth_client, db_session):
    admin = db_session.query(User).filter(User.username == "admin").first()
    for nid in (DQ, DG, MD):
        if db_session.get(DOMNode, nid) is None:
            db_session.add(DOMNode(id=nid, level="l2_capability", label_en=nid, label_fr=nid))
    # taxonomy relations are global: start each test without those of the test capabilities
    db_session.query(DCDOMEdge).filter(DCDOMEdge.source_dc_id.in_((DQ, DG, MD)) |
                                       DCDOMEdge.target_dc_id.in_((DQ, DG, MD))).delete(synchronize_session=False)
    db_session.commit()
    p = Project(name="Readiness", client="ACME", description="", owner_id=admin.id)
    db_session.add(p)
    db_session.commit()
    pid = p.id
    n = {}
    for level, name in (("business_target", "Grow"), ("critical_capability", "Assets"),
                        ("business_process", "Maintenance"), ("business_process", "Orphan")):
        node = ProjectNode(project_id=pid, level=level, name=name)
        db_session.add(node)
        db_session.commit()
        n[name] = node

    def edge(src, tt, tgt, mt, impact="critical", target_level=None):
        db_session.add(ProjectEdge(project_id=pid, source_type="project_node", source_id=str(src), target_type=tt,
                                   target_id=str(tgt), matrix_type=mt, impact=impact, target_level=target_level))
    edge(n["Grow"].id, "project_node", n["Assets"].id, "IMP")
    edge(n["Assets"].id, "project_node", n["Maintenance"].id, "ICT", target_level="on_par")
    edge(n["Maintenance"].id, "dom_node", DQ, "ICT", target_level="on_par")
    edge(n["Maintenance"].id, "dom_node", DG, "ICT", target_level="leading")     # over-demand (CC asks on_par)
    edge(n["Orphan"].id, "dom_node", MD, "ICT", target_level="leading")          # BP serving no CC
    edge(n["Maintenance"].id, "dom_node", MD, "ICT", target_level="absent")      # "absent": no expectation
    db_session.commit()
    _levels(db_session, pid, DQ, {"people": "on_par", "process": "on_par", "system": "basic", "data": "on_par"},
            {"people": "leading", "process": "on_par", "system": "on_par", "data": "basic"})
    _levels(db_session, pid, DG, {"people": "leading", "process": "leading", "system": "leading", "data": "leading"})
    sh = Stakeholder(project_id=pid, full_name="Head of Maintenance", data_role="Other")
    db_session.add(sh)
    db_session.commit()
    return {"pid": pid, "n": n, "sh": sh, "admin": admin}


def test_pure_profile_rules():
    proj = {("X", "on_par"): {"mins": {"people": "basic", "process": "on_par", "system": None, "data": None},
                              "source": "project", "why": "w"}}
    cur = {"people": "basic", "process": "on_par"}
    assert svc.profile_for("X", "basic", {}, {})["source"] == "generic"
    assert svc.attained("X", cur, proj, {}) == "on_par"          # project profile: system / data free
    assert svc.attained("X", cur, {}, {}) == "absent"            # generic: system absent blocks basic
    assert svc.gap_against(cur, {"people": "on_par", "process": "basic", "system": None, "data": None}) == {
        "people": ["basic", "on_par"]}
    assert svc.holds({"people": "leading"}, {"people": "basic", "data": None})


def test_attained_required_and_checks(db_session, r):
    res = svc.compute(db_session, r["pid"], TODAY)
    dq, dg = res["dcs"][DQ], res["dcs"][DG]
    assert (dq["required"], dq["attained"], dq["own"], dq["status"]) == ("on_par", "basic", "uncovered", "uncovered")
    assert dq["gap"] == {"system": ["basic", "on_par"]}
    assert dq["declared_vs"] == {"people": "over", "process": "fit", "system": "fit", "data": "under"}
    assert [b.name for b in dq["exposure"]["bt"]] == ["Grow"] and [c.name for c in dq["exposure"]["cc"]] == ["Assets"]
    assert (dg["required"], dg["attained"], dg["status"]) == ("leading", "leading", "ready")
    assert dg["overdemand"][0]["cc_level"] == "on_par"
    assert res["dcs"][MD]["required"] is None and res["dcs"][MD]["status"] == "no_requirement"
    # a project profile that does not require System makes DQ ready at On Par
    svc.save_profile(db_session, r["pid"], dc_id=DQ, level="on_par",
                     mins={"people": "on_par", "process": "on_par", "system": "", "data": "basic"}, why="system later")
    db_session.commit()
    dq = svc.compute(db_session, r["pid"], TODAY)["dcs"][DQ]
    assert (dq["attained"], dq["status"], dq["profile"]["source"]) == ("on_par", "ready", "project")
    with pytest.raises(ValueError, match="Say why"):
        svc.save_profile(db_session, r["pid"], dc_id=DQ, level="basic", mins={}, why="")


def test_acceptance_inheritance_and_expiry(db_session, r):
    pid, sh = r["pid"], r["sh"]
    db_session.add(DCDOMEdge(source_dc_id=DQ, target_dc_id=DG, relation_type="feeds", status="validated"))
    db_session.commit()
    res = svc.compute(db_session, pid, TODAY)
    assert res["dcs"][DG]["inherited"] == [DQ] and res["dcs"][DG]["status"] == "uncovered"
    with pytest.raises(ValueError, match="Name who accepts"):
        svc.accept_risk(db_session, pid, dc_id=DQ, statement="x", nature="regulatory", accepted_by=None,
                        valid_until="2027-12-31", today=TODAY)
    with pytest.raises(ValueError, match="end after"):
        svc.accept_risk(db_session, pid, dc_id=DQ, statement="x", nature="regulatory", accepted_by=sh.id,
                        valid_until="2027-01-01", today=TODAY)
    with pytest.raises(ValueError, match="no risk to accept"):
        svc.accept_risk(db_session, pid, dc_id=MD, statement="x", nature="other", accepted_by=sh.id,
                        valid_until="2027-12-31", today=TODAY)
    acc = svc.accept_risk(db_session, pid, dc_id=DQ, statement="SCADA data quality checked by hand",
                          nature="regulatory", accepted_by=sh.id, valid_until="2027-06-30",
                          compensating_measures="weekly manual check", today=TODAY)
    db_session.commit()
    assert acc.required_level == "on_par" and '"system"' in acc.gap and "Grow" in acc.exposure
    res = svc.compute(db_session, pid, TODAY)
    assert res["dcs"][DQ]["status"] == "accepted"
    assert res["dcs"][DG]["status"] == "uncovered"                 # inherits, not covered
    svc.accept_risk(db_session, pid, dc_id=DG, statement="inherits DQ", nature="operational", accepted_by=sh.id,
                    valid_until="2027-06-30", covers_inherited=True, today=TODAY)
    db_session.commit()
    res = svc.compute(db_session, pid, TODAY)
    assert res["dcs"][DG]["status"] == "accepted" and res["summary"]["accepted"] == 2
    later = svc.compute(db_session, pid, date(2027, 7, 1))       # both expired
    assert later["dcs"][DQ]["status"] == "uncovered" and later["dcs"][DQ]["expired"]
    svc.withdraw(db_session, pid, acc.id, "superseded")
    db_session.commit()
    assert svc.compute(db_session, pid, TODAY)["dcs"][DQ]["status"] == "uncovered"
    with pytest.raises(ValueError, match="already withdrawn"):
        svc.withdraw(db_session, pid, acc.id, "again")


def test_pages_and_routes(auth_client, db_session, r):
    pid, sh = r["pid"], r["sh"]
    page = auth_client.get(f"/projects/{pid}/readiness")
    assert page.status_code == 200 and "Uncovered risk" in page.text and "over-demand" in page.text
    assert auth_client.get(f"/projects/{pid}/readiness?status=ready").status_code == 200
    detail = auth_client.get(f"/projects/{pid}/readiness/dc/{DQ}")
    assert detail.status_code == 200 and "Accept the risk" in detail.text and "generic" in detail.text
    assert auth_client.get(f"/projects/{pid}/readiness/dc/NOPE").status_code == 404
    until = (date.today() + timedelta(days=90)).isoformat()
    data = {"dc_id": DQ, "statement": "manual checks", "nature": "regulatory", "accepted_by": str(sh.id),
            "valid_until": until}
    r1 = auth_client.post(f"/projects/{pid}/readiness/acceptances", data=data, follow_redirects=False)
    assert "error=" in r1.headers["location"]                    # not acknowledged
    r2 = auth_client.post(f"/projects/{pid}/readiness/acceptances", data={**data, "acknowledged": "1"},
                          follow_redirects=False)
    assert "notice=" in r2.headers["location"]
    acc = db_session.query(RiskAcceptance).filter_by(project_id=pid).one()
    assert acc.nature == "regulatory" and acc.recorded_by == r["admin"].id
    assert "valid" in auth_client.get(f"/projects/{pid}/readiness/dc/{DQ}").text
    excom = auth_client.get(f"/projects/{pid}/excom")
    assert excom.status_code == 200 and "Data capabilities used below what is expected of them" in excom.text
    assert "manual checks" in excom.text
    assert auth_client.get(f"/projects/{pid}/readiness/profiles").status_code == 200
    auth_client.post(f"/projects/{pid}/readiness/profiles",
                     data={"dc_id": DQ, "level": "on_par", "min_people": "on_par", "min_system": "basic", "why": "ok"})
    assert db_session.query(ReadinessProfile).filter_by(project_id=pid).count() == 1
    auth_client.post(f"/projects/{pid}/readiness/acceptances/{acc.id}/withdraw", data={"dc_id": DQ, "reason": "fixed"})
    db_session.expire_all()
    assert db_session.get(RiskAcceptance, acc.id).status == "withdrawn"


def test_reader_cannot_accept(db_session, r):
    from types import SimpleNamespace
    from core.auth import hash_password, project_route_guard
    from core.models import ProjectMember
    pid = r["pid"]
    u = User(username="rd_reader", display_name="R", password_hash=hash_password("password123"), role="viewer",
             language="en")
    db_session.add(u)
    db_session.commit()
    db_session.add(ProjectMember(project_id=pid, user_id=u.id, role="readonly"))
    db_session.commit()
    reader = SimpleNamespace(id=u.id, role="viewer")
    for path in (f"/projects/{pid}/readiness/acceptances", f"/projects/{pid}/readiness/profiles"):
        assert project_route_guard(db_session, reader, "POST", path) is not None
    assert project_route_guard(db_session, reader, "GET", f"/projects/{pid}/readiness") is None


def test_m104_idempotent(tmp_path):
    from sqlalchemy import create_engine, inspect, text
    from migrations import m104_readiness as m
    eng = create_engine(f"sqlite:///{tmp_path / 'm104.db'}")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE projects (id INTEGER PRIMARY KEY)"))
    assert set(m.run(eng)["done"]) == {"readiness_profiles", "risk_acceptances"}
    assert m.run(eng)["done"] == []
    assert {"readiness_profiles", "risk_acceptances"} <= set(inspect(eng).get_table_names())


def test_l3_reads_its_parent_levels(db_session, r):
    l3 = DQ + ".L3.X"
    if db_session.get(DOMNode, l3) is None:
        db_session.add(DOMNode(id=l3, level="l3_sub_capability", parent_id=DQ, label_en="X", label_fr="X"))
    db_session.add(ProjectEdge(project_id=r["pid"], source_type="project_node", source_id=str(r["n"]["Maintenance"].id),
                               target_type="dom_node", target_id=l3, matrix_type="ICT", impact="critical",
                               target_level="basic"))
    db_session.commit()
    x = svc.compute(db_session, r["pid"], TODAY)["dcs"][l3]
    assert (x["levels_from"], x["attained"], x["status"]) == (DQ, "basic", "ready")


def test_whatif_sufficiency_by_readiness(db_session, r):
    from packages.whatif.services import simulation_service as sim
    from packages.whatif.services.state_service import build_snapshot
    snap = build_snapshot(db_session, r["pid"], TODAY)
    assert snap["readiness"]["a:" + DQ]["required"] == "on_par" and snap["readiness"]["a:" + DQ]["accepted_until"] is None
    base = sim.run(snap, [], ["2028"])
    rows = {x["node"]: x for x in base["readiness"]}
    assert rows["a:" + DQ]["at"]["2028"]["status"] == "uncovered" and base["sufficient"] is False
    # raise System to On Par: DQ is ready, the scenario sufficient
    up = sim.run(snap, [{"type": "set_level", "node": "a:" + DQ, "dimension": "system", "level": "on_par",
                         "date": "2027-06-30", "why": "tooling"}], ["2028"])
    assert {x["node"]: x for x in up["readiness"]}["a:" + DQ]["at"]["2028"]["status"] == "ready"
    assert up["sufficient"] is True and up["sufficient_under_risk"] is False
    # or accept the risk until the end of 2028: sufficient under accepted risk
    acc = sim.run(snap, [{"type": "accept_risk", "node": "a:" + DQ, "until": "2028", "why": "manual checks"}], ["2028"])
    assert acc["sufficient"] is True and acc["sufficient_under_risk"] is True
    assert acc["mutation_notes"][0]["applied"]
    short = sim.run(snap, [{"type": "accept_risk", "node": "a:" + DQ, "until": "2027-Q4", "why": "x"}], ["2028"])
    assert short["sufficient"] is False                               # the acceptance ends before
    bad = sim.run(snap, [{"type": "accept_risk", "node": "a:" + MD, "until": "2028", "why": "x"}], ["2028"])
    assert not bad["mutation_notes"][0]["applied"]


def test_relations_layers_conditions_and_dsm(auth_client, db_session, r):
    from packages.readiness.services import relations_service as rel
    pid = r["pid"]
    # taxonomy: DG depends on DQ (precedence: the source relies on the target); MD feeds DG
    db_session.add_all([
        DCDOMEdge(source_dc_id=DG, target_dc_id=DQ, relation_type="depends_on", status="validated", weight=4),
        DCDOMEdge(source_dc_id=MD, target_dc_id=DG, relation_type="feeds", status="validated"),
        DCDOMEdge(source_dc_id=DQ, target_dc_id=MD, relation_type="improves", status="proposed"),
    ])
    db_session.commit()
    # the DOM OWL reference relations are loaded too: look only at the test capabilities
    mine = lambda rels: [x for x in rels if x["source"] in (DQ, DG, MD) and x["target"] in (DQ, DG, MD)]  # noqa: E731
    rels = mine(rel.effective(db_session, pid))
    assert {(x["source"], x["type"]) for x in rels} == {(DG, "depends_on"), (MD, "feeds")}
    dep = next(x for x in rels if x["type"] == "depends_on")
    assert rel.reliance(dep) == [(DQ, DG)] and rel.reliance(next(x for x in rels if x["type"] == "feeds")) == [(MD, DG)]
    # DG inherits DQ's uncovered risk through the precedence relation
    res = svc.compute(db_session, pid, TODAY)
    assert res["dcs"][DG]["inherited"] == [DQ] and res["dcs"][DQ]["downstream"] == [DG]
    # readiness condition: DG cannot be ready at Leading unless DQ is ready at On Par (DQ is Basic)
    with pytest.raises(ValueError, match="precedence"):
        rel.save_refinement(db_session, pid, source=MD, target=DG, relation_type="feeds", action="reweight",
                            why="x", for_level="leading", min_source_level="on_par")
    rel.save_refinement(db_session, pid, source=DG, target=DQ, relation_type="depends_on", action="reweight",
                        why="quality first", for_level="leading", min_source_level="on_par")
    db_session.commit()
    dg = svc.compute(db_session, pid, TODAY)["dcs"][DG]
    assert dg["attained"] == "on_par" and dg["held_by"] == [{"by": DQ, "for_level": "leading", "min": "on_par"}]
    # the same condition in What-If: raising DQ's System releases DG
    from packages.whatif.services import simulation_service as sim
    from packages.whatif.services.state_service import build_snapshot
    snap = build_snapshot(db_session, pid, TODAY)
    base = {x["node"]: x for x in sim.run(snap, [], ["2028"])["readiness"]}
    assert base["a:" + DG]["at"]["2028"]["level"] == "on_par"
    up = {x["node"]: x for x in sim.run(snap, [{"type": "set_level", "node": "a:" + DQ, "dimension": "system",
                                                  "level": "on_par", "date": "2027-06-30", "why": "x"}], ["2028"])["readiness"]}
    assert up["a:" + DG]["at"]["2028"]["level"] == "leading"
    # remove the flow relation for this project; add a loop to see the cycle and the block
    rel.save_refinement(db_session, pid, source=MD, target=DG, relation_type="feeds", action="remove", why="not here")
    rel.save_refinement(db_session, pid, source=DQ, target=DG, relation_type="depends_on", action="add", why="loop")
    db_session.commit()
    rels = mine(rel.effective(db_session, pid))
    assert not any(x["type"] == "feeds" for x in rels)
    assert rel.precedence_cycles(rels)
    m = rel.dsm(rels, {DQ: "DQ", DG: "DG"})
    assert m["blocks"] == [sorted([DG, DQ])] and (DG, DQ) in m["cells"]
    with pytest.raises(ValueError, match="no such validated relation"):
        rel.save_refinement(db_session, pid, source=DQ, target=MD, relation_type="improves", action="remove", why="x")
    page = auth_client.get(f"/projects/{pid}/readiness/dsm?layers=precedence")
    assert page.status_code == 200 and "Design Structure Matrix" in page.text and "loops" in page.text
    detail = auth_client.get(f"/projects/{pid}/readiness/dc/{DG}")
    assert "Held below" in detail.text
    r2 = auth_client.post(f"/projects/{pid}/readiness/relations",
                          data={"source": MD, "target": DQ, "relation_type": "conditions", "action": "add", "why": "framing"},
                          follow_redirects=False)
    assert "error" not in r2.headers["location"]
    assert any(x["type"] == "conditions" for x in rel.effective(db_session, pid))


def test_natives_are_assessed_on_their_own_levels(r, db_session, auth_client):
    from core.models import DCMapping, DCNative, DCStateIndicator
    pid = r["pid"]
    natives = {}
    for name, cov, lv in (("DQ for SCADA", "full", "basic"), ("DQ for finance", "full", "on_par"),
                          ("DQ lab", "partial", None)):
        n = DCNative(project_id=pid, name=name)
        db_session.add(n)
        db_session.flush()
        db_session.add(DCMapping(project_id=pid, ou_name=name, dom_dc_id=DQ, native_id=n.id, coverage=cov))
        if lv:
            for d in ("people", "process", "system", "data"):
                db_session.add(DCStateIndicator(project_id=pid, native_id=n.id, dimension="ppsd", ppsd_sub=d,
                                                current_value="unknown", current_level=lv))   # m121
        natives[name] = n
    db_session.commit()
    res = svc.compute(db_session, pid, TODAY)
    out = {x["native"].name: x for x in svc.natives_readiness(db_session, pid, DQ, res["dcs"][DQ], res)}
    assert out["DQ for finance"]["ready"] and not out["DQ for SCADA"]["ready"]
    assert not out["DQ lab"]["assessed"]
    # V75-7: per native, no aggregate — the anchor has no level, each native is its own row
    anchor = res["dcs"][DQ]
    assert anchor["status"] == "natives" and anchor["attained"] is None
    assert sorted(anchor["natives"]) == sorted(f"n:{n.id}" for n in natives.values())
    fin = res["dcs"][f"n:{natives['DQ for finance'].id}"]
    scada = res["dcs"][f"n:{natives['DQ for SCADA'].id}"]
    assert fin["native"] and fin["anchor"] == DQ and fin["required"] == anchor["required"]
    assert fin["own"] == "ready" and scada["own"] in ("uncovered", "accepted")
    assert f"n:{natives['DQ for finance'].id}" not in svc.required_by_dc(db_session, pid, TODAY)
    page = auth_client.get(f"/projects/{pid}/readiness/dc/{DQ}")
    assert page.status_code == 200 and "DQ for SCADA" in page.text and "not assessed" in page.text
    npage = auth_client.get(f"/projects/{pid}/readiness/dc/n:{natives['DQ for SCADA'].id}")
    assert npage.status_code == 200 and "DQ for SCADA" in npage.text and "Native on" in npage.text
    assert auth_client.get(f"/projects/{pid}/readiness").status_code == 200
