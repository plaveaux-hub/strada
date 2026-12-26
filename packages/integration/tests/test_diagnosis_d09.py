"""Rule D-09: a capability required on a high-impact path still uses the generic readiness profile."""
import pytest

from core.models import DiagFinding, DOMNode, Project, ProjectEdge, ProjectNode, User
from core.models.readiness import ReadinessProfile
from packages.diagnosis.services import diagnosis_service as dsv


@pytest.fixture
def world(client, db_session):
    admin = db_session.query(User).filter(User.username == "admin").first()
    p = Project(name="D-09", client="ACME", description="", owner_id=admin.id)
    db_session.add(p)
    db_session.commit()
    dc = db_session.query(DOMNode).filter(DOMNode.level == "l3_sub_capability").order_by(DOMNode.id).first().id
    n = {}
    for level, name in (("business_target", "Grow"), ("critical_capability", "Assets"),
                        ("business_process", "Maintenance")):
        node = ProjectNode(project_id=p.id, level=level, name=name)
        db_session.add(node)
        db_session.commit()
        n[name] = node

    def edge(src, tt, tgt, mt, impact, target_level=None):
        db_session.add(ProjectEdge(project_id=p.id, source_type="project_node", source_id=str(src), target_type=tt,
                                   target_id=str(tgt), matrix_type=mt, impact=impact, target_level=target_level))
    edge(n["Grow"].id, "project_node", n["Assets"].id, "IMP", "critical")
    edge(n["Assets"].id, "project_node", n["Maintenance"].id, "ICT", "highly_significant", "on_par")
    edge(n["Maintenance"].id, "dom_node", dc, "ICT", "critical", "on_par")
    db_session.commit()
    return {"pid": p.id, "dc": dc}


def _d09(db, pid):
    run = dsv.run(db, pid)
    return [f for f in db.query(DiagFinding).filter(DiagFinding.run_id == run.id, DiagFinding.rule_id == "D-09")]


def test_d09_suggests_then_stops_once_the_profile_is_adapted(db_session, world):
    pid, dc = world["pid"], world["dc"]
    hits = _d09(db_session, pid)
    assert len(hits) == 1 and hits[0].dc_anchor_id == dc and hits[0].severity == "low"
    assert "generic" in hits[0].message
    db_session.add(ReadinessProfile(project_id=pid, dc_anchor_id=dc, level="on_par", min_people="basic",
                                    min_process="on_par", min_system="basic", min_data="basic",
                                    why="Programme priorities"))
    db_session.commit()
    assert _d09(db_session, pid) == []
    # a higher threshold than the path impact silences it
    db_session.query(ReadinessProfile).filter(ReadinessProfile.project_id == pid).delete()
    db_session.commit()
    dsv.update_rule(db_session, pid, "D-09", enabled=True, severity=None, params={"min_impact": 5},
                    why="Only critical paths")
    assert _d09(db_session, pid) == []
