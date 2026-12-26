"""Needs and effects proposed from the IDF matrix feed the critical path, only once an analyst accepts them."""
import json

import pytest

from core.models import (DCRELink, DOMNode, Project, ProjectEdge, ProjectNode, REAIProposal, REEffect, REPlan,
                         User)
from core.models.citizenship.dc_state import DCStateIndicator
from packages.matrices.services import need_proposal_service as nps
from packages.matrices.services import re_ai_service, re_plan_service


@pytest.fixture
def world(client, db_session):          # the client loads the DOM taxonomy at startup
    admin = db_session.query(User).filter(User.username == "admin").first()
    p = Project(name="IDF proposals", client="ACME", description="", owner_id=admin.id)
    db_session.add(p)
    db_session.flush()
    dcs = [n.id for n in db_session.query(DOMNode).filter(DOMNode.level == "l3_sub_capability").order_by(DOMNode.id).limit(4)]
    assert len(dcs) == 4, "the DOM taxonomy must be loaded"
    a, b = (ProjectNode(project_id=p.id, level="realization", name=n, node_subtype="programme") for n in ("Historian", "PdM"))
    db_session.add_all([a, b])
    db_session.flush()
    edges = [(dcs[0], b, "critical"), (dcs[1], b, "highly_significant"), (dcs[2], b, "some_value"),
             (dcs[3], b, "no_value"), (dcs[0], a, "critical")]
    for dc, re_, imp in edges:
        db_session.add(ProjectEdge(project_id=p.id, source_type="dom_node", source_id=dc, target_type="project_node",
                                   target_id=str(re_.id), matrix_type="IDF", impact=imp, fulfillment="25"))
    # the historian builds dcs[0]: an effect, never a need of its own
    db_session.add(DCRELink(project_id=p.id, dc_node_id=dcs[0], re_node_id=a.id, dc_action="creation"))
    for dim, cur, want in (("system", "absent", "on_par"), ("data", "basic", "basic"), ("people", None, None)):
        db_session.add(DCStateIndicator(project_id=p.id, dc_anchor_id=dcs[0], dimension="ppsd", ppsd_sub=dim,
                                        current_value=cur or "unknown", current_level=cur, commitment_level=want))
    db_session.commit()
    re_plan_service.upsert_plan(db_session, project_id=p.id, re_node_id=a.id, start="2026-01", end="2026-06")
    re_plan_service.upsert_plan(db_session, project_id=p.id, re_node_id=b.id, start="2026-03", end="2026-12")
    return {"pid": p.id, "dcs": dcs, "a": a.id, "b": b.id, "admin": admin}


def _payloads(db, pid):
    return [(p.kind, p.re_node_id, json.loads(p.payload)) for p in
            db.query(REAIProposal).filter(REAIProposal.project_id == pid).order_by(REAIProposal.id)]


def test_rules(db_session, world):
    out = nps.propose(db_session, project_id=world["pid"])
    rows = _payloads(db_session, world["pid"])
    needs = {pl["dc_node_id"]: pl for k, r, pl in rows if k == "links"}
    d = world["dcs"]
    assert needs[d[0]]["reliance"] == "required" and needs[d[0]]["criticality"] == "critical_path"
    assert needs[d[1]]["criticality"] == "standard" and needs[d[1]]["required_level"] == "basic"
    assert needs[d[2]]["reliance"] == "helpful" and d[3] not in needs
    assert all(r == world["b"] for k, r, pl in rows if k == "links")          # the creator does not need what it builds
    effects = [pl for k, r, pl in rows if k == "effects"]
    assert effects == [{"dom_node_id": d[0], "dimension": "system", "to_level": "on_par", "when": "2026-06"}]
    assert out == {"needs": 3, "effects": 1, "skipped": {"already_qualified": 0, "pending_or_rejected": 0,
                                                       "creation": 1, "no_commitment": 0, "no_value": 1}}
    assert nps.propose(db_session, project_id=world["pid"])["skipped"]["pending_or_rejected"] == 4   # idempotent
    assert db_session.query(DCRELink).filter(DCRELink.project_id == world["pid"]).count() == 1      # nothing applied


def test_accept_feeds_the_critical_path(auth_client, db_session, world):
    from packages.matrices.services.critical_path_service import project_critical_path
    nps.propose(db_session, project_id=world["pid"])
    for p in nps.pending(db_session, project_id=world["pid"]):
        if p["kind"] == "effects" or p["dc"] == world["dcs"][0]:
            edits = {"required_level": "on_par"} if p["kind"] == "links" else None
            re_ai_service.accept(db_session, project_id=world["pid"], proposal_id=p["id"],
                                 user_id=world["admin"].id, edits=edits)
        else:
            re_ai_service.reject(db_session, project_id=world["pid"], proposal_id=p["id"], user_id=world["admin"].id)
    link = db_session.query(DCRELink).filter(DCRELink.re_node_id == world["b"]).one()
    assert (link.reliance, link.required_level) == ("required", "on_par")
    assert db_session.query(REEffect).filter(REEffect.re_node_id == world["a"]).one().source == "ai_proposal"
    d = project_critical_path(db_session, world["pid"])
    assert d["diag"]["needs"] == 1 and d["diag"]["effects"] == 1
    assert any(x["re"] == world["b"] for x in d["plan"]["deps"])                # the accepted need is now used
    assert nps.propose(db_session, project_id=world["pid"])["needs"] == 0          # rejected ones stay rejected


def test_routes_and_rights(auth_client, db_session, world):
    r = auth_client.post(f"/projects/{world['pid']}/critical-path/proposals", headers={"X-Requested-With": "XMLHttpRequest"})
    assert r.status_code == 200 and r.json()["data"]["needs"] == 3 and len(r.json()["pending"]) == 4
    assert len(auth_client.get(f"/projects/{world['pid']}/critical-path/proposals").json()["data"]) == 4
    page = auth_client.get(f"/projects/{world['pid']}/critical-path").text
    assert "Propose from the IDF matrix" in page


def test_data_needs_a_session(client, world):
    client.cookies.clear()
    assert client.get(f"/projects/{world['pid']}/critical-path/data", follow_redirects=False).status_code in (401, 302, 303, 307)
