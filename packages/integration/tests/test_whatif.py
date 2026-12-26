"""What-If mode (F-04) on live data: snapshot, natives, prerequisites, scenarios, pages, promotion."""
import json

import pytest

from core.models import (
    DCMapping, DCNative, DCPrerequisite, DCRELink, DecisionCase, DecisionOption, DOMNode, Project,
    ProjectEdge, ProjectNode, User, WhatIfScenario,
)
from packages.dc_dashboard.services.state_service import set_ppsd_level
from packages.matrices.services import re_effect_service as effects
from packages.matrices.services import re_plan_service as plans
from packages.whatif.services import scenario_service as svc
from packages.whatif.services.state_service import build_snapshot

DG, DQ, OTHER = "TWI.L2.DG", "TWI.L2.DQ", "TWI.L2.OT"
X = {"X-Requested-With": "XMLHttpRequest"}


@pytest.fixture
def w(auth_client, db_session):
    admin = db_session.query(User).filter(User.username == "admin").first()
    for nid in (DG, DQ, OTHER):
        if db_session.get(DOMNode, nid) is None:
            db_session.add(DOMNode(id=nid, level="l2_capability", label_en=nid, label_fr=nid))
    p = Project(name="What-If", client="ACME", description="", owner_id=admin.id)
    db_session.add(p)
    db_session.commit()
    pid = p.id
    nodes = {}
    for level, name in (("business_target", "Grow EBITDA"), ("critical_capability", "Reliable assets"),
                        ("business_process", "Maintenance"), ("realization", "DG programme"),
                        ("realization", "DQ tooling")):
        n = ProjectNode(project_id=pid, level=level, name=name,
                        node_subtype="programme" if level == "realization" else None)
        db_session.add(n)
        db_session.commit()
        nodes[name] = n
    # BT → CC → BP → DQ, every link strong: DQ is at stake
    for src, tgt, mt, tt in ((nodes["Grow EBITDA"].id, nodes["Reliable assets"].id, "IMP", "project_node"),
                             (nodes["Reliable assets"].id, nodes["Maintenance"].id, "ICT", "project_node"),
                             (nodes["Maintenance"].id, DQ, "ICT", "dom_node")):
        db_session.add(ProjectEdge(project_id=pid, source_type="project_node", source_id=str(src), target_type=tt,
                                   target_id=str(tgt), matrix_type=mt, impact="critical"))
    db_session.commit()
    for dc, cur, tgt in ((DG, "absent", "basic"), (DQ, "basic", "on_par")):
        set_ppsd_level(db_session, project_id=pid, dc_anchor_id=dc, ppsd_sub="process", which="current", level=cur)
        set_ppsd_level(db_session, project_id=pid, dc_anchor_id=dc, ppsd_sub="process", which="target", level=tgt)
    dg_re, dq_re = nodes["DG programme"], nodes["DQ tooling"]
    plans.upsert_plan(db_session, project_id=pid, re_node_id=dg_re.id, user_id=admin.id, grain="quarter",
                      start="2027-Q1", end="2027-Q4", build_budget=400, currency="EUR")
    plans.upsert_plan(db_session, project_id=pid, re_node_id=dq_re.id, user_id=admin.id, grain="quarter",
                      start="2027-Q1", end="2027-Q2", build_budget=200, currency="EUR")
    db_session.add_all([DCRELink(project_id=pid, dc_node_id=DG, re_node_id=dg_re.id, dc_action="evolution"),
                        DCRELink(project_id=pid, dc_node_id=DQ, re_node_id=dq_re.id, dc_action="evolution")])
    db_session.commit()
    effects.set_effect(db_session, project_id=pid, re_node_id=dg_re.id, dom_node_id=DG, dimension="process",
                       to_level="basic", when="2027-Q4", user_id=admin.id)
    effects.set_effect(db_session, project_id=pid, re_node_id=dq_re.id, dom_node_id=DQ, dimension="process",
                       to_level="on_par", when="2027-Q2", user_id=admin.id)
    db_session.commit()
    return {"pid": pid, "admin": admin, "dg_re": dg_re, "dq_re": dq_re}


