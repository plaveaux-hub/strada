"""
Tests for packages.dc_dashboard.services.state_service

Uses an in-memory SQLite DB + minimal ORM fixtures.
No AI calls, no HTTP.
"""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

# Import all models so SQLAlchemy's metadata is fully populated before create_all
import core.models  # noqa: F401 — registers all ORM tables on Base.metadata
from packages.core.models.base import Base


# ── Shared fixtures ───────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def engine():
    e = create_engine("sqlite:///:memory:", echo=False)
    # create_all uses the shared metadata populated by core.models import above
    Base.metadata.create_all(e)
    return e


@pytest.fixture
def db(engine):
    Session = sessionmaker(bind=engine)
    session = Session()
    yield session
    session.rollback()
    session.close()


@pytest.fixture
def seed(db):
    """Seed minimal DB fixtures: project, dom_node, user."""
    from core.models import Project, DOMNode, User

    user = User(username="analyst", display_name="Test Analyst",
                password_hash="x", role="analyst")
    db.add(user)

    proj = Project(name="Test Project", tenant_id="default")
    db.add(proj)

    node = DOMNode(id="GOVERN.L2.1", level="l2_capability",
                   label_en="Data Governance", sort_order=1)
    db.add(node)
    db.flush()
    return {"project_id": proj.id, "dc_id": "GOVERN.L2.1", "user_id": user.id}


# ── Tests: update_dc_state ────────────────────────────────────────────────────

class TestUpdateDCState:
    def test_creates_indicator_on_first_call(self, db, seed):
        from packages.dc_dashboard.services.state_service import update_dc_state

        result = update_dc_state(
            db, project_id=seed["project_id"], dc_anchor_id=seed["dc_id"],
            dimension="ppsd", new_value="basic", ppsd_sub="people",
            changed_by="test",
        )
        assert result["indicator"] is not None
        assert result["indicator"].current_level == "basic"      # a PPSD write records the current level
        assert result["indicator"].ppsd_sub == "people"

    def test_creates_history_entry(self, db, seed):
        from packages.dc_dashboard.services.state_service import update_dc_state
        from core.models import DCStateHistory

        update_dc_state(db, project_id=seed["project_id"], dc_anchor_id=seed["dc_id"],
                        dimension="budget", new_value="funded", changed_by="test")
        history = (db.query(DCStateHistory)
                   .filter(DCStateHistory.project_id == seed["project_id"],
                           DCStateHistory.dc_anchor_id == seed["dc_id"],
                           DCStateHistory.dimension == "budget")
                   .all())
        assert len(history) >= 1
        assert history[-1].new_value == "funded"

    def test_version_monotonically_increases(self, db, seed):
        from packages.dc_dashboard.services.state_service import update_dc_state
        from core.models import DCStateHistory

        for val in ("basic", "on_par", "leading"):
            update_dc_state(db, project_id=seed["project_id"], dc_anchor_id=seed["dc_id"],
                            dimension="ppsd", ppsd_sub="system",
                            new_value=val, changed_by="test")

        entries = (db.query(DCStateHistory)
                   .filter(DCStateHistory.project_id == seed["project_id"],
                           DCStateHistory.dc_anchor_id == seed["dc_id"],
                           DCStateHistory.dimension == "current_level",
                           DCStateHistory.ppsd_sub == "system")
                   .order_by(DCStateHistory.version)
                   .all())
        versions = [e.version for e in entries]
        assert versions == sorted(versions)
        assert versions == list(range(1, len(versions) + 1))

    def test_upserts_indicator_not_duplicates(self, db, seed):
        from packages.dc_dashboard.services.state_service import update_dc_state
        from core.models import DCStateIndicator

        for val in ("unknown", "partial", "funded"):
            update_dc_state(db, project_id=seed["project_id"], dc_anchor_id=seed["dc_id"],
                            dimension="budget", new_value=val, changed_by="test")

        count = (db.query(DCStateIndicator)
                 .filter(DCStateIndicator.project_id == seed["project_id"],
                         DCStateIndicator.dc_anchor_id == seed["dc_id"],
                         DCStateIndicator.dimension == "budget")
                 .count())
        assert count == 1   # one indicator, multiple history entries

    def test_rejects_invalid_dimension(self, db, seed):
        from packages.dc_dashboard.services.state_service import update_dc_state
        with pytest.raises(ValueError, match="Invalid dimension"):
            update_dc_state(db, project_id=seed["project_id"], dc_anchor_id=seed["dc_id"],
                            dimension="invalid_dim", new_value="basic", changed_by="test")

    def test_rejects_invalid_value_for_dimension(self, db, seed):
        from packages.dc_dashboard.services.state_service import update_dc_state
        with pytest.raises(ValueError, match="Invalid value"):
            update_dc_state(db, project_id=seed["project_id"], dc_anchor_id=seed["dc_id"],
                            dimension="roadmap", new_value="not_a_valid_state", changed_by="test")

    def test_ppsd_requires_ppsd_sub(self, db, seed):
        from packages.dc_dashboard.services.state_service import update_dc_state
        with pytest.raises(ValueError, match="ppsd_sub required"):
            update_dc_state(db, project_id=seed["project_id"], dc_anchor_id=seed["dc_id"],
                            dimension="ppsd", new_value="basic",
                            ppsd_sub=None, changed_by="test")

    def test_budget_fields_stored(self, db, seed):
        from packages.dc_dashboard.services.state_service import update_dc_state
        result = update_dc_state(
            db, project_id=seed["project_id"], dc_anchor_id=seed["dc_id"],
            dimension="budget", new_value="partial",
            budget_allocated=500, budget_consumed=200, budget_projected=400,
            budget_currency="USD", changed_by="test",
        )
        ind = result["indicator"]
        assert ind.budget_allocated == 500
        assert ind.budget_consumed  == 200
        assert ind.budget_currency  == "USD"


