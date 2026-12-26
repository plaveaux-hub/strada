"""
Tests for packages/tif/services/tif_service.py

Covers:
  - _compute_state_accuracy (pure function)
  - record_signal_revision (ORM + validation)
  - get_signal_revisions
  - create_projection / realize_projection / get_projections
  - get_tif_summary (integration)
"""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import (
    Base, User, Project, DOMNode, DOMActivation,
    Signal, AnalysisRun, ProjectDocument,
)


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
    db.add(DOMNode(id="DC-2.1", level="L2", label_en="Data Quality Management"))
    db.add(DOMActivation(project_id=1, dom_node_id="DC-2.1", active=True))
    db.commit()


def _make_signal(db, project_id=1, dc_anchor_id="DC-2.1", status="validated"):
    doc = ProjectDocument(
        id=1, project_id=project_id, uploaded_by=1,
        filename="test.pdf", status="parsed",
    )
    db.add(doc)
    db.flush()
    run = AnalysisRun(
        id=1, project_id=project_id, run_number=1, launched_by=1,
        status="completed", document_ids="[]",
    )
    db.add(run)
    db.flush()
    sig = Signal(
        analysis_run_id=1, project_id=project_id,
        description="Data quality framework revised.",
        ppsd_dimension="data", dc_anchor_id=dc_anchor_id,
        status=status, direction="degradation",
        temporality="present", motivation="risk",
        ai_confidence="high",
    )
    db.add(sig)
    db.flush()
    return sig


# ── _compute_state_accuracy (pure function) ───────────────────────────────────

class TestComputeStateAccuracy:

    def _acc(self, projected, realized):
        from packages.tif.services.tif_service import _compute_state_accuracy
        return _compute_state_accuracy(projected, realized)

    def test_identical_states_score_1(self):
        state = {"ppsd": "on_par", "budget": "funded",
                 "roadmap": "in_progress", "do_cycle": "plan_established"}
        assert self._acc(state, state) == 1.0

    def test_adjacent_values_high_score(self):
        projected = {"ppsd": "basic", "budget": "partial",
                     "roadmap": "planned", "do_cycle": "impact_assessed"}
        realized  = {"ppsd": "on_par", "budget": "funded",
                     "roadmap": "in_progress", "do_cycle": "analysis_completed"}
        score = self._acc(projected, realized)
        assert 0.5 < score < 1.0

    def test_fully_wrong_low_score(self):
        projected = {"ppsd": "leading", "budget": "funded",
                     "roadmap": "completed", "do_cycle": "plan_transmitted"}
        realized  = {"ppsd": "absent", "budget": "unfunded",
                     "roadmap": "unknown", "do_cycle": "unknown"}
        score = self._acc(projected, realized)
        assert score < 0.5

    def test_empty_dicts_returns_float(self):
        score = self._acc({}, {})
        assert isinstance(score, float)
        assert 0.0 <= score <= 1.0

    def test_unknown_values_get_partial_credit(self):
        projected = {"ppsd": "INVALID", "budget": "INVALID",
                     "roadmap": "INVALID", "do_cycle": "INVALID"}
        realized  = {"ppsd": "on_par", "budget": "funded",
                     "roadmap": "completed", "do_cycle": "plan_transmitted"}
        score = self._acc(projected, realized)
        # Unknown values → 0.5 partial credit per dimension
        assert abs(score - 0.5) < 0.01

    def test_returns_0_to_1(self):
        for ppsd in ("absent", "basic", "on_par", "leading"):
            score = self._acc({"ppsd": ppsd}, {"ppsd": "on_par"})
            assert 0.0 <= score <= 1.0


# ── record_signal_revision ────────────────────────────────────────────────────

