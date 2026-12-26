"""
Phase 4: verification of effects after delivery, running cost follow-up, ExCom portfolio, migration m089.
"""
import os
from datetime import date, datetime

import pytest
from sqlalchemy import create_engine, text

from core.models import DCRELink, DOMNode, Project, ProjectNode, User
from core.models.citizenship import DCStateIndicator
from packages.matrices.services import re_effect_service as eff
from packages.matrices.services import re_followup_service as fu
from packages.matrices.services import re_plan_service as plans

MACRO, L2, L3A, L3B = "TFU.L0.1", "TFU.L2.1", "TFU.L3.1", "TFU.L3.2"


@pytest.fixture
def world(db_session):
    admin = db_session.query(User).filter(User.username == "admin").first()
    for nid, level, parent in ((MACRO, "macro_process", None), (L2, "l2_capability", MACRO),
                               (L3A, "l3_sub_capability", L2), (L3B, "l3_sub_capability", L2)):
        n = db_session.get(DOMNode, nid)
        if n is None:
            db_session.add(DOMNode(id=nid, level=level, parent_id=parent, label_en=nid, label_fr=nid))
        else:
            n.level, n.parent_id = level, parent
    project = Project(name="Follow-up", client="ACME", description="", owner_id=admin.id)
    db_session.add(project)
    db_session.flush()
    res = [ProjectNode(project_id=project.id, level="realization", name=f"RE{i}", node_subtype="programme") for i in range(3)]
    db_session.add_all(res)
    db_session.commit()
    return {"admin": admin, "pid": project.id, "res": res}


def _delivered(db, w, i=0, **plan_kw):
    rid = w["res"][i].id
    plans.upsert_plan(db, project_id=w["pid"], re_node_id=rid, grain="year", start="2025", end="2025", **plan_kw)
    for to in ("approved", "in_delivery", "delivered"):
        plans.transition(db, project_id=w["pid"], re_node_id=rid, to=to, user_id=w["admin"].id)
    return rid


def _indicator(db, w, dc, dim, level):
    """Set (or replace) the current level of a PPSD dimension: where the organisation stands today."""
    row = db.query(DCStateIndicator).filter_by(project_id=w["pid"], dc_anchor_id=dc, dimension="ppsd", ppsd_sub=dim).first()
    if row is None:
        row = DCStateIndicator(project_id=w["pid"], dc_anchor_id=dc, dimension="ppsd", ppsd_sub=dim)
        db.add(row)
    row.current_level = level
    db.commit()


def _effect(db, w, rid, dom=L2, dim="data", lvl="on_par", when=None):
    return eff.set_effect(db, project_id=w["pid"], re_node_id=rid, dom_node_id=dom, dimension=dim, to_level=lvl, when=when)


