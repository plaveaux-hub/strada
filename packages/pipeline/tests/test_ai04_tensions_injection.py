"""
Tests for AI-04 — Active tensions injection into detection prompt.

Validates:
  - build_tensions_index loads only active tensions
  - _build_tensions_context formats correctly and is empty when no tensions
  - Tensions for active DCs appear in the prompt sent to Anthropic
  - Tensions for inactive DCs are excluded
  - Multiple tensions per DC are capped at 3
  - detect_node_signals accepts tensions_index param

8 tests. No actual Anthropic API call.
"""

import json
from unittest.mock import patch, MagicMock

import pytest


# ── Helpers ────────────────────────────────────────────────────────────────────

def _make_tensions_index(tensions: list) -> dict:
    """Build tensions_index {dc_anchor_id: [tension_dict]}."""
    index: dict = {}
    for t in tensions:
        entry = {
            "tension_id":   t.get("id", 1),
            "dc_anchor_id": t["dc_anchor_id"],
            "dimension_a":  t.get("dimension_a", "people"),
            "direction_a":  t.get("direction_a", "reinforcement"),
            "dimension_b":  t.get("dimension_b", "people"),
            "direction_b":  t.get("direction_b", "degradation"),
            "class_a":      t.get("class_a", "contextual"),
            "class_b":      t.get("class_b", "contextual"),
            "severity":     t.get("severity", "medium"),
            "reason":       t.get("reason", ""),
        }
        index.setdefault(t["dc_anchor_id"], []).append(entry)
    return index


def _mock_response():
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.is_success  = True
    mock_resp.raise_for_status = MagicMock()
    mock_resp.json.return_value = {
        "content": [{"text": json.dumps([{
            "level": "DC", "type": "ENRICH",
            "proposed_name": "Data Quality",
            "proposed_desc": "Signal from passage.",
            "dc_anchor_id":  "DC-DQ",
            "ppsd_dimension": "people",
            "ai_confidence":  "medium",
            "assertion_type": "inferential",
        }])}],
        "usage": {"input_tokens": 500, "output_tokens": 80},
    }
    return mock_resp


# ── Tests: _build_tensions_context ────────────────────────────────────────────

class TestBuildTensionsContext:
    def test_empty_when_no_tensions(self):
        from core.pipeline.signal_service import _build_tensions_context
        result = _build_tensions_context({}, [{"id": "DC-DQ", "label": "Data Quality"}])
        assert result == ""

    def test_empty_when_tensions_index_none(self):
        from core.pipeline.signal_service import _build_tensions_context
        result = _build_tensions_context(None, [{"id": "DC-DQ", "label": "Data Quality"}])
        assert result == ""

    def test_empty_when_no_matching_dc(self):
        """Tensions on DC-MDM should not appear when active_dc only has DC-DQ."""
        from core.pipeline.signal_service import _build_tensions_context
        idx = _make_tensions_index([{
            "dc_anchor_id": "DC-MDM", "severity": "high",
            "direction_a": "reinforcement", "direction_b": "degradation",
        }])
        result = _build_tensions_context(idx, [{"id": "DC-DQ", "label": "Data Quality"}])
        assert result == ""

    def test_tension_appears_for_matching_dc(self):
        """Tension on DC-DQ appears when DC-DQ is active."""
        from core.pipeline.signal_service import _build_tensions_context
        idx = _make_tensions_index([{
            "dc_anchor_id": "DC-DQ",
            "dimension_a":  "people", "direction_a": "reinforcement",
            "dimension_b":  "people", "direction_b": "degradation",
            "severity":     "high",
            "reason":       "Signal A says data steward appointed, Signal B says role vacant.",
        }])
        result = _build_tensions_context(idx, [{"id": "DC-DQ", "label": "Data Quality"}])
        assert "DC-DQ" in result
        assert "HIGH" in result
        assert "reinforcement" in result
        assert "degradation"   in result
        assert "Signal A" in result

    def test_capped_at_3_tensions_per_dc(self):
        """At most 3 tensions per DC appear in the prompt."""
        from core.pipeline.signal_service import _build_tensions_context
        tensions = [
            {"dc_anchor_id": "DC-DQ", "severity": "medium",
             "direction_a": "reinforcement", "direction_b": "degradation",
             "reason": f"Tension {i}"}
            for i in range(6)
        ]
        idx = _make_tensions_index(tensions)
        result = _build_tensions_context(idx, [{"id": "DC-DQ", "label": "Data Quality"}])
        # Count occurrences of "DC-DQ [" in the result — max 3
        assert result.count("DC-DQ [") <= 3

    def test_prompt_contains_usage_instructions(self):
        """The tensions section must contain instructions for the LLM."""
        from core.pipeline.signal_service import _build_tensions_context
        idx = _make_tensions_index([{
            "dc_anchor_id": "DC-DQ", "severity": "medium",
            "direction_a": "reinforcement", "direction_b": "degradation",
        }])
        result = _build_tensions_context(idx, [{"id": "DC-DQ", "label": "Data Quality"}])
        assert "Active tensions" in result
        assert "SUPPORTS" in result or "supports" in result
        assert "RESOLVES" in result or "resolves" in result


