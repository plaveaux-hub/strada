"""
Phase 2: effects (re_effects), progressive refinement, baseline at approval, dependency-aware
slippage and notifications, capability roadmap (derived beside analyst), RE sheet and roadmap pages.
"""
import os
from datetime import date

import pytest
from sqlalchemy import create_engine, text

from core.models import DCRELink, DOMNode, Project, ProjectNode, User
from core.models.citizenship import DCStateIndicator
from core.models.citizenship.collaboration import ProjectNotification
from packages.matrices.services import re_effect_service as eff
from packages.matrices.services import re_plan_service as plans

MACRO, L2, L3A, L3B = "TEFF.L0.1", "TEFF.L2.1", "TEFF.L3.1", "TEFF.L3.2"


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
    project = Project(name="Effects", client="ACME", description="", owner_id=admin.id)
    db_session.add(project)
    db_session.flush()
    res = [ProjectNode(project_id=project.id, level="realization", name=f"RE{i}", node_subtype="programme",
                       re_project_manager_id=admin.id) for i in range(3)]
    db_session.add_all(res)
    db_session.commit()
    return {"admin": admin, "pid": project.id, "res": res}


def _plan(db, w, i, **kw):
    return plans.upsert_plan(db, project_id=w["pid"], re_node_id=w["res"][i].id, user_id=w["admin"].id, **kw)


def _eff(db, w, i, dom=L2, dim="data", lvl="on_par", **kw):
    return eff.set_effect(db, project_id=w["pid"], re_node_id=w["res"][i].id, dom_node_id=dom, dimension=dim,
                          to_level=lvl, user_id=w["admin"].id, **kw)


class TestEffects:
    def test_validation(self, db_session, world):
        with pytest.raises(ValueError, match="L1, L2 or L3"):
            _eff(db_session, world, 0, dom="NOPE")
        with pytest.raises(ValueError, match="dimension"):
            _eff(db_session, world, 0, dim="money")
        with pytest.raises(ValueError, match="level"):
            _eff(db_session, world, 0, lvl="great")
        with pytest.raises(ValueError, match="Plan the realization"):
            _eff(db_session, world, 0, when="2026-Q4")
        with pytest.raises(ValueError, match="source"):
            _eff(db_session, world, 0, source="oracle")
        bt = ProjectNode(project_id=world["pid"], level="business_target", name="BT")
        db_session.add(bt); db_session.commit()
        with pytest.raises(ValueError, match="Realization not found"):
            eff.set_effect(db_session, project_id=world["pid"], re_node_id=bt.id, dom_node_id=L2,
                           dimension="data", to_level="basic")

    def test_date_follows_the_plan_grain(self, db_session, world):
        _plan(db_session, world, 0, grain="quarter", start="2026-Q1", end="2026-Q4")
        e = _eff(db_session, world, 0, when="2026-Q3")
        assert e.effect_date == date(2026, 9, 30)
        with pytest.raises(ValueError):
            _eff(db_session, world, 0, dim="people", when="2026")      # a year label is not a quarter label

    def test_refinement_keeps_history_and_parent_shows_its_children(self, db_session, world):
        _plan(db_session, world, 0, grain="year", start="2026", end="2028")
        _eff(db_session, world, 0, dom=L2, lvl="basic", when="2027", source="charter")
        r2 = _eff(db_session, world, 0, dom=L2, lvl="on_par", when="2028", source="pmo", reason="detailed design")
        assert r2.revision == 2
        _eff(db_session, world, 0, dom=L3A, lvl="on_par", when="2027")
        cur = eff.list_effects(db_session, project_id=world["pid"], re_node_id=world["res"][0].id)
        parent = next(c for c in cur if c["dom_node_id"] == L2)
        assert parent["revision"] == 2 and parent["covers"] == 2 and parent["refined_by"] == [L3A]
        hist = eff.list_effects(db_session, project_id=world["pid"], re_node_id=world["res"][0].id, history=True)
        assert [h["revision"] for h in hist if h["dom_node_id"] == L2] == [1, 2]
        assert len(cur) == 2      # the superseded revision is not current
        # writing at L2 never writes a child DC indicator
        assert db_session.query(DCStateIndicator).filter(DCStateIndicator.project_id == world["pid"]).count() == 0

    def test_baseline_is_frozen_at_approval_and_inherited(self, db_session, world):
        _plan(db_session, world, 0, grain="year", start="2026", end="2027")
        _eff(db_session, world, 0, lvl="basic", when="2027")
        plans.transition(db_session, project_id=world["pid"], re_node_id=world["res"][0].id, to="approved")
        r2 = _eff(db_session, world, 0, lvl="on_par", when="2028")        # after approval: a forecast
        assert (r2.baseline_level, r2.baseline_date) == ("basic", date(2027, 12, 31))
        assert (r2.to_level, r2.effect_date) == ("on_par", date(2028, 12, 31))
        added = _eff(db_session, world, 0, dom=L3B, lvl="basic", when="2027")
        assert added.baseline_level is None          # added after approval: no committed baseline

    def test_retire_and_closed_realization(self, db_session, world):
        e = _eff(db_session, world, 1)
        assert eff.retire_effect(db_session, effect_id=e.id, project_id=world["pid"], reason="out of scope")
        assert not eff.retire_effect(db_session, effect_id=e.id, project_id=world["pid"])
        _plan(db_session, world, 1, build_budget=1)
        plans.transition(db_session, project_id=world["pid"], re_node_id=world["res"][1].id, to="cancelled")
        with pytest.raises(ValueError, match="closed"):
            _eff(db_session, world, 1)