def test_snapshot_from_live_data(db_session, w):
    snap = build_snapshot(db_session, w["pid"])
    assert {"a:" + DG, "a:" + DQ} <= set(snap["nodes"])
    assert snap["nodes"]["a:" + DQ]["levels"]["process"] == {"current": "basic", "target": "on_par"}
    assert snap["stake"] == {"a:" + DQ: ["Grow EBITDA"]}
    assert {(e["node"], e["to_level"], e["date"]) for e in snap["effects"]} == {
        ("a:" + DG, "basic", "2027-12-31"), ("a:" + DQ, "on_par", "2027-06-30")}
    assert snap["realizations"][str(w["dq_re"].id)]["build_budget"] == 200.0


def test_project_prerequisite_holds_the_quality_effect_and_waiver(db_session, w):
    nodes = build_snapshot(db_session, w["pid"])["nodes"]
    svc.save_prerequisite(db_session, w["pid"], source="a:" + DG, target="a:" + DQ, dimension="all",
                          min_level="basic", action="add", why="governance first", user_id=None, nodes=nodes)
    db_session.commit()
    sc = svc.create(db_session, w["pid"], name="Plan", purpose=None, checkpoints=["2027-H1", "2028"], user_id=None)
    r = svc.compute(db_session, sc)
    dq = next(t for t in r["targets"] if t["node"] == "a:" + DQ)
    assert dq["at"]["2027-H1"]["status"] == "partially_met" and dq["first_met"] == "2027-12-31"
    assert r["held"][0]["blockers"][0]["layer"] == "project" and r["sufficient"] is True
    with pytest.raises(ValueError, match="Say why"):
        svc.save_prerequisite(db_session, w["pid"], source="a:" + DG, target="a:" + DQ, dimension="all",
                              min_level="basic", action="add", why=" ", user_id=None, nodes=nodes)


def test_taxonomy_defaults_are_refined_by_the_project(db_session, w, monkeypatch):
    import core.taxonomy_prerequisites as tp
    default = {"source": "a:" + DG, "target": "a:" + DQ, "dimension": "process", "min_level": "on_par",
               "why": "author default", "layer": "taxonomy"}
    monkeypatch.setattr(tp, "default_prerequisites", lambda: (default,))
    snap = build_snapshot(db_session, w["pid"])
    assert snap["prerequisites"] == [default]
    db_session.add(DCPrerequisite(project_id=w["pid"], source="a:" + DG, target="a:" + DQ, dimension="process",
                                  min_level="basic", action="override", why="basic is enough here"))
    db_session.commit()
    p = build_snapshot(db_session, w["pid"])["prerequisites"][0]
    assert (p["layer"], p["min_level"], p["overrides"]["min_level"]) == ("project", "basic", "on_par")
    row = db_session.query(DCPrerequisite).filter_by(project_id=w["pid"]).one()
    row.action, row.min_level = "waive", None
    db_session.commit()
    snap = build_snapshot(db_session, w["pid"])
    assert snap["prerequisites"] == [] and snap["waived"][0]["waived"]["why"] == "basic is enough here"


def test_natives_many_to_many_and_unanchored(db_session, w):
    a = svc.save_native(db_session, w["pid"], native_id=None, name="DQ for SCADA", description=None,
                        owner_ou_id=None, user_id=None)
    b = svc.save_native(db_session, w["pid"], native_id=None, name="Customer hub", description=None,
                        owner_ou_id=None, user_id=None)
    c = svc.save_native(db_session, w["pid"], native_id=None, name="Shop-floor data", description=None,
                        owner_ou_id=None, user_id=None)
    svc.map_native(db_session, w["pid"], a, dc_id=DQ, coverage="full")
    svc.map_native(db_session, w["pid"], b, dc_id=DQ, coverage="partial")
    svc.map_native(db_session, w["pid"], b, dc_id=OTHER, coverage="full")
    svc.set_native_levels(db_session, a, {"process": {"current": "absent", "target": "on_par"}}, None)
    db_session.commit()
    snap = build_snapshot(db_session, w["pid"])
    assert {x["key"] for x in snap["nodes"]["n:%d" % b.id]["anchors"]} == {"a:" + DQ, "a:" + OTHER}
    assert snap["nodes"]["n:%d" % c.id]["anchors"] == []
    sc = svc.create(db_session, w["pid"], name="Natives", purpose=None, checkpoints=["2028"], user_id=None)
    r = svc.compute(db_session, sc)
    dq = next(t for t in r["targets"] if t["node"] == "a:" + DQ)
    assert dq["driven_by_natives"] and dq["current"] == "absent"            # DQ for SCADA drives it
    assert dq["at"]["2028"]["level"] == "on_par"                            # the anchor's effect reached it
    assert "n:%d" % c.id in r["unanchored"]
    with pytest.raises(ValueError, match="already exists"):
        svc.save_native(db_session, w["pid"], native_id=None, name="DQ for SCADA", description=None,
                        owner_ou_id=None, user_id=None)


