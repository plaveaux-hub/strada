"""
Tests for packages/collection_runs/services/collection_run_service.py

Covers: create_run, get_run, get_active_run, get_baseline_run,
        close_run, list_runs, compute_node_deltas, to_dict.
"""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import Base, User, Project, ProjectNode


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture(scope="function")
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    S = sessionmaker(bind=engine)
    session = S()
    yield session
    session.close()


@pytest.fixture
def seed(db):
    db.add(User(id=1, username="u", display_name="U", role="analyst", password_hash="x"))
    db.add(Project(id=1, name="P", tenant_id="default", owner_id=1))
    db.commit()


# ── create_run ────────────────────────────────────────────────────────────────

class TestCreateRun:

    def test_first_run_is_baseline(self, db, seed):
        from packages.collection_runs.services.collection_run_service import create_run
        run = create_run(db, project_id=1, period_label="Baseline 2024", created_by=1)
        db.commit()
        assert run.is_baseline is True
        assert run.run_type == "baseline"
        assert run.baseline_run_id is None

    def test_second_run_is_incremental(self, db, seed):
        from packages.collection_runs.services.collection_run_service import create_run
        r1 = create_run(db, project_id=1, period_label="Baseline 2024")
        db.commit()
        r2 = create_run(db, project_id=1, period_label="Q1 2025")
        db.commit()
        assert r2.is_baseline is False
        assert r2.run_type == "incremental"
        assert r2.baseline_run_id == r1.id

    def test_run_type_forced_baseline_on_first(self, db, seed):
        """Even if caller passes run_type='incremental', first run becomes baseline."""
        from packages.collection_runs.services.collection_run_service import create_run
        run = create_run(db, project_id=1, period_label="X", run_type="incremental")
        db.commit()
        assert run.run_type == "baseline"
        assert run.is_baseline is True

    def test_explicit_baseline_run_id_respected(self, db, seed):
        """Explicit baseline_run_id overrides auto-resolution."""
        from packages.collection_runs.services.collection_run_service import create_run
        r1 = create_run(db, project_id=1, period_label="Base")
        db.commit()
        r2 = create_run(db, project_id=1, period_label="Inc1")
        db.commit()
        r3 = create_run(db, project_id=1, period_label="Inc2", baseline_run_id=r1.id)
        db.commit()
        assert r3.baseline_run_id == r1.id

    def test_period_label_stripped(self, db, seed):
        from packages.collection_runs.services.collection_run_service import create_run
        run = create_run(db, project_id=1, period_label="  Baseline 2024  ")
        db.commit()
        assert run.period_label == "Baseline 2024"

    def test_status_defaults_to_active(self, db, seed):
        from packages.collection_runs.services.collection_run_service import create_run
        run = create_run(db, project_id=1, period_label="Base")
        db.commit()
        assert run.status == "active"

    def test_multiple_projects_independent_baselines(self, db, seed):
        """Each project has its own baseline — runs don't interfere."""
        from packages.collection_runs.services.collection_run_service import create_run
        db.add(Project(id=2, name="P2", tenant_id="default", owner_id=1))
        db.commit()
        r1 = create_run(db, project_id=1, period_label="Base P1")
        r2 = create_run(db, project_id=2, period_label="Base P2")
        db.commit()
        assert r1.is_baseline is True
        assert r2.is_baseline is True
        assert r1.id != r2.id


# ── get_run / get_active_run / get_baseline_run / list_runs ───────────────────

class TestGetters:

    def test_get_run_existing(self, db, seed):
        from packages.collection_runs.services.collection_run_service import create_run, get_run
        run = create_run(db, project_id=1, period_label="Base")
        db.commit()
        fetched = get_run(db, project_id=1, run_id=run.id)
        assert fetched is not None
        assert fetched.id == run.id

    def test_get_run_wrong_project(self, db, seed):
        from packages.collection_runs.services.collection_run_service import create_run, get_run
        run = create_run(db, project_id=1, period_label="Base")
        db.commit()
        assert get_run(db, project_id=999, run_id=run.id) is None

    def test_get_active_run_none_when_empty(self, db, seed):
        from packages.collection_runs.services.collection_run_service import get_active_run
        assert get_active_run(db, project_id=1) is None

    def test_get_active_run_returns_active(self, db, seed):
        from packages.collection_runs.services.collection_run_service import create_run, get_active_run
        run = create_run(db, project_id=1, period_label="Base")
        db.commit()
        active = get_active_run(db, project_id=1)
        assert active is not None
        assert active.id == run.id

    def test_get_baseline_run_none_when_empty(self, db, seed):
        from packages.collection_runs.services.collection_run_service import get_baseline_run
        assert get_baseline_run(db, project_id=1) is None

    def test_get_baseline_run_returns_baseline(self, db, seed):
        from packages.collection_runs.services.collection_run_service import create_run, get_baseline_run
        base = create_run(db, project_id=1, period_label="Baseline 2024")
        _inc = create_run(db, project_id=1, period_label="Q1 2025")
        db.commit()
        found = get_baseline_run(db, project_id=1)
        assert found.id == base.id

    def test_list_runs_ordered(self, db, seed):
        from packages.collection_runs.services.collection_run_service import create_run, list_runs
        create_run(db, project_id=1, period_label="A")
        create_run(db, project_id=1, period_label="B")
        db.commit()
        runs = list_runs(db, project_id=1)
        assert len(runs) == 2

    def test_list_runs_empty_project(self, db, seed):
        from packages.collection_runs.services.collection_run_service import list_runs
        assert list_runs(db, project_id=1) == []


