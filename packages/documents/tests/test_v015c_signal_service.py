"""
Tests for Phase 1c: signal_service.py
Covers: list_signals, get_signal, arbitrate_signal, merge_signals,
        detect_tensions, get_evidence_base
"""

import json
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import (
    Base, User, Project, ProjectDocument, DocumentPassage,
    AnalysisRun, Signal,
)
from packages.documents.services import signal_service


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    session.add(User(id=1, username="analyst", display_name="Analyst",
                     password_hash="x", role="admin"))
    session.add(Project(id=1, name="TW Digital", client="Thames Water",
                        tenant_id="default", owner_id=1))
    session.commit()
    yield session
    session.close()


@pytest.fixture
def run(db):
    r = AnalysisRun(project_id=1, launched_by=1, run_number=1,
                    document_ids="[]", status="completed")
    db.add(r)
    db.commit()
    return r


@pytest.fixture
def doc(db):
    d = ProjectDocument(project_id=1, uploaded_by=1,
                        filename="strategy.pptx", file_type="pptx")
    db.add(d)
    db.commit()
    return d


@pytest.fixture
def passage(db, doc):
    p = DocumentPassage(document_id=doc.id, content="Digital First ambition slide.",
                        page_number=1, content_type="text")
    db.add(p)
    db.commit()
    return p


def _make_signal(db, run, passage, **kwargs):
    defaults = dict(
        analysis_run_id=run.id,
        project_id=1,
        source_passage_id=passage.id,
        description="Test signal",
        signal_class="decision",
        ppsd_dimension="system",
        direction="reinforcement",
        dc_anchor_id="MANAGE.L2.4",
        status="proposed",
        temporal_status="active",
        frequency=1,
        source_document_ids=json.dumps([1]),
    )
    defaults.update(kwargs)
    s = Signal(**defaults)
    db.add(s)
    db.commit()
    return s


# ══════════════════════════════════════════════════
# list_signals
# ══════════════════════════════════════════════════

class TestListSignals:

    def test_empty(self, db):
        assert signal_service.list_signals(db, project_id=1) == []

    def test_returns_signals(self, db, run, passage):
        _make_signal(db, run, passage)
        result = signal_service.list_signals(db, project_id=1)
        assert len(result) == 1

    def test_filters_by_status(self, db, run, passage):
        _make_signal(db, run, passage, status="proposed")
        _make_signal(db, run, passage, status="validated")
        proposed = signal_service.list_signals(db, project_id=1, status="proposed")
        assert len(proposed) == 1
        assert proposed[0].status == "proposed"

    def test_filters_by_signal_class(self, db, run, passage):
        _make_signal(db, run, passage, signal_class="decision")
        _make_signal(db, run, passage, signal_class="contextual")
        decisions = signal_service.list_signals(db, project_id=1, signal_class="decision")
        assert all(s.signal_class == "decision" for s in decisions)

    def test_excludes_superseded_by_default(self, db, run, passage):
        _make_signal(db, run, passage, temporal_status="active")
        _make_signal(db, run, passage, temporal_status="superseded")
        result = signal_service.list_signals(db, project_id=1)
        assert all(s.temporal_status != "superseded" for s in result)

    def test_includes_superseded_when_flag_set(self, db, run, passage):
        _make_signal(db, run, passage, temporal_status="superseded")
        result = signal_service.list_signals(db, project_id=1, include_superseded=True)
        assert any(s.temporal_status == "superseded" for s in result)

    def test_filters_by_dc_anchor(self, db, run, passage):
        _make_signal(db, run, passage, dc_anchor_id="MANAGE.L2.4")
        _make_signal(db, run, passage, dc_anchor_id="GOVERN.L2.1")
        result = signal_service.list_signals(db, project_id=1, dc_anchor_id="MANAGE.L2.4")
        assert all(s.dc_anchor_id == "MANAGE.L2.4" for s in result)


# ══════════════════════════════════════════════════
# get_signal
# ══════════════════════════════════════════════════

