"""Governance-quality JSON endpoints: each must answer for a project, empty or not (they had no test;
the signal-quality one used to return nothing)."""
import pytest

from core.models import AnalysisRun, Project, Signal, User

ENDPOINTS = ["signal-quality", "signal-calibration", "golden-signals", "golden-signals/metrics",
             "longitudinal-metrics", "euf-calibration", "backend-equivalence", "decisions/quality-metrics",
             "citizenship/raci-summary", "settings/hs-weights", "catalogue-drift/compliance",
             "catalogue-drift/analyst-queue", "ai-calibration", "webhooks"]


@pytest.fixture()
def pid(auth_client, db_session):
    auth_client.post("/projects/new", data={"name": "Quality", "client": "A", "description": "d", "version_label": "v"},
                     follow_redirects=False)
    db_session.expire_all()
    return db_session.query(Project).order_by(Project.id.desc()).first().id


@pytest.mark.parametrize("endpoint", ENDPOINTS)
def test_endpoint_answers_json_on_an_empty_project(auth_client, pid, endpoint):
    r = auth_client.get(f"/api/v1/projects/{pid}/{endpoint}", headers={"X-Requested-With": "XMLHttpRequest"})
    assert r.status_code == 200, (endpoint, r.status_code, r.text[:200])
    assert r.json() is not None, endpoint


def test_signal_quality_reports_reviewed_signals(auth_client, db_session, pid):
    admin = db_session.query(User).filter(User.username == "admin").first()
    run = AnalysisRun(project_id=pid, launched_by=admin.id, run_number=1)
    db_session.add(run)
    db_session.commit()
    for status in ("validated", "validated", "rejected"):
        db_session.add(Signal(project_id=pid, analysis_run_id=run.id, description="s", status=status,
                              ai_confidence="high", ppsd_dimension="data"))
    db_session.commit()
    body = auth_client.get(f"/api/v1/projects/{pid}/signal-quality", headers={"X-Requested-With": "XMLHttpRequest"}).json()
    assert body["ok"] is True and len(body) > 1
