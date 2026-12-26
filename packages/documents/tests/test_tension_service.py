"""
Tests for packages.documents.services.tension_service (GAP-05, v0.21)

Uses in-memory SQLite. No AI calls, no HTTP.
Covers: detection logic, idempotency, lifecycle (resolve/supersede),
        post-validation trigger, summary aggregation.
"""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from packages.core.models.base import Base


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def engine():
    e = create_engine("sqlite:///:memory:", echo=False)
    Base.metadata.create_all(e)
    return e


@pytest.fixture
def db(engine):
    Session = sessionmaker(bind=engine)
    s = Session()
    yield s
    s.rollback()
    s.close()


@pytest.fixture
def user(db):
    from core.models import User
    from packages.core.auth.passwords import hash_password
    u = User(
        username      = "test_analyst",
        display_name  = "Test Analyst",
        password_hash = hash_password("pwd"),
        role          = "analyst",
    )
    db.add(u)
    db.flush()
    return u


@pytest.fixture
def project(db):
    from core.models import Project
    p = Project(name="Tension Test", tenant_id="default")
    db.add(p)
    db.flush()
    return p


@pytest.fixture
def run(db, project, user):
    from core.models import AnalysisRun
    r = AnalysisRun(
        project_id   = project.id,
        launched_by  = user.id,   # FK → users.id (NOT NULL)
        run_number   = 1,          # NOT NULL
        status       = "completed",
        document_ids = "[]",
    )
    db.add(r)
    db.flush()
    return r


def _make_signal(db, project, run, dc_anchor_id, direction,
                 ppsd_dimension="data", signal_class="operational",
                 status="validated"):
    from core.models import Signal
    sig = Signal(
        analysis_run_id = run.id,
        project_id      = project.id,
        description     = f"Signal {direction} on {dc_anchor_id}",
        direction       = direction,
        ppsd_dimension  = ppsd_dimension,
        signal_class    = signal_class,
        dc_anchor_id    = dc_anchor_id,
        temporality     = "present",
        motivation      = "risk",
        ai_confidence   = "high",
        status          = status,
        temporal_status = "active",
    )
    db.add(sig)
    db.flush()
    return sig


# ── Tests: detect_tensions_for_signal ────────────────────────────────────────

class TestDetectTensionsForSignal:

    def test_creates_tension_for_opposing_directions(self, db, project, run):
        from packages.documents.services.tension_service import detect_tensions_for_signal
        from core.models import SignalTension

        sig_r = _make_signal(db, project, run, "DC.L2.1", "reinforcement")
        sig_d = _make_signal(db, project, run, "DC.L2.1", "degradation")

        result = detect_tensions_for_signal(db, signal=sig_d, project_id=project.id)

        assert len(result) == 1
        assert result[0]["signal_a_id"] == sig_r.id   # lower id = a
        assert result[0]["signal_b_id"] == sig_d.id
        assert result[0]["dc_anchor_id"] == "DC.L2.1"

        tension = db.query(SignalTension).filter(
            SignalTension.project_id == project.id
        ).first()
        assert tension is not None
        assert tension.status == "active"

    def test_no_tension_for_same_direction(self, db, project, run):
        from packages.documents.services.tension_service import detect_tensions_for_signal

        sig1 = _make_signal(db, project, run, "DC.L2.2", "degradation")
        sig2 = _make_signal(db, project, run, "DC.L2.2", "degradation")

        result = detect_tensions_for_signal(db, signal=sig2, project_id=project.id)
        assert len(result) == 0

    def test_no_tension_for_uncertain_direction(self, db, project, run):
        from packages.documents.services.tension_service import detect_tensions_for_signal

        sig1 = _make_signal(db, project, run, "DC.L2.3", "reinforcement")
        sig2 = _make_signal(db, project, run, "DC.L2.3", "uncertain")

        result = detect_tensions_for_signal(db, signal=sig2, project_id=project.id)
        assert len(result) == 0

    def test_no_tension_across_different_anchors(self, db, project, run):
        from packages.documents.services.tension_service import detect_tensions_for_signal

        sig1 = _make_signal(db, project, run, "DC.L2.4", "reinforcement")
        sig2 = _make_signal(db, project, run, "DC.L2.5", "degradation")

        result = detect_tensions_for_signal(db, signal=sig2, project_id=project.id)
        assert len(result) == 0

    def test_marks_both_signals_as_tension_temporal_status(self, db, project, run):
        from packages.documents.services.tension_service import detect_tensions_for_signal

        sig_r = _make_signal(db, project, run, "DC.L2.6", "reinforcement")
        sig_d = _make_signal(db, project, run, "DC.L2.6", "degradation")

        detect_tensions_for_signal(db, signal=sig_d, project_id=project.id)

        db.refresh(sig_r)
        db.refresh(sig_d)
        assert sig_r.temporal_status == "tension"
        assert sig_d.temporal_status == "tension"

    def test_updates_json_field_on_both_signals(self, db, project, run):
        from packages.documents.services.tension_service import detect_tensions_for_signal
        import json

        sig_r = _make_signal(db, project, run, "DC.L2.7", "reinforcement")
        sig_d = _make_signal(db, project, run, "DC.L2.7", "degradation")

        detect_tensions_for_signal(db, signal=sig_d, project_id=project.id)

        db.refresh(sig_r)
        db.refresh(sig_d)
        assert sig_d.id in json.loads(sig_r.tension_with_signal_ids or "[]")
        assert sig_r.id in json.loads(sig_d.tension_with_signal_ids or "[]")

    def test_skips_non_validated_signals(self, db, project, run):
        from packages.documents.services.tension_service import detect_tensions_for_signal

        sig_r = _make_signal(db, project, run, "DC.L2.8", "reinforcement",
                             status="proposed")   # not validated
        sig_d = _make_signal(db, project, run, "DC.L2.8", "degradation")

        result = detect_tensions_for_signal(db, signal=sig_d, project_id=project.id)
        assert len(result) == 0  # proposed signal not included


