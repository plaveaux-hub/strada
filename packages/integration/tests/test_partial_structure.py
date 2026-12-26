"""Partial structure (F-07): dummy CC / BP, attachments, moves, overview, pages, import, migration."""
import pandas as pd
import pytest

from core.models import DOMNode, EdgeMove, Project, ProjectEdge, ProjectNode, User
from packages.matrices.services import structure_service as svc

DQ, DG = "TPS.L2.DQ", "TPS.L2.DG"


@pytest.fixture
def s(auth_client, db_session):
    admin = db_session.query(User).filter(User.username == "admin").first()
    for nid in (DQ, DG):
        if db_session.get(DOMNode, nid) is None:
            db_session.add(DOMNode(id=nid, level="l2_capability", label_en=nid, label_fr=nid))
    p = Project(name="Partial", client="ACME", description="", owner_id=admin.id)
    db_session.add(p)
    db_session.commit()
    n = {}
    for level, name in (("business_target", "Grow"), ("business_target", "Comply"),
                        ("critical_capability", "Assets"), ("critical_capability", "Billing"),
                        ("business_process", "Maintenance")):
        node = ProjectNode(project_id=p.id, level=level, name=name)
        db_session.add(node)
        db_session.commit()
        n[name] = node
    # Grow → Assets (IMP, critical); Assets → Maintenance (ICT)
    db_session.add_all([
        ProjectEdge(project_id=p.id, source_type="project_node", source_id=str(n["Grow"].id),
                    target_type="project_node", target_id=str(n["Assets"].id), matrix_type="IMP", impact="critical"),
        ProjectEdge(project_id=p.id, source_type="project_node", source_id=str(n["Assets"].id),
                    target_type="project_node", target_id=str(n["Maintenance"].id), matrix_type="ICT",
                    impact="critical"),
    ])
    db_session.commit()
    return {"pid": p.id, "n": n, "admin": admin}


def _edge(db, pid, src, tgt):
    return db.query(ProjectEdge).filter_by(project_id=pid, source_id=str(src), target_id=str(tgt)).first()


def test_attach_through_dummies_and_coarse_flags(db_session, s):
    pid, n = s["pid"], s["n"]
    r = svc.attach_dc(db_session, pid, dc_id=DQ, parent_id=n["Assets"].id, impact="critical", target_level="on_par")
    db_session.commit()
    bp = r["bp"]
    assert bp.is_dummy and bp.level == "business_process" and bp.name == "Unmodelled processes — Assets"
    assert _edge(db_session, pid, n["Assets"].id, bp.id).impact == "critical"
    e = _edge(db_session, pid, bp.id, DQ)
    assert (e.matrix_type, e.impact, e.target_level) == ("ICT", "critical", "on_par")
    # reused, then a named one
    again = svc.attach_dc(db_session, pid, dc_id=DG, parent_id=n["Assets"].id, impact="critical")
    assert again["bp"].id == bp.id and not again["created"]
    named = svc.attach_dc(db_session, pid, dc_id=DG, parent_id=n["Billing"].id, bp_name="Invoicing, to describe")
    assert named["bp"].name == "Invoicing, to describe"
    with pytest.raises(ValueError, match="already attached"):
        svc.attach_dc(db_session, pid, dc_id=DQ, parent_id=n["Assets"].id)
    # through a BT: dummy CC carrying a dummy BP
    bt = svc.attach_dc(db_session, pid, dc_id=DG, parent_id=n["Comply"].id, impact="highly_significant")
    db_session.commit()
    assert bt["cc"].is_dummy and bt["cc"].level == "critical_capability" and bt["bp"].is_dummy
    assert (bt["cc"].name, bt["bp"].name) == ("Unmodelled capabilities — Comply", "Unmodelled processes — Comply")
    assert _edge(db_session, pid, n["Comply"].id, bt["cc"].id).matrix_type == "IMP"
    with pytest.raises(ValueError, match="critical capability or a business target"):
        svc.attach_dc(db_session, pid, dc_id=DQ, parent_id=n["Maintenance"].id)

    cm = svc.coarse_map(db_session, pid)
    assert cm["dc"] == {DQ: "bp", DG: "cc"}
    assert cm["bt"] == {str(n["Grow"].id): "bp", str(n["Comply"].id): "cc"}

    from packages.whatif.services.state_service import build_snapshot
    snap = build_snapshot(db_session, pid)
    assert snap["stake"]["a:" + DQ] == ["Grow"] and snap["coarse"]["a:" + DQ] == "bp"
    assert snap["coarse"]["a:" + DG] == "cc"
    from packages.excom.services.excom_service import get_bt_alignment
    rows = {r["bt_name"]: r for r in get_bt_alignment(db_session, project_id=pid)}
    assert rows["Grow"]["coarse"] == "bp" and rows["Comply"]["coarse"] == "cc" and DQ in rows["Grow"]["chain"]["dcs"]