class TestDependencies:
    def _link(self, db, w, i, dc, **kw):
        db.add(DCRELink(project_id=w["pid"], dc_node_id=dc, re_node_id=w["res"][i].id, **kw)); db.commit()

    def _setup(self, db, w, a_end="2026-06", b_start="2026-09", a_tol=60):
        _plan(db, w, 0, grain="month", start="2026-01", end=a_end, slippage_tolerance_days=a_tol)   # A creates DC
        _plan(db, w, 1, grain="month", start=b_start, end="2026-12")                                  # B relies on it
        self._link(db, w, 0, L2, dc_action="creation")
        self._link(db, w, 1, L2, reliance="required", criticality="critical_path")

    def test_effective_tolerance_is_the_smaller_of_own_and_room(self, db_session, world):
        self._setup(db_session, world)          # A ends 30 Jun, B starts 1 Sep → room 63 days, own 60
        rep = eff.dependency_report(db_session, project_id=world["pid"])
        a = rep[0]
        assert a["re_name"] == "RE0" and a["effective_tolerance_days"] == 60 and not a["limited_by_dependency"]
        assert a["at_risk_dependents"] == []

    def test_dependency_limits_a_generous_tolerance(self, db_session, world):
        self._setup(db_session, world, a_tol=200)
        a = eff.dependency_report(db_session, project_id=world["pid"])[0]
        assert a["effective_tolerance_days"] == 63 and a["limited_by_dependency"]

    def test_forecast_passing_the_start_flags_the_dependent_and_notifies_once(self, db_session, world):
        self._setup(db_session, world)
        plans.transition(db_session, project_id=world["pid"], re_node_id=world["res"][0].id, to="approved")
        _plan(db_session, world, 0, end="2026-10")                         # forecast slips past B's start
        a = eff.dependency_report(db_session, project_id=world["pid"])[0]
        risk = a["at_risk_dependents"][0]
        assert risk["re_name"] == "RE1" and risk["late_by_days"] == 60 and a["effective_tolerance_days"] == 0
        sent = eff.notify_dependency_risks(db_session, project_id=world["pid"])
        assert sent == 1
        assert eff.notify_dependency_risks(db_session, project_id=world["pid"]) == 0       # same situation: once
        n = db_session.query(ProjectNotification).filter(ProjectNotification.project_id == world["pid"],
                                                         ProjectNotification.type == "re_stakeholder_dependency_risk").one()
        assert "RE0" in n.message and n.object_id == str(world["res"][1].id)

    def test_effect_date_drives_the_delivery_date(self, db_session, world):
        self._setup(db_session, world)
        _eff(db_session, world, 0, dom=L3A, when="2026-12")              # effect on a child of the DC: counts
        a = eff.dependency_report(db_session, project_id=world["pid"])[0]
        assert a["at_risk_dependents"] and a["at_risk_dependents"][0]["provider_delivery"] == "2026-12-31"


