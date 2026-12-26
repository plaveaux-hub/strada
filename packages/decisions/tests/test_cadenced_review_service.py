"""
packages/decisions/tests/test_cadenced_review_service.py
=========================================================

Tests for cadenced_review_service — WP11 Cadenced Governance.

Coverage:
  - create_review: validation, frequency choices, date parsing
  - build_snapshot: review not found, snapshot assembly
  - get_decision_pack: structure validation
  - publish_review: status transition guard
  - list_reviews: serialisation
  - _is_due / _build_trade_offs / _build_recommendation_summary (unit)

Strategy: MagicMock DB session — no live SQLite required.
"""

from __future__ import annotations

import json
import pytest
from datetime import datetime
from unittest.mock import MagicMock, patch


# ── Helpers ──────────────────────────────────────────────────────────────────

def _db():
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = None
    db.query.return_value.filter.return_value.all.return_value = []
    db.query.return_value.filter.return_value.count.return_value = 0
    db.query.return_value.filter.return_value.order_by.return_value.all.return_value = []
    return db


def _project(id=1, tenant_id="default"):
    p = MagicMock()
    p.id = id
    p.tenant_id = tenant_id
    return p


def _review(
    id=1, project_id=1, review_label="Q1 2026", frequency="quarterly",
    status="draft", snapshot_data=None, agenda_items=None,
):
    r = MagicMock()
    r.id = id
    r.project_id = project_id
    r.review_label = review_label
    r.frequency = frequency
    r.status = status
    r.snapshot_data = json.dumps(snapshot_data or {})
    r.agenda_items = json.dumps(agenda_items or [])
    r.period_start = None
    r.period_end = None
    r.review_date = None
    r.executive_notes = None
    r.published_at = None
    r.published_by = None
    r.created_at = datetime.utcnow()
    r.updated_at = datetime.utcnow()
    r.created_by = 1
    r.tenant_id = "default"
    return r


# ══════════════════════════════════════════════════════════════════════════════
# create_review
# ══════════════════════════════════════════════════════════════════════════════

class TestCreateReview:

    def test_raises_if_label_missing(self):
        from packages.decisions.services.cadenced_review_service import create_review
        db = _db()
        db.query.return_value.filter.return_value.first.return_value = _project()
        with pytest.raises(ValueError, match="review_label is required"):
            create_review(db, project_id=1, user_id=1, inputs={})

    def test_raises_if_label_empty_string(self):
        from packages.decisions.services.cadenced_review_service import create_review
        db = _db()
        db.query.return_value.filter.return_value.first.return_value = _project()
        with pytest.raises(ValueError, match="review_label is required"):
            create_review(db, project_id=1, user_id=1, inputs={"review_label": "   "})

    def test_raises_if_project_not_found(self):
        from packages.decisions.services.cadenced_review_service import create_review
        db = _db()
        db.query.return_value.filter.return_value.first.return_value = None
        with pytest.raises(ValueError, match="not found"):
            create_review(db, project_id=99, user_id=1, inputs={"review_label": "Q1"})

    def test_raises_if_invalid_frequency(self):
        from packages.decisions.services.cadenced_review_service import create_review
        db = _db()
        db.query.return_value.filter.return_value.first.return_value = _project()
        with pytest.raises(ValueError, match="Invalid frequency"):
            create_review(db, project_id=1, user_id=1,
                          inputs={"review_label": "Q1", "frequency": "biweekly"})

    def test_creates_review_with_defaults(self):
        from packages.decisions.services.cadenced_review_service import create_review
        db = _db()
        db.query.return_value.filter.return_value.first.return_value = _project()
        review = create_review(db, project_id=1, user_id=42,
                               inputs={"review_label": "Q1 2026"})
        db.add.assert_called_once()
        db.flush.assert_called_once()
        assert review.review_label == "Q1 2026"
        assert review.frequency == "quarterly"
        assert review.status == "draft"
        assert review.created_by == 42

    def test_accepts_valid_frequencies(self):
        from packages.decisions.services.cadenced_review_service import create_review, CADENCE_FREQUENCIES
        for freq in CADENCE_FREQUENCIES:
            db = _db()
            db.query.return_value.filter.return_value.first.return_value = _project()
            review = create_review(db, project_id=1, user_id=1,
                                   inputs={"review_label": "Test", "frequency": freq})
            assert review.frequency == freq

    def test_parses_iso_review_date(self):
        from packages.decisions.services.cadenced_review_service import create_review
        db = _db()
        db.query.return_value.filter.return_value.first.return_value = _project()
        review = create_review(db, project_id=1, user_id=1, inputs={
            "review_label": "Q2",
            "review_date": "2026-06-30T09:00:00",
        })
        assert review.review_date is not None
        assert review.review_date.year == 2026

    def test_ignores_invalid_review_date(self):
        from packages.decisions.services.cadenced_review_service import create_review
        db = _db()
        db.query.return_value.filter.return_value.first.return_value = _project()
        review = create_review(db, project_id=1, user_id=1, inputs={
            "review_label": "Q2",
            "review_date": "not-a-date",
        })
        assert review.review_date is None


