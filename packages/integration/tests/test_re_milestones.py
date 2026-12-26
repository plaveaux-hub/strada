"""Realization milestones (m114): dates as labels, baseline frozen at approval, slippage, overdue, API and scope."""
from datetime import date, timedelta

import pytest

from core.models import Project, ProjectNode, REMilestone, User
from packages.matrices.services import re_milestone_service as ms
from packages.matrices.services import re_plan_service as rps


@pytest.fixture
def re_node(db_session):
    admin = db_session.query(User).filter(User.username == "admin").first()
    p = Project(name="Milestones", client="ACME", description="", owner_id=admin.id)
    db_session.add(p)
    db_session.commit()
    n = ProjectNode(project_id=p.id, level="realization", name="Data quality programme", node_subtype="programme")
    db_session.add(n)
    db_session.commit()
    return {"pid": p.id, "rid": n.id, "admin": admin}


def test_labels_baseline_and_slip(db_session, re_node):
    pid, rid = re_node["pid"], re_node["rid"]
    assert ms.parse_date("2026-Q3") == ("2026-Q3", date(2026, 9, 30))
    assert ms.parse_date("2026-03-15") == ("2026-03-15", date(2026, 3, 15))
    with pytest.raises(ValueError):
        ms.parse_date("soon")
    m = ms.add(db_session, project_id=pid, re_node_id=rid, name="Go-live", kind="go_live", date_label="2027-Q1")
    assert m.baseline_date is None                                       # not approved yet
    rps.upsert_plan(db_session, project_id=pid, re_node_id=rid, grain="quarter", start="2026-Q1", end="2027-Q2")
    rps.transition(db_session, project_id=pid, re_node_id=rid, to="approved")
    db_session.refresh(m)
    assert m.baseline_date == date(2027, 3, 31)
    ms.update(db_session, project_id=pid, milestone_id=m.id, date_label="2027-Q2")
    s = ms.serialize(m)
    assert s["slip_days"] == 91 and s["baseline"] == "2027-03-31"
    late = ms.add(db_session, project_id=pid, re_node_id=rid, name="Gate 1", kind="gate",
                  date_label=(date.today() - timedelta(days=40)).isoformat())
    assert late.baseline_date is not None                                # added to an approved RE
    assert ms.serialize(late)["overdue"]
    ms.update(db_session, project_id=pid, milestone_id=late.id, status="achieved")
    assert late.actual_date == date.today() and not ms.serialize(late)["overdue"]
    with pytest.raises(ValueError):
        ms.add(db_session, project_id=pid, re_node_id=rid, name="x", kind="party")
    assert [x["name"] for x in ms.by_realization(db_session, pid)[rid]] == ["Gate 1", "Go-live"]


@pytest.fixture
def client(auth_client, storage):
    from packages.matrices.api import v1

    def _db():
        s = storage._session_factory()
        try:
            yield s
        finally:
            s.close()
    app = auth_client._c.app
    app.dependency_overrides[v1._get_db] = _db
    yield auth_client
    app.dependency_overrides.pop(v1._get_db, None)


def test_milestone_api_and_scope(client, db_session, re_node):
    pid, rid = re_node["pid"], re_node["rid"]
    base = f"/api/v1/projects/{pid}"
    r = client.post(f"{base}/realizations/{rid}/milestones", json={"name": "Delivery", "kind": "delivery",
                                                                    "date_label": "2026-12"})
    assert r.status_code == 200, r.text
    mid = r.json()["data"]["id"]
    assert r.json()["data"]["date"] == "2026-12-31"
    r = client.put(f"{base}/milestones/{mid}", json={"actual_date": "2026-12-20"})
    assert r.json()["data"]["status"] == "achieved"
    assert client.get(f"{base}/realizations/{rid}/milestones").json()["data"][0]["actual"] == "2026-12-20"
    r = client.post(f"{base}/realizations/{rid}/milestones", json={"name": "Bad", "date_label": "later"})
    assert r.status_code == 400
    other = Project(name="Other", client="X", description="", owner_id=re_node["admin"].id)
    db_session.add(other)
    db_session.commit()
    r = client.put(f"/api/v1/projects/{other.id}/milestones/{mid}", json={"name": "hijack"})
    assert r.status_code in (403, 404)
    assert client.delete(f"{base}/milestones/{mid}").json()["data"]["deleted"]
    db_session.expire_all()
    assert db_session.query(REMilestone).filter(REMilestone.id == mid).first() is None