# ── close_run ─────────────────────────────────────────────────────────────────

class TestCloseRun:

    def test_close_active_run(self, db, seed):
        from packages.collection_runs.services.collection_run_service import create_run, close_run
        run = create_run(db, project_id=1, period_label="Base")
        db.commit()
        closed = close_run(db, project_id=1, run_id=run.id, snapshot_scores=False)
        db.commit()
        assert closed.status == "closed"
        assert closed.closed_at is not None

    def test_close_already_closed_raises(self, db, seed):
        from packages.collection_runs.services.collection_run_service import create_run, close_run
        run = create_run(db, project_id=1, period_label="Base")
        db.commit()
        close_run(db, project_id=1, run_id=run.id, snapshot_scores=False)
        db.commit()
        with pytest.raises(ValueError, match="already closed"):
            close_run(db, project_id=1, run_id=run.id, snapshot_scores=False)

    def test_close_nonexistent_raises(self, db, seed):
        from packages.collection_runs.services.collection_run_service import close_run
        with pytest.raises(ValueError, match="not found"):
            close_run(db, project_id=1, run_id=9999, snapshot_scores=False)

    def test_close_wrong_project_raises(self, db, seed):
        from packages.collection_runs.services.collection_run_service import create_run, close_run
        run = create_run(db, project_id=1, period_label="Base")
        db.commit()
        with pytest.raises(ValueError, match="not found"):
            close_run(db, project_id=999, run_id=run.id, snapshot_scores=False)


# ── compute_node_deltas ───────────────────────────────────────────────────────

class TestComputeNodeDeltas:

    def test_no_nodes_returns_dict(self, db, seed):
        from packages.collection_runs.services.collection_run_service import create_run, compute_node_deltas
        r1 = create_run(db, project_id=1, period_label="Base")
        r2 = create_run(db, project_id=1, period_label="Q1")
        db.commit()
        result = compute_node_deltas(db, project_id=1, run_a_id=r1.id, run_b_id=r2.id)
        assert isinstance(result, dict)
        assert "new" in result and "removed" in result and "unchanged" in result

    def test_node_only_in_b_is_new(self, db, seed):
        from packages.collection_runs.services.collection_run_service import create_run, compute_node_deltas
        r1 = create_run(db, project_id=1, period_label="Base")
        db.commit()
        r2 = create_run(db, project_id=1, period_label="Q1")
        db.commit()
        node = ProjectNode(
            project_id=1, name="BT-01", level="business_target",
            collection_run_id=r2.id, temporal_status="new",
        )
        db.add(node)
        db.commit()
        deltas = compute_node_deltas(db, project_id=1, run_a_id=r1.id, run_b_id=r2.id)
        assert deltas["counts"]["new"] == 1

    def test_same_node_both_runs_is_unchanged(self, db, seed):
        from packages.collection_runs.services.collection_run_service import create_run, compute_node_deltas
        r1 = create_run(db, project_id=1, period_label="Base")
        db.commit()
        r2 = create_run(db, project_id=1, period_label="Q1")
        db.commit()
        for run_id in (r1.id, r2.id):
            db.add(ProjectNode(project_id=1, name="BT-01", level="business_target",
                               collection_run_id=run_id))
        db.commit()
        deltas = compute_node_deltas(db, project_id=1, run_a_id=r1.id, run_b_id=r2.id)
        assert deltas["counts"]["unchanged"] == 1
        assert deltas["counts"]["new"] == 0


# ── to_dict ───────────────────────────────────────────────────────────────────

class TestToDict:

    def test_to_dict_contains_required_keys(self, db, seed):
        from packages.collection_runs.services.collection_run_service import create_run, to_dict
        run = create_run(db, project_id=1, period_label="Baseline 2024")
        db.commit()
        d = to_dict(run)
        for key in ("id", "project_id", "period_label", "run_type", "is_baseline",
                    "status", "created_at"):
            assert key in d, f"Missing key: {key}"

    def test_to_dict_baseline_flag(self, db, seed):
        from packages.collection_runs.services.collection_run_service import create_run, to_dict
        run = create_run(db, project_id=1, period_label="Base")
        db.commit()
        d = to_dict(run)
        assert d["is_baseline"] is True
        assert d["run_type"] == "baseline"
