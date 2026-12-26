"""
Tests for core.pipeline.signal_service (offline — no AI calls, no DB)

These tests focus on pure logic: glossary routing, prompt rendering,
JSON parsing resilience, and data shape.
"""

from unittest.mock import MagicMock, patch
from core.pipeline.signal_service import (
    route_glossary,
    detect_node_signals,
)
from core.pipeline._utils import _clean_json


class TestRouteGlossary:
    def _index(self, langs):
        return {lang: [{"term": f"term_{lang}", "domain": "DOM", "term_type": "vocabulary",
                        "definition": f"def_{lang}", "abbreviation": ""}]
                for lang in langs}

    def test_exact_match(self):
        index = self._index(["en", "fr"])
        result = route_glossary(index, "fr")
        assert result[0]["term"] == "term_fr"

    def test_fallback_to_en(self):
        index = self._index(["en", "fr"])
        result = route_glossary(index, "de")   # de not in index
        assert result[0]["term"] == "term_en"

    def test_empty_index_returns_empty(self):
        result = route_glossary({}, "en")
        assert result == []

    def test_unsupported_lang_falls_back_to_en(self):
        index = self._index(["en"])
        result = route_glossary(index, "ar")   # Arabic — not in SUPPORTED_LANGUAGES
        assert result[0]["term"] == "term_en"

    def test_no_en_uses_first_available(self):
        index = self._index(["fr"])
        result = route_glossary(index, "de")
        assert result[0]["term"] == "term_fr"


class TestCleanJson:
    def test_plain_json_unchanged(self):
        raw = '{"key": "value"}'
        assert _clean_json(raw) == '{"key": "value"}'

    def test_strips_json_fence(self):
        raw = '```json\n{"key": "value"}\n```'
        assert _clean_json(raw) == '{"key": "value"}'

    def test_strips_plain_fence(self):
        raw = '```\n[1,2,3]\n```'
        assert _clean_json(raw) == '[1,2,3]'

    def test_strips_surrounding_whitespace(self):
        raw = '  \n  [1, 2]  \n  '
        assert _clean_json(raw).strip() == '[1, 2]'


class TestDetectNodeSignals:
    def _make_passage(self, content="Data governance policy was updated."):
        p = MagicMock()
        p.id            = 42
        p.content       = content
        p.page_number   = 1
        return p

    def _make_doc(self, title="Test Doc"):
        d = MagicMock()
        d.title    = title
        d.filename = "test.pdf"
        return d

    def test_returns_list_on_success(self):
        passage = self._make_passage()
        doc     = self._make_doc()

        with patch("core.pipeline.signal_service.llm_call") as mock_api:
            mock_api.return_value = {
                "content": [{"text": '[{"action_type":"create","target_level":"DC","proposed_name":"Data Quality","proposed_desc":"Test","raw_excerpt":"Data governance policy was updated","signal_class":"operational","temporality":"present","ppsd_dimension":"data","motivation":"risk","direction":"degradation","ai_confidence":"medium","glossary_terms_matched":[]}]'}]
            }
            result = detect_node_signals(
                passage=passage, doc=doc,
                existing_nodes=[], active_dc=[], available_dc=[],
                api_key="test-key",
            )

        assert isinstance(result, list)
        assert len(result) == 1
        assert result[0]["action_type"] == "create"

    def test_returns_empty_list_on_api_error(self):
        passage = self._make_passage()
        doc     = self._make_doc()

        with patch("core.pipeline.signal_service.llm_call") as mock_api:
            mock_api.side_effect = Exception("Connection error")
            result = detect_node_signals(
                passage=passage, doc=doc,
                existing_nodes=[], active_dc=[], available_dc=[],
                api_key="test-key",
            )

        assert result == []

    def test_returns_empty_list_on_malformed_json(self):
        passage = self._make_passage()
        doc     = self._make_doc()

        with patch("core.pipeline.signal_service.llm_call") as mock_api:
            mock_api.return_value = {"content": [{"text": "not valid json {{{"}]}
            result = detect_node_signals(
                passage=passage, doc=doc,
                existing_nodes=[], active_dc=[], available_dc=[],
                api_key="test-key",
            )

        assert result == []

    def test_glossary_injected_in_prompt(self):
        passage = self._make_passage()
        doc     = self._make_doc()

        glossary = [{"term": "Data Quality", "domain": "DOM", "term_type": "vocabulary",
                     "definition": "Fitness for use", "abbreviation": "DQ"}]

        captured_payload = {}

        def fake_api(api_key, payload, **kwargs):
            captured_payload.update(payload)
            return {"content": [{"text": "[]"}]}

        with patch("core.pipeline.signal_service.llm_call", side_effect=fake_api):
            detect_node_signals(
                passage=passage, doc=doc,
                existing_nodes=[], active_dc=[], available_dc=[],
                glossary_collection=glossary,
                api_key="test-key",
            )

        # glossary is injected into the SYSTEM prompt (FR-03-01 prompt caching),
        # not into the user message — check system + user combined
        system_text = ""
        if isinstance(captured_payload.get("system"), list):
            system_text = " ".join(
                s.get("text", "") for s in captured_payload["system"]
                if isinstance(s, dict)
            )
        else:
            system_text = captured_payload.get("system", "")
        prompt_text = system_text + captured_payload["messages"][0]["content"]
        assert "Data Quality" in prompt_text
        assert "Fitness for use" in prompt_text

    def test_empty_glossary_produces_empty_array_in_prompt(self):
        passage = self._make_passage()
        doc     = self._make_doc()

        captured_payload = {}

        def fake_api(api_key, payload, **kwargs):
            captured_payload.update(payload)
            return {"content": [{"text": "[]"}]}

        with patch("core.pipeline.signal_service.llm_call", side_effect=fake_api):
            detect_node_signals(
                passage=passage, doc=doc,
                existing_nodes=[], active_dc=[], available_dc=[],
                glossary_collection=[],
                api_key="test-key",
            )

        prompt_text = captured_payload["messages"][0]["content"]
        assert "[]" in prompt_text   # empty glossary renders as []
