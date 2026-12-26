"""
Realization plan (m086): periods at a grain, lifecycle, baseline freeze, budget and running cost,
slippage, derived DC rollup, strategic-period parameter, API and migration.
"""
import os
from datetime import date

import pytest
from sqlalchemy import create_engine, text

from core.models import DCRELink, DOMNode, Project, ProjectNode, User
from packages.matrices.services import re_plan_service as svc

DC_A, DC_B = "TPLAN.L2.A", "TPLAN.L2.B"


@pytest.fixture
def world(db_session):
    admin = db_session.query(User).filter(User.username == "admin").first()
    for nid in (DC_A, DC_B):
        node = db_session.get(DOMNode, nid)
        if node is None:
            db_session.add(DOMNode(id=nid, level="l2_capability", label_en=nid, label_fr=nid))
        else:
            node.level = "l2_capability"
    project = Project(name="Plan test", client="ACME", description="", owner_id=admin.id)
    db_session.add(project)
    db_session.flush()
    res = [ProjectNode(project_id=project.id, level="realization", name=f"RE{i}", node_subtype="programme")
           for i in range(3)]
    db_session.add_all(res)
    db_session.commit()
    return {"admin": admin, "pid": project.id, "res": res}


def _plan(db, w, i=0, **kw):
    return svc.upsert_plan(db, project_id=w["pid"], re_node_id=w["res"][i].id, user_id=w["admin"].id, **kw)


class TestPeriods:
    @pytest.mark.parametrize("label,grain,end,expected", [
        ("2026-02", "month", False, date(2026, 2, 1)), ("2024-02", "month", True, date(2024, 2, 29)),
        ("2026-Q3", "quarter", False, date(2026, 7, 1)), ("2026-Q3", "quarter", True, date(2026, 9, 30)),
        ("2027", "year", False, date(2027, 1, 1)), ("2027", "year", True, date(2027, 12, 31)),
    ])
    def test_grains(self, label, grain, end, expected):
        assert svc.parse_period(label, grain, end=end) == expected

    def test_strategic_period_uses_the_company_parameter(self):
        sp = {"start_year": 2026, "years": 5}
        assert svc.parse_period("SP1", "strategic", end=False, strategic=sp) == date(2026, 1, 1)
        assert svc.parse_period("SP2", "strategic", end=True, strategic=sp) == date(2035, 12, 31)
        with pytest.raises(ValueError, match="Define the strategic period"):
            svc.parse_period("SP1", "strategic", end=False)

    @pytest.mark.parametrize("label,grain", [("2026-13", "month"), ("2026-Q5", "quarter"), ("26", "year"),
                                             ("2026-Q1", "year"), ("SP0", "strategic"), ("", "month")])
    def test_bad_labels(self, label, grain):
        with pytest.raises(ValueError):
            svc.parse_period(label, grain, end=False, strategic={"start_year": 2026, "years": 3})


