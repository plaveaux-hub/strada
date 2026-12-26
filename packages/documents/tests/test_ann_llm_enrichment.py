"""
packages/documents/tests/test_ann_llm_enrichment.py

Unit tests for WP-A — LLM Enrichment Layer: decay, weight computation,
role validation, marker parsing, AnnotationCorpus absence handling.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta
from unittest.mock import MagicMock

import pytest

from packages.documents.services.annotation_service import (
    AnnotationChunk,
    AnnotationCorpus,
    LLM_WEIGHT_THRESHOLD_DEFAULT,
    _LAMBDA_BY_TYPE,
    _parse_chunks,
    compute_decay,
    compute_llm_weight,
    get_annotation_corpus,
    reindex_project_annotations,
    validate_llm_role,
)


# ── Helpers ────────────────────────────────────────────────────────────────────

def _make_ann(**kwargs) -> MagicMock:
    """Create a minimal WorkAnnotation mock."""
    ann = MagicMock()
    ann.id             = kwargs.get("id", 1)
    ann.project_id     = kwargs.get("project_id", 1)
    ann.object_type    = kwargs.get("object_type", "node")
    ann.object_id      = str(kwargs.get("object_id", "42"))
    ann.annotation_type= kwargs.get("annotation_type", "note")
    ann.body           = kwargs.get("body", "<p>Test annotation</p>")
    ann.llm_eligible   = kwargs.get("llm_eligible", True)
    ann.llm_role       = kwargs.get("llm_role", "context")
    ann.resolved       = kwargs.get("resolved", False)
    ann.created_at     = kwargs.get("created_at", datetime.utcnow())
    return ann


# ── Decay function ─────────────────────────────────────────────────────────────

class TestComputeDecay:

    def test_fresh_annotation_returns_near_one(self):
        val = compute_decay(datetime.utcnow(), "node")
        assert 0.98 <= val <= 1.0

    def test_old_annotation_decays(self):
        old = datetime.utcnow() - timedelta(days=365 * 3)  # 3 years
        val = compute_decay(old, "node")
        assert val < 0.5

    def test_decision_decays_slower_than_signal(self):
        two_years_ago = datetime.utcnow() - timedelta(days=730)
        dec_decision = compute_decay(two_years_ago, "decision")
        dec_signal   = compute_decay(two_years_ago, "signal")
        assert dec_decision > dec_signal

    def test_unknown_object_type_uses_default_lambda(self):
        from packages.documents.services.annotation_service import _LAMBDA_DEFAULT
        val = compute_decay(datetime.utcnow() - timedelta(days=30), "unknown_type")
        expected = math.exp(-_LAMBDA_DEFAULT * 1.0)  # ~1 month
        assert abs(val - expected) < 0.01

    def test_returns_float_in_0_1_range(self):
        for otype in list(_LAMBDA_BY_TYPE.keys()) + ["other"]:
            val = compute_decay(datetime.utcnow() - timedelta(days=500), otype)
            assert 0.0 <= val <= 1.0, f"Out of range for {otype}: {val}"


# ── Weight computation ─────────────────────────────────────────────────────────

class TestComputeLLMWeight:

    def test_not_eligible_returns_zero(self):
        ann = _make_ann(llm_eligible=False)
        assert compute_llm_weight(ann) == 0.0

    def test_eligible_fresh_note_open_near_one(self):
        ann = _make_ann(llm_eligible=True, annotation_type="note", resolved=False)
        w = compute_llm_weight(ann)
        assert 0.95 <= w <= 1.0

    def test_resolved_halves_weight(self):
        ann_open     = _make_ann(resolved=False)
        ann_resolved = _make_ann(resolved=True)
        assert compute_llm_weight(ann_open) > compute_llm_weight(ann_resolved)
        ratio = compute_llm_weight(ann_open) / compute_llm_weight(ann_resolved)
        assert abs(ratio - 2.0) < 0.01

    def test_message_lower_than_note(self):
        note    = _make_ann(annotation_type="note")
        message = _make_ann(annotation_type="message")
        assert compute_llm_weight(note) > compute_llm_weight(message)

    def test_question_between_note_and_message(self):
        note     = compute_llm_weight(_make_ann(annotation_type="note"))
        question = compute_llm_weight(_make_ann(annotation_type="question"))
        message  = compute_llm_weight(_make_ann(annotation_type="message"))
        assert note > question > message

    def test_returns_float(self):
        ann = _make_ann()
        assert isinstance(compute_llm_weight(ann), float)


# ── Role validation ────────────────────────────────────────────────────────────

class TestValidateLLMRole:

    def test_valid_roles_accepted(self):
        for role in ("context", "rationale", "constraint", "validation"):
            assert validate_llm_role("note", role) == role

    def test_none_role_returns_none(self):
        assert validate_llm_role("note", None) is None

    def test_invalid_role_raises(self):
        with pytest.raises(ValueError, match="Invalid llm_role"):
            validate_llm_role("note", "opinion")

    def test_message_cannot_be_constraint(self):
        with pytest.raises(ValueError, match="not allowed"):
            validate_llm_role("message", "constraint")

    def test_message_cannot_be_rationale(self):
        with pytest.raises(ValueError, match="not allowed"):
            validate_llm_role("message", "rationale")

    def test_message_can_be_context(self):
        assert validate_llm_role("message", "context") == "context"

    def test_message_can_be_validation(self):
        assert validate_llm_role("message", "validation") == "validation"

    def test_role_normalised_to_lowercase(self):
        assert validate_llm_role("note", "  Context  ") == "context"


# ── HTML chunk parser ──────────────────────────────────────────────────────────

class TestParseChunks:

    def _chunks(self, body: str, **kwargs) -> list[AnnotationChunk]:
        ann = _make_ann(body=body, **kwargs)
        return _parse_chunks(ann, base_weight=0.9)

    def test_plain_text_creates_neutral_chunk(self):
        chunks = self._chunks("<p>Simple note.</p>")
        assert len(chunks) == 1
        assert chunks[0].marker is None
        assert chunks[0].weight == pytest.approx(0.9)

    def test_critical_span_has_marker_critical(self):
        chunks = self._chunks('<span class="ann-llm-critical">Critical info</span>')
        assert any(c.marker == "critical" for c in chunks)

    def test_critical_weight_doubled_capped_at_one(self):
        chunks = self._chunks('<span class="ann-llm-critical">Critical</span>')
        critical = [c for c in chunks if c.marker == "critical"]
        assert critical, "No critical chunk found"
        assert critical[0].weight == pytest.approx(1.0)  # 0.9 × 2.0 capped at 1.0

    def test_exclude_span_has_marker_exclude(self):
        chunks = self._chunks('<span class="ann-llm-exclude">Private note</span>')
        assert any(c.marker == "exclude" for c in chunks)

    def test_exclude_weight_is_zero(self):
        chunks = self._chunks('<span class="ann-llm-exclude">Private</span>')
        exclude = [c for c in chunks if c.marker == "exclude"]
        assert exclude[0].weight == pytest.approx(0.0)

    def test_mixed_body_produces_multiple_chunks(self):
        body = (
            '<span class="ann-llm-critical">Important</span>'
            '<p>Normal text</p>'
            '<span class="ann-llm-exclude">Private</span>'
        )
        chunks = self._chunks(body)
        markers = {c.marker for c in chunks}
        assert "critical" in markers
        assert "exclude"  in markers
        assert None       in markers

    def test_empty_body_returns_no_chunks(self):
        chunks = self._chunks("")
        assert all(c.text == "" for c in chunks) or len(chunks) == 0

    def test_role_inherited_from_annotation(self):
        ann = _make_ann(body="<p>text</p>", llm_role="rationale")
        chunks = _parse_chunks(ann, 0.8)
        assert all(c.role == "rationale" for c in chunks)


# ── AnnotationCorpus ──────────────────────────────────────────────────────────

class TestAnnotationCorpus:

    def test_is_empty_true_when_no_eligible(self):
        corpus = AnnotationCorpus(eligible=[], expired=[], total_count=0)
        assert corpus.is_empty is True

    def test_is_empty_false_when_eligible_present(self):
        chunk = MagicMock(spec=AnnotationChunk)
        corpus = AnnotationCorpus(eligible=[chunk], expired=[], total_count=1)
        assert corpus.is_empty is False

    def test_has_expired_true_when_expired_and_empty(self):
        chunk = MagicMock(spec=AnnotationChunk)
        corpus = AnnotationCorpus(eligible=[], expired=[chunk], total_count=1)
        assert corpus.has_expired is True

    def test_has_expired_false_when_eligible_also_present(self):
        chunk = MagicMock(spec=AnnotationChunk)
        corpus = AnnotationCorpus(eligible=[chunk], expired=[chunk], total_count=2)
        assert corpus.has_expired is False

    def test_has_expired_false_when_nothing_expired(self):
        corpus = AnnotationCorpus(eligible=[], expired=[], total_count=0)
        assert corpus.has_expired is False


# ── get_annotation_corpus absence scenarios ────────────────────────────────────

class TestGetAnnotationCorpus:

    def _db_mock(self, annotations: list, total_count: int) -> MagicMock:
        db = MagicMock()
        query_mock = MagicMock()
        db.query.return_value = query_mock
        # First query (opt-in annotations) → .all() returns annotations
        # Second query (total count) → .count() returns total_count
        query_mock.filter.return_value = query_mock
        query_mock.all.return_value    = annotations
        query_mock.count.return_value  = total_count
        return db

    def test_no_annotations_returns_empty_corpus(self):
        db = self._db_mock([], 0)
        corpus = get_annotation_corpus(1, "node", "42", db)
        assert corpus.is_empty
        assert corpus.total_count == 0
        assert not corpus.has_expired

    def test_annotations_exist_none_optin_returns_empty(self):
        # total_count > 0 but query returns [] (no opt-in)
        db = self._db_mock([], 5)
        corpus = get_annotation_corpus(1, "node", "42", db)
        assert corpus.is_empty
        assert corpus.total_count == 5

    def test_eligible_annotation_lands_in_eligible(self):
        ann = _make_ann(
            llm_eligible=True, annotation_type="note", resolved=False,
            body="<p>Important context</p>", llm_role="context",
        )
        db = self._db_mock([ann], 1)
        corpus = get_annotation_corpus(1, "node", "42", db)
        assert not corpus.is_empty
        assert len(corpus.eligible) >= 1

    def test_exclude_chunks_not_in_eligible(self):
        ann = _make_ann(
            body='<span class="ann-llm-exclude">Private</span>',
            llm_eligible=True,
        )
        db = self._db_mock([ann], 1)
        corpus = get_annotation_corpus(1, "node", "42", db)
        assert not any(c.marker == "exclude" for c in corpus.eligible)

    def test_critical_chunks_sorted_first(self):
        ann = _make_ann(
            body=(
                '<p>Normal text first</p>'
                '<span class="ann-llm-critical">Critical second</span>'
            ),
            llm_eligible=True,
        )
        db = self._db_mock([ann], 1)
        corpus = get_annotation_corpus(1, "node", "42", db)
        if len(corpus.eligible) >= 2:
            assert corpus.eligible[0].marker == "critical"

    def test_db_exception_returns_empty_corpus(self):
        db = MagicMock()
        db.query.side_effect = Exception("DB error")
        corpus = get_annotation_corpus(1, "node", "42", db)
        assert corpus.is_empty  # graceful degradation


# ── reindex_project_annotations ───────────────────────────────────────────────

class TestReindexProjectAnnotations:

    def test_reindex_updates_weights_and_returns_stats(self):
        ann = _make_ann(llm_eligible=True, annotation_type="note", resolved=False)
        ann.llm_weight = None  # not yet computed

        db = MagicMock()
        db.query.return_value.filter.return_value.all.return_value = [ann]

        stats = reindex_project_annotations(1, db)

        assert ann.llm_weight is not None
        assert ann.llm_weight > 0
        assert "eligible" in stats
        assert "expired"  in stats
        assert "total"    in stats
        assert stats["total"] == 1

    def test_expired_annotation_counted_separately(self):
        # 8-year-old annotation decays below the eligibility threshold
        # (node λ=0.04 → ~6.2y to expire; 8y is safely past it).
        ann = _make_ann(
            llm_eligible=True,
            created_at=datetime.utcnow() - timedelta(days=365 * 8),
        )
        db = MagicMock()
        db.query.return_value.filter.return_value.all.return_value = [ann]

        stats = reindex_project_annotations(1, db, threshold=LLM_WEIGHT_THRESHOLD_DEFAULT)
        assert stats["expired"] == 1
        assert stats["eligible"] == 0
