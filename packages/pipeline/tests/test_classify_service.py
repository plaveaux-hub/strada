"""
Tests for core.pipeline.classify_service (offline — mocked AI calls)
"""

from unittest.mock import patch
from core.pipeline.classify_service import classify_document, _clean_json


class TestCleanJson:
    def test_strips_markdown_fence(self):
        raw = "```json\n{}\n```"
        assert _clean_json(raw) == "{}"

    def test_plain_json_unchanged(self):
        raw = '{"key": 1}'
        assert _clean_json(raw) == '{"key": 1}'


class TestClassifyDocument:
    def _api_response(self, doc_type="strategic_document", title="Test Doc",
                      language="en", confidence=0.9):
        return {
            "content": [{
                "text": f'{{"document_type": "{doc_type}", "title": "{title}", '
                        f'"language": "{language}", "summary": "A test document.", '
                        f'"key_topics": ["data"], "mentions_data_management": true, '
                        f'"confidence": {confidence}, '
                        f'"document_date": "2025-Q3", "coverage_start": "2025-01", '
                        f'"coverage_end": "2025-12"}}'
            }]
        }

    def test_successful_classification(self):
        with patch("core.pipeline.classify_service.llm_call") as mock_api:
            mock_api.return_value = self._api_response("annual_report")
            result = classify_document("Sample document text.", api_key="test-key")

        assert result["error"] is None
        assert result["document_type"] == "annual_report"
        assert result["language"] == "en"
        assert result["confidence"] == 0.9

    def test_temporal_fields_normalised(self):
        with patch("core.pipeline.classify_service.llm_call") as mock_api:
            mock_api.return_value = self._api_response()
            result = classify_document("Some text.", api_key="test-key")

        assert result["document_date"]   == "2025-Q3"
        assert result["coverage_start"]  == "2025-01"
        assert result["coverage_end"]    == "2025-12"

    def test_empty_text_returns_error(self):
        result = classify_document("", api_key="test-key")
        assert result["error"] is not None
        assert result["document_type"] == "other"

    def test_api_error_returns_error_dict(self):
        with patch("core.pipeline.classify_service.llm_call") as mock_api:
            mock_api.side_effect = Exception("Network error")
            result = classify_document("Some content here.", api_key="test-key")

        assert result["error"] is not None
        assert result["document_type"] == "other"

    def test_null_document_type_defaults_to_strategic(self):
        response_text = ('{"document_type": "", "title": "T", "language": "en", '
                         '"summary": "S", "key_topics": [], "mentions_data_management": false, '
                         '"confidence": 0.5, "document_date": null, '
                         '"coverage_start": null, "coverage_end": null}')
        with patch("core.pipeline.classify_service.llm_call") as mock_api:
            mock_api.return_value = {"content": [{"text": response_text}]}
            result = classify_document("Some text.", api_key="test-key")

        assert result["document_type"] == "strategic_document"

    def test_null_temporal_fields_stay_none(self):
        response_text = ('{"document_type": "strategic_document", "title": "T", "language": "en", '
                         '"summary": "S", "key_topics": [], "mentions_data_management": false, '
                         '"confidence": 0.5, "document_date": null, '
                         '"coverage_start": null, "coverage_end": null}')
        with patch("core.pipeline.classify_service.llm_call") as mock_api:
            mock_api.return_value = {"content": [{"text": response_text}]}
            result = classify_document("Some text.", api_key="test-key")

        assert result["document_date"]  is None
        assert result["coverage_start"] is None
        assert result["coverage_end"]   is None
