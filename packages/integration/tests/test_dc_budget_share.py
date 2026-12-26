"""F-01 (17 November 2026, options 1 and 3): a budget share on each DC↔RE link, and the allocated /
committed / consumed table of a DC."""
import pytest

from core.models import DOMNode, Project, ProjectNode, RERunningCostActual, User
from packages.matrices.services import dc_re_link_service as links
from packages.matrices.services import re_plan_service as plans

DC_A, DC_B, DC_C = "TBUD.L2.A", "TBUD.L2.B", "TBUD.L2.C"


@pytest.fixture
def w(db_session):
    admin = db_session.query(User).filter(User.username == "admin").first()
    for nid in (DC_A, DC_B, DC_C):
        if db_session.get(DOMNode, nid) is None:
            db_session.add(DOMNode(id=nid, level="l2_capability", label_en=nid, label_fr=nid))
    p = Project(name="Budget share", client="ACME", description="", owner_id=admin.id)
    db_session.add(p)
    db_session.flush()
    res = [ProjectNode(project_id=p.id, level="realization", name=f"RE{i}", node_subtype="programme") for i in range(3)]
    db_session.add_all(res)
    db_session.commit()
    return {"admin": admin, "pid": p.id, "res": res}


def _link(db, w, i, dc, **kw):
    return links.upsert_link(db, project_id=w["pid"], dc_node_id=dc, re_node_id=w["res"][i].id, **kw)


def test_explicit_shares_and_equal_split_of_the_rest(db_session, w):
    _link(db_session, w, 0, DC_A, dc_action="evolution", budget_share=60)
    _link(db_session, w, 0, DC_B, dc_action="evolution")
    _link(db_session, w, 0, DC_C, dc_action="creation")
    shares = links.budget_shares(db_session, project_id=w["pid"], re_node_id=w["res"][0].id)
    assert {dc: (float(f), s) for dc, (f, s) in shares.items()} == {
        DC_A: (0.6, "explicit"), DC_B: (0.2, "equal"), DC_C: (0.2, "equal")}
    with pytest.raises(ValueError, match="exceed 100%"):
        _link(db_session, w, 0, DC_B, dc_action="evolution", budget_share=50)
    with pytest.raises(ValueError, match="only when the RE changes the DC"):
        _link(db_session, w, 1, DC_A, reliance="required", budget_share=10)
    with pytest.raises(ValueError, match="between 0 and 100"):
        _link(db_session, w, 1, DC_A, dc_action="evolution", budget_share=120)
    # saving the link again without sending the share keeps it
    _link(db_session, w, 0, DC_A, dc_action="evolution", notes="kept")
    assert float(links.get_link(db_session, project_id=w["pid"], dc_node_id=DC_A,
                                re_node_id=w["res"][0].id).budget_share) == 60
    assert links.serialize(links.get_link(db_session, project_id=w["pid"], dc_node_id=DC_A,
                                          re_node_id=w["res"][0].id))["budget_share"] == 60.0


def test_rollup_uses_the_shares(db_session, w):
    plans.upsert_plan(db_session, project_id=w["pid"], re_node_id=w["res"][0].id, user_id=w["admin"].id,
                      build_budget=1000, currency="EUR")
    _link(db_session, w, 0, DC_A, dc_action="evolution", budget_share=75)
    _link(db_session, w, 0, DC_B, dc_action="evolution")
    r = plans.dc_rollup(db_session, project_id=w["pid"], dc_node_id=DC_A)
    assert r["totals"]["pending_build_budget"] == 750.0 and r["changing"][0]["share_source"] == "explicit"
    assert plans.dc_rollup(db_session, project_id=w["pid"], dc_node_id=DC_B)["totals"]["pending_build_budget"] == 250.0