class TestVerification:
    def test_only_after_delivery(self, db_session, world):
        rid = world["res"][0].id
        plans.upsert_plan(db_session, project_id=world["pid"], re_node_id=rid, grain="year", start="2025", end="2025")
        e = _effect(db_session, world, rid)
        with pytest.raises(ValueError, match="once its realization is delivered"):
            fu.verify_effect(db_session, project_id=world["pid"], effect_id=e.id, verified_level="on_par")

    def test_system_view_met_partial_not_met_no_data(self, db_session, world):
        rid = _delivered(db_session, world)
        e = _effect(db_session, world, rid, dom=L2, lvl="on_par")
        assert fu.assess_effect(db_session, e)["status"] == "no_data"
        _indicator(db_session, world, L3A, "data", "leading")
        _indicator(db_session, world, L3B, "data", "basic")     # L2 has no own indicator: its L3 children are read
        a = fu.assess_effect(db_session, e)
        assert a["status"] == "partial" and a["observed"] == {L3A: "leading", L3B: "basic"}
        _indicator(db_session, world, L2, "data", "on_par")     # the node's own indicator takes precedence
        assert fu.assess_effect(db_session, e)["status"] == "met"
        d = _effect(db_session, world, rid, dom=L2, dim="people", lvl="absent")
        _indicator(db_session, world, L2, "people", "basic")
        assert fu.assess_effect(db_session, d)["status"] == "not_met"   # a decommission is met only when absent

    def test_human_level_has_the_final_word_and_all_effects_gate_the_state(self, db_session, world):
        rid = _delivered(db_session, world)
        e1 = _effect(db_session, world, rid, dom=L2, dim="data", lvl="on_par")
        e2 = _effect(db_session, world, rid, dom=L3A, dim="system", lvl="basic")
        with pytest.raises(ValueError, match="verified against the capability state"):
            plans.transition(db_session, project_id=world["pid"], re_node_id=rid, to="effect_verified")
        with pytest.raises(ValueError, match="No single level"):
            fu.verify_effect(db_session, project_id=world["pid"], effect_id=e1.id)         # no state, no level given
        _indicator(db_session, world, L2, "data", "basic")                                  # the state says basic…
        v = fu.verify_effect(db_session, project_id=world["pid"], effect_id=e1.id, user_id=world["admin"].id,
                             verified_level="on_par", note="confirmed by the data owner in the steering committee")
        assert v.verified_level == "on_par"                                                 # …the analyst's value is kept
        summary = fu.verification_summary(db_session, project_id=world["pid"], re_node_id=rid)
        first = next(r for r in summary["effects"] if r["effect_id"] == e1.id)
        assert first["system_view"] == "not_met" and first["verified"]["outcome"] == "met" and summary["pending"] == 1
        fu.verify_effect(db_session, project_id=world["pid"], effect_id=e2.id, verified_level="basic")
        p = plans.transition(db_session, project_id=world["pid"], re_node_id=rid, to="effect_verified")
        assert p.lifecycle == "effect_verified"

    def test_a_realization_without_effects_cannot_be_verified(self, db_session, world):
        rid = _delivered(db_session, world, 1)
        with pytest.raises(ValueError, match="Declare the effects"):
            plans.transition(db_session, project_id=world["pid"], re_node_id=rid, to="effect_verified")


class TestRunningCost:
    def _setup(self, db, w):
        rid = _delivered(db, w, 0, running_cost=300000, running_cost_years=3, running_cost_source="pmo", currency="EUR")
        plan = plans.get_plan(db, project_id=w["pid"], re_node_id=rid)
        plan.delivered_at = datetime(2025, 6, 1)
        db.commit()
        return rid

    def test_follow_up_statuses(self, db_session, world):
        rid = self._setup(db_session, world)
        f = lambda today: fu.running_cost_follow_up(db_session, project_id=world["pid"], today=today)[0]
        assert f(date(2025, 12, 1))["status"] == "no_actuals" and f(date(2025, 12, 1))["expected_to_date"] == 100000.0
        fu.record_running_cost_actual(db_session, project_id=world["pid"], re_node_id=rid, year=2025, amount=95000)
        assert f(date(2025, 12, 1))["status"] == "within"
        fu.record_running_cost_actual(db_session, project_id=world["pid"], re_node_id=rid, year=2025, amount=125000, note="licence uplift")
        s = f(date(2025, 12, 1))
        assert s["status"] == "over" and s["drift_pct"] == 25.0           # the year is replaced, not added twice
        assert f(date(2026, 3, 1))["expected_to_date"] == 200000.0
        assert f(date(2028, 1, 1))["status"] == "estimate_horizon_over" and f(date(2028, 1, 1))["years_counted"] == 3

    def test_validation(self, db_session, world):
        rid = self._setup(db_session, world)
        with pytest.raises(ValueError, match="negative"):
            fu.record_running_cost_actual(db_session, project_id=world["pid"], re_node_id=rid, year=2025, amount=-1)
        with pytest.raises(ValueError, match="Invalid year"):
            fu.record_running_cost_actual(db_session, project_id=world["pid"], re_node_id=rid, year=1800, amount=1)
        with pytest.raises(ValueError, match="delivered"):
            fu.record_running_cost_actual(db_session, project_id=world["pid"], re_node_id=world["res"][2].id, year=2025, amount=1)

    def test_delivery_date_is_recorded_by_the_transition(self, db_session, world):
        rid = _delivered(db_session, world, 2)
        assert plans.get_plan(db_session, project_id=world["pid"], re_node_id=rid).delivered_at is not None