class TestPlan:
    def test_dates_need_a_grain_and_must_be_ordered(self, db_session, world):
        assert _plan(db_session, world, start="2026-Q1").grain == "quarter"   # no grain chosen: the dates give it
        with pytest.raises(ValueError, match="finer than the plan's grain"):
            _plan(db_session, world, start="2026-02")
        with pytest.raises(ValueError, match="before its start"):
            _plan(db_session, world, grain="quarter", start="2026-Q3", end="2026-Q1")
        db_session.rollback()

    def test_before_approval_dates_replace_baseline_and_forecast(self, db_session, world):
        p = _plan(db_session, world, grain="quarter", start="2026-Q1", end="2026-Q2")
        p = _plan(db_session, world, start="2026-Q2", end="2026-Q3")
        assert (p.baseline_start, p.baseline_end) == (date(2026, 4, 1), date(2026, 9, 30))
        assert (p.forecast_start, p.forecast_end) == (p.baseline_start, p.baseline_end)

    def test_approval_freezes_the_baseline(self, db_session, world):
        _plan(db_session, world, grain="quarter", start="2026-Q1", end="2026-Q2", slippage_tolerance_days=30)
        p = svc.transition(db_session, project_id=world["pid"], re_node_id=world["res"][0].id, to="approved",
                           user_id=world["admin"].id)
        assert p.approved_at and p.baseline_end == date(2026, 6, 30)
        p = _plan(db_session, world, end="2026-Q3")          # after approval: forecast only
        assert p.baseline_end == date(2026, 6, 30) and p.forecast_end == date(2026, 9, 30)
        s = svc.slippage(p)
        assert s["days"] == 92 and s["status"] == "over_tolerance"
        p = _plan(db_session, world, end="2026-Q2", reason="recovered")
        assert svc.slippage(p)["status"] == "on_track"

    def test_slippage_statuses(self, db_session, world):
        _plan(db_session, world, 1, grain="month", start="2026-01", end="2026-03", slippage_tolerance_days=45)
        svc.transition(db_session, project_id=world["pid"], re_node_id=world["res"][1].id, to="approved")
        assert svc.slippage(_plan(db_session, world, 1, end="2026-04"))["status"] == "within_tolerance"
        assert svc.slippage(_plan(db_session, world, 1, end="2026-06"))["status"] == "over_tolerance"
        _plan(db_session, world, 1, slippage_tolerance_days=None)
        assert svc.slippage(_plan(db_session, world, 1, end="2026-06"))["status"] == "late_no_tolerance_declared"

    def test_approval_needs_dates_and_lifecycle_is_ordered(self, db_session, world):
        _plan(db_session, world, 2, build_budget=10)
        with pytest.raises(ValueError, match="dates before approving"):
            svc.transition(db_session, project_id=world["pid"], re_node_id=world["res"][2].id, to="approved")
        with pytest.raises(ValueError, match="cannot become"):
            svc.transition(db_session, project_id=world["pid"], re_node_id=world["res"][2].id, to="delivered")
        with pytest.raises(ValueError, match="no plan"):
            svc.transition(db_session, project_id=world["pid"], re_node_id=world["res"][0].id, to="approved")

    def test_budget_rules(self, db_session, world):
        with pytest.raises(ValueError, match="horizon"):
            _plan(db_session, world, running_cost=100, running_cost_source="pmo")
        with pytest.raises(ValueError, match="source"):
            _plan(db_session, world, running_cost=100, running_cost_years=3)
        with pytest.raises(ValueError, match="3 or 5"):
            _plan(db_session, world, running_cost=100, running_cost_years=4, running_cost_source="pmo")
        with pytest.raises(ValueError, match="negative"):
            _plan(db_session, world, build_budget=-1)
        p = _plan(db_session, world, build_budget="1000.50", currency="EUR", running_cost=300,
                  running_cost_years=3, running_cost_source="charter")
        assert float(p.build_budget) == 1000.5 and p.running_cost_source == "charter"

    def test_only_realizations_and_closed_plans_are_refused(self, db_session, world):
        bt = ProjectNode(project_id=world["pid"], level="business_target", name="BT")
        db_session.add(bt); db_session.commit()
        with pytest.raises(ValueError, match="Realization not found"):
            svc.upsert_plan(db_session, project_id=world["pid"], re_node_id=bt.id)
        _plan(db_session, world, 0, build_budget=1)
        svc.transition(db_session, project_id=world["pid"], re_node_id=world["res"][0].id, to="cancelled")
        with pytest.raises(ValueError, match="closed"):
            _plan(db_session, world, 0, build_budget=2)

    def test_history_is_kept(self, db_session, world):
        _plan(db_session, world, grain="year", start="2026", end="2027", source="charter", reason="charter v1")
        _plan(db_session, world, build_budget=5, source="pmo")
        plan = svc.get_plan(db_session, project_id=world["pid"], re_node_id=world["res"][0].id)
        revs = svc.revisions(db_session, plan.id)
        assert [r["source"] for r in revs] == ["charter", "pmo"]
        assert revs[0]["snapshot"]["build_budget"] is None and revs[1]["snapshot"]["build_budget"] == 5.0

    def test_strategic_parameter_rederives_dates(self, db_session, world):
        svc.set_strategic_period(db_session, start_year=2026, years=3)
        p = _plan(db_session, world, grain="strategic", start="SP1", end="SP1")
        assert (p.forecast_start, p.forecast_end) == (date(2026, 1, 1), date(2028, 12, 31))
        svc.set_strategic_period(db_session, start_year=2027, years=5)
        db_session.refresh(p)
        assert (p.forecast_start, p.forecast_end) == (date(2027, 1, 1), date(2031, 12, 31))
        with pytest.raises(ValueError):
            svc.set_strategic_period(db_session, start_year=2026, years=4)


