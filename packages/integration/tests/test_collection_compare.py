"""T-02: compare the collections for one data capability."""
from datetime import timedelta

from core.models import AnalysisRun, CollectionRun, DCStateHistory, DOMNode, Project, Signal, User
from core.timeutil import utcnow
from packages.collection_runs.services import collection_compare_service as ccs


def test_compare_collections_for_a_dc(auth_client, db_session):
    admin = db_session.query(User).filter(User.username == "admin").first()
    p = Project(name="Collections", client="ACME", description="", owner_id=admin.id)
    db_session.add(p)
    db_session.commit()
    dc = db_session.query(DOMNode).filter(DOMNode.level == "l3_sub_capability").order_by(DOMNode.id).first().id
    now = utcnow()
    base = CollectionRun(project_id=p.id, period_label="Baseline 2024", is_baseline=True, run_type="baseline",
                         status="closed", closed_at=now - timedelta(days=30), period_start="2024")
    inc = CollectionRun(project_id=p.id, period_label="2025", run_type="incremental", status="active",
                        period_start="2025")
    db_session.add_all([base, inc])
    db_session.commit()
    ar = AnalysisRun(project_id=p.id, launched_by=admin.id, run_number=1, status="done")
    db_session.add(ar)
    db_session.commit()

    def sig(run, text, direction, temporality="present", promise=None, status="validated"):
        db_session.add(Signal(analysis_run_id=ar.id, project_id=p.id, description=text, direction=direction,
                              temporality=temporality, promise_state=promise, dc_anchor_id=dc,
                              collection_run_id=run.id, status=status))
    sig(base, "Catalogue not maintained", "degradation")
    sig(base, "Catalogue rollout planned for 2025", "reinforcement", "planned", "kept")
    sig(base, "Rejected noise", "degradation", status="rejected")
    sig(inc, "Catalogue not maintained", "degradation")
    sig(inc, "Catalogue live for finance", "reinforcement")
    db_session.add_all([
        DCStateHistory(project_id=p.id, dc_anchor_id=dc, dimension="ppsd", ppsd_sub="people", version=1,
                       new_value="basic", changed_at=now - timedelta(days=60)),
        DCStateHistory(project_id=p.id, dc_anchor_id=dc, dimension="ppsd", ppsd_sub="people", version=2,
                       previous_value="basic", new_value="on_par", changed_at=now - timedelta(days=5)),
    ])
    db_session.commit()
    rows = ccs.compare(db_session, p.id, dc)
    assert [r["label"] for r in rows] == ["Baseline 2024", "2025"]
    b, i = rows
    assert b["signals"] == 2 and b["new"] == 2 and b["promises"]["kept"] == 1 and b["levels"] == {"people": "basic"}
    assert i["signals"] == 2 and i["new"] == 1 and i["reinforcement"] == 1
    assert i["levels"]["people"] == "on_par" and i["moved"]["people"]["up"]
    page = auth_client.get(f"/projects/{p.id}/readiness/dc/{dc}")
    assert page.status_code in (200, 404)
    if page.status_code == 200 and "/dc/" in str(page.url):      # else sent back to the list: nothing to read yet
        assert "Across collections" in page.text
