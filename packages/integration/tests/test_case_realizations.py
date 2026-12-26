"""Which realizations a Decision Case concerns (T2 / T3 notifications of their stakeholders), 29 Nov 2026."""
from core.models import (
    AnalysisRun, DCRELink, DecisionCase, DOMNode, Project, ProjectEdge, ProjectNode, REEffect, REPlan, Signal, User,
)
from core.models.decisions import CausalNode, CausalTree
from packages.notifications.services import re_stakeholder_service as rs


def test_realizations_of_a_case(client, db_session):
    admin = db_session.query(User).filter(User.username == "admin").first()
    p = Project(name="Case REs", client="", description="", owner_id=admin.id)
    db_session.add(p)
    db_session.commit()
    a, b, c = [n.id for n in db_session.query(DOMNode).filter(DOMNode.level == "l3_sub_capability")
               .order_by(DOMNode.id).limit(3)]
    re = {}
    for name in ("link", "effect", "idf", "closed", "unrelated"):
        n = ProjectNode(project_id=p.id, level="realization", name=name)
        db_session.add(n)
        db_session.flush()
        re[name] = n.id
    db_session.add(DCRELink(project_id=p.id, dc_node_id=a, re_node_id=re["link"], dc_action="evolution"))
    db_session.add(REEffect(project_id=p.id, re_node_id=re["effect"], dom_node_id=b, dimension="data", to_level="basic"))
    db_session.add(ProjectEdge(project_id=p.id, source_type="dom_node", source_id=a, target_type="project_node",
                               target_id=str(re["idf"]), matrix_type="IDF", impact="significant"))
    db_session.add(DCRELink(project_id=p.id, dc_node_id=a, re_node_id=re["closed"], dc_action="evolution"))
    db_session.add(REPlan(project_id=p.id, re_node_id=re["closed"], lifecycle="cancelled"))
    db_session.add(DCRELink(project_id=p.id, dc_node_id=c, re_node_id=re["unrelated"], dc_action="evolution"))
    run = AnalysisRun(project_id=p.id, launched_by=admin.id, run_number=1)
    db_session.add(run)
    db_session.flush()
    sig = Signal(project_id=p.id, analysis_run_id=run.id, dc_anchor_id=a, description="x", status="validated")
    db_session.add(sig)
    db_session.flush()
    case = DecisionCase(project_id=p.id, title="case", status="draft", signal_id=sig.id)
    db_session.add(case)
    db_session.commit()
    assert rs._get_re_nodes_for_case(db_session, case_id=case.id, project_id=p.id) == sorted([re["link"], re["idf"]])
    tree = CausalTree(case_id=case.id, is_current=True)
    db_session.add(tree)
    db_session.flush()
    db_session.add(CausalNode(tree_id=tree.id, node_type="capability_impact", label="impact", ref_dc_anchor_id=b))
    db_session.commit()
    assert rs._get_re_nodes_for_case(db_session, case_id=case.id, project_id=p.id) == sorted(
        [re["link"], re["idf"], re["effect"]])
    assert rs._get_re_nodes_for_case(db_session, case_id=case.id, project_id=p.id + 999) == []
