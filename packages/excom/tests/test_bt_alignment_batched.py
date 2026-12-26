"""Q-18: BT alignment reads the project once instead of once per Business Target.
The batched path must give exactly what the per-target path gives, in a constant number of queries."""
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from core.models import Base, DCStateIndicator, DOMNode, Project, ProjectEdge, ProjectNode
from packages.excom.services import excom_service as svc


@pytest.fixture()
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    s.add(Project(id=1, name="P"))
    s.add_all([DOMNode(id=f"DC.{i}", level="L3", label_en=f"Capability {i}") for i in range(4)])
    nodes = {}
    for level, names in (("business_target", ["BT1", "BT2", "BT3"]), ("critical_capability", ["CC1", "CC2"]),
                         ("business_process", ["BP1", "BP2"])):
        for n in names:
            nodes[n] = ProjectNode(project_id=1, level=level, name=n)
            s.add(nodes[n])
    s.commit()

    def edge(mt, src, tgt, impact, tgt_type="project_node"):
        s.add(ProjectEdge(project_id=1, matrix_type=mt, source_type="project_node", source_id=str(nodes[src].id),
                          target_type=tgt_type, target_id=tgt if tgt_type == "dom_node" else str(nodes[tgt].id),
                          impact=impact))

    edge("IMP", "BT1", "CC1", "critical")
    edge("IMP", "BT1", "CC2", "significant")
    edge("IMP", "BT2", "CC2", "some_value")           # BT3 has no chain at all
    edge("ICT", "CC1", "BP1", "critical")
    edge("ICT", "CC2", "BP2", "significant")
    edge("ICT", "BP1", "DC.0", "critical", "dom_node")
    edge("ICT", "BP1", "DC.1", "some_value", "dom_node")
    edge("ICT", "BP2", "DC.1", "highly_significant", "dom_node")
    edge("ICT", "BP2", "DC.2", "significant", "dom_node")
    for dc, values in (("DC.0", ["not_met", "partially_met"]), ("DC.1", ["met", "partially_met"]), ("DC.2", ["met"])):
        for v in values:
            s.add(DCStateIndicator(project_id=1, dc_anchor_id=dc, dimension="ppsd", current_value=v))
    s.add(DCStateIndicator(project_id=1, dc_anchor_id="DC.0", dimension="other", current_value="met"))
    s.commit()
    return s


def _per_target(db):
    out = []
    for bt in db.query(ProjectNode).filter_by(project_id=1, level="business_target").order_by(ProjectNode.name):
        chain = svc._trace_bt_chain(db, project_id=1, bt=bt)
        score, critical = svc._compute_alignment(db, 1, chain)
        out.append((bt.name, sorted(chain["ccs"]), sorted(chain["bps"]), sorted(chain["dcs"]), score, critical))
    return out


def test_batched_alignment_equals_the_per_target_computation(db):
    batched = [(r["bt_name"], sorted(r["chain"]["ccs"]), sorted(r["chain"]["bps"]), sorted(r["chain"]["dcs"]),
                r["alignment_score"], r["critical_dcs"]) for r in svc.get_bt_alignment(db, project_id=1)]
    assert batched == _per_target(db)
    by_name = {r[0]: r for r in batched}
    assert by_name["BT1"][3] == ["DC.0", "DC.1", "DC.2"] and by_name["BT1"][4] > 0
    assert [d["dc_name"] for d in by_name["BT1"][5]] == ["Capability 0", "Capability 1"]
    assert by_name["BT3"][3] == [] and by_name["BT3"][4] == 0.0


def test_query_count_does_not_grow_with_the_number_of_targets(db):
    counter = [0]
    event.listen(db.get_bind(), "before_cursor_execute", lambda *a: counter.__setitem__(0, counter[0] + 1))
    svc.get_bt_alignment(db, project_id=1)
    first = counter[0]
    for i in range(20):
        db.add(ProjectNode(project_id=1, level="business_target", name=f"Extra {i}"))
    db.commit()
    counter[0] = 0
    svc.get_bt_alignment(db, project_id=1)
    assert counter[0] <= first <= 7             # +1 constant since V75-7: the natives of the anchors