class TestDcRollup:
    def _link(self, db, w, i, dc, **kw):
        db.add(DCRELink(project_id=w["pid"], dc_node_id=dc, re_node_id=w["res"][i].id, **kw))
        db.commit()

    def test_rollup_counts_changers_splits_shared_and_keeps_running_cost(self, db_session, world):
        # RE0 evolves DC_A and DC_B (budget split in two); RE1 creates DC_A and is delivered; RE2 only relies on DC_A
        _plan(db_session, world, 0, grain="year", start="2026", end="2027", build_budget=1000, currency="EUR")
        _plan(db_session, world, 1, grain="year", start="2027", end="2028", build_budget=500, currency="EUR",
              running_cost=300, running_cost_years=3, running_cost_source="pmo")
        for i in (1,):
            _ = i
        svc.transition(db_session, project_id=world["pid"], re_node_id=world["res"][1].id, to="approved")
        svc.transition(db_session, project_id=world["pid"], re_node_id=world["res"][1].id, to="in_delivery")
        svc.transition(db_session, project_id=world["pid"], re_node_id=world["res"][1].id, to="delivered")
        self._link(db_session, world, 0, DC_A, dc_action="evolution")
        self._link(db_session, world, 0, DC_B, dc_action="evolution")
        self._link(db_session, world, 1, DC_A, dc_action="creation")
        self._link(db_session, world, 2, DC_A, reliance="required", criticality="critical_path")
        r = svc.dc_rollup(db_session, project_id=world["pid"], dc_node_id=DC_A)
        assert r["totals"] == {"pending_build_budget": 500.0, "running_cost_per_year": 100.0}   # 1000/2; RE1 delivered
        assert [e["share"] for e in r["changing"]] == [0.5, 1.0]
        assert [e["re_name"] for e in r["relying"]] == ["RE2"]
        assert r["window"] == {"start": "2026-01-01", "end": "2028-12-31"}
        assert r["by_lifecycle"] == {"proposed": 1, "delivered": 1} and not r["mixed_currencies"]

    def test_cancelled_is_listed_not_counted_and_currencies_are_never_mixed_silently(self, db_session, world):
        _plan(db_session, world, 0, build_budget=100, currency="EUR")
        _plan(db_session, world, 1, build_budget=100, currency="USD")
        _plan(db_session, world, 2, build_budget=900, currency="EUR")
        svc.transition(db_session, project_id=world["pid"], re_node_id=world["res"][2].id, to="cancelled")
        for i in range(3):
            self._link(db_session, world, i, DC_B, dc_action="rescoping")
        r = svc.dc_rollup(db_session, project_id=world["pid"], dc_node_id=DC_B)
        assert r["totals"]["pending_build_budget"] == 200.0 and len(r["changing"]) == 3
        assert r["mixed_currencies"] and r["currencies"] == ["EUR", "USD"]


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


