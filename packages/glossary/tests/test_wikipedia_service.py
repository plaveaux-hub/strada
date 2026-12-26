"""
Tests for the Wikipedia lookup service.

Tests use mocked HTTP responses to avoid network calls.
"""

from unittest.mock import patch

from packages.glossary.services import wikipedia_service


# ── Fixtures ──

MOCK_SEARCH_RESPONSE = {
    "query": {
        "search": [
            {
                "pageid": 1234,
                "title": "SQL",
                "snippet": "SQL is a domain-specific language used for managing data",
            },
            {
                "pageid": 5678,
                "title": "ANSI SQL",
                "snippet": "ANSI SQL refers to the standard form of SQL",
            },
        ]
    }
}

MOCK_EXTRACTS_RESPONSE = {
    "query": {
        "pages": {
            "1234": {
                "pageid": 1234,
                "title": "SQL",
                "extract": "SQL (Structured Query Language) is a domain-specific language used in programming and designed for managing data held in a relational database management system. It is particularly useful in handling structured data, i.e., data incorporating relations among entities and variables.",
                "fullurl": "https://en.wikipedia.org/wiki/SQL",
            },
            "5678": {
                "pageid": 5678,
                "title": "ANSI SQL",
                "extract": "ANSI SQL refers to the standard form of SQL that was concurrently defined by ANSI and ISO and first released in 1986.",
                "fullurl": "https://en.wikipedia.org/wiki/ANSI_SQL",
            },
        }
    }
}

MOCK_SUMMARY_RESPONSE = {
    "title": "SQL",
    "description": "Programming language for databases",
    "extract": "SQL (Structured Query Language) is a domain-specific language used in programming.",
    "content_urls": {
        "desktop": {
            "page": "https://en.wikipedia.org/wiki/SQL",
        }
    },
}


def _mock_wiki_request(url: str):
    """Route mock requests based on URL pattern."""
    if "action=query&list=search" in url:
        return MOCK_SEARCH_RESPONSE
    elif "action=query&prop=extracts" in url:
        return MOCK_EXTRACTS_RESPONSE
    elif "/page/summary/" in url:
        return MOCK_SUMMARY_RESPONSE
    return None


# ── Tests ──

class TestSearchDefinitions:
    """Tests for search_definitions()."""

    @patch.object(wikipedia_service, "_wiki_request", side_effect=_mock_wiki_request)
    def test_returns_definitions(self, mock_req):
        results = wikipedia_service.search_definitions("SQL", lang="en")
        assert len(results) == 2
        assert results[0]["title"] == "SQL"
        assert results[1]["title"] == "ANSI SQL"
        assert "SQL" in results[0]["extract"]

    @patch.object(wikipedia_service, "_wiki_request", side_effect=_mock_wiki_request)
    def test_includes_source_and_url(self, mock_req):
        results = wikipedia_service.search_definitions("SQL", lang="en")
        assert results[0]["source"] == "Wikipedia (EN)"
        assert results[0]["url"] == "https://en.wikipedia.org/wiki/SQL"

    @patch.object(wikipedia_service, "_wiki_request", side_effect=_mock_wiki_request)
    def test_uses_language_subdomain(self, mock_req):
        wikipedia_service.search_definitions("SQL", lang="fr")
        # Verify the first call (search) used the French subdomain
        first_call_url = mock_req.call_args_list[0][0][0]
        assert "fr.wikipedia.org" in first_call_url

    @patch.object(wikipedia_service, "_wiki_request", return_value=None)
    def test_returns_empty_on_network_error(self, mock_req):
        results = wikipedia_service.search_definitions("SQL", lang="en")
        assert results == []

    @patch.object(wikipedia_service, "_wiki_request", return_value={"query": {"search": []}})
    def test_returns_empty_when_no_results(self, mock_req):
        results = wikipedia_service.search_definitions("xyznonexistent123", lang="en")
        assert results == []

    @patch.object(wikipedia_service, "_wiki_request", side_effect=_mock_wiki_request)
    def test_respects_limit(self, mock_req):
        results = wikipedia_service.search_definitions("SQL", lang="en", limit=1)
        # The mock returns 2 results from search, but both have extracts
        # limit controls the search request parameter
        first_call_url = mock_req.call_args_list[0][0][0]
        assert "srlimit=1" in first_call_url


class TestGetPageSummary:
    """Tests for get_page_summary()."""

    @patch.object(wikipedia_service, "_wiki_request", return_value=MOCK_SUMMARY_RESPONSE)
    def test_returns_summary(self, mock_req):
        result = wikipedia_service.get_page_summary("SQL", lang="en")
        assert result is not None
        assert result["title"] == "SQL"
        assert "SQL" in result["extract"]
        assert result["source"] == "Wikipedia (EN)"

    @patch.object(wikipedia_service, "_wiki_request", return_value=None)
    def test_returns_none_on_error(self, mock_req):
        result = wikipedia_service.get_page_summary("SQL", lang="en")
        assert result is None

    @patch.object(wikipedia_service, "_wiki_request", return_value={"extract": "x"})
    def test_returns_none_for_short_extract(self, mock_req):
        result = wikipedia_service.get_page_summary("SQL", lang="en")
        assert result is None


class TestCleanHtml:
    """Tests for _clean_html()."""

    def test_strips_tags(self):
        assert wikipedia_service._clean_html("<b>bold</b> text") == "bold text"

    def test_decodes_entities(self):
        assert wikipedia_service._clean_html("a &amp; b") == "a & b"

    def test_collapses_whitespace(self):
        assert wikipedia_service._clean_html("a   b\n\nc") == "a b c"


class TestLangMap:
    """Tests for language mapping."""

    def test_all_strada_langs_mapped(self):
        strada_langs = ("en", "fr", "nl", "de", "es", "it", "pt")
        for lang in strada_langs:
            assert lang in wikipedia_service.WIKI_LANG_MAP

    def test_unknown_lang_defaults_to_en(self):
        results_url_would_use = wikipedia_service.WIKI_LANG_MAP.get("xx", "en")
        assert results_url_would_use == "en"