def test_pages_mutations_compare_and_promote(auth_client, db_session, w):
    pid = w["pid"]
    assert auth_client.get(f"/projects/{pid}/whatif").status_code == 200
    r = auth_client.post(f"/projects/{pid}/whatif", data={"name": "Late DQ", "checkpoints": "2027-H1, 2028"},
                         follow_redirects=False)
    sid = int(r.headers["location"].rsplit("/", 1)[1])
    page = auth_client.get(f"/projects/{pid}/whatif/{sid}")
    assert page.status_code == 200 and "Targets" in page.text and "⚑" in page.text

    r = auth_client.post(f"/projects/{pid}/whatif/{sid}/mutations",
                         data={"type": "shift_re", "re": str(w["dq_re"].id), "months": "12", "why": ""},
                         follow_redirects=False)
    assert "error=" in r.headers["location"]                                # the reason is mandatory
    auth_client.post(f"/projects/{pid}/whatif/{sid}/mutations",
                     data={"type": "shift_re", "re": str(w["dq_re"].id), "months": "12", "why": "vendor late"})
    auth_client.post(f"/projects/{pid}/whatif/{sid}/mutations",
                     data={"type": "add_re", "name": "Quick win", "start": "2027-Q1", "end": "2027-Q1",
                           "build_budget": "50", "currency": "EUR", "node": "a:" + OTHER, "dimension": "process",
                           "level": "basic", "share": "", "why": "test"})
    sc = db_session.get(WhatIfScenario, sid)
    db_session.refresh(sc)
    assert [m["type"] for m in svc.mutations_of(sc)] == ["shift_re", "add_re"]
    page = auth_client.get(f"/projects/{pid}/whatif/{sid}")
    assert "Shift DQ tooling by +12 month(s)" in page.text and "2028-06-30" in page.text

    auth_client.post(f"/projects/{pid}/whatif/{sid}/mutations/1/delete")
    db_session.refresh(sc)
    assert len(svc.mutations_of(sc)) == 1

    r = auth_client.post(f"/projects/{pid}/whatif/{sid}/duplicate", follow_redirects=False)
    sid2 = int(r.headers["location"].rsplit("/", 1)[1])
    cmp_page = auth_client.get(f"/projects/{pid}/whatif/compare?ids={sid}&ids={sid2}")
    assert cmp_page.status_code == 200 and "on the front" in cmp_page.text
    assert "error=" in auth_client.get(f"/projects/{pid}/whatif/compare?ids={sid}", follow_redirects=False).headers["location"]

    case = DecisionCase(project_id=pid, title="DQ plan", status="qualified")
    db_session.add(case)
    db_session.commit()
    r = auth_client.post(f"/projects/{pid}/whatif/{sid}/promote", data={"case_id": str(case.id)}, follow_redirects=False)
    assert r.headers["location"].endswith(f"/decisions/{case.id}")
    opt = db_session.query(DecisionOption).filter_by(case_id=case.id).one()
    assert opt.title == "What-If: Late DQ" and "vendor late" in opt.description
    assert json.loads(opt.dependencies)[0] == {"type": "whatif_scenario", "id": sid, "label": "Late DQ"}
    db_session.refresh(sc)
    assert (sc.status, sc.promoted_option_id) == ("promoted", opt.id)

    assert auth_client.get(f"/projects/{pid}/whatif/natives").status_code == 200
    r = auth_client.post(f"/projects/{pid}/whatif/natives",
                         data={"name": "Asset data", "anchor": DQ, "coverage": "full", "process_current": "basic",
                               "process_target": "leading"}, follow_redirects=False)
    assert r.status_code == 303
    n = db_session.query(DCNative).filter_by(project_id=pid, name="Asset data").one()
    assert db_session.query(DCMapping).filter_by(native_id=n.id, dom_dc_id=DQ).one().coverage == "full"
    assert auth_client.get(f"/projects/{pid}/whatif/prerequisites").status_code == 200
    r = auth_client.post(f"/projects/{pid}/whatif/prerequisites",
                         data={"source": "a:" + DG, "target": "a:" + DQ, "dimension": "process",
                               "min_level": "basic", "action": "add", "why": "governance first"},
                         follow_redirects=False)
    assert "error" not in r.headers["location"]
    assert db_session.query(DCPrerequisite).filter_by(project_id=pid).count() == 1


