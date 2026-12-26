"""
Tests for core.pipeline.extract_service

Tests are fully offline — no API calls, no DB, no filesystem.
"""

from core.pipeline.extract_service import (
    compute_text_fingerprint,
    check_similarity,
)


class TestComputeTextFingerprint:
    def test_basic_normalization(self):
        fp = compute_text_fingerprint("  Hello   World  ")
        assert fp == "hello world"

    def test_whitespace_collapsed(self):
        fp = compute_text_fingerprint("line1\n\nline2\tword")
        assert "\n" not in fp
        assert "\t" not in fp
        assert "  " not in fp

    def test_lowercase(self):
        fp = compute_text_fingerprint("UPPER CASE TEXT")
        assert fp == fp.lower()

    def test_truncation(self):
        long_text = "x" * 5000
        fp = compute_text_fingerprint(long_text, length=100)
        assert len(fp) <= 100

    def test_empty_string(self):
        assert compute_text_fingerprint("") == ""

    def test_only_whitespace(self):
        assert compute_text_fingerprint("   \n\t  ") == ""


class TestCheckSimilarity:
    def test_identical_texts_are_duplicates(self):
        text = "This is a document about data management governance."
        result = check_similarity(text, text)
        assert result["is_duplicate"] is True
        assert result["similarity"] == 1.0

    def test_completely_different_texts_not_duplicates(self):
        a = "Data governance framework for enterprise management."
        b = "The quick brown fox jumps over the lazy dog."
        result = check_similarity(a, b)
        assert result["is_duplicate"] is False
        assert result["similarity"] < 0.85

    def test_similarity_in_0_1_range(self):
        result = check_similarity("hello world", "hello earth")
        assert 0.0 <= result["similarity"] <= 1.0

    def test_custom_threshold(self):
        a = "The data quality report covers Q3 2024 findings."
        b = "The data quality report covers Q4 2024 findings."
        # High similarity, but not 100%
        result_strict = check_similarity(a, b, threshold=0.99)
        result_loose  = check_similarity(a, b, threshold=0.50)
        # With loose threshold it should be a duplicate; with very strict it may not be
        assert result_loose["is_duplicate"] is True

    def test_similarity_is_rounded(self):
        result = check_similarity("abc def", "abc xyz")
        # similarity should be a float with at most 3 decimal places
        assert result["similarity"] == round(result["similarity"], 3)

    def test_returns_dict_with_required_keys(self):
        result = check_similarity("foo", "bar")
        assert "is_duplicate" in result
        assert "similarity"   in result
        assert isinstance(result["is_duplicate"], bool)
        assert isinstance(result["similarity"],   float)