class TestGetSignal:

    def test_found(self, db, run, passage):
        s = _make_signal(db, run, passage)
        result = signal_service.get_signal(db, signal_id=s.id, project_id=1)
        assert result is not None
        assert result.id == s.id

    def test_not_found(self, db):
        result = signal_service.get_signal(db, signal_id=9999, project_id=1)
        assert result is None

    def test_wrong_project(self, db, run, passage):
        s = _make_signal(db, run, passage)
        result = signal_service.get_signal(db, signal_id=s.id, project_id=999)
        assert result is None


# ══════════════════════════════════════════════════
# arbitrate_signal
# ══════════════════════════════════════════════════

class TestArbitrateSignal:

    def test_validate(self, db, run, passage):
        s = _make_signal(db, run, passage)
        result = signal_service.arbitrate_signal(
            db, signal_id=s.id, project_id=1,
            reviewer="pascal", decision="validated", intensity="strong",
        )
        assert result["status"] == "ok"
        db.refresh(s)
        assert s.status == "validated"
        assert s.intensity == "strong"
        assert s.reviewed_by == "pascal"
        assert s.reviewed_at is not None

    def test_reformulate_with_overrides(self, db, run, passage):
        s = _make_signal(db, run, passage, dc_anchor_id="MANAGE.L2.4")
        result = signal_service.arbitrate_signal(
            db, signal_id=s.id, project_id=1,
            reviewer="pascal", decision="reformulated",
            intensity="moderate",
            dc_anchor_id="GOVERN.L2.1",
            signal_class="risk",
            final_desc="Corrected description.",
        )
        assert result["status"] == "ok"
        db.refresh(s)
        assert s.status == "reformulated"
        assert s.dc_anchor_id == "GOVERN.L2.1"
        assert s.signal_class == "risk"
        assert s.final_desc == "Corrected description."

    def test_reject(self, db, run, passage):
        s = _make_signal(db, run, passage)
        result = signal_service.arbitrate_signal(
            db, signal_id=s.id, project_id=1,
            reviewer="pascal", decision="rejected",
        )
        assert result["status"] == "ok"
        db.refresh(s)
        assert s.status == "rejected"

    def test_invalid_decision(self, db, run, passage):
        s = _make_signal(db, run, passage)
        result = signal_service.arbitrate_signal(
            db, signal_id=s.id, project_id=1,
            reviewer="pascal", decision="approve",  # invalid
        )
        assert "error" in result

    def test_invalid_intensity(self, db, run, passage):
        s = _make_signal(db, run, passage)
        result = signal_service.arbitrate_signal(
            db, signal_id=s.id, project_id=1,
            reviewer="pascal", decision="validated", intensity="extreme",
        )
        assert "error" in result

    def test_signal_not_found(self, db):
        result = signal_service.arbitrate_signal(
            db, signal_id=9999, project_id=1,
            reviewer="pascal", decision="validated",
        )
        assert "error" in result


# ══════════════════════════════════════════════════
# merge_signals
# ══════════════════════════════════════════════════

class TestMergeSignals:

    def test_basic_merge(self, db, run, passage):
        canonical = _make_signal(db, run, passage, description="Digital First ambition",
                                 frequency=1, source_document_ids=json.dumps([1]))
        dup1 = _make_signal(db, run, passage, description="Digital First strategy",
                            frequency=1, source_document_ids=json.dumps([2]))
        dup2 = _make_signal(db, run, passage, description="Digital-first goal",
                            frequency=1, source_document_ids=json.dumps([3]))

        result = signal_service.merge_signals(
            db,
            project_id=1,
            canonical_id=canonical.id,
            duplicate_ids=[dup1.id, dup2.id],
            merged_by="pascal",
        )

        assert result["status"] == "ok"
        assert result["merged"] == 2
        assert result["frequency"] == 3

        db.refresh(canonical)
        db.refresh(dup1)
        db.refresh(dup2)

        assert canonical.frequency == 3
        assert dup1.temporal_status == "superseded"
        assert dup1.canonical_signal_id == canonical.id
        assert dup2.temporal_status == "superseded"

        doc_ids = json.loads(canonical.source_document_ids)
        assert sorted(doc_ids) == [1, 2, 3]

    def test_canonical_not_found(self, db, run, passage):
        dup = _make_signal(db, run, passage)
        result = signal_service.merge_signals(
            db, project_id=1, canonical_id=9999,
            duplicate_ids=[dup.id], merged_by="pascal",
        )
        assert "error" in result

    def test_canonical_not_superseded(self, db, run, passage):
        """The canonical itself is never marked superseded."""
        canonical = _make_signal(db, run, passage)
        # Pass canonical's own ID in duplicate_ids — should be ignored
        result = signal_service.merge_signals(
            db, project_id=1, canonical_id=canonical.id,
            duplicate_ids=[canonical.id], merged_by="pascal",
        )
        db.refresh(canonical)
        assert canonical.temporal_status != "superseded"


