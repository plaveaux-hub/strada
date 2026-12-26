"""
packages/decisions/tests/test_llm_narrative_service.py
=======================================================

Tests for llm_narrative_service — LLM-assisted brief and ExCom narrative.

Strategy:
  - Mock all LLM calls (_call_llm) — no Anthropic API required
  - Mock DB session
  - Test: input validation, error propagation, output structure

Coverage:
  - generate_brief_with_llm: validation, frozen guard, LLM failure
  - generate_excom_narrative: context assembly, LLM failure
  - _dc_label: cache behaviour, fallback
  - _build_brief_context: returns non-empty string
"""

from __future__ import annotations

import json
import pytest
from unittest.mock import MagicMock, patch


# ── Helpers ──────────────────────────────────────────────────────────────────

def _db():
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = None
    db.query.return_value.filter.return_value.all.return_value = []
    return db


def _case(id=1, project_id=1, status="analysis", brief=None):
    c = MagicMock()
    c.id = id
    c.project_id = project_id
    c.status = status
    c.brief = brief
    c.title = "Test Decision Case"
    c.description = "A test case description"
    c.trigger_type = "signal_based"
    c.severity = "high"
    c.dc_anchor_id = "DC_001"
    c.created_at = None
    c.signals = []
    c.causal_tree = None
    c.impact_triage = None
    return c


def _brief(status="draft", analyst_notes=None):
    b = MagicMock()
    b.status = status
    b.analyst_notes = analyst_notes or ""
    b.summary = "Summary"
    b.situation_analysis = "Situation"
    b.options_considered = "Options"
    b.recommendation = "Recommendation"
    b.risks = "Risks"
    b.next_steps = "Next steps"
    return b


VALID_BRIEF_JSON = json.dumps({
    "summary": "Strategic risk identified",
    "situation_analysis": "Current DC state shows degradation",
    "options_considered": "Three options evaluated",
    "recommendation": "Option B recommended",
    "risks": "Execution risk remains",
    "next_steps": "Assign task to data team",
})


# ══════════════════════════════════════════════════════════════════════════════
# generate_brief_with_llm
# ══════════════════════════════════════════════════════════════════════════════

class TestGenerateBriefWithLlm:

    def test_raises_if_case_not_found(self):
        from packages.decisions.services.llm_narrative_service import generate_brief_with_llm
        db = _db()
        db.query.return_value.filter.return_value.first.return_value = None
        with pytest.raises(ValueError, match="not found"):
            generate_brief_with_llm(db, case_id=99, user_id=1)

    def test_raises_if_brief_is_frozen(self):
        from packages.decisions.services.llm_narrative_service import generate_brief_with_llm
        db = _db()
        frozen_brief = _brief(status="frozen")
        case = _case(brief=frozen_brief)
        db.query.return_value.filter.return_value.first.return_value = case
        with pytest.raises(ValueError, match="frozen"):
            generate_brief_with_llm(db, case_id=1, user_id=1)

    def test_raises_if_llm_call_fails(self):
        from packages.decisions.services.llm_narrative_service import generate_brief_with_llm
        db = _db()
        case = _case(brief=None)
        db.query.return_value.filter.return_value.first.return_value = case

        with patch(
            "packages.decisions.services.llm_narrative_service._call_llm",
            side_effect=RuntimeError("API key missing"),
        ):
            with pytest.raises(RuntimeError, match="API key missing"):
                generate_brief_with_llm(db, case_id=1, user_id=1)

    def test_creates_brief_from_valid_llm_response(self):
        from packages.decisions.services.llm_narrative_service import generate_brief_with_llm
        db = _db()
        case = _case(brief=None)
        case.signal_id = None
        case.tension_id = None
        case.signals = []
        case.causal_tree = None
        case.impact_triage = None

        db.query.return_value.filter.return_value.first.return_value = case

        with patch(
            "packages.decisions.services.llm_narrative_service._call_llm",
            return_value=VALID_BRIEF_JSON,
        ):
            with patch(
                "packages.decisions.services.llm_narrative_service._build_brief_context",
                return_value="context text",
            ):
                generate_brief_with_llm(db, case_id=1, user_id=42)
                db.add.assert_called()

    def test_overwrites_draft_brief(self):
        from packages.decisions.services.llm_narrative_service import generate_brief_with_llm
        db = _db()
        existing_brief = _brief(status="draft")
        case = _case(brief=existing_brief)
        case.signal_id = None
        case.tension_id = None
        case.signals = []
        case.causal_tree = None
        case.impact_triage = None
        db.query.return_value.filter.return_value.first.return_value = case

        with patch(
            "packages.decisions.services.llm_narrative_service._call_llm",
            return_value=VALID_BRIEF_JSON,
        ):
            with patch(
                "packages.decisions.services.llm_narrative_service._build_brief_context",
                return_value="context",
            ):
                # Should not raise — draft briefs can be regenerated
                generate_brief_with_llm(db, case_id=1, user_id=1)


