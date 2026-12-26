"""Continuity screen: page renders, mutations through the JSON API, ExCom panel on Level-3 cases."""
import pytest
from core.models import DecisionCase, ImpactTriage, Project


def _make_project(auth_client, db_session) -> int:
    auth_client.post("/projects/new", data={"name": "Continuity", "client": "ACME",
                                            "description": "d", "version_label": "v0.1"},
                     follow_redirects=False)
    db_session.expire_all()
    return db_session.query(Project).order_by(Project.id.desc()).first().id


@pytest.fixture()
def project_id(auth_client, db_session):
    return _make_project(auth_client, db_session)


H = {"X-Requested-With": "XMLHttpRequest"}


def test_page_renders_empty(auth_client, project_id):
    r = auth_client.get(f"/projects/{project_id}/continuity")
    assert r.status_code == 200
    assert "Doctrine continuity" in r.text and "epoch-form" in r.text


def test_page_lists_records_created_through_api(auth_client, project_id):
    base = f"/api/v1/projects/{project_id}/continuity"
    assert auth_client.post(base + "/epochs", headers=H, json={
        "mode_observed": "centralized", "started_on": "2020-01-01", "label": "Founding"}).status_code == 201
    assert auth_client.post(base + "/legacy", headers=H, json={
        "kind": "platform", "label": "Old Hadoop", "annual_cost": 1000}).status_code == 201
    assert auth_client.post(base + "/frameworks", headers=H, json={"name": "DAMA-DMBOK"}).status_code == 201
    r = auth_client.get(f"/projects/{project_id}/continuity")
    assert r.status_code == 200
    assert "Founding" in r.text and "Old Hadoop" in r.text and "DAMA-DMBOK" in r.text
    assert "built-in method" not in r.text          # dict.items must not leak into the debt table


def test_excom_panel_only_on_level3_case(auth_client, db_session, project_id):
    def make(level):
        c = DecisionCase(project_id=project_id, title="t", status="options_ready")
        db_session.add(c)
        db_session.commit()
        db_session.add(ImpactTriage(case_id=c.id, authority_level=level))
        db_session.commit()
        return c.id

    l3, l2 = make("level_3"), make("level_2")
    assert "excom-panel" in auth_client.get(f"/projects/{project_id}/decisions/{l3}").text
    assert "excom-panel" not in auth_client.get(f"/projects/{project_id}/decisions/{l2}").text