def test_move_copy_merge_and_log(db_session, s):
    pid, n = s["pid"], s["n"]
    imp = _edge(db_session, pid, n["Grow"].id, n["Assets"].id)
    with pytest.raises(ValueError, match="Say why"):
        svc.move_edge(db_session, pid, imp.id, end="source", to_id=n["Comply"].id, why=" ")
    r = svc.move_edge(db_session, pid, imp.id, end="source", to_id=n["Comply"].id, why="reorganisation")
    db_session.commit()
    e = r["edge"]
    assert (e.id, e.source_id, e.impact, e.stale) == (imp.id, str(n["Comply"].id), "critical", True)
    assert e.stale_reason == f"edge_moved:{n['Comply'].id}"
    log = db_session.query(EdgeMove).filter_by(project_id=pid).one()
    assert (log.from_id, log.to_id, log.other_id, log.mode, log.why) == (
        str(n["Grow"].id), str(n["Comply"].id), str(n["Assets"].id), "move", "reorganisation")
    with pytest.raises(ValueError, match="already there"):
        svc.move_edge(db_session, pid, imp.id, end="source", to_id=n["Comply"].id, why="x")
    with pytest.raises(ValueError, match="Unknown element"):       # wrong level
        svc.move_edge(db_session, pid, imp.id, end="source", to_id=n["Billing"].id, why="x")
    # copy back to Grow, then a move onto the existing pair is refused unless merged
    c = svc.move_edge(db_session, pid, imp.id, end="source", to_id=n["Grow"].id, why="both", mode="copy")
    db_session.commit()
    assert c["edge"].id != imp.id and _edge(db_session, pid, n["Comply"].id, n["Assets"].id) is not None
    with pytest.raises(ValueError, match="already exists"):
        svc.move_edge(db_session, pid, imp.id, end="source", to_id=n["Grow"].id, why="x")
    m = svc.move_edge(db_session, pid, imp.id, end="source", to_id=n["Grow"].id, why="undo", merge=True)
    db_session.commit()
    assert m["mode"] == "merge" and _edge(db_session, pid, n["Comply"].id, n["Assets"].id) is None
    # the DC end does not move
    dc = svc.attach_dc(db_session, pid, dc_id=DQ, parent_id=n["Billing"].id)["edge"]
    db_session.commit()
    with pytest.raises(ValueError, match="data capability end"):
        svc.move_edge(db_session, pid, dc.id, end="target", to_id=n["Maintenance"].id, why="x")
    svc.confirm_scores(db_session, pid, m["edge"].id)
    db_session.commit()
    assert not m["edge"].stale


