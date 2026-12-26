"""
Integration test for AI-01 — DC subgraph injection into detection prompt.

Tests that the DC dependency graph is actually present in the prompt
sent to the LLM when validated DCDOMEdges exist.

Strategy:
  - Build a real OUIndex with validated edges (in-memory)
  - Create a mock DocumentPassage with anchor_annotation set
  - Call detect_node_signals() with the real ou_index
  - Mock httpx.post to capture the prompt payload
  - Assert the prompt contains the DC subgraph section

No actual Anthropic API call is made.
3 tests.
"""

import json
from unittest.mock import patch, MagicMock

import pytest


# ── Helpers ────────────────────────────────────────────────────────────────────

def _make_ou_index_with_edges(edges: list):
    """Build an OUIndex with the given validated edges."""
    from core.pipeline.passage_enrichment_service import OUIndex

    dc_neighbors: dict = {}
    for src, tgt, rel, weight in edges:
        dc_neighbors.setdefault(src, []).append({
            "target_dc_id":  tgt,
            "relation_type": rel,
            "weight":        weight,
            "direction":     "unidirectional",
        })

    return OUIndex(
        ou_by_name={}, osu_by_name={},
        dc_mappings_by_ou={}, dom_dc_by_mapping={},
        dc_neighbors=dc_neighbors,
    )


def _make_passage(anchor_dc: str = "DC-DQ", content: str = None):
    """Build a mock DocumentPassage ORM object with anchor_annotation set."""
    passage = MagicMock()
    passage.content       = content or (
        "La migration de notre plateforme de qualité données a été reportée au Q3. "
        "Le Data Steward de la direction Data a confirmé l'impact sur les règles DQ. "
        "Ce retard affecte directement la capacité d'analyse prédictive."
    )
    passage.page_number   = 1
    passage.paragraph_index = 0

    # anchor_annotation: Passe B detected dc/data as primary
    annotation = {
        "primary_entity":          "dc",
        "primary_dimension":       "data",
        "dc_anchor_id":            anchor_dc,
        "secondary_entities":      [],
        "has_data_office_budget":  False,
        "has_data_office_roadmap": True,
        "has_formal_decision":     False,
        "stakeholder_events":      [],
        "ou_mentions":             [],
        "confidence":              0.72,
        "evidence_tokens":         ["qualité données", "data quality"],
    }
    passage.anchor_annotation = json.dumps(annotation)
    passage._context_before   = ""
    return passage


def _make_doc():
    doc = MagicMock()
    doc.title    = "Test Document"
    doc.filename = "test.pdf"
    return doc


def _mock_anthropic_response(prompt_capture: list):
    """
    Return a mock for httpx.post that:
    1. Captures the prompt payload into prompt_capture[0]
    2. Returns a valid Anthropic-shaped JSON response
    """
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.is_success  = True
    mock_resp.raise_for_status = MagicMock()
    mock_resp.json.return_value = {
        "content": [{"text": json.dumps([
            {
                "level":          "DC",
                "type":           "ENRICH",
                "proposed_name":  "Data Quality",
                "proposed_desc":  "DC-DQ requires enrichment based on the passage.",
                "dc_anchor_id":   "DC-DQ",
                "ppsd_dimension": "data",
                "ai_confidence":  "medium",
                "assertion_type": "inferential",
            }
        ])}],
        "usage": {"input_tokens": 800, "output_tokens": 120},
    }

    def _capture_and_return(*args, **kwargs):
        # Capture the prompt from the payload
        payload = kwargs.get("json") or (args[1] if len(args) > 1 else {})
        messages = payload.get("messages", [])
        if messages:
            prompt_capture.append(messages[0].get("content", ""))
        return mock_resp

    return _capture_and_return


# ── Tests ─────────────────────────────────────────────────────────────────────