class TestPortfolio:
    def test_rows_indicators_budget_and_alerts(self, db_session, world):
        pid = world["pid"]
        # RE0 delivered with a running cost over budget; RE1 in delivery, forecast fresh; RE2 proposed, cancelled later
        r0 = _delivered(db_session, world, 0, running_cost=300000, running_cost_years=3, running_cost_source="pmo",
                        currency="EUR", build_budget=500)
        plan0 = plans.get_plan(db_session, project_id=pid, re_node_id=r0)
        plan0.delivered_at = datetime.utcnow()
        db_session.commit()
        fu.record_running_cost_actual(db_session, project_id=pid, re_node_id=r0, year=datetime.utcnow().year, amount=200000)
        r1 = world["res"][1].id
        plans.upsert_plan(db_session, project_id=pid, re_node_id=r1, grain="year", start="2026", end="2027",
                          build_budget=1000, currency="EUR", slippage_tolerance_days=30)
        for to in ("approved", "in_delivery"):
            plans.transition(db_session, project_id=pid, re_node_id=r1, to=to)
        r2 = world["res"][2].id
        plans.upsert_plan(db_session, project_id=pid, re_node_id=r2, grain="year", start="2026", end="2026", build_budget=7000, currency="USD")
        plans.transition(db_session, project_id=pid, re_node_id=r2, to="cancelled")
        other = "TFU.L2.9"                      # a capability outside the tree: nothing declared on it
        if db_session.get(DOMNode, other) is None:
            db_session.add(DOMNode(id=other, level="l2_capability", label_en=other, label_fr=other))
        db_session.add_all([DCRELink(project_id=pid, dc_node_id=L2, re_node_id=r1, dc_action="evolution"),
                            DCRELink(project_id=pid, dc_node_id=L3A, re_node_id=r0, dc_action="creation"),
                            DCRELink(project_id=pid, dc_node_id=other, re_node_id=r1, dc_action="evolution")])
        db_session.commit()
        _effect(db_session, world, r1, dom=L2, when="2027")
        pf = fu.portfolio(db_session, project_id=pid)
        by = {r["re_name"]: r for r in pf["realizations"]}
        assert by["RE1"]["lifecycle"] == "in_delivery" and by["RE1"]["effects"] == {"declared": 1, "verified": 0}
        assert by["RE1"]["effective_tolerance_days"] == 30 and by["RE1"]["dcs_changed"] == 2
        assert pf["by_lifecycle"] == {"delivered": 1, "in_delivery": 1, "cancelled": 1}
        assert pf["budget"]["pending_build_by_currency"] == {"EUR": 1000.0}            # delivered and cancelled excluded
        assert pf["budget"]["running_cost_per_year_by_currency"] == {"EUR": 100000.0}
        i = pf["indicators"]
        assert (i["dcs_changed"], i["dcs_with_declared_effect"]) == (3, 2)             # the L2 effect covers its L3; the outside DC has none
        assert i["share_forecast_fresh"] == 1.0 and (i["delivered_realizations"], i["effect_verified"]) == (1, 0)
        assert by["RE0"]["running_cost_follow_up"] == "over" and pf["running_cost_alerts"][0]["re_name"] == "RE0"

    def test_empty_portfolio(self, db_session, world):
        pf = fu.portfolio(db_session, project_id=world["pid"])
        assert pf["realizations"] == [] and pf["indicators"]["share_dcs_with_declared_effect"] is None


@pytest.fixture
def api(auth_client, storage):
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


