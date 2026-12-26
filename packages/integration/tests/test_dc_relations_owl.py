"""DC-DC relations from the DOM OWL v2.3 (26 Nov 2026): reference layer loaded from the ontology,
project relations (added, removed, proposed by AI or drift, accepted or rejected), contribution layer."""
import json

import pytest

from core.models import DCDOMEdge, DCRelationRefinement, DOMNode, Project, User
from packages.readiness.services import relations_service as rel

A, B, C = "TRL.L2.A", "TRL.L2.B", "TRL.L2.C"


@pytest.fixture
def pid(auth_client, db_session):
    admin = db_session.query(User).filter(User.username == "admin").first()
    for nid in (A, B, C):
        if db_session.get(DOMNode, nid) is None:
            db_session.add(DOMNode(id=nid, level="l2_capability", label_en=nid, label_fr=nid))
    db_session.query(DCDOMEdge).filter(DCDOMEdge.source_dc_id.in_((A, B, C)) |
                                       DCDOMEdge.target_dc_id.in_((A, B, C))).delete(synchronize_session=False)
    p = Project(name="Relations", client="ACME", description="", owner_id=admin.id)
    db_session.add(p)
    db_session.commit()
    return p.id


def test_owl_v23_holds_typed_relations_and_contributions():
    from core.taxonomy_prerequisites import default_dc_relations, default_enabler_contributions
    rels, contribs = default_dc_relations(), default_enabler_contributions()
    assert len(rels) > 300 and len(contribs) > 1300
    assert {r["type"] for r in rels} <= set(rel.LAYERS)
    import networkx as nx
    g = nx.DiGraph([(r["source"], r["target"]) for r in rels if r["type"] == "depends_on"])
    assert nx.is_directed_acyclic_graph(g)                    # precedence stays acyclic in the reference
    ai_l3 = {"GOVERN.L2.2.L3.6", "MANAGE.L2.4.L3.7", "RUN.L2.3.L3.8"}
    assert ai_l3 <= {r["source"] for r in rels} | {r["target"] for r in rels}   # the v2.2 AI L3 are related


def test_sync_is_idempotent_and_supersedes_what_left_the_owl(db_session, pid):
    rels = [{"source": A, "target": B, "type": "depends_on", "weight": 4, "excerpt": "x", "basis": "S08"}]
    contribs = [{"source": C, "target": A, "pct": 80, "basis": "judgement", "sources": "", "rationale": "r"}]
    first = rel.sync_taxonomy_from_owl(db_session, rels, contribs)
    db_session.commit()
    again = rel.sync_taxonomy_from_owl(db_session, rels, contribs)
    assert first["added"] >= 2 and again["added"] == again["updated"] == 0
    effective = [x for x in rel.effective(db_session, pid) if x["source"] in (A, B, C)]
    assert {(x["source"], x["type"], x["layer"]) for x in effective} == {(A, "depends_on", "precedence"),
                                                                       (C, "enabled_by", "contribution")}
    assert rel.reliance(next(x for x in effective if x["type"] == "enabled_by")) == []   # never blocking
    gone = rel.sync_taxonomy_from_owl(db_session, [], contribs)
    assert gone["superseded"] >= 1
    db_session.rollback()


def test_project_relations_from_the_dc_matrix(auth_client, db_session, pid, monkeypatch):
    rel.sync_taxonomy_from_owl(db_session, [{"source": A, "target": B, "type": "depends_on", "weight": 3,
                                             "excerpt": "", "basis": "S08"}], [])
    db_session.commit()
    page = auth_client.get(f"/projects/{pid}/dc-matrix")
    assert page.status_code == 200 and "DC-DC relations in force" in page.text and "Reference" in page.text

    # AI extraction only proposes; nothing is in force until accepted
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")      # an LLM must look configured; the call is mocked
    monkeypatch.setattr("api.routes.dc_matrix._get_s13_text", lambda db, nid: "A feeds C" if nid == A else "")
    monkeypatch.setattr("api.routes.dc_matrix._get_s5_text", lambda db, nid: "")
    import packages.matrices.services.re_ai_service as re_ai
    monkeypatch.setattr(re_ai, "_call_llm", lambda system, prompt, db, n: json.dumps(
        [{"target_dc_id": C, "relation_type": "feeds", "weight": 4, "excerpt": "feeds C"}]) if A + " —" in prompt else "[]")
    res = auth_client.post(f"/projects/{pid}/dc-matrix/dom-edges/extract").json()
    assert res.get("new") == 1, res
    prop = db_session.query(DCRelationRefinement).filter_by(project_id=pid, source_dc_id=A, target_dc_id=C).one()
    assert prop.status == "proposed" and prop.origin == "ai_extraction"
    assert not any(x["source"] == A and x["target"] == C for x in rel.effective(db_session, pid))
    assert auth_client.post(f"/projects/{pid}/dc-matrix/dom-edges/{prop.id}/arbitrate",
                            json={"action": "accept"}).json()["status"] == "accepted"
    db_session.expire_all()
    assert any(x["source"] == A and x["target"] == C and x["origin"] == "project" for x in rel.effective(db_session, pid))
    assert db_session.query(DCDOMEdge).filter_by(source_dc_id=A, target_dc_id=C).count() == 0   # reference untouched

    # a reference relation that does not hold here is removed for this project only
    assert auth_client.post(f"/projects/{pid}/dc-matrix/dom-edges/remove-reference",
                            json={"source_dc_id": A, "target_dc_id": B, "relation_type": "depends_on",
                                  "why": "not here"}).json()["removed"]
    db_session.expire_all()
    assert not any(x["source"] == A and x["target"] == B for x in rel.effective(db_session, pid))
    assert db_session.query(DCDOMEdge).filter_by(source_dc_id=A, target_dc_id=B, status="validated").count() == 1

    # manual relation needs a why
    bad = auth_client.post(f"/projects/{pid}/dc-matrix/dom-edges",
                           json={"source_dc_id": B, "target_dc_id": C, "relation_type": "improves", "weight": 2})
    assert bad.status_code == 400
    ok = auth_client.post(f"/projects/{pid}/dc-matrix/dom-edges",
                          json={"source_dc_id": B, "target_dc_id": C, "relation_type": "improves", "weight": 2,
                                "why": "seen in the field"}).json()
    assert auth_client.delete(f"/projects/{pid}/dc-matrix/dom-edges/{ok['id']}").json()["deleted"]


def test_graph_uses_project_relations_and_strong_contributions_only(db_session, pid):
    from core.pipeline.dc_graph_service import build_dc_graph
    rel.sync_taxonomy_from_owl(db_session, [{"source": A, "target": B, "type": "depends_on", "weight": 3,
                                             "excerpt": "", "basis": ""}],
                               [{"source": C, "target": A, "pct": 80, "basis": "", "sources": "", "rationale": ""},
                                {"source": C, "target": B, "pct": 30, "basis": "", "sources": "", "rationale": ""}])
    db_session.commit()
    g = build_dc_graph(db_session, pid)
    up_a = {u["from_dc"] for u in g.get_upstream(A, depth=1)}
    assert up_a == {B, C}                       # A relies on B (depends_on) and on C (80 % contribution)
    assert C not in {u["from_dc"] for u in g.get_upstream(B, depth=1)}      # 30 % stays out
    db_session.rollback()
