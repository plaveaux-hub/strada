"""Tests for packages.core.utils.helpers."""

from packages.core.utils.helpers import safe_json_loads, slugify, truncate, now_utc


class TestSafeJsonLoads:
    def test_valid_json(self):
        assert safe_json_loads('["a", "b"]') == ["a", "b"]

    def test_valid_json_object(self):
        assert safe_json_loads('{"key": "val"}') == {"key": "val"}

    def test_none_returns_default(self):
        assert safe_json_loads(None) == []

    def test_empty_string_returns_default(self):
        assert safe_json_loads("") == []

    def test_invalid_json_returns_default(self):
        assert safe_json_loads("not json") == []

    def test_custom_default(self):
        assert safe_json_loads(None, default={}) == {}

    def test_custom_default_on_error(self):
        assert safe_json_loads("broken", default="fallback") == "fallback"


class TestSlugify:
    def test_basic(self):
        assert slugify("Hello World") == "hello-world"

    def test_special_characters(self):
        assert slugify("Data Quality & Governance!") == "data-quality-governance"

    def test_unicode(self):
        assert slugify("Données stratégiques") == "donnees-strategiques"

    def test_max_length(self):
        result = slugify("a" * 300, max_length=50)
        assert len(result) == 50

    def test_empty(self):
        assert slugify("") == ""


class TestTruncate:
    def test_short_text_unchanged(self):
        assert truncate("hello", 10) == "hello"

    def test_long_text_truncated(self):
        result = truncate("a" * 200, 100)
        assert len(result) == 100
        assert result.endswith("…")

    def test_none_returns_empty(self):
        assert truncate(None) == ""

    def test_custom_suffix(self):
        result = truncate("a" * 20, 10, suffix="...")
        assert result.endswith("...")


class TestNowUtc:
    def test_returns_datetime(self):
        from datetime import datetime
        result = now_utc()
        assert isinstance(result, datetime)