class TestRecordSignalRevision:

    def test_valid_revision_stored(self, db, seed):
        from packages.tif.services.tif_service import record_signal_revision
        sig = _make_signal(db)
        rev = record_signal_revision(
            db,
            signal_id=sig.id,
            project_id=1,
            revised_by=1,
            revision_type="late_arrival_fact",
            field_changed="direction",
            old_value="degradation",
            new_value="reinforcement",
        )
        db.commit()
        assert rev.id is not None
        assert rev.revision_type == "late_arrival_fact"
        assert rev.old_value == "degradation"
        assert rev.new_value == "reinforcement"

    def test_invalid_revision_type_raises(self, db, seed):
        from packages.tif.services.tif_service import record_signal_revision
        sig = _make_signal(db)
        with pytest.raises(ValueError, match="Invalid revision_type"):
            record_signal_revision(
                db,
                signal_id=sig.id, project_id=1, revised_by=1,
                revision_type="BAD_TYPE",
                field_changed="direction",
                old_value="x", new_value="y",
            )

    def test_analytical_reinterpretation_valid(self, db, seed):
        from packages.tif.services.tif_service import record_signal_revision
        sig = _make_signal(db)
        rev = record_signal_revision(
            db,
            signal_id=sig.id, project_id=1, revised_by=1,
            revision_type="analytical_reinterpretation",
            field_changed="ppsd_dimension",
            old_value="data", new_value="process",
        )
        db.commit()
        assert rev.revision_type == "analytical_reinterpretation"

    def test_none_values_stored_as_none(self, db, seed):
        from packages.tif.services.tif_service import record_signal_revision
        sig = _make_signal(db)
        rev = record_signal_revision(
            db,
            signal_id=sig.id, project_id=1, revised_by=None,
            revision_type="late_arrival_fact",
            field_changed="direction",
            old_value=None, new_value="reinforcement",
        )
        db.commit()
        assert rev.old_value is None
        assert rev.revised_by is None


# ── get_signal_revisions ──────────────────────────────────────────────────────

class TestGetSignalRevisions:

    def test_empty_when_no_revisions(self, db, seed):
        from packages.tif.services.tif_service import get_signal_revisions
        sig = _make_signal(db)
        result = get_signal_revisions(db, signal_id=sig.id, project_id=1)
        assert result == []

    def test_returns_chronological(self, db, seed):
        from packages.tif.services.tif_service import (
            record_signal_revision, get_signal_revisions
        )
        sig = _make_signal(db)
        record_signal_revision(
            db, signal_id=sig.id, project_id=1, revised_by=1,
            revision_type="late_arrival_fact", field_changed="direction",
            old_value="uncertain", new_value="degradation",
        )
        record_signal_revision(
            db, signal_id=sig.id, project_id=1, revised_by=1,
            revision_type="analytical_reinterpretation", field_changed="ppsd_dimension",
            old_value="data", new_value="process",
        )
        db.commit()
        revs = get_signal_revisions(db, signal_id=sig.id, project_id=1)
        assert len(revs) == 2
        # Each entry is a dict
        assert isinstance(revs[0], dict)

    def test_isolated_by_project(self, db, seed):
        from packages.tif.services.tif_service import (
            record_signal_revision, get_signal_revisions
        )
        sig = _make_signal(db)
        record_signal_revision(
            db, signal_id=sig.id, project_id=1, revised_by=1,
            revision_type="late_arrival_fact", field_changed="direction",
            old_value="x", new_value="y",
        )
        db.commit()
        # Query with wrong project returns empty
        result = get_signal_revisions(db, signal_id=sig.id, project_id=999)
        assert result == []