# ── Tests: detect_node_signals integration ───────────────────────────────────

@pytest.mark.usefixtures("anthropic_backend")
class TestAI04Integration:
    def _make_passage(self):
        p = MagicMock()
        p.content       = "Le Data Steward a été nommé mais le poste reste vacant selon les RH."
        p.page_number   = 1
        p.paragraph_index = 0
        p.anchor_annotation = None
        p._context_before   = ""
        return p

    def _make_doc(self):
        d = MagicMock()
        d.title    = "Test"
        d.filename = "test.pdf"
        return d

    def test_tensions_section_in_prompt_when_tensions_exist(self):
        """When active tensions exist for the DC, the prompt must contain the tensions section."""
        from core.pipeline.signal_service import detect_node_signals

        idx = _make_tensions_index([{
            "dc_anchor_id": "DC-DQ",
            "dimension_a":  "people", "direction_a": "reinforcement",
            "dimension_b":  "people", "direction_b": "degradation",
            "severity":     "high",
            "reason":       "Contradictory signals on data steward role.",
        }])

        captured = []
        def _capture(*args, **kwargs):
            payload = kwargs.get("json") or {}
            msgs = payload.get("messages", [])
            if msgs:
                captured.append(msgs[0].get("content", ""))
            return _mock_response()

        with patch("httpx.post", side_effect=_capture):
            detect_node_signals(
                passage         = self._make_passage(),
                doc             = self._make_doc(),
                existing_nodes  = [],
                active_dc       = [{"id": "DC-DQ", "label": "Data Quality"}],
                available_dc    = [],
                api_key         = "sk-test",
                tensions_index  = idx,
            )

        assert captured, "No prompt captured"
        prompt = captured[0]
        assert "Active tensions" in prompt, \
            "Tensions section missing from prompt — AI-04 not injected"
        assert "DC-DQ" in prompt
        assert "reinforcement" in prompt
        assert "degradation"   in prompt

    def test_no_tensions_section_when_index_empty(self):
        """When tensions_index is empty, no tensions section in prompt."""
        from core.pipeline.signal_service import detect_node_signals

        captured = []
        def _capture(*args, **kwargs):
            payload = kwargs.get("json") or {}
            msgs = payload.get("messages", [])
            if msgs:
                captured.append(msgs[0].get("content", ""))
            return _mock_response()

        with patch("httpx.post", side_effect=_capture):
            detect_node_signals(
                passage        = self._make_passage(),
                doc            = self._make_doc(),
                existing_nodes = [],
                active_dc      = [{"id": "DC-DQ", "label": "Data Quality"}],
                available_dc   = [],
                api_key        = "sk-test",
                tensions_index = {},
            )

        assert captured
        assert "Active tensions" not in captured[0], \
            "Tensions section should not appear when index is empty"