def test_m102_backfills_natives_from_mappings(tmp_path):
    from sqlalchemy import create_engine, text
    from migrations import m102_whatif as m
    eng = create_engine(f"sqlite:///{tmp_path / 'm102.db'}")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE projects (id INTEGER PRIMARY KEY)"))
        c.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY)"))
        c.execute(text("CREATE TABLE org_units (id INTEGER PRIMARY KEY)"))
        c.execute(text("CREATE TABLE decision_cases (id INTEGER PRIMARY KEY)"))
        c.execute(text("CREATE TABLE decision_options (id INTEGER PRIMARY KEY)"))
        c.execute(text("CREATE TABLE dc_mappings (id INTEGER PRIMARY KEY, project_id INTEGER, ou_name TEXT, dom_dc_id TEXT)"))
        c.execute(text("INSERT INTO dc_mappings VALUES (1, 1, 'Customer hub', 'A'), (2, 1, 'Customer hub', 'B'), "
                       "(3, 1, 'DQ SCADA', 'B'), (4, 2, 'Customer hub', 'A')"))
    m.run(eng)
    m.run(eng)
    with eng.connect() as c:
        natives = c.execute(text("SELECT project_id, name FROM dc_natives ORDER BY project_id, name")).fetchall()
        assert natives == [(1, "Customer hub"), (1, "DQ SCADA"), (2, "Customer hub")]
        rows = c.execute(text("SELECT id, native_id FROM dc_mappings ORDER BY id")).fetchall()
        assert rows[0][1] == rows[1][1] != rows[3][1] and all(r[1] for r in rows)


def test_reader_cannot_write(auth_client, db_session, w):
    from core.auth import hash_password, project_route_guard
    from core.models import ProjectMember
    from types import SimpleNamespace
    pid = w["pid"]
    u = User(username="wi_reader", display_name="Reader", password_hash=hash_password("password123"),
             role="viewer", language="en")
    db_session.add(u)
    db_session.commit()
    db_session.add(ProjectMember(project_id=pid, user_id=u.id, role="readonly"))
    db_session.commit()
    sc = svc.create(db_session, pid, name="Shared", purpose=None, checkpoints=["2028"], user_id=None)
    db_session.commit()
    sid = sc.id
    reader = SimpleNamespace(id=u.id, role="viewer")
    for path in (f"/projects/{pid}/whatif", f"/projects/{pid}/whatif/{sid}/mutations",
                 f"/projects/{pid}/whatif/natives", f"/projects/{pid}/whatif/prerequisites"):
        assert project_route_guard(db_session, reader, "POST", path) is not None, path
    assert project_route_guard(db_session, reader, "GET", f"/projects/{pid}/whatif/{sid}") is None

    c = auth_client._c
    c.cookies.clear()
    c.get("/login")
    tok = c.cookies.get("csrf_token")
    c.post("/login", data={"username": "wi_reader", "password": "password123"},
           headers={"X-CSRF-Token": tok} if tok else {}, follow_redirects=False)
    H = {"X-CSRF-Token": c.cookies.get("csrf_token")}
    page = c.get(f"/projects/{pid}/whatif/{sid}")
    assert page.status_code == 200 and "Add the change" not in page.text
    c.post(f"/projects/{pid}/whatif/{sid}/mutations", headers=H,
           data={"type": "cancel_re", "re": str(w["dq_re"].id), "why": "x"}, follow_redirects=False)
    c.post(f"/projects/{pid}/whatif", headers=H, data={"name": "Sneaky", "checkpoints": "2028"}, follow_redirects=False)
    db_session.expire_all()
    assert svc.mutations_of(db_session.get(WhatIfScenario, sid)) == []
    assert db_session.query(WhatIfScenario).filter_by(project_id=pid).count() == 1