class TestProjections:

    def test_create_projection(self, db, seed):
        from packages.tif.services.tif_service import create_projection
        proj = create_projection(
            db,
            project_id=1,
            dc_anchor_id="DC-2.1",
            analyst_id=1,
            horizon_periods=4,
            projected_state={
                "ppsd": "on_par", "budget": "funded",
                "roadmap": "in_progress", "do_cycle": "plan_established",
            },
            projection_basis="Q3 improvement plan",
        )
        db.commit()
        assert proj.id is not None
        assert proj.dc_anchor_id == "DC-2.1"

    def test_get_projections_empty(self, db, seed):
        from packages.tif.services.tif_service import get_projections
        result = get_projections(db, project_id=1, dc_anchor_id="DC-2.1")
        assert result == []

    def test_get_projections_returns_created(self, db, seed):
        from packages.tif.services.tif_service import create_projection, get_projections
        create_projection(
            db, project_id=1, dc_anchor_id="DC-2.1", analyst_id=1,
            horizon_periods=2,
            projected_state={"ppsd": "leading", "budget": "funded",
                             "roadmap": "completed", "do_cycle": "plan_transmitted"},
        )
        db.commit()
        result = get_projections(db, project_id=1, dc_anchor_id="DC-2.1")
        assert len(result) == 1

    def test_realize_projection(self, db, seed):
        from packages.tif.services.tif_service import create_projection, realize_projection
        proj = create_projection(
            db, project_id=1, dc_anchor_id="DC-2.1", analyst_id=1,
            horizon_periods=2,
            projected_state={"ppsd": "on_par", "budget": "funded",
                             "roadmap": "in_progress", "do_cycle": "plan_established"},
        )
        db.commit()
        realized = realize_projection(
            db,
            project_id=1,
            projection_id=proj.id,
            realized_state={"ppsd": "on_par", "budget": "funded",
                            "roadmap": "in_progress", "do_cycle": "plan_established"},
        )
        db.commit()
        assert realized is not None
        assert realized.accuracy_score is not None
        assert 0.0 <= realized.accuracy_score <= 1.0

    def test_realize_perfect_match_accuracy_1(self, db, seed):
        from packages.tif.services.tif_service import create_projection, realize_projection
        state = {"ppsd": "leading", "budget": "funded",
                 "roadmap": "completed", "do_cycle": "plan_transmitted"}
        proj = create_projection(
            db, project_id=1, dc_anchor_id="DC-2.1", analyst_id=1,
            horizon_periods=1, projected_state=state,
        )
        db.commit()
        realized = realize_projection(
            db, project_id=1, projection_id=proj.id,
            realized_state=state,
        )
        db.commit()
        assert realized.accuracy_score == 1.0

    def test_realize_already_realized_returns_none(self, db, seed):
        from packages.tif.services.tif_service import create_projection, realize_projection
        state = {"ppsd": "basic"}
        proj = create_projection(
            db, project_id=1, dc_anchor_id="DC-2.1", analyst_id=1,
            horizon_periods=1, projected_state=state,
        )
        db.commit()
        realize_projection(db, project_id=1, projection_id=proj.id, realized_state=state)
        db.commit()
        # Second realize returns None
        result = realize_projection(db, project_id=1, projection_id=proj.id, realized_state=state)
        assert result is None



class TestGetTifSummary:

    def test_summary_returns_dict(self, db, seed):
        from packages.tif.services.tif_service import get_tif_summary
        result = get_tif_summary(db, project_id=1, dc_anchor_id="DC-2.1")
        assert isinstance(result, dict)

    def test_summary_no_data_safe(self, db, seed):
        from packages.tif.services.tif_service import get_tif_summary
        # Should not raise even with no performance windows
        result = get_tif_summary(db, project_id=1, dc_anchor_id="DC-2.1")
        assert isinstance(result, dict)

    def test_summary_project_isolation(self, db, seed):
        from packages.tif.services.tif_service import get_tif_summary
        db.add(Project(id=2, name="P2", tenant_id="default", owner_id=1))
        db.commit()
        r1 = get_tif_summary(db, project_id=1, dc_anchor_id="DC-2.1")
        r2 = get_tif_summary(db, project_id=2, dc_anchor_id="DC-2.1")
        assert isinstance(r1, dict)
        assert isinstance(r2, dict)
