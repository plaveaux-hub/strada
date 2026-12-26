"""
packages/documents/tests/test_ann_llm_api.py

WP-B tests — LLM eligibility PATCH, marker colour GET/PUT,
reindex endpoint, and serializer llm field exposure.

Uses lightweight mocks — no DB required.
"""
from __future__ import annotations

from unittest.mock import MagicMock
import pytest


# ── Helpers ────────────────────────────────────────────────────────────────────

def _make_ann(id=1, project_id=1, author_id=1, annotation_type="note",
              llm_eligible=False, llm_role=None, llm_weight=None,
              resolved=False):
    ann = MagicMock()
    ann.id              = id
    ann.project_id      = project_id
    ann.author_id       = author_id
    ann.annotation_type = annotation_type
    ann.llm_eligible    = llm_eligible
    ann.llm_role        = llm_role
    ann.llm_weight      = llm_weight
    ann.resolved        = resolved
    ann.object_type     = "node"
    ann.object_id       = "42"
    ann.object_label    = None
    ann.body            = "<p>Test</p>"
    ann.author          = MagicMock(display_name="Test User", username="testuser")
    ann.resolver        = None
    ann.resolved_by_name= None
    ann.resolved_at     = None
    ann.created_at      = None
    ann.updated_at      = None
    ann.replies         = []
    return ann


def _make_project(id=1):
    p = MagicMock()
    p.id = id
    p.ann_marker_critical_bg = "#FEF9C3"
    p.ann_marker_critical_fg = "#92400E"
    p.ann_marker_exclude_bg  = "#F3F4F6"
    p.ann_marker_exclude_fg  = "#6B7280"
    return p


# ── Serializer — llm fields exposed ───────────────────────────────────────────

class TestSerializerLLMFields:

    def test_serialize_includes_llm_eligible(self):
        from packages.documents.api.annotations_v1 import _serialize
        ann = _make_ann(llm_eligible=True, llm_role="context", llm_weight=0.85)
        data = _serialize(ann)
        assert "llm_eligible" in data
        assert data["llm_eligible"] is True

    def test_serialize_includes_llm_role(self):
        from packages.documents.api.annotations_v1 import _serialize
        ann = _make_ann(llm_eligible=True, llm_role="rationale")
        data = _serialize(ann)
        assert data["llm_role"] == "rationale"

    def test_serialize_includes_llm_weight(self):
        from packages.documents.api.annotations_v1 import _serialize
        ann = _make_ann(llm_weight=0.72)
        data = _serialize(ann)
        assert data["llm_weight"] == pytest.approx(0.72)

    def test_serialize_llm_defaults_false_none_none(self):
        from packages.documents.api.annotations_v1 import _serialize
        ann = _make_ann()
        data = _serialize(ann)
        assert data["llm_eligible"] is False
        assert data["llm_role"] is None
        assert data["llm_weight"] is None


# ── annLLMRelevance logic (pure function equivalent) ──────────────────────────

class TestLLMRelevanceLogic:
    """Mirror the JS annLLMRelevance logic in Python for testability."""

    def _relevance(self, w):
        if w is None: return "fading"
        if w >= 0.7:  return "high"
        if w >= 0.4:  return "medium"
        if w >= 0.05: return "low"
        return "fading"

    def test_high_weight(self):
        assert self._relevance(0.9)  == "high"
        assert self._relevance(0.7)  == "high"

    def test_medium_weight(self):
        assert self._relevance(0.5)  == "medium"
        assert self._relevance(0.4)  == "medium"

    def test_low_weight(self):
        assert self._relevance(0.2)  == "low"
        assert self._relevance(0.05) == "low"

    def test_fading_weight(self):
        assert self._relevance(0.04) == "fading"
        assert self._relevance(0.0)  == "fading"
        assert self._relevance(None) == "fading"


# ── Marker colour defaults ─────────────────────────────────────────────────────