# ══════════════════════════════════════════════════
# detect_tensions
# ══════════════════════════════════════════════════

class TestDetectTensions:

    def test_no_tensions_when_same_direction(self, db, run, passage):
        _make_signal(db, run, passage, status="validated", direction="reinforcement",
                     dc_anchor_id="MANAGE.L2.4")
        _make_signal(db, run, passage, status="validated", direction="reinforcement",
                     dc_anchor_id="MANAGE.L2.4")
        tensions = signal_service.detect_tensions(db, project_id=1)
        assert tensions == []

    def test_tension_detected_opposing_directions(self, db, run, passage):
        s1 = _make_signal(db, run, passage, status="validated",
                          direction="reinforcement", signal_class="decision",
                          dc_anchor_id="MANAGE.L2.4")
        s2 = _make_signal(db, run, passage, status="validated",
                          direction="degradation", signal_class="contextual",
                          dc_anchor_id="MANAGE.L2.4")

        tensions = signal_service.detect_tensions(db, project_id=1)
        assert len(tensions) == 1
        t = tensions[0]
        assert set([t["signal_a_id"], t["signal_b_id"]]) == {s1.id, s2.id}
        assert t["dc_anchor_id"] == "MANAGE.L2.4"

    def test_both_signals_marked_tension(self, db, run, passage):
        s1 = _make_signal(db, run, passage, status="validated",
                          direction="reinforcement", dc_anchor_id="MANAGE.L2.4")
        s2 = _make_signal(db, run, passage, status="validated",
                          direction="degradation", dc_anchor_id="MANAGE.L2.4")

        signal_service.detect_tensions(db, project_id=1)
        db.refresh(s1)
        db.refresh(s2)

        assert s1.temporal_status == "tension"
        assert s2.temporal_status == "tension"
        assert s2.id in json.loads(s1.tension_with_signal_ids or "[]")
        assert s1.id in json.loads(s2.tension_with_signal_ids or "[]")

    def test_no_tension_different_dc(self, db, run, passage):
        _make_signal(db, run, passage, status="validated", direction="reinforcement",
                     dc_anchor_id="MANAGE.L2.4")
        _make_signal(db, run, passage, status="validated", direction="degradation",
                     dc_anchor_id="GOVERN.L2.1")
        tensions = signal_service.detect_tensions(db, project_id=1)
        assert tensions == []

    def test_proposed_signals_not_checked(self, db, run, passage):
        """Only validated/reformulated signals participate in tension detection."""
        _make_signal(db, run, passage, status="proposed", direction="reinforcement",
                     dc_anchor_id="MANAGE.L2.4")
        _make_signal(db, run, passage, status="proposed", direction="degradation",
                     dc_anchor_id="MANAGE.L2.4")
        tensions = signal_service.detect_tensions(db, project_id=1)
        assert tensions == []

    def test_target_signal_scoped(self, db, run, passage):
        s1 = _make_signal(db, run, passage, status="validated",
                          direction="reinforcement", dc_anchor_id="MANAGE.L2.4")
        s2 = _make_signal(db, run, passage, status="validated",
                          direction="degradation", dc_anchor_id="MANAGE.L2.4")
        # Unrelated pair on different DC
        _make_signal(db, run, passage, status="validated",
                     direction="reinforcement", dc_anchor_id="GOVERN.L2.1")
        _make_signal(db, run, passage, status="validated",
                     direction="degradation", dc_anchor_id="GOVERN.L2.1")

        tensions = signal_service.detect_tensions(db, project_id=1, target_signal_id=s1.id)
        assert len(tensions) == 1
        assert tensions[0]["signal_b_id"] == s2.id or tensions[0]["signal_a_id"] == s2.id

    def test_idempotent_tension_links(self, db, run, passage):
        """Running detect_tensions twice should not duplicate tension IDs."""
        _make_signal(db, run, passage, status="validated",
                     direction="reinforcement", dc_anchor_id="MANAGE.L2.4")
        s2 = _make_signal(db, run, passage, status="validated",
                          direction="degradation", dc_anchor_id="MANAGE.L2.4")

        signal_service.detect_tensions(db, project_id=1)
        signal_service.detect_tensions(db, project_id=1)  # second run

        db.refresh(s2)
        ids = json.loads(s2.tension_with_signal_ids or "[]")
        assert len(ids) == len(set(ids))  # no duplicates