class TestApiAndPages:
    def test_api_cycle(self, api, db_session, world):
        pid = world["pid"]
        rid = _delivered(db_session, world, 0, running_cost=300, running_cost_years=3, running_cost_source="charter")
        e = _effect(db_session, world, rid)
        base = f"/api/v1/projects/{pid}"
        v = api.get(f"{base}/realizations/{rid}/verification").json()["data"]
        assert v["pending"] == 1 and v["effects"][0]["system_view"] == "no_data"
        assert api.post(f"{base}/effects/{e.id}/verify", json={}).status_code == 400
        assert api.post(f"{base}/effects/{e.id}/verify", json={"verified_level": "on_par", "note": "ok"}).status_code == 200
        r = api.put(f"{base}/realizations/{rid}/running-cost-actual", json={"year": date.today().year, "amount": 90})
        assert r.status_code == 200 and r.json()["data"]["actual_to_date"] == 90.0
        assert api.put(f"{base}/realizations/{rid}/running-cost-actual", json={"year": 2026, "amount": -5}).status_code == 400
        assert api.get(f"{base}/running-cost-follow-up").status_code == 200
        pf = api.get(f"{base}/re-portfolio").json()["data"]
        assert pf["realizations"][0]["effects"]["verified"] == 1
        assert api.post(f"{base}/realizations/{rid}/plan/transition", json={"to": "effect_verified"}).json()["data"]["lifecycle"] == "effect_verified"

    def test_excom_page_has_the_realizations_tab(self, auth_client, db_session, world):
        _delivered(db_session, world, 0, build_budget=10, currency="EUR")
        r = auth_client.get(f"/projects/{world['pid']}/excom")
        assert r.status_code == 200, r.text[:200]
        assert "tab-realizations" in r.text and "RE0" in r.text

    def test_sheet_has_the_follow_up_block(self, auth_client, world):
        html = auth_client.get(f"/projects/{world['pid']}/nodes/realization/{world['res'][0].id}").text
        assert "rp-followup" in html and "rcSave" in html


class TestMigration:
    def _old(self, c):
        for t in ("projects", "project_nodes", "users"):
            c.execute(text(f"CREATE TABLE {t} (id INTEGER PRIMARY KEY)"))
        c.execute(text("CREATE TABLE re_plans (id INTEGER PRIMARY KEY, lifecycle TEXT, updated_at TIMESTAMP)"))
        c.execute(text("INSERT INTO re_plans VALUES (1, 'delivered', '2025-03-01 10:00:00'), (2, 'approved', '2025-03-01 10:00:00')"))

    def test_sqlite(self, tmp_path):
        from migrations import m089_re_followup as m089
        engine = create_engine(f"sqlite:///{tmp_path / 'm089.db'}")
        with engine.begin() as c:
            self._old(c)
        assert m089.run(engine)["done"] == ["re_plans.delivered_at", "re_running_cost_actuals"]
        assert m089.run(engine)["status"] == "skipped"
        with engine.begin() as c:
            rows = dict(c.execute(text("SELECT id, delivered_at FROM re_plans")).fetchall())
            assert rows[1] is not None and rows[2] is None               # only already-delivered plans get a date
            c.execute(text("INSERT INTO projects VALUES (1)")); c.execute(text("INSERT INTO project_nodes VALUES (1)"))
            c.execute(text("INSERT INTO re_running_cost_actuals (project_id, re_node_id, year, amount) VALUES (1,1,2026,5)"))
            with pytest.raises(Exception):
                c.execute(text("INSERT INTO re_running_cost_actuals (project_id, re_node_id, year, amount) VALUES (1,1,2026,6)"))

    @pytest.mark.skipif(not os.environ.get("STRADA_TEST_PG_URL"), reason="set STRADA_TEST_PG_URL")
    def test_postgres(self):
        from sqlalchemy.engine import make_url
        from migrations import m089_re_followup as m089
        base = make_url(os.environ["STRADA_TEST_PG_URL"])
        admin = create_engine(base, isolation_level="AUTOCOMMIT")
        with admin.connect() as c:
            c.execute(text("DROP DATABASE IF EXISTS m089_scratch")); c.execute(text("CREATE DATABASE m089_scratch"))
        engine = create_engine(base.set(database="m089_scratch"))
        try:
            with engine.begin() as c:
                for t in ("projects", "project_nodes", "users"):
                    c.execute(text(f"CREATE TABLE {t} (id SERIAL PRIMARY KEY)"))
                c.execute(text("CREATE TABLE re_plans (id SERIAL PRIMARY KEY, lifecycle TEXT, updated_at TIMESTAMP)"))
                c.execute(text("INSERT INTO re_plans (lifecycle, updated_at) VALUES ('delivered', now()), ('approved', now())"))
            assert m089.run(engine)["status"] == "ok" and m089.run(engine)["status"] == "skipped"
            with engine.begin() as c:
                assert c.execute(text("SELECT count(*) FROM re_plans WHERE delivered_at IS NOT NULL")).scalar() == 1
        finally:
            engine.dispose()
            with admin.connect() as c:
                c.execute(text("DROP DATABASE IF EXISTS m089_scratch"))
