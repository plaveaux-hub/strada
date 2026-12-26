"""Type 3 (Discovery) drift: a discovered dependency becomes a PROPOSED relation of the case's project,
never an accepted one, never a reference (DOM OWL) relation."""
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import Base, DCDOMEdge, DCRelationRefinement, DecisionCase, DOMNode, Project
from packages.decisions.services.inter_cycle_learning_service import propose_discovered_edge


def _db():
    e = create_engine("sqlite://")
    Base.metadata.create_all(e)
    db = sessionmaker(bind=e)()
    for i in ("A", "B"):
        db.add(DOMNode(id=f"RUN.L2.1.L3.{i}", level="l3_sub_capability", label_en=i, sort_order=1))
    p = Project(name="P"); db.add(p); db.flush()
    db.add(DecisionCase(id=3, project_id=p.id, title="case", status="qualified"))
    db.commit()
    return db


def test_relation_is_proposed_for_the_project_and_not_duplicated():
    db = _db()
    dep = {"source_dc_id": "RUN.L2.1.L3.A", "target_dc_id": "RUN.L2.1.L3.B", "relation_type": "depends_on", "weight": 9}
    r = propose_discovered_edge(db, 7, 3, dep)
    assert r["proposed"] and r["status"] == "proposed"
    row = db.query(DCRelationRefinement).one()
    assert row.status == "proposed" and row.origin == "drift" and row.weight == 5 and "drift #7" in row.why
    assert db.query(DCDOMEdge).count() == 0                       # the reference layer is never written
    again = propose_discovered_edge(db, 7, 3, dep)
    assert not again["proposed"]


def test_invalid_proposals_are_refused():
    db = _db()
    base = {"source_dc_id": "RUN.L2.1.L3.A", "target_dc_id": "RUN.L2.1.L3.B"}
    assert not propose_discovered_edge(db, 1, 3, {**base, "target_dc_id": "RUN.L2.1.L3.A"})["proposed"]
    assert not propose_discovered_edge(db, 1, 3, {**base, "relation_type": "nonsense"})["proposed"]
    assert not propose_discovered_edge(db, 1, 3, {**base, "target_dc_id": "NOPE"})["proposed"]
    assert not propose_discovered_edge(db, 1, 999, base)["proposed"]                     # unknown case