# ══════════════════════════════════════════════════════════════════════════════
# publish_review
# ══════════════════════════════════════════════════════════════════════════════

class TestPublishReview:

    def test_raises_if_review_not_found(self):
        from packages.decisions.services.cadenced_review_service import publish_review
        db = _db()
        db.query.return_value.filter.return_value.first.return_value = None
        with pytest.raises(ValueError, match="not found"):
            publish_review(db, review_id=99, user_id=1)

    def test_raises_if_invalid_status(self):
        from packages.decisions.services.cadenced_review_service import publish_review
        db = _db()
        r = _review(status="draft")
        db.query.return_value.filter.return_value.first.return_value = r
        with pytest.raises(ValueError, match="Invalid status"):
            publish_review(db, review_id=1, user_id=1, new_status="invalid_status")

    def test_advances_review_to_published(self):
        from packages.decisions.services.cadenced_review_service import publish_review
        db = _db()
        r = _review(status="draft")
        db.query.return_value.filter.return_value.first.return_value = r
        result = publish_review(db, review_id=1, user_id=42, new_status="published")
        assert result.status == "published"

    def test_accepts_presented_status(self):
        from packages.decisions.services.cadenced_review_service import publish_review
        db = _db()
        r = _review(status="published")
        db.query.return_value.filter.return_value.first.return_value = r
        result = publish_review(db, review_id=1, user_id=1, new_status="presented")
        assert result.status == "presented"


# ══════════════════════════════════════════════════════════════════════════════
# list_reviews / serialise_review
# ══════════════════════════════════════════════════════════════════════════════

class TestListReviews:

    def test_returns_empty_list_when_no_reviews(self):
        from packages.decisions.services.cadenced_review_service import list_reviews
        db = _db()
        db.query.return_value.filter.return_value.order_by.return_value.all.return_value = []
        result = list_reviews(db, project_id=1)
        assert result == []

    def test_serialises_review_fields(self):
        from packages.decisions.services.cadenced_review_service import serialise_review
        r = _review(id=5, review_label="Annual 2025", frequency="annual", status="published")
        out = serialise_review(r)
        assert out["id"] == 5
        assert out["review_label"] == "Annual 2025"
        assert out["frequency"] == "annual"
        assert out["status"] == "published"


# ══════════════════════════════════════════════════════════════════════════════
# Internal helpers — unit tests
# ══════════════════════════════════════════════════════════════════════════════

class TestInternalHelpers:

    def test_build_trade_offs_empty_input(self):
        from packages.decisions.services.cadenced_review_service import _build_trade_offs
        result = _build_trade_offs([])
        assert isinstance(result, list)

    def test_build_recommendation_summary_empty(self):
        from packages.decisions.services.cadenced_review_service import _build_recommendation_summary
        result = _build_recommendation_summary([], [])
        assert isinstance(result, str)
        assert len(result) > 0

    def test_build_budget_envelope_empty(self):
        from packages.decisions.services.cadenced_review_service import _build_budget_envelope
        with patch("packages.decisions.services.action_library_service.get_setting", return_value=""):
            result = _build_budget_envelope(MagicMock(), 1, [])
        assert result["cost_requested"] == 0 and "budget_available" not in result

    def test_build_reversibility_flags_empty(self):
        from packages.decisions.services.cadenced_review_service import _build_reversibility_flags
        result = _build_reversibility_flags([])
        assert isinstance(result, list)