# ── Tests: Idempotency ────────────────────────────────────────────────────────

class TestIdempotency:

    def test_second_call_does_not_duplicate_tension(self, db, project, run):
        from packages.documents.services.tension_service import detect_tensions_for_signal
        from core.models import SignalTension

        sig_r = _make_signal(db, project, run, "DC.L2.10", "reinforcement")
        sig_d = _make_signal(db, project, run, "DC.L2.10", "degradation")

        detect_tensions_for_signal(db, signal=sig_d, project_id=project.id)
        detect_tensions_for_signal(db, signal=sig_d, project_id=project.id)

        count = db.query(SignalTension).filter(
            SignalTension.signal_a_id == sig_r.id,
            SignalTension.signal_b_id == sig_d.id,
        ).count()
        assert count == 1

    def test_canonical_ordering_signal_a_lt_signal_b(self, db, project, run):
        from packages.documents.services.tension_service import detect_tensions_for_signal
        from core.models import SignalTension

        sig_d = _make_signal(db, project, run, "DC.L2.11", "degradation")
        sig_r = _make_signal(db, project, run, "DC.L2.11", "reinforcement")
        # sig_d.id < sig_r.id — trigger on reinforcement signal
        detect_tensions_for_signal(db, signal=sig_r, project_id=project.id)

        tension = db.query(SignalTension).filter(
            SignalTension.dc_anchor_id == "DC.L2.11"
        ).first()
        assert tension is not None
        assert tension.signal_a_id < tension.signal_b_id


# ── Tests: Lifecycle ──────────────────────────────────────────────────────────

