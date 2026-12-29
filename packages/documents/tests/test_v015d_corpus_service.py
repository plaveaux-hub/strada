"""
Tests for Phase 1d: corpus_service.py
Covers: create_corpus_run, _auto_merge_pass, get_corpus_status,
        _get_prior_signals_context, execute_corpus_run (mocked AI)
"""

import json
import pytest
from unittest.mock import patch
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import (
    Base, User, Project, ProjectDocument, DocumentPassage,
    AnalysisRun, Signal,
)
from packages.documents.services import corpus_service, analysis_service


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


def _make_doc(db, doc_id=None, status="parsed", title=None):
    d = ProjectDocument(
        project_id=1, uploaded_by=1,
        filename=f"doc_{doc_id or 'x'}.pptx",
        title=title,
        file_type="pptx", status=status,
    )
    if doc_id:
        d.id = doc_id
    db.add(d)
    db.commit()
    return d


def _make_passage(db, doc_id, content="Slide content about data strategy."):
    p = DocumentPassage(
        document_id=doc_id, content=content,
        page_number=1, content_type="text",
    )
    db.add(p)
    db.commit()
    return p


def _make_signal(db, run_id, passage_id, **kwargs):
    defaults = dict(
        analysis_run_id=run_id,
        project_id=1,
        source_passage_id=passage_id,
        description="Test signal",
        signal_class="decision",
        ppsd_dimension="system",
        direction="reinforcement",
        dc_anchor_id="MANAGE.L2.4",
        ai_confidence="high",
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
# create_corpus_run
# ══════════════════════════════════════════════════

class TestCreateCorpusRun:

    def test_basic_creation(self, db):
        d1 = _make_doc(db, title="IT Strategy")
        d2 = _make_doc(db, title="EY Maturity")

        result = corpus_service.create_corpus_run(
            db,
            project_id=1,
            launched_by=1,
            document_ids=[d1.id, d2.id],
            label="TW Corpus",
        )
        db.commit()

        assert "error" not in result
        assert result["document_count"] == 2
        assert result["run_id"] is not None
        assert len(result["ordered_docs"]) == 2
        assert result["ordered_docs"][0]["position"] == 1
        assert result["ordered_docs"][1]["position"] == 2

    def test_sets_corpus_order_on_docs(self, db):
        d1 = _make_doc(db)
        d2 = _make_doc(db)
        d3 = _make_doc(db)

        corpus_service.create_corpus_run(
            db, project_id=1, launched_by=1,
            document_ids=[d3.id, d1.id, d2.id],  # custom order
        )
        db.commit()
        db.refresh(d1)
        db.refresh(d2)
        db.refresh(d3)

        assert d3.corpus_order == 1
        assert d1.corpus_order == 2
        assert d2.corpus_order == 3

    def test_empty_document_ids(self, db):
        result = corpus_service.create_corpus_run(
            db, project_id=1, launched_by=1, document_ids=[],
        )
        assert "error" in result

    def test_wrong_project_document(self, db):
        # Doc belongs to a different project
        other_project = Project(id=2, name="Other", client="X",
                                tenant_id="default", owner_id=1)
        db.add(other_project)
        db.commit()
        d = ProjectDocument(project_id=2, uploaded_by=1,
                            filename="alien.pptx", file_type="pptx")
        db.add(d)
        db.commit()

        result = corpus_service.create_corpus_run(
            db, project_id=1, launched_by=1, document_ids=[d.id],
        )
        assert "error" in result

    def test_run_document_ids_ordered(self, db):
        d1 = _make_doc(db)
        d2 = _make_doc(db)
        result = corpus_service.create_corpus_run(
            db, project_id=1, launched_by=1,
            document_ids=[d2.id, d1.id],
        )
        db.commit()
        run = db.query(AnalysisRun).get(result["run_id"])
        stored_ids = json.loads(run.document_ids)
        assert stored_ids == [d2.id, d1.id]


# ══════════════════════════════════════════════════
# _auto_merge_pass
# ══════════════════════════════════════════════════

class TestAutoMergePass:

    def test_merges_same_dc_direction_class(self, db):
        run = analysis_service.create_run(
            db, project_id=1, launched_by=1, label="test")
        db.commit()
        d = _make_doc(db)
        p = _make_passage(db, d.id)

        # Three signals with same (dc_anchor_id, direction, signal_class)
        s1 = _make_signal(db, run.id, p.id, ai_confidence="high")
        s2 = _make_signal(db, run.id, p.id, ai_confidence="medium")
        s3 = _make_signal(db, run.id, p.id, ai_confidence="low")

        merged = corpus_service._auto_merge_pass(db, run_id=run.id, project_id=1)
        db.commit()

        assert merged == 2  # s2 and s3 superseded
        db.refresh(s1)
        db.refresh(s2)
        db.refresh(s3)
        assert s1.temporal_status == "active"      # canonical kept
        assert s2.temporal_status == "superseded"
        assert s3.temporal_status == "superseded"

    def test_no_merge_different_direction(self, db):
        run = analysis_service.create_run(
            db, project_id=1, launched_by=1, label="test")
        db.commit()
        d = _make_doc(db)
        p = _make_passage(db, d.id)

        _make_signal(db, run.id, p.id, direction="reinforcement", ai_confidence="high")
        _make_signal(db, run.id, p.id, direction="degradation", ai_confidence="high")

        merged = corpus_service._auto_merge_pass(db, run_id=run.id, project_id=1)
        assert merged == 0

    def test_no_merge_low_confidence_only(self, db):
        run = analysis_service.create_run(
            db, project_id=1, launched_by=1, label="test")
        db.commit()
        d = _make_doc(db)
        p = _make_passage(db, d.id)

        _make_signal(db, run.id, p.id, ai_confidence="low")
        _make_signal(db, run.id, p.id, ai_confidence="low")

        merged = corpus_service._auto_merge_pass(db, run_id=run.id, project_id=1)
        assert merged == 0  # below threshold

    def test_canonical_is_highest_confidence(self, db):
        run = analysis_service.create_run(
            db, project_id=1, launched_by=1, label="test")
        db.commit()
        d = _make_doc(db)
        p = _make_passage(db, d.id)

        s_medium = _make_signal(db, run.id, p.id, ai_confidence="medium")
        s_high = _make_signal(db, run.id, p.id, ai_confidence="high")

        corpus_service._auto_merge_pass(db, run_id=run.id, project_id=1)
        db.commit()
        db.refresh(s_high)
        db.refresh(s_medium)

        assert s_high.temporal_status == "active"     # highest confidence = canonical
        assert s_medium.temporal_status == "superseded"

    def test_merges_across_signal_classes_and_keeps_the_stronger(self, db):
        run = analysis_service.create_run(
            db, project_id=1, launched_by=1, label="test")
        db.commit()
        d = _make_doc(db)
        p = _make_passage(db, d.id)

        s_op = _make_signal(db, run.id, p.id, signal_class="operational", ai_confidence="high")
        s_dec = _make_signal(db, run.id, p.id, signal_class="decision", ai_confidence="medium")

        merged = corpus_service._auto_merge_pass(db, run_id=run.id, project_id=1)
        db.commit()
        db.refresh(s_op)
        db.refresh(s_dec)

        assert merged == 1
        assert s_op.temporal_status == "active" and s_op.signal_class == "decision"
        assert s_dec.temporal_status == "superseded"

    def test_no_merge_different_dimension(self, db):
        run = analysis_service.create_run(
            db, project_id=1, launched_by=1, label="test")
        db.commit()
        d = _make_doc(db)
        p = _make_passage(db, d.id)

        _make_signal(db, run.id, p.id, ppsd_dimension="people", ai_confidence="high")
        _make_signal(db, run.id, p.id, ppsd_dimension="data", ai_confidence="high")

        merged = corpus_service._auto_merge_pass(db, run_id=run.id, project_id=1)
        assert merged == 0


# ══════════════════════════════════════════════════
# _get_prior_signals_context
# ══════════════════════════════════════════════════

class TestGetPriorSignalsContext:

    def test_empty_when_no_signals(self, db):
        run = analysis_service.create_run(
            db, project_id=1, launched_by=1, label="test")
        db.commit()
        result = corpus_service._get_prior_signals_context(
            db, run_id=run.id, project_id=1)
        assert result == []

    def test_returns_signals_in_priority_order(self, db):
        run = analysis_service.create_run(
            db, project_id=1, launched_by=1, label="test")
        db.commit()
        d = _make_doc(db)
        p = _make_passage(db, d.id)

        s_ctx = _make_signal(db, run.id, p.id, signal_class="contextual")
        s_dec = _make_signal(db, run.id, p.id, signal_class="decision")
        s_risk = _make_signal(db, run.id, p.id, signal_class="risk")

        result = corpus_service._get_prior_signals_context(
            db, run_id=run.id, project_id=1)

        classes = [r["signal_class"] for r in result]
        # decision first, then risk, then contextual
        assert classes.index("decision") < classes.index("risk")
        assert classes.index("risk") < classes.index("contextual")

    def test_excludes_superseded(self, db):
        run = analysis_service.create_run(
            db, project_id=1, launched_by=1, label="test")
        db.commit()
        d = _make_doc(db)
        p = _make_passage(db, d.id)

        _make_signal(db, run.id, p.id, temporal_status="superseded")
        _make_signal(db, run.id, p.id, temporal_status="active")

        result = corpus_service._get_prior_signals_context(
            db, run_id=run.id, project_id=1)
        assert len(result) == 1

    def test_capped_at_max_signals(self, db):
        run = analysis_service.create_run(
            db, project_id=1, launched_by=1, label="test")
        db.commit()
        d = _make_doc(db)
        p = _make_passage(db, d.id)

        for _ in range(40):
            _make_signal(db, run.id, p.id)

        result = corpus_service._get_prior_signals_context(
            db, run_id=run.id, project_id=1, max_signals=10)
        assert len(result) <= 10


# ══════════════════════════════════════════════════
# get_corpus_status
# ══════════════════════════════════════════════════

class TestGetCorpusStatus:

    def test_not_found(self, db):
        result = corpus_service.get_corpus_status(db, run_id=9999, project_id=1)
        assert result is None

    def test_basic_status(self, db):
        d1 = _make_doc(db, title="Strategy")
        d2 = _make_doc(db, title="Maturity")
        create_result = corpus_service.create_corpus_run(
            db, project_id=1, launched_by=1,
            document_ids=[d1.id, d2.id],
        )
        db.commit()
        run_id = create_result["run_id"]

        status = corpus_service.get_corpus_status(db, run_id=run_id, project_id=1)

        assert status["document_count"] == 2
        assert len(status["per_doc"]) == 2
        assert status["per_doc"][0]["position"] == 1
        assert status["per_doc"][1]["position"] == 2

    def test_signal_counts_per_doc(self, db):
        d1 = _make_doc(db)
        d2 = _make_doc(db)
        create_result = corpus_service.create_corpus_run(
            db, project_id=1, launched_by=1,
            document_ids=[d1.id, d2.id],
        )
        db.commit()
        run_id = create_result["run_id"]

        p1 = _make_passage(db, d1.id)
        p2 = _make_passage(db, d2.id)
        _make_signal(db, run_id, p1.id)
        _make_signal(db, run_id, p1.id)
        _make_signal(db, run_id, p2.id)

        status = corpus_service.get_corpus_status(db, run_id=run_id, project_id=1)
        d1_status = next(s for s in status["per_doc"] if s["doc_id"] == d1.id)
        d2_status = next(s for s in status["per_doc"] if s["doc_id"] == d2.id)

        assert d1_status["signals"] == 2
        assert d2_status["signals"] == 1
        assert status["total_signals"] == 3

    def test_superseded_not_in_total(self, db):
        d = _make_doc(db)
        create_result = corpus_service.create_corpus_run(
            db, project_id=1, launched_by=1, document_ids=[d.id],
        )
        db.commit()
        run_id = create_result["run_id"]

        p = _make_passage(db, d.id)
        _make_signal(db, run_id, p.id, temporal_status="active")
        _make_signal(db, run_id, p.id, temporal_status="superseded")

        status = corpus_service.get_corpus_status(db, run_id=run_id, project_id=1)
        assert status["total_signals"] == 1
        assert status["superseded_signals"] == 1


# ══════════════════════════════════════════════════
# execute_corpus_run (mocked AI)
# ══════════════════════════════════════════════════

class TestExecuteCorpusRun:

    def test_run_not_found(self, db):
        result = corpus_service.execute_corpus_run(
            db, run_id=9999, project_id=1, api_key="key")
        assert "error" in result

    def test_already_running(self, db):
        run = analysis_service.create_run(
            db, project_id=1, launched_by=1, label="test")
        run.status = "running"
        db.commit()
        result = corpus_service.execute_corpus_run(
            db, run_id=run.id, project_id=1, api_key="key")
        assert "error" in result

    def test_no_api_key(self, db, monkeypatch):
        monkeypatch.setenv("STRADA_LLM_BACKEND", "anthropic")      # the only engine that needs a key
        d = _make_doc(db)
        create_result = corpus_service.create_corpus_run(
            db, project_id=1, launched_by=1, document_ids=[d.id],
        )
        db.commit()
        result = corpus_service.execute_corpus_run(
            db, run_id=create_result["run_id"], project_id=1, api_key="")
        assert "error" in result

    def test_executes_per_doc_with_mock(self, db):
        """Full execution with mocked _run_single_doc."""
        d1 = _make_doc(db, title="Doc 1")
        d2 = _make_doc(db, title="Doc 2")
        _make_passage(db, d1.id)
        _make_passage(db, d2.id)

        create_result = corpus_service.create_corpus_run(
            db, project_id=1, launched_by=1,
            document_ids=[d1.id, d2.id],
        )
        db.commit()
        run_id = create_result["run_id"]

        with patch.object(corpus_service, "_run_single_doc") as mock_run:
            mock_run.return_value = {"signals_created": 3}

            result = corpus_service.execute_corpus_run(
                db, run_id=run_id, project_id=1,
                api_key="test-key", auto_merge=False,
            )

        assert result["status"] == "completed"
        assert result["docs_processed"] == 2
        assert result["total_signals"] == 6   # 3 per doc × 2 docs
        assert mock_run.call_count == 2

    def test_skips_unparsed_docs(self, db):
        """Documents not in 'parsed' status are skipped."""
        d_parsed = _make_doc(db, status="parsed")
        d_uploading = _make_doc(db, status="uploaded")  # not parsed
        _make_passage(db, d_parsed.id)

        create_result = corpus_service.create_corpus_run(
            db, project_id=1, launched_by=1,
            document_ids=[d_parsed.id, d_uploading.id],
        )
        db.commit()

        with patch.object(corpus_service, "_run_single_doc") as mock_run:
            mock_run.return_value = {"signals_created": 2}
            result = corpus_service.execute_corpus_run(
                db, run_id=create_result["run_id"],
                project_id=1, api_key="test-key", auto_merge=False,
            )

        assert result["docs_processed"] == 1
        assert result["docs_skipped"] == 1
        assert mock_run.call_count == 1

    def test_prior_context_injected_on_second_doc(self, db):
        """The second doc receives prior context from first doc signals."""
        d1 = _make_doc(db, title="First doc")
        d2 = _make_doc(db, title="Second doc")
        _make_passage(db, d1.id)
        _make_passage(db, d2.id)

        create_result = corpus_service.create_corpus_run(
            db, project_id=1, launched_by=1,
            document_ids=[d1.id, d2.id],
        )
        db.commit()
        run_id = create_result["run_id"]
        p1 = db.query(DocumentPassage).filter_by(document_id=d1.id).first()

        call_contexts = []

        def capture_run(db, *, run, doc, api_key, prior_signals_context, target_dc_anchor=None, **kwargs):
            call_contexts.append(list(prior_signals_context))
            # Simulate a signal being created on first doc call
            if doc.id == d1.id:
                _make_signal(db, run.id, p1.id, signal_class="decision")
                db.commit()
            return {"signals_created": 1}

        with patch.object(corpus_service, "_run_single_doc", side_effect=capture_run):
            corpus_service.execute_corpus_run(
                db, run_id=run_id, project_id=1,
                api_key="test-key", auto_merge=False,
            )

        assert len(call_contexts) == 2
        assert call_contexts[0] == []     # first doc: no prior context
        assert len(call_contexts[1]) >= 1  # second doc: has context from first
