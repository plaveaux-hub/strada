"""Defects found by filling every section of a large project (Petronor showcase, 25 December 2026)."""
import json
import re
from datetime import datetime, timedelta

import pytest

from core.models import AnalysisRun, DOMNode, Project, ProjectEdge, ProjectNode, SDRISnapshot, Signal, SignalTension, User


@pytest.fixture
def pid(client, db_session):
    admin = db_session.query(User).filter(User.username == "admin").first()
    p = Project(name="Large project", owner_id=admin.id)
    db_session.add(p)
    db_session.commit()
    return p.id


def test_the_index_trend_shows_the_latest_pictures(db_session, pid):
    from packages.dc_dashboard.services.state_service import get_sdri_history
    from packages.excom.services.excom_service import get_excom_payload
    start = datetime(2024, 1, 1)
    for i in range(12):
        db_session.add(SDRISnapshot(project_id=pid, snapshot_at=start + timedelta(days=90 * i), sdri_score=80 - i,
                                    ppsd_score=50, budget_score=50, roadmap_score=50, dc_count=1, signal_count=0,
                                    tension_count=0))
    db_session.commit()
    trend = [t["sdri_score"] for t in get_excom_payload(db_session, project_id=pid)["sdri_trend"]]
    assert trend == [76, 75, 74, 73, 72, 71, 70, 69]                 # the last eight, oldest first
    assert [h["sdri_score"] for h in get_sdri_history(db_session, project_id=pid, limit=3)] == [71, 70, 69]


def test_planning_unfolds_a_node_once_and_skips_no_value(auth_client, db_session, pid):
    db = db_session
    dc = db.query(DOMNode).filter(DOMNode.id == "BUILD.L2.1").first() or DOMNode(id="BUILD.L2.1", level="L2",
                                                                                   label_en="Integration")
    db.add(dc)
    node = {k: ProjectNode(project_id=pid, level=lv, name=k) for k, lv in (
        ("BT1", "business_target"), ("BT2", "business_target"), ("CC1", "critical_capability"),
        ("CC2", "critical_capability"), ("BP1", "business_process"), ("RE1", "realization"))}
    db.add_all(node.values())
    db.flush()

    def edge(a, b, kind, impact, ta="project_node", tb="project_node"):
        db.add(ProjectEdge(project_id=pid, source_type=ta, source_id=str(a), target_type=tb, target_id=str(b),
                           matrix_type=kind, impact=impact))
    edge(node["BT1"].id, node["CC1"].id, "IMP", "critical")
    edge(node["BT2"].id, node["CC1"].id, "IMP", "critical")
    edge(node["BT2"].id, node["CC2"].id, "IMP", "no_value")
    edge(node["CC1"].id, node["BP1"].id, "ICT", "critical")
    edge(node["BP1"].id, dc.id, "ICT", "critical", tb="dom_node")
    edge(dc.id, node["RE1"].id, "IDF", "critical", ta="dom_node")
    db.commit()
    page = auth_client.get(f"/projects/{pid}/nodes/roadmap").text
    rows = json.loads(re.search(r"const RM_ROWS = (\[.*?\]);\n", page).group(1))
    seen = [(r.get("name"), r["depth"], r.get("again")) for r in rows if not r.get("separator")]
    assert seen[:7] == [("BT1", 0, False), ("CC1", 1, False), ("BP1", 2, False), (dc.label_en, 3, False),
                        ("RE1", 4, False), ("BT2", 0, False), ("CC1", 1, True)]
    assert [r["linked"] for r in rows if r.get("name") == "CC2"] == [False]


def test_a_rupture_keeps_the_tensions_page_well_formed(auth_client, db_session, pid):
    from html.parser import HTMLParser
    admin = db_session.query(User).filter(User.username == "admin").first()
    run = AnalysisRun(project_id=pid, launched_by=admin.id, run_number=1, status="completed", document_ids="[]")
    db_session.add(run)
    db_session.flush()
    s = Signal(project_id=pid, analysis_run_id=run.id, description="s", status="validated")
    db_session.add(s)
    db_session.flush()
    for kind in ("rupture", "rupture_exposure", "expired_promise", "contradiction"):
        db_session.add(SignalTension(project_id=pid, signal_a_id=s.id, dc_anchor_id="BUILD.L2.1",
                                     signal_b_id=s.id if kind == "contradiction" else None,
                                     kind=kind, status="active", severity="high", reason=kind))
    db_session.commit()

    class Depth(HTMLParser):
        depth, cards = 0, []

        def handle_starttag(self, tag, attrs):
            if tag == "div":
                if "tension-card" in (dict(attrs).get("class") or "").split():
                    self.cards = self.cards + [self.depth]
                self.depth += 1

        def handle_endtag(self, tag):
            self.depth -= tag == "div"
    p = Depth()
    p.feed(auth_client.get(f"/projects/{pid}/documents/tensions").text)
    assert len(p.cards) == 4 and len(set(p.cards)) == 1 and p.depth == 0


def test_the_review_page_brings_the_case_of_each_signal(auth_client, db_session, pid):
    from core.models import DecisionCase
    admin = db_session.query(User).filter(User.username == "admin").first()
    run = AnalysisRun(project_id=pid, launched_by=admin.id, run_number=1, status="completed", document_ids="[]")
    db_session.add(run)
    db_session.flush()
    kw = dict(project_id=pid, analysis_run_id=run.id, status="validated", signal_class="risk")
    with_case = Signal(description="a", **kw)
    strong = Signal(description="b", intensity="strong", direction="degradation", motivation="risk",
                    ai_confidence="high", **kw)
    quiet = Signal(description="c", **kw)
    db_session.add_all([with_case, strong, quiet])
    db_session.flush()
    case = DecisionCase(project_id=pid, title="Open", signal_id=with_case.id, status="qualified", created_by=admin.id)
    db_session.add(case)
    db_session.commit()
    page = auth_client.get(f"/projects/{pid}/documents/analysis/{run.id}/review").text
    got = json.loads(re.search(r"const _CASE_BADGES = (\{.*?\});", page).group(1))
    assert got[str(with_case.id)]["case"]["case_id"] == case.id
    assert got[str(strong.id)]["level"] in ("alert", "suggest") and str(quiet.id) not in got
    assert "active-decision-case" not in page and "case-readiness" not in page