@pytest.mark.usefixtures("anthropic_backend")
class TestAI01SubgraphInjection:

    def test_dc_subgraph_present_in_prompt_when_edges_exist(self):
        """
        Core AI-01 test: when validated DC-DC edges exist,
        the prompt sent to Anthropic must contain the DC dependency section.
        """
        from core.pipeline.signal_service import detect_node_signals

        ou_index = _make_ou_index_with_edges([
            ("DC-DQ", "DC-Analytics", "feeds",      4),
            ("DC-DQ", "DC-Reporting", "depends_on", 3),
        ])
        passage = _make_passage(anchor_dc="DC-DQ")
        doc     = _make_doc()

        prompt_capture = []

        with patch("httpx.post", side_effect=_mock_anthropic_response(prompt_capture)):
            signals = detect_node_signals(
                passage         = passage,
                doc             = doc,
                existing_nodes  = [],
                active_dc       = [{"id": "DC-DQ",        "label": "Data Quality"},
                                   {"id": "DC-Analytics",  "label": "Analytics"},
                                   {"id": "DC-Reporting",  "label": "Reporting"}],
                available_dc    = [],
                api_key         = "sk-test",
                ou_index        = ou_index,
            )

        assert prompt_capture, "No prompt was captured — httpx.post was not called"
        prompt = prompt_capture[0]

        # Core assertion: DC subgraph section must be in the prompt
        assert "DC dependency graph" in prompt, \
            "DC dependency graph section missing from prompt — AI-01 not injected"

        # Downstream relations must be present
        assert "DC-Analytics" in prompt, "Downstream DC-Analytics missing from prompt"
        assert "DC-Reporting"  in prompt, "Downstream DC-Reporting missing from prompt"

        # Relation type must be present
        assert "feeds" in prompt or "depends_on" in prompt, \
            "Relation type missing from prompt"

    def test_no_subgraph_section_when_no_edges(self):
        """
        When ou_index has no DC-DC edges (empty dc_neighbors),
        section 7 must NOT appear in the prompt.
        """
        from core.pipeline.signal_service import detect_node_signals
        from core.pipeline.passage_enrichment_service import OUIndex

        empty_idx = OUIndex(
            ou_by_name={}, osu_by_name={},
            dc_mappings_by_ou={}, dom_dc_by_mapping={},
            dc_neighbors={},
        )
        passage = _make_passage()
        doc     = _make_doc()
        prompt_capture = []

        with patch("httpx.post", side_effect=_mock_anthropic_response(prompt_capture)):
            detect_node_signals(
                passage        = passage,
                doc            = doc,
                existing_nodes = [],
                active_dc      = [{"id": "DC-DQ", "label": "Data Quality"}],
                available_dc   = [],
                api_key        = "sk-test",
                ou_index       = empty_idx,
            )

        assert prompt_capture
        prompt = prompt_capture[0]
        assert "DC dependency graph" not in prompt, \
            "DC dependency graph section should not appear when no edges exist"

    def test_upstream_and_downstream_both_injected(self):
        """
        When edges exist both upstream (X → anchor) and downstream (anchor → Y),
        both must appear in the prompt with correct labels.
        """
        from core.pipeline.signal_service import detect_node_signals

        ou_index = _make_ou_index_with_edges([
            # Downstream: DC-DQ feeds DC-Analytics
            ("DC-DQ",  "DC-Analytics", "feeds",      4),
            # Upstream: DC-Gov conditions DC-DQ
            ("DC-Gov", "DC-DQ",        "conditions", 5),
        ])
        passage = _make_passage()
        doc     = _make_doc()
        prompt_capture = []

        with patch("httpx.post", side_effect=_mock_anthropic_response(prompt_capture)):
            detect_node_signals(
                passage        = passage,
                doc            = doc,
                existing_nodes = [],
                active_dc      = [
                    {"id": "DC-DQ",        "label": "Data Quality"},
                    {"id": "DC-Analytics", "label": "Analytics"},
                    {"id": "DC-Gov",       "label": "Data Governance"},
                ],
                available_dc   = [],
                api_key        = "sk-test",
                ou_index       = ou_index,
            )

        assert prompt_capture
        prompt = prompt_capture[0]

        assert "Downstream" in prompt, "Downstream section missing from prompt"
        assert "Upstream"   in prompt, "Upstream section missing from prompt"
        assert "DC-Analytics" in prompt
        assert "DC-Gov"       in prompt

        # Weight 5 → "critical"
        assert "critical" in prompt.lower(), \
            "Weight label 'critical' (weight=5) missing from prompt"