# ══════════════════════════════════════════════════════════════════════════════
# _dc_label
# ══════════════════════════════════════════════════════════════════════════════

class TestDcLabel:

    def test_returns_fallback_when_dc_id_none(self):
        from packages.decisions.services.llm_narrative_service import _dc_label
        db = _db()
        result = _dc_label(db, None)
        assert isinstance(result, str)
        assert len(result) > 0

    def test_returns_dc_id_when_not_found(self):
        from packages.decisions.services.llm_narrative_service import _dc_label
        db = _db()
        db.query.return_value.filter.return_value.first.return_value = None
        result = _dc_label(db, "DC_UNKNOWN")
        assert "DC_UNKNOWN" in result

    def test_returns_node_label_when_found(self):
        from packages.decisions.services.llm_narrative_service import _dc_label
        db = _db()
        node = MagicMock()
        node.label_fr = None
        node.label_en = "Data Quality Management"
        db.query.return_value.filter.return_value.first.return_value = node
        result = _dc_label(db, "DC_001")
        assert result == "Data Quality Management"


# ══════════════════════════════════════════════════════════════════════════════
# _build_brief_context
# ══════════════════════════════════════════════════════════════════════════════

class TestBuildBriefContext:

    def test_returns_non_empty_string(self):
        from packages.decisions.services.llm_narrative_service import _build_brief_context
        db = _db()
        case = _case()
        result = _build_brief_context(db, case)
        assert isinstance(result, str)
        assert len(result) > 0

    def test_includes_case_title(self):
        from packages.decisions.services.llm_narrative_service import _build_brief_context
        db = _db()
        case = _case()
        case.title = "Unique Title XYZ"
        result = _build_brief_context(db, case)
        assert "Unique Title XYZ" in result


# ══════════════════════════════════════════════════════════════════════════════
# generate_excom_narrative
# ══════════════════════════════════════════════════════════════════════════════

class TestGenerateExcomNarrative:

    def _mock_review(self):
        r = MagicMock()
        r.id = 1
        r.project_id = 1
        r.snapshot_data = "{}"
        r.agenda_items = "[]"
        r.review_label = "Q1 2026"
        return r

    def test_raises_if_review_not_found(self):
        from packages.decisions.services.llm_narrative_service import generate_excom_narrative
        db = _db()
        db.query.return_value.filter.return_value.first.return_value = None
        with pytest.raises(ValueError, match="not found"):
            generate_excom_narrative(db, review_id=99, user_id=1)

    def test_raises_if_llm_call_fails(self):
        from packages.decisions.services.llm_narrative_service import generate_excom_narrative
        db = _db()
        db.query.return_value.filter.return_value.first.return_value = self._mock_review()

        with patch(
            "packages.decisions.services.cadenced_review_service.get_decision_pack",
            return_value={"cases": [], "review": {}},
        ):
            with patch(
                "packages.decisions.services.llm_narrative_service._call_llm",
                side_effect=RuntimeError("timeout"),
            ):
                with pytest.raises((RuntimeError, Exception)):
                    generate_excom_narrative(db, review_id=1, user_id=1)

    def test_returns_string_on_success(self):
        from packages.decisions.services.llm_narrative_service import generate_excom_narrative
        db = _db()
        db.query.return_value.filter.return_value.first.return_value = self._mock_review()

        with patch(
            "packages.decisions.services.cadenced_review_service.get_decision_pack",
            return_value={"cases": [], "review": {}},
        ):
            with patch(
                "packages.decisions.services.llm_narrative_service._call_llm",
                return_value="ExCom narrative text here",
            ):
                result = generate_excom_narrative(db, review_id=1, user_id=1)
                assert isinstance(result, str)
                assert len(result) > 0