class TestCapabilityRoadmap:
    def test_derived_state_beside_analyst_state_the_analyst_prevails(self, db_session, world):
        _plan(db_session, world, 0, grain="year", start="2026", end="2027", build_budget=60000, currency="EUR")
        plans.transition(db_session, project_id=world["pid"], re_node_id=world["res"][0].id, to="approved")
        plans.transition(db_session, project_id=world["pid"], re_node_id=world["res"][0].id, to="in_delivery")
        _eff(db_session, world, 0, dom=MACRO, lvl="basic", when="2027")          # L1 effect covers the L2
        db_session.add(DCLink := DCRELink(project_id=world["pid"], dc_node_id=L2, re_node_id=world["res"][0].id,
                                          dc_action="evolution"))
        db_session.add(DCStateIndicator(project_id=world["pid"], dc_anchor_id=L2, dimension="roadmap",
                                        current_value="delayed"))
        db_session.add(DCStateIndicator(project_id=world["pid"], dc_anchor_id=L2, dimension="ppsd", ppsd_sub="data",
                                        current_level="basic", commitment_level="on_par", current_value="partially_met"))
        db_session.commit()
        row = eff.capability_roadmap(db_session, project_id=world["pid"])[0]
        assert row["dc_node_id"] == L2
        assert row["roadmap"] == {"derived": "in_progress", "analyst": "delayed", "shown": "delayed",
                                  "source": "analyst", "differs": True}
        assert row["ppsd_current"]["data"] == "basic" and row["ppsd_current"]["people"] is None
        assert row["ppsd_commitment"]["data"] == "on_par"            # where we stand today, and the target
        assert row["effects"][0]["covering"] is True and row["effects"][0]["on_node"] == MACRO
        assert row["budget"]["pending_build"] == 60000.0 and row["budget"]["source"] == "derived"
        assert row["window"] == {"start": "2026-01-01", "end": "2027-12-31"}

    def test_derived_states(self):
        d = eff._derive_roadmap_state
        assert d([], False) == "unknown" and d(["cancelled"], False) == "unknown"
        assert d(["proposed", "approved"], False) == "planned"
        assert d(["in_delivery", "approved"], False) == "in_progress"
        assert d(["delivered", "effect_verified"], False) == "completed"
        assert d(["on_hold"], False) == "on_hold"
        assert d(["in_delivery"], True) == "delayed"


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
    def test_effect_cycle(self, api, world):
        base = f"/api/v1/projects/{world['pid']}/realizations/{world['res'][0].id}"
        api.put(base + "/plan", json={"grain": "year", "start": "2026", "end": "2027"})
        r = api.put(base + "/effects", json={"dom_node_id": L2, "dimension": "data", "to_level": "basic", "when": "2027"})
        assert r.status_code == 200, r.text
        api.put(base + "/effects", json={"dom_node_id": L2, "dimension": "data", "to_level": "on_par", "when": "2027"})
        assert [e["revision"] for e in api.get(base + "/effects").json()["data"]] == [2]
        assert len(api.get(base + "/effects", params={"history": "true"}).json()["data"]) == 2
        assert api.put(base + "/effects", json={"dom_node_id": "NOPE", "dimension": "data", "to_level": "basic"}).status_code == 400
        eid = api.get(base + "/effects").json()["data"][0]["id"]
        assert api.delete(base + f"/effects/{eid}").json()["data"]["retired"] is True
        assert api.get(f"/api/v1/projects/{world['pid']}/re-dependencies").json()["data"] == []
        assert api.get(f"/api/v1/projects/{world['pid']}/capability-roadmap").status_code == 200

    def test_pages_render(self, auth_client, db_session, world):
        _plan(db_session, world, 0, grain="year", start="2026", end="2027", build_budget=1000)
        db_session.add(DCRELink(project_id=world["pid"], dc_node_id=L2, re_node_id=world["res"][0].id, dc_action="creation"))
        db_session.commit()
        r = auth_client.get(f"/projects/{world['pid']}/capability-roadmap")
        assert r.status_code == 200 and "RE0" in r.text and "Capability roadmap" in r.text
        r = auth_client.get(f"/projects/{world['pid']}/nodes/realization/{world['res'][0].id}")
        assert r.status_code == 200
        for marker in ("re-plan-panel", "rpSave", "efSave", "re-effects-body"):
            assert marker in r.text