def test_allocated_committed_consumed(auth_client, db_session, w):
    pid, uid = w["pid"], w["admin"].id
    plans.upsert_plan(db_session, project_id=pid, re_node_id=w["res"][0].id, user_id=uid,
                      build_budget=1000, currency="EUR")                                    # proposed
    plans.upsert_plan(db_session, project_id=pid, re_node_id=w["res"][1].id, user_id=uid,
                      grain="year", start="2026", end="2027", build_budget=400, currency="EUR", running_cost=300, running_cost_years=3,
                      running_cost_source="pmo")
    plans.transition(db_session, project_id=pid, re_node_id=w["res"][1].id, to="approved")
    plans.upsert_plan(db_session, project_id=pid, re_node_id=w["res"][2].id, user_id=uid,
                      grain="year", start="2025", end="2026", build_budget=200, currency="EUR", running_cost=90, running_cost_years=3,
                      running_cost_source="pmo")
    for to in ("approved", "in_delivery", "delivered"):
        plans.transition(db_session, project_id=pid, re_node_id=w["res"][2].id, to=to)
    db_session.add(RERunningCostActual(project_id=pid, re_node_id=w["res"][2].id, year=2026, amount=40))
    db_session.commit()
    _link(db_session, w, 0, DC_A, dc_action="evolution", budget_share=50)
    _link(db_session, w, 1, DC_A, dc_action="creation")                     # alone: 100 %
    _link(db_session, w, 2, DC_A, dc_action="evolution", budget_share=50)

    t = plans.dc_budget_table(db_session, project_id=pid, dc_node_id=DC_A)
    assert t["totals"]["EUR"]["build"] == {"allocated": 1000.0, "committed": 500.0, "consumed": 100.0}
    assert t["totals"]["EUR"]["run"] == {"allocated": 115.0, "committed": 115.0, "consumed": 20.0}
    assert not t["mixed_currencies"]
    by = {r["re_name"]: r for r in t["rows"]}
    assert by["RE1"]["share_pct"] == 100.0 and by["RE1"]["share_source"] == "equal"
    assert by["RE2"]["run_actuals"] == 20.0

    page = auth_client.get(f"/projects/{pid}/dc-dashboard/{DC_A}")
    assert page.status_code == 200 and "Contributive budget" in page.text and "1,000" in page.text


@pytest.fixture
def api(auth_client, storage):
    """The v1 router opens its own session: point it at the shared test storage."""
    from packages.matrices.api import v1

    def _db():
        session = storage._session_factory()
        try:
            yield session
        finally:
            session.close()

    app = auth_client._c.app
    app.dependency_overrides[v1._get_db] = _db
    yield auth_client
    app.dependency_overrides.pop(v1._get_db, None)


def test_api_accepts_the_share(api, db_session, w):
    auth_client = api
    url = f"/api/v1/projects/{w['pid']}/matrix/dc_re/link"
    body = {"dc_node_id": DC_A, "re_node_id": w["res"][0].id, "dc_action": "evolution", "budget_share": 40}
    r = auth_client.post(url, json=body, headers={"X-Requested-With": "XMLHttpRequest"})
    assert r.status_code == 200 and r.json()["data"]["budget_share"] == 40.0
    r = auth_client.post(url, json={**body, "dc_node_id": DC_B, "budget_share": 70},
                         headers={"X-Requested-With": "XMLHttpRequest"})
    assert r.status_code == 400 and "exceed" in r.json()["error"]["message"]
    del body["budget_share"]
    r = auth_client.post(url, json=body, headers={"X-Requested-With": "XMLHttpRequest"})
    assert r.json()["data"]["budget_share"] == 40.0                          # omitted = unchanged


def test_m101_is_idempotent(tmp_path):
    from sqlalchemy import create_engine, text
    from migrations import m101_dc_budget_share as m
    eng = create_engine(f"sqlite:///{tmp_path / 'm101.db'}")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE dc_re_links (id INTEGER PRIMARY KEY)"))
    assert m.run(eng)["done"] == ["dc_re_links.budget_share"] and m.run(eng)["done"] == []