# ══════════════════════════════════════════════════
# get_evidence_base
# ══════════════════════════════════════════════════

class TestGetEvidenceBase:

    def test_empty(self, db):
        result = signal_service.get_evidence_base(db, project_id=1)
        assert result["total_signals"] == 0
        assert result["tension_count"] == 0
        assert result["by_dc"] == {}

    def test_groups_by_dc(self, db, run, passage):
        _make_signal(db, run, passage, status="validated",
                     dc_anchor_id="MANAGE.L2.4", signal_class="decision")
        _make_signal(db, run, passage, status="validated",
                     dc_anchor_id="MANAGE.L2.4", signal_class="risk")
        _make_signal(db, run, passage, status="validated",
                     dc_anchor_id="GOVERN.L2.1", signal_class="contextual")

        result = signal_service.get_evidence_base(db, project_id=1)
        assert result["total_signals"] == 3
        assert len(result["by_dc"]["MANAGE.L2.4"]) == 2
        assert len(result["by_dc"]["GOVERN.L2.1"]) == 1

    def test_excludes_proposed_signals(self, db, run, passage):
        _make_signal(db, run, passage, status="proposed")
        _make_signal(db, run, passage, status="validated")
        result = signal_service.get_evidence_base(db, project_id=1)
        assert result["total_signals"] == 1  # only validated

    def test_by_class_counts(self, db, run, passage):
        _make_signal(db, run, passage, status="validated", signal_class="decision")
        _make_signal(db, run, passage, status="validated", signal_class="decision")
        _make_signal(db, run, passage, status="validated", signal_class="risk")

        result = signal_service.get_evidence_base(db, project_id=1)
        assert result["by_class"]["decision"] == 2
        assert result["by_class"]["risk"] == 1

    def test_tension_count(self, db, run, passage):
        s1 = _make_signal(db, run, passage, status="validated",
                          direction="reinforcement", temporal_status="tension",
                          dc_anchor_id="MANAGE.L2.4")
        s2 = _make_signal(db, run, passage, status="validated",
                          direction="degradation", temporal_status="tension",
                          dc_anchor_id="MANAGE.L2.4")
        result = signal_service.get_evidence_base(db, project_id=1)
        assert result["tension_count"] == 2

    def test_filter_by_dc_anchor(self, db, run, passage):
        _make_signal(db, run, passage, status="validated", dc_anchor_id="MANAGE.L2.4")
        _make_signal(db, run, passage, status="validated", dc_anchor_id="GOVERN.L2.1")
        result = signal_service.get_evidence_base(db, project_id=1, dc_anchor_id="MANAGE.L2.4")
        assert "MANAGE.L2.4" in result["by_dc"]
        assert "GOVERN.L2.1" not in result["by_dc"]
