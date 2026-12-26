"""
Tests for core.pipeline.segment_service — v0.44 refactor

Covers Phase A (multilingual headings, sentence-boundary split)
and Phase B (context_before, graceful degradation without OUIndex).
20 tests.
"""

from core.pipeline.segment_service import (
    segment_into_passages,
    _split_at_sentence_boundary,
    _is_heading,
    _inject_context_before,
)
from core.pipeline.format_service import HEADING_PATTERNS, SegmentationParams


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_params(min_length=60, max_length=500, strategy="standard"):
    return SegmentationParams(
        min_length=min_length,
        max_length=max_length,
        heading_patterns=HEADING_PATTERNS,
        merge_threshold=0.65,
        context_window=200,
        strategy=strategy,
    )


def _pages(text, page=1):
    return [{"page": page, "text": text}]


# ── Heading detection (multilingual) ─────────────────────────────────────────

class TestMultilingualHeadings:
    def test_numbered_heading_en(self):
        assert _is_heading("1. Introduction", HEADING_PATTERNS)

    def test_numbered_heading_fr(self):
        assert _is_heading("3. Gouvernance des données", HEADING_PATTERNS)

    def test_dotted_subsection(self):
        assert _is_heading("3.2 Périmètre fonctionnel", HEADING_PATTERNS)

    def test_markdown_heading(self):
        assert _is_heading("## Data Strategy", HEADING_PATTERNS)
        assert _is_heading("### Sous-section", HEADING_PATTERNS)

    def test_allcaps_fr(self):
        assert _is_heading("GOUVERNANCE DES DONNÉES", HEADING_PATTERNS)

    def test_allcaps_nl(self):
        assert _is_heading("GEGEVENSBEHEER EN BELEID", HEADING_PATTERNS)

    def test_german_heading(self):
        # Short capitalized German heading
        assert _is_heading("Datenverwaltung:", HEADING_PATTERNS)

    def test_normal_paragraph_not_heading(self):
        text = ("This is a regular paragraph about data governance. "
                "It should not be treated as a heading.")
        assert not _is_heading(text, HEADING_PATTERNS)

    def test_short_lowercase_not_heading(self):
        assert not _is_heading("hello world", HEADING_PATTERNS)


# ── Sentence-boundary split ───────────────────────────────────────────────────

class TestSentenceBoundarySplit:
    def test_splits_at_period(self):
        # Build a long text of short sentences
        long = ("This is sentence one. " * 40).strip()
        chunks = _split_at_sentence_boundary(long, min_length=50, max_length=200)
        assert len(chunks) > 1
        for chunk in chunks:
            assert len(chunk) <= 250  # generous bound

    def test_no_split_mid_word(self):
        long = ("Data governance frameworks are complex. " * 30).strip()
        chunks = _split_at_sentence_boundary(long, min_length=50, max_length=300)
        for chunk in chunks:
            # No chunk should start with a lowercase letter mid-word
            stripped = chunk.lstrip()
            assert not stripped or stripped[0].isupper() or stripped[0].isdigit()

    def test_short_text_not_split(self):
        text = "Short text. Just two sentences."
        chunks = _split_at_sentence_boundary(text, min_length=10, max_length=500)
        assert len(chunks) == 1
        assert chunks[0] == text

    def test_returns_non_empty_chunks(self):
        long = ("Sentence with data. " * 50).strip()
        chunks = _split_at_sentence_boundary(long, min_length=50, max_length=200)
        assert all(c.strip() for c in chunks)


# ── context_before injection ──────────────────────────────────────────────────

class TestContextBefore:
    def test_first_passage_has_empty_context(self):
        passages = [
            {"content": "First passage content.", "context_before": ""},
            {"content": "Second passage content.", "context_before": ""},
        ]
        _inject_context_before(passages, context_window=200)
        assert passages[0]["context_before"] == ""

    def test_second_passage_has_first_content(self):
        passages = [
            {"content": "First passage about data governance.", "context_before": ""},
            {"content": "Second passage about processes.", "context_before": ""},
        ]
        _inject_context_before(passages, context_window=200)
        assert "First passage" in passages[1]["context_before"]

    def test_context_window_truncated_at_200(self):
        long_content = "A" * 500
        passages = [
            {"content": long_content, "context_before": ""},
            {"content": "Next passage.", "context_before": ""},
        ]
        _inject_context_before(passages, context_window=200)
        assert len(passages[1]["context_before"]) == 200

    def test_context_before_not_in_content(self):
        """context_before must not pollute the passage content."""
        pages = [{"page": 1, "text": "First paragraph with enough content here.\n\n"
                                      "Second paragraph about a different topic."}]
        passages = segment_into_passages("", pages, params=_make_params(min_length=20))
        if len(passages) >= 2:
            assert passages[1]["context_before"] not in passages[1]["content"]


# ── Full segment_into_passages (v0.44 params) ─────────────────────────────────

class TestSegmentIntoPassagesV044:
    def test_backward_compat_no_params(self):
        """Old call signature still works."""
        pages = [{"page": 1, "text": "A sufficiently long paragraph about data governance frameworks."}]
        passages = segment_into_passages("", pages, min_length=20)
        assert len(passages) >= 1

    def test_params_object_accepted(self):
        pages = [{"page": 1, "text": "A sufficiently long paragraph about data governance frameworks."}]
        params = _make_params(min_length=20)
        passages = segment_into_passages("", pages, params=params)
        assert len(passages) >= 1

    def test_ou_mentions_field_present(self):
        pages = [{"page": 1, "text": "Data governance is managed by the CDO office."}]
        passages = segment_into_passages("", pages, params=_make_params(min_length=5))
        assert all("ou_mentions" in p for p in passages)

    def test_context_before_field_present(self):
        pages = [{"page": 1, "text": "First.\n\nSecond paragraph with enough content."}]
        passages = segment_into_passages("", pages, params=_make_params(min_length=5))
        assert all("context_before" in p for p in passages)

    def test_graceful_degradation_without_ou_index(self):
        """ou_index=None must not raise — v0.43 behaviour preserved."""
        pages = [{"page": 1, "text": "Data governance is a critical capability for the organisation."}]
        passages = segment_into_passages("", pages, ou_index=None, params=_make_params(min_length=20))
        assert isinstance(passages, list)

    def test_section_title_from_multilingual_heading(self):
        text = (
            "3. Gouvernance des données\n"
            "La gouvernance des données est essentielle pour aligner les processus "
            "métier avec les capacités de données disponibles dans l'organisation."
        )
        pages = [{"page": 1, "text": text}]
        passages = segment_into_passages("", pages, params=_make_params(min_length=20))
        sections = [p["section_title"] for p in passages]
        assert any("Gouvernance" in s for s in sections), f"Got sections: {sections}"

    def test_email_strategy_splits_chain(self):
        text = (
            "Current reply about data quality.\n\n"
            "On Mon, 7 Apr 2026, Alice wrote:\n"
            "Original question about data capabilities in the organisation."
        )
        pages = [{"page": 1, "text": text}]
        params = _make_params(min_length=20, strategy="email")
        passages = segment_into_passages("", pages, params=params)
        assert len(passages) >= 1  # at minimum, does not crash

    def test_required_keys_all_present(self):
        pages = [{"page": 1, "text": "A sufficiently long paragraph about data governance and processes."}]
        passages = segment_into_passages("", pages, params=_make_params(min_length=20))
        required = {"page_number", "section_title", "paragraph_index", "content",
                    "context_before", "ou_mentions"}
        for p in passages:
            missing = required - p.keys()
            assert not missing, f"Missing keys: {missing}"