# ── Tests: DO Cycle ───────────────────────────────────────────────────────────

class TestDOCycle:
    def test_forward_progression_allowed(self, db, seed):
        from packages.dc_dashboard.services.state_service import update_dc_state

        states = ["not_started", "impact_assessed", "analysis_completed"]
        for s in states:
            update_dc_state(db, project_id=seed["project_id"], dc_anchor_id=seed["dc_id"],
                            dimension="do_cycle", new_value=s, changed_by="test")

    def test_backward_regression_rejected(self, db, seed):
        from packages.dc_dashboard.services.state_service import update_dc_state

        update_dc_state(db, project_id=seed["project_id"], dc_anchor_id=seed["dc_id"],
                        dimension="do_cycle", new_value="analysis_completed", changed_by="test")
        with pytest.raises(ValueError, match="forward"):
            update_dc_state(db, project_id=seed["project_id"], dc_anchor_id=seed["dc_id"],
                            dimension="do_cycle", new_value="not_started", changed_by="test")

    def test_do_cycle_pct_increases_monotonically(self, db, seed):
        from packages.dc_dashboard.services.state_service import _do_cycle_pct
        from core.models import DC_DO_CYCLE_STATES as STATES
        pcts = [_do_cycle_pct(s) for s in STATES]
        assert pcts == sorted(pcts)
        assert pcts[0] == 0
        assert pcts[-1] == 100


# ── Tests: get_dc_state ───────────────────────────────────────────────────────