class TestLifecycle:

    def test_resolve_tension(self, db, project, run):
        from packages.documents.services.tension_service import (
            detect_tensions_for_signal, resolve_tension,
        )

        sig_r = _make_signal(db, project, run, "DC.L2.20", "reinforcement")
        sig_d = _make_signal(db, project, run, "DC.L2.20", "degradation")
        tensions = detect_tensions_for_signal(db, signal=sig_d, project_id=project.id)
        db.flush()

        db.flush()   # ensure tension row has an id before resolving
        tension_id = tensions[0]["tension_id"]
        result = resolve_tension(
            db,
            tension_id=tension_id,
            resolved_by="analyst@test",
            resolution_note="Signal A = plan; Signal B = current state — both valid.",
        )

        assert result is not None
        assert result.status == "resolved"
        assert result.resolved_by == "analyst@test"
        assert "both valid" in result.resolution_note

    def test_supersede_tensions_on_signal_rejection(self, db, project, run):
        from packages.documents.services.tension_service import (
            detect_tensions_for_signal, supersede_tensions_for_signal,
        )
        from core.models import SignalTension

        sig_r = _make_signal(db, project, run, "DC.L2.21", "reinforcement")
        sig_d = _make_signal(db, project, run, "DC.L2.21", "degradation")
        detect_tensions_for_signal(db, signal=sig_d, project_id=project.id)
        db.flush()

        count = supersede_tensions_for_signal(db, signal_id=sig_d.id)
        assert count == 1

        tension = db.query(SignalTension).filter(
            SignalTension.dc_anchor_id == "DC.L2.21"
        ).first()
        assert tension.status == "superseded"

    def test_cannot_resolve_already_resolved_tension(self, db, project, run):
        from packages.documents.services.tension_service import (
            detect_tensions_for_signal, resolve_tension,
        )

        sig_r = _make_signal(db, project, run, "DC.L2.22", "reinforcement")
        sig_d = _make_signal(db, project, run, "DC.L2.22", "degradation")
        tensions = detect_tensions_for_signal(db, signal=sig_d, project_id=project.id)
        db.flush()

        tid = tensions[0]["tension_id"]
        resolve_tension(db, tension_id=tid, resolved_by="a", resolution_note="ok")
        db.flush()

        # Second resolve attempt should return None
        result = resolve_tension(db, tension_id=tid, resolved_by="b", resolution_note="again")
        assert result is None


# ── Tests: detect_tensions_for_anchor ────────────────────────────────────────

class TestDetectForAnchor:

    def test_finds_all_tensions_on_anchor(self, db, project, run):
        from packages.documents.services.tension_service import detect_tensions_for_anchor

        sig_r1 = _make_signal(db, project, run, "DC.L2.30", "reinforcement")
        sig_r2 = _make_signal(db, project, run, "DC.L2.30", "reinforcement")
        sig_d1 = _make_signal(db, project, run, "DC.L2.30", "degradation")

        result = detect_tensions_for_anchor(db, dc_anchor_id="DC.L2.30",
                                             project_id=project.id)

        # 2 reinforcement vs 1 degradation = 2 tension pairs
        assert len(result) == 2

    def test_returns_empty_for_anchor_with_no_tensions(self, db, project, run):
        from packages.documents.services.tension_service import detect_tensions_for_anchor

        _make_signal(db, project, run, "DC.L2.31", "reinforcement")
        _make_signal(db, project, run, "DC.L2.31", "reinforcement")

        result = detect_tensions_for_anchor(db, dc_anchor_id="DC.L2.31",
                                             project_id=project.id)
        assert len(result) == 0


# ── Tests: Summary ────────────────────────────────────────────────────────────

class TestTensionSummary:

    def test_summary_counts_active_tensions(self, db, project, run):
        from packages.documents.services.tension_service import (
            detect_tensions_for_signal, get_tension_summary,
        )

        sig_r = _make_signal(db, project, run, "DC.L2.40", "reinforcement")
        sig_d = _make_signal(db, project, run, "DC.L2.40", "degradation")
        detect_tensions_for_signal(db, signal=sig_d, project_id=project.id)
        db.flush()

        summary = get_tension_summary(db, project_id=project.id)

        assert summary["total_active"] >= 1
        assert "DC.L2.40" in summary["by_anchor"]
        assert summary["by_anchor"]["DC.L2.40"] >= 1

    def test_summary_identifies_most_tensioned_dc(self, db, project, run):
        from packages.documents.services.tension_service import (
            detect_tensions_for_signal, detect_tensions_for_anchor,
            get_tension_summary,
        )

        # Create 2 tensions on anchor 41, 1 on anchor 42
        _make_signal(db, project, run, "DC.L2.41", "reinforcement")
        _make_signal(db, project, run, "DC.L2.41", "reinforcement")
        sig_d = _make_signal(db, project, run, "DC.L2.41", "degradation")
        detect_tensions_for_anchor(db, dc_anchor_id="DC.L2.41", project_id=project.id)
        db.flush()

        sig_r = _make_signal(db, project, run, "DC.L2.42", "reinforcement")
        sig_d2 = _make_signal(db, project, run, "DC.L2.42", "degradation")
        detect_tensions_for_signal(db, signal=sig_d2, project_id=project.id)
        db.flush()

        summary = get_tension_summary(db, project_id=project.id)
        assert summary["most_tensioned_dc"] == "DC.L2.41"