class TestApi:
    def test_full_cycle(self, api, world):
        base = f"/api/v1/projects/{world['pid']}/realizations/{world['res'][0].id}/plan"
        assert api.get(base).json()["data"] is None
        r = api.put(base, json={"grain": "quarter", "start": "2026-Q1", "end": "2026-Q2", "build_budget": 250000,
                                "currency": "EUR", "slippage_tolerance_days": 20, "source": "charter"})
        assert r.status_code == 200, r.text
        assert r.json()["data"]["baseline"]["end_date"] == "2026-06-30"
        assert api.post(base + "/transition", json={"to": "approved"}).json()["data"]["lifecycle"] == "approved"
        r = api.put(base, json={"end": "2026-Q3"}).json()["data"]
        assert r["baseline"]["end"] == "2026-Q2" and r["forecast"]["end"] == "2026-Q3"
        assert r["slippage"]["status"] == "over_tolerance"
        assert len(api.get(base + "/revisions").json()["data"]) == 3
        assert api.put(base, json={"grain": "decade"}).status_code == 400
        assert api.post(base + "/transition", json={"to": "delivered"}).status_code == 400

    def test_dc_plan_and_strategic_period(self, api, world):
        r = api.put(f"/api/v1/projects/{world['pid']}/strategic-period", json={"start_year": 2026, "years": 5})
        assert r.status_code == 200 and api.get(f"/api/v1/projects/{world['pid']}/strategic-period").json()["data"]["years"] == 5
        assert api.put(f"/api/v1/projects/{world['pid']}/strategic-period", json={"start_year": 2026, "years": 7}).status_code == 400
        r = api.get(f"/api/v1/projects/{world['pid']}/dc-plan/{DC_A}")
        assert r.status_code == 200 and r.json()["data"]["changing"] == []


class TestMigration:
    def test_creates_tables_and_is_idempotent_on_sqlite(self, tmp_path):
        from migrations import m086_re_plan as m086
        engine = create_engine(f"sqlite:///{tmp_path / 'm086.db'}")
        with engine.begin() as c:
            for t in ("projects", "project_nodes", "users"):
                c.execute(text(f"CREATE TABLE {t} (id INTEGER PRIMARY KEY)"))
        assert m086.run(engine)["created"] == ["re_plans", "re_plan_revisions"]
        assert m086.run(engine)["status"] == "skipped"
        with engine.begin() as c:
            c.execute(text("INSERT INTO projects VALUES (1)")); c.execute(text("INSERT INTO project_nodes VALUES (1)"))
            c.execute(text("INSERT INTO re_plans (project_id, re_node_id, grain, running_cost_years) VALUES (1, 1, 'year', 3)"))
            with pytest.raises(Exception):
                c.execute(text("INSERT INTO re_plans (project_id, re_node_id, running_cost_years) VALUES (1, 1, 4)"))

    @pytest.mark.skipif(not os.environ.get("STRADA_TEST_PG_URL"), reason="set STRADA_TEST_PG_URL")
    def test_postgres(self):
        from sqlalchemy.engine import make_url
        from migrations import m086_re_plan as m086
        base = make_url(os.environ["STRADA_TEST_PG_URL"])
        admin = create_engine(base, isolation_level="AUTOCOMMIT")
        with admin.connect() as c:
            c.execute(text("DROP DATABASE IF EXISTS m086_scratch")); c.execute(text("CREATE DATABASE m086_scratch"))
        engine = create_engine(base.set(database="m086_scratch"))
        try:
            with engine.begin() as c:
                for t in ("projects", "project_nodes", "users"):
                    c.execute(text(f"CREATE TABLE {t} (id SERIAL PRIMARY KEY)"))
            assert m086.run(engine)["status"] == "ok" and m086.run(engine)["status"] == "skipped"
        finally:
            engine.dispose()
            with admin.connect() as c:
                c.execute(text("DROP DATABASE IF EXISTS m086_scratch"))