class TestGetDCState:
    def test_returns_defaults_for_unset_dc(self, db, seed):
        from packages.dc_dashboard.services.state_service import get_dc_state
        # Use a DC that has no indicators
        state = get_dc_state(db, project_id=seed["project_id"],
                             dc_anchor_id="GOVERN.L2.99")
        assert state["ppsd"]["people"] == "unknown"
        assert state["do_cycle"]["state"] == "not_started"
        assert state["do_cycle"]["progress_pct"] == 0

    def test_returns_set_values(self, db, seed):
        from packages.dc_dashboard.services.state_service import update_dc_state, get_dc_state
        dc_id = "GOVERN.L2.1"
        update_dc_state(db, project_id=seed["project_id"], dc_anchor_id=dc_id,
                        dimension="ppsd", ppsd_sub="data", new_value="leading",
                        changed_by="test")
        update_dc_state(db, project_id=seed["project_id"], dc_anchor_id=dc_id,
                        dimension="roadmap", new_value="in_progress", changed_by="test")

        state = get_dc_state(db, project_id=seed["project_id"], dc_anchor_id=dc_id)
        assert state["current"]["data"] == "leading"
        assert state["roadmap"]["state"] == "in_progress"

    def test_accountability_included(self, db, seed):
        from packages.dc_dashboard.services.state_service import assign_accountability, get_dc_state
        assign_accountability(
            db, project_id=seed["project_id"], dc_anchor_id=seed["dc_id"],
            role="accountable", party_type="free_text", party_name="CDO Office",
            governance_model="centralized",
        )
        state = get_dc_state(db, project_id=seed["project_id"],
                             dc_anchor_id=seed["dc_id"])
        assert len(state["accountability"]["accountable"]) >= 1
        assert state["accountability"]["accountable"][0]["name"] == "CDO Office"


# ── Tests: assign_accountability ─────────────────────────────────────────────

class TestAssignAccountability:
    def test_creates_accountability_entry(self, db, seed):
        from packages.dc_dashboard.services.state_service import assign_accountability
        acc = assign_accountability(
            db, project_id=seed["project_id"], dc_anchor_id=seed["dc_id"],
            role="responsible", party_type="free_text", party_name="Data Steward BU A",
            governance_model="federated",
        )
        assert acc.id is not None
        assert acc.role == "responsible"
        assert acc.party_name == "Data Steward BU A"

    def test_replaces_existing_accountable(self, db, seed):
        from packages.dc_dashboard.services.state_service import assign_accountability
        from core.models import DCAccountability

        assign_accountability(db, project_id=seed["project_id"],
                              dc_anchor_id=seed["dc_id"],
                              role="accountable", party_type="free_text",
                              party_name="CDO Office")
        assign_accountability(db, project_id=seed["project_id"],
                              dc_anchor_id=seed["dc_id"],
                              role="accountable", party_type="free_text",
                              party_name="Data Office v2")

        current = (db.query(DCAccountability)
                   .filter(DCAccountability.project_id == seed["project_id"],
                           DCAccountability.dc_anchor_id == seed["dc_id"],
                           DCAccountability.role == "accountable",
                           DCAccountability.valid_to == None)
                   .all())
        assert len(current) == 1
        assert current[0].party_name == "Data Office v2"

    def test_invalid_role_raises(self, db, seed):
        from packages.dc_dashboard.services.state_service import assign_accountability
        with pytest.raises(ValueError, match="Invalid role"):
            assign_accountability(db, project_id=seed["project_id"],
                                  dc_anchor_id=seed["dc_id"],
                                  role="viewer", party_type="free_text",
                                  party_name="Someone")

    def test_no_party_raises(self, db, seed):
        from packages.dc_dashboard.services.state_service import assign_accountability
        with pytest.raises(ValueError, match="At least one"):
            assign_accountability(db, project_id=seed["project_id"],
                                  dc_anchor_id=seed["dc_id"],
                                  role="responsible", party_type="free_text")


# ── Current level, target level and computed status (decision of November 2026) ──