def test_split_promote_dissolve_and_overview(db_session, s):
    pid, n = s["pid"], s["n"]
    r = svc.attach_dc(db_session, pid, dc_id=DQ, parent_id=n["Assets"].id, impact="critical")
    svc.attach_dc(db_session, pid, dc_id=DG, parent_id=n["Assets"].id, impact="significant")
    db_session.commit()
    dummy = r["bp"]
    ov = svc.overview(db_session, pid)
    d = ov["dummies"][0]
    assert d["node"].id == dummy.id and set(d["dcs"]) == {DQ, DG}
    assert [x.name for x in d["real_siblings"]] == ["Maintenance"]          # refinement proposed
    assert {x["node"].name for x in ov["debt"]} == {"Assets", "Grow"}
    with pytest.raises(ValueError, match="once empty"):
        svc.dissolve(db_session, pid, dummy.id)
    links = {e.target_id: e for e in d["dc_links"]}
    moved = svc.split_dummy(db_session, pid, dummy.id, [(links[DQ].id, n["Maintenance"].id, "copy"),
                                                        (links[DG].id, "", "move")], why="process modelled")
    db_session.commit()
    assert moved == 1
    ov = svc.overview(db_session, pid)
    assert ov["redundant"][0]["dc"] == DQ and len(ov["moved"]) == 1         # copied: on both
    svc.split_dummy(db_session, pid, dummy.id, [(links[DG].id, n["Maintenance"].id, "move")], why="done")
    db_session.commit()
    dq_dummy = _edge(db_session, pid, dummy.id, DQ)
    db_session.delete(dq_dummy)
    db_session.commit()
    name = svc.dissolve(db_session, pid, dummy.id)
    db_session.commit()
    assert name.startswith("Unmodelled") and db_session.get(ProjectNode, dummy.id) is None
    assert _edge(db_session, pid, n["Assets"].id, dummy.id) is None          # its upward link went too
    other = svc.attach_dc(db_session, pid, dc_id=DQ, parent_id=n["Billing"].id)["bp"]
    db_session.commit()
    svc.promote(db_session, pid, other.id, name="Invoicing")
    db_session.commit()
    assert (other.is_dummy, other.name) == (False, "Invoicing")
    with pytest.raises(ValueError, match="not a dummy"):
        svc.promote(db_session, pid, other.id)


def test_deleting_a_node_removes_its_links(db_session, s):
    from packages.matrices.services import node_service
    pid, n = s["pid"], s["n"]
    node_service.delete_node(db_session, n["Assets"])
    db_session.commit()
    assert db_session.query(ProjectEdge).filter_by(project_id=pid).count() == 0


def test_pages_and_routes(auth_client, db_session, s):
    pid, n = s["pid"], s["n"]
    page = auth_client.get(f"/projects/{pid}/structure")
    assert page.status_code == 200 and "Modelling debt" in page.text
    r = auth_client.post(f"/projects/{pid}/structure/attach",
                         data={"dc_id": DQ, "parent_id": str(n["Assets"].id), "impact": "critical",
                               "back": f"/projects/{pid}/structure"}, follow_redirects=False)
    assert r.status_code == 303 and "notice=" in r.headers["location"]
    dummy = db_session.query(ProjectNode).filter_by(project_id=pid, is_dummy=True).one()
    page = auth_client.get(f"/projects/{pid}/structure")
    assert "Unmodelled processes" in page.text and "split this dummy" in page.text
    detail = auth_client.get(f"/projects/{pid}/nodes/business_process/{dummy.id}?tab=links")
    assert detail.status_code == 200 and "Linked below" in detail.text and "Promote to a real element" in detail.text
    matrix = auth_client.get(f"/projects/{pid}/matrix/cc_bp")
    assert matrix.status_code == 200 and "Unmodelled processes — Assets ◌" in matrix.text

    imp = _edge(db_session, pid, n["Grow"].id, n["Assets"].id)
    back = f"/projects/{pid}/nodes/critical_capability/{n['Assets'].id}?tab=links"
    r = auth_client.post(f"/projects/{pid}/structure/edges/{imp.id}/move",
                         data={"end": "source", "to_id": str(n["Comply"].id), "why": "", "back": back},
                         follow_redirects=False)
    assert "error=" in r.headers["location"] and r.headers["location"].startswith(back)
    auth_client.post(f"/projects/{pid}/structure/edges/{imp.id}/move",
                     data={"end": "source", "to_id": str(n["Comply"].id), "why": "new owner", "back": back})
    db_session.expire_all()
    assert db_session.get(ProjectEdge, imp.id).source_id == str(n["Comply"].id)
    detail = auth_client.get(back)
    assert "moved — scores to review" in detail.text
    auth_client.post(f"/projects/{pid}/structure/edges/{imp.id}/confirm", data={"back": back})
    db_session.expire_all()
    assert not db_session.get(ProjectEdge, imp.id).stale
    r = auth_client.post(f"/projects/{pid}/structure/edges/{imp.id}/move",
                         data={"end": "source", "to_id": str(n["Grow"].id), "why": "x", "back": "https://evil.example/"},
                         follow_redirects=False)
    assert r.headers["location"].startswith(f"/projects/{pid}/structure")