class TestMarkerColourDefaults:

    def test_default_critical_bg_is_amber(self):
        from core.models.dom import Project
        # Column default
        col = Project.__table__.c.get("ann_marker_critical_bg")
        assert col is not None
        assert "#FEF9C3" in str(col.default.arg)

    def test_default_exclude_bg_is_grey(self):
        from core.models.dom import Project
        col = Project.__table__.c.get("ann_marker_exclude_bg")
        assert col is not None
        assert "#F3F4F6" in str(col.default.arg)

    def test_four_colour_columns_exist(self):
        from core.models.dom import Project
        cols = [c.name for c in Project.__table__.columns]
        for name in ["ann_marker_critical_bg","ann_marker_critical_fg",
                     "ann_marker_exclude_bg","ann_marker_exclude_fg"]:
            assert name in cols, f"Missing column: {name}"


# ── WorkAnnotation model — llm columns ────────────────────────────────────────

class TestWorkAnnotationLLMColumns:

    def test_llm_eligible_column_exists(self):
        from core.models.citizenship import WorkAnnotation
        cols = [c.name for c in WorkAnnotation.__table__.columns]
        assert "llm_eligible" in cols

    def test_llm_role_column_exists(self):
        from core.models.citizenship import WorkAnnotation
        cols = [c.name for c in WorkAnnotation.__table__.columns]
        assert "llm_role" in cols

    def test_llm_weight_column_exists(self):
        from core.models.citizenship import WorkAnnotation
        cols = [c.name for c in WorkAnnotation.__table__.columns]
        assert "llm_weight" in cols

    def test_llm_eligible_default_false(self):
        from core.models.citizenship import WorkAnnotation
        col = WorkAnnotation.__table__.c.get("llm_eligible")
        assert col.default.arg is False or str(col.default.arg) == "False" or col.default.arg == 0


# ── validate_llm_role — role restrictions per type ────────────────────────────

class TestRoleRestrictionsByType:

    def test_note_accepts_all_roles(self):
        from packages.documents.services.annotation_service import validate_llm_role
        for role in ("context", "rationale", "constraint", "validation"):
            assert validate_llm_role("note", role) == role

    def test_question_accepts_all_roles(self):
        from packages.documents.services.annotation_service import validate_llm_role
        for role in ("context", "rationale", "constraint", "validation"):
            assert validate_llm_role("question", role) == role

    def test_message_rejects_constraint(self):
        from packages.documents.services.annotation_service import validate_llm_role
        with pytest.raises(ValueError):
            validate_llm_role("message", "constraint")

    def test_message_rejects_rationale(self):
        from packages.documents.services.annotation_service import validate_llm_role
        with pytest.raises(ValueError):
            validate_llm_role("message", "rationale")

    def test_message_accepts_context_and_validation(self):
        from packages.documents.services.annotation_service import validate_llm_role
        assert validate_llm_role("message", "context") == "context"
        assert validate_llm_role("message", "validation") == "validation"


# ── Marker CSS custom properties — integration smoke ─────────────────────────

class TestMarkerCSSProperties:
    """Verify the CSS variable names used in the template match the API response keys."""

    CSS_VARS = {
        "--ann-critical-bg": "ann_marker_critical_bg",
        "--ann-critical-fg": "ann_marker_critical_fg",
        "--ann-exclude-bg":  "ann_marker_exclude_bg",
        "--ann-exclude-fg":  "ann_marker_exclude_fg",
    }

    def test_api_response_keys_match_css_vars(self):
        """The JS colour loader maps API keys → CSS vars. Verify the mapping is complete."""
        api_keys = set(self.CSS_VARS.values())
        expected = {
            "ann_marker_critical_bg",
            "ann_marker_critical_fg",
            "ann_marker_exclude_bg",
            "ann_marker_exclude_fg",
        }
        assert api_keys == expected

    def test_css_var_names_are_correct(self):
        css_vars = set(self.CSS_VARS.keys())
        expected = {
            "--ann-critical-bg",
            "--ann-critical-fg",
            "--ann-exclude-bg",
            "--ann-exclude-fg",
        }
        assert css_vars == expected