class TestCurrentAndTargetLevels:
    """Each PPSD dimension holds where the organisation stands today and the level wanted by
    management, each with its "why"; whether the target is reached is computed from the gap."""

    def _kw(self, seed):
        return dict(project_id=seed["project_id"], dc_anchor_id=seed["dc_id"])

    def test_status_is_computed_from_the_gap(self, db, seed):
        from packages.dc_dashboard.services.state_service import get_dc_state, set_ppsd_level
        kw = self._kw(seed)
        set_ppsd_level(db, ppsd_sub="system", which="current", level="basic", note="Manual extracts", **kw)
        assert get_dc_state(db, **kw)["ppsd"]["system"] == "unknown"          # no target yet
        set_ppsd_level(db, ppsd_sub="system", which="target", level="on_par", note="Needed for BT-3", **kw)
        state = get_dc_state(db, **kw)
        assert (state["current"]["system"], state["commitment"]["system"], state["ppsd"]["system"]) == (
            "basic", "on_par", "partially_met")
        assert state["ppsd_notes"]["system"] == {"current": "Manual extracts", "target": "Needed for BT-3"}
        set_ppsd_level(db, ppsd_sub="system", which="target", level="leading", **kw)
        assert get_dc_state(db, **kw)["ppsd"]["system"] == "not_met"
        set_ppsd_level(db, ppsd_sub="system", which="current", level="leading", **kw)
        state = get_dc_state(db, **kw)
        assert state["ppsd"]["system"] == "met"
        assert state["ppsd_notes"]["system"]["current"] == "Manual extracts"   # a note left out is kept

    def test_a_signal_moves_the_current_level_never_the_target(self, db, seed):
        from packages.dc_dashboard.services.state_service import get_dc_state, set_ppsd_level, update_dc_state
        kw = self._kw(seed)
        set_ppsd_level(db, ppsd_sub="data", which="target", level="on_par", **kw)
        update_dc_state(db, dimension="ppsd", ppsd_sub="data", new_value="on_par", changed_by="signal", **kw)
        update_dc_state(db, dimension="ppsd", ppsd_sub="data", new_value="absent", changed_by="signal", **kw)
        state = get_dc_state(db, **kw)
        assert (state["current"]["data"], state["commitment"]["data"], state["ppsd"]["data"]) == (
            "absent", "on_par", "not_met")

    def test_each_value_has_its_own_journal(self, db, seed):
        from core.models import DCStateHistory
        from packages.dc_dashboard.services.state_service import set_ppsd_level
        kw = dict(ppsd_sub="process", **self._kw(seed))
        set_ppsd_level(db, which="target", level="on_par", **kw)
        set_ppsd_level(db, which="current", level="basic", **kw)
        res = set_ppsd_level(db, which="current", level="basic", **kw)
        assert res["history"] is None and res["status_history"] is None        # no change, nothing journaled
        set_ppsd_level(db, which="current", level="on_par", **kw)
        def journal(dim):
            rows = (db.query(DCStateHistory)
                    .filter_by(project_id=seed["project_id"], dc_anchor_id=seed["dc_id"], dimension=dim, ppsd_sub="process")
                    .order_by(DCStateHistory.version).all())
            return [(r.previous_value, r.new_value) for r in rows]
        assert journal("commitment") == [(None, "on_par")]
        assert journal("current_level") == [(None, "basic"), ("basic", "on_par")]
        assert journal("ppsd") == [("unknown", "partially_met"), ("partially_met", "met")]

    def test_a_status_or_a_number_cannot_be_written(self, db, seed):
        from packages.dc_dashboard.services.state_service import set_ppsd_level, update_dc_state
        kw = self._kw(seed)
        with pytest.raises(ValueError, match="computed"):
            update_dc_state(db, dimension="ppsd", ppsd_sub="data", new_value="met", changed_by="t", **kw)
        for bad in ("3", "level_4", "met"):
            with pytest.raises(ValueError):
                set_ppsd_level(db, ppsd_sub="data", which="current", level=bad, **kw)
        with pytest.raises(ValueError):
            set_ppsd_level(db, ppsd_sub="data", which="future", level="basic", **kw)

    def test_status_reached_by_a_level(self):
        from core.models import commitment_status_for as f
        assert f("leading", "on_par") == "met" and f("on_par", "on_par") == "met"
        assert f("basic", "on_par") == "partially_met" and f("basic", "leading") == "not_met"
        assert f("absent", "basic") == "not_met" and f("basic", None) == "unknown"