def test_reader_cannot_restructure(db_session, s):
    from types import SimpleNamespace
    from core.auth import hash_password, project_route_guard
    from core.models import ProjectMember
    pid = s["pid"]
    u = User(username="ps_reader", display_name="R", password_hash=hash_password("password123"), role="viewer",
             language="en")
    db_session.add(u)
    db_session.commit()
    db_session.add(ProjectMember(project_id=pid, user_id=u.id, role="readonly"))
    db_session.commit()
    reader = SimpleNamespace(id=u.id, role="viewer")
    for path in (f"/projects/{pid}/structure/attach", f"/projects/{pid}/structure/edges/1/move",
                 f"/projects/{pid}/structure/dummies/1/promote"):
        assert project_route_guard(db_session, reader, "POST", path) is not None, path
    assert project_route_guard(db_session, reader, "GET", f"/projects/{pid}/structure") is None


def test_import_flags_dummies(db_session, s):
    from core.importer import _import_standard
    pid = s["pid"]
    df = pd.DataFrame({"Name": ["Pricing", "Unknown processes"], "Dummy": ["", "yes"]})
    r = _import_standard(db_session, df, pid, "business_process", None,
                         {"hierarchy_strategy": "flat", "name_column": "Name", "dummy_column": "Dummy"}, "skip")
    db_session.commit()
    assert r["imported"] == 2
    got = {x.name: x.is_dummy for x in db_session.query(ProjectNode).filter_by(project_id=pid, level="business_process")}
    assert got["Pricing"] is False and got["Unknown processes"] is True


def test_m103_idempotent(tmp_path):
    from sqlalchemy import create_engine, inspect, text
    from migrations import m103_partial_structure as m
    eng = create_engine(f"sqlite:///{tmp_path / 'm103.db'}")
    with eng.begin() as c:
        for t in ("projects", "users"):
            c.execute(text(f"CREATE TABLE {t} (id INTEGER PRIMARY KEY)"))
        c.execute(text("CREATE TABLE project_nodes (id INTEGER PRIMARY KEY, name TEXT)"))
        c.execute(text("INSERT INTO project_nodes VALUES (1, 'x')"))
    assert "project_nodes.is_dummy" in m.run(eng)["done"]
    assert m.run(eng)["done"] == []
    with eng.connect() as c:
        assert c.execute(text("SELECT is_dummy FROM project_nodes")).scalar() == 0
    assert "edge_moves" in inspect(eng).get_table_names()


def test_dc_bp_reverse_view(auth_client, db_session, s):
    from core.models import DOMActivation
    pid, n = s["pid"], s["n"]
    db_session.add_all([
        ProjectEdge(project_id=pid, source_type="project_node", source_id=str(n["Maintenance"].id),
                    target_type="dom_node", target_id=DQ, matrix_type="ICT", impact="significant",
                    target_level="on_par"),
        DOMActivation(project_id=pid, dom_node_id=DG, active=True),
    ])
    db_session.commit()
    svc.attach_dc(db_session, pid, dc_id=DQ, parent_id=n["Billing"].id, impact="critical")
    db_session.commit()
    u = svc.dc_bp_usage(db_session, pid)
    g = {x["dc_id"]: x for x in u["groups"]}
    assert [x["bp"].name for x in g[DQ]["links"]] == ["Unmodelled processes — Billing", "Maintenance"]   # by impact
    assert g[DQ]["counts"]["critical"] == 1 and g[DQ]["n_dummy"] == 1 and g[DQ]["max_rank"] == 4
    assert [c.name for c in g[DQ]["links"][1]["ccs"]] == ["Assets"] and g[DQ]["links"][0]["coarse"] == "bp"
    assert g[DG]["links"] == [] and u["n_without"] == 1 and u["groups"][0]["dc_id"] == DQ
    page = auth_client.get(f"/projects/{pid}/structure/dc-bp")
    assert page.status_code == 200 and "Maintenance" in page.text and "no business process relies on it" in page.text
