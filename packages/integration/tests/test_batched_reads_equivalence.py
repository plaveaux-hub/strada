"""Q-14: the batched reads of the dashboards must give exactly the per-item results they replace."""
import random

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from core.models import (
    AnalysisRun, Base, DecisionCase, DOMActivation, DOMNode, Project, ProjectEdge, ProjectNode, Signal,
    SignalTension, User,
)
from packages.decisions.services import signal_scoring_service as scoring
from packages.excom.services import executive_summary_service as health

DCS = ["GOV.L2.1", "GOV.L2.2", "MAN.L2.1"]


@pytest.fixture()
def world():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    rnd = random.Random(3)
    db.add(User(id=1, username="a", display_name="A", email="a@x.org", password_hash="x", role="admin"))
    db.add(Project(id=1, name="P"))
    for i, dc in enumerate(DCS):
        db.add(DOMNode(id=dc, level="l2_capability", label_en=dc, sort_order=i))
        db.add(DOMActivation(project_id=1, dom_node_id=dc, active=True))
    db.commit()
    run = AnalysisRun(project_id=1, launched_by=1, run_number=1)
    bp = [ProjectNode(project_id=1, level="business_process", name=f"BP{i}") for i in range(6)]
    db.add_all([run, *bp])
    db.commit()
    for b in bp:
        for dc in rnd.sample(DCS, 2):
            db.add(ProjectEdge(project_id=1, matrix_type="ict", source_type="project_node", source_id=str(b.id),
                               target_type="dom_node", target_id=dc, impact=rnd.choice(["high", None])))
    sigs = [Signal(project_id=1, analysis_run_id=run.id, description=f"s{i}", status="validated",
                   dc_anchor_id=rnd.choice(DCS), direction=rnd.choice(["degradation", "improvement"]),
                   motivation=rnd.choice(["risk", "value_capture"])) for i in range(12)]
    db.add_all(sigs)
    db.commit()
    db.add(DecisionCase(project_id=1, title="c", status="qualified", signal_id=sigs[0].id))
    db.add(SignalTension(project_id=1, dc_anchor_id=DCS[0], status="active",
                         signal_a_id=sigs[1].id, signal_b_id=sigs[2].id))
    db.commit()
    return engine, db


def _count_queries(engine, fn):
    n = [0]

    def before(*_a, **_k):
        n[0] += 1
    event.listen(engine, "before_cursor_execute", before)
    try:
        out = fn()
    finally:
        event.remove(engine, "before_cursor_execute", before)
    return out, n[0]


def test_portfolio_scan_equals_signal_by_signal_scoring_with_fewer_queries(world):
    engine, db = world
    ids = [s.id for s in db.query(Signal).all()]
    one_by_one, q_single = _count_queries(engine, lambda: {i: scoring.score_signal(db, i, 1) for i in ids})
    scanned, q_scan = _count_queries(engine, lambda: scoring.score_all_validated(db, 1))
    assert {r.signal_id: (r.score, r.contributions, r.has_active_case) for r in scanned} == \
           {i: (r.score, r.contributions, r.has_active_case) for i, r in one_by_one.items()}
    assert q_scan < q_single / 3


def test_health_scores_with_precomputed_counts_equal_per_dc_queries(world):
    engine, db = world
    state = {"ppsd": {"people": "on_par", "process": "basic", "system": "on_par", "data": "leading"},
             "do_cycle": {"state": "impact_assessed", "progress_pct": 33}}
    trends = {"people": "stable", "process": "up", "system": "stable", "data": "down"}
    pre = health._health_precompute(db, 1)
    assert pre is not None and pre["tensions"] == {DCS[0]: 1}
    for dc in DCS:
        assert health._compute_dc_health_score(db, 1, dc, state, trends, pre=pre) == \
               health._compute_dc_health_score(db, 1, dc, state, trends)


def test_large_pages_are_compressed(auth_client):
    r = auth_client.get("/glossary", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200 and r.headers.get("content-encoding") == "gzip"