class TestMigration:
    def test_sqlite_and_postgres(self, tmp_path):
        from migrations import m087_re_effects as m087
        engine = create_engine(f"sqlite:///{tmp_path / 'm087.db'}")
        with engine.begin() as c:
            for t in ("projects", "project_nodes", "dom_nodes", "users"):
                c.execute(text(f"CREATE TABLE {t} (id INTEGER PRIMARY KEY)"))
        assert m087.run(engine)["status"] == "ok" and m087.run(engine)["status"] == "skipped"
        with engine.begin() as c:
            with pytest.raises(Exception):
                c.execute(text("INSERT INTO re_effects (project_id, re_node_id, dom_node_id, dimension, to_level) "
                               "VALUES (1, 1, 'X', 'money', 'basic')"))

    @pytest.mark.skipif(not os.environ.get("STRADA_TEST_PG_URL"), reason="set STRADA_TEST_PG_URL")
    def test_postgres(self):
        from sqlalchemy.engine import make_url
        from migrations import m087_re_effects as m087
        base = make_url(os.environ["STRADA_TEST_PG_URL"])
        admin = create_engine(base, isolation_level="AUTOCOMMIT")
        with admin.connect() as c:
            c.execute(text("DROP DATABASE IF EXISTS m087_scratch")); c.execute(text("CREATE DATABASE m087_scratch"))
        engine = create_engine(base.set(database="m087_scratch"))
        try:
            with engine.begin() as c:
                for t in ("projects", "project_nodes", "users"):
                    c.execute(text(f"CREATE TABLE {t} (id SERIAL PRIMARY KEY)"))
                c.execute(text("CREATE TABLE dom_nodes (id VARCHAR(50) PRIMARY KEY)"))
            assert m087.run(engine)["status"] == "ok" and m087.run(engine)["status"] == "skipped"
        finally:
            engine.dispose()
            with admin.connect() as c:
                c.execute(text("DROP DATABASE IF EXISTS m087_scratch"))


def test_every_project_notification_uses_real_columns():
    """Bug class: wrong keyword names (entity_id, user_id, read) raised TypeError inside a try/except,
    so the notification was silently never saved."""
    import ast
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[3]
    cols = {c.name for c in ProjectNotification.__table__.columns}
    bad = []
    for path in list((root / "packages").rglob("*.py")) + list((root / "api").rglob("*.py")) + list((root / "core").rglob("*.py")):
        if "tests" in path.parts or path.name.startswith("_documents_ARCHIVED"):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == "ProjectNotification":
                for kw in node.keywords:
                    if kw.arg and kw.arg not in cols:
                        bad.append(f"{path.relative_to(root)}:{node.lineno} {kw.arg}")
    assert not bad, bad
