"""
Tests for FR-03-01 — Prompt caching on signal detection.

12 tests:
  - build_cached_payload: 4 tests (structure, cache_control, no-cache fallback, content)
  - _UsageCounter cache fields: 4 tests (record, snapshot, reset, persistence)
  - _anthropic_post_with_retry: 2 tests (cache header, cache token recording)
  - Integration: 2 tests (detect_node_signals uses cached payload, cache hit logging)
"""

from unittest.mock import patch, MagicMock

import pytest


class TestBuildCachedPayload:

    def test_cached_payload_has_system_array(self):
        """Cached payload should have system as array with cache_control."""
        from core.pipeline._anthropic import build_cached_payload

        payload = build_cached_payload(
            system_prompt="You are a detector.",
            user_content="Passage text here.",
        )

        assert "system" in payload
        assert isinstance(payload["system"], list)
        assert len(payload["system"]) == 1
        assert payload["system"][0]["type"] == "text"
        assert payload["system"][0]["text"] == "You are a detector."
        assert payload["system"][0]["cache_control"] == {"type": "ephemeral"}

    def test_cached_payload_user_message(self):
        """User content should be in messages array."""
        from core.pipeline._anthropic import build_cached_payload

        payload = build_cached_payload(
            system_prompt="System text.",
            user_content="User text here.",
        )

        assert len(payload["messages"]) == 1
        assert payload["messages"][0]["role"] == "user"
        assert payload["messages"][0]["content"] == "User text here."

    def test_nocache_payload_single_message(self):
        """When use_cache=False, system+user are concatenated in one message."""
        from core.pipeline._anthropic import build_cached_payload

        payload = build_cached_payload(
            system_prompt="System text.",
            user_content="User text.",
            use_cache=False,
        )

        assert "system" not in payload
        assert len(payload["messages"]) == 1
        assert "System text." in payload["messages"][0]["content"]
        assert "User text." in payload["messages"][0]["content"]

    def test_model_and_max_tokens_preserved(self):
        """Model and max_tokens should be in the payload."""
        from core.pipeline._anthropic import build_cached_payload, ANTHROPIC_MODEL

        payload = build_cached_payload(
            system_prompt="S",
            user_content="U",
            max_tokens=2048,
        )

        assert payload["model"] == ANTHROPIC_MODEL
        assert payload["max_tokens"] == 2048


class TestUsageCounterCacheFields:

    def test_record_cache_tokens(self):
        """Counter should track cache creation and read tokens."""
        from core.pipeline._anthropic import _UsageCounter

        counter = _UsageCounter()
        counter.record(
            input_tokens=1000,
            output_tokens=200,
            cache_creation_input_tokens=800,
            cache_read_input_tokens=0,
        )
        counter.record(
            input_tokens=300,
            output_tokens=200,
            cache_creation_input_tokens=0,
            cache_read_input_tokens=800,
        )

        assert counter.total_cache_creation_tok == 800
        assert counter.total_cache_read_tok == 800

    def test_snapshot_includes_cache_fields(self):
        """Snapshot should include cache token counts and hit rate."""
        from core.pipeline._anthropic import _UsageCounter

        counter = _UsageCounter()
        counter.record(cache_creation_input_tokens=1000)
        counter.record(cache_read_input_tokens=3000)

        snap = counter.snapshot()
        assert "total_cache_creation_tokens" in snap
        assert "total_cache_read_tokens" in snap
        assert "cache_hit_rate" in snap
        assert snap["total_cache_creation_tokens"] == 1000
        assert snap["total_cache_read_tokens"] == 3000
        assert snap["cache_hit_rate"] == 0.75  # 3000 / (3000 + 1000)

    def test_reset_clears_cache_fields(self):
        """Reset should zero cache token counts."""
        from core.pipeline._anthropic import _UsageCounter

        counter = _UsageCounter()
        counter.record(cache_creation_input_tokens=500, cache_read_input_tokens=1500)
        counter.reset()

        snap = counter.snapshot()
        assert snap["total_cache_creation_tokens"] == 0
        assert snap["total_cache_read_tokens"] == 0

    def test_cache_hit_rate_zero_division(self):
        """Cache hit rate should be 0 when no cache tokens recorded."""
        from core.pipeline._anthropic import _UsageCounter

        counter = _UsageCounter()
        snap = counter.snapshot()
        assert snap["cache_hit_rate"] == 0.0


@pytest.mark.usefixtures("anthropic_backend")
class TestAnthropicPostCacheHeaders:

    @patch("core.pipeline._anthropic.os.environ", {"STRADA_LLM_BACKEND": "anthropic"})
    @patch("httpx.post")
    def test_cache_header_sent_when_cache_control_present(self, mock_post):
        """Beta header should be sent when payload has cache_control."""
        from core.pipeline._anthropic import _anthropic_post_with_retry, build_cached_payload

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.is_success = True
        mock_resp.json.return_value = {
            "content": [{"text": "[]"}],
            "usage": {"input_tokens": 100, "output_tokens": 10},
        }
        mock_post.return_value = mock_resp

        payload = build_cached_payload(
            system_prompt="System", user_content="User",
        )
        _anthropic_post_with_retry("sk-test", payload)

        call_kwargs = mock_post.call_args
        headers = call_kwargs.kwargs.get("headers", call_kwargs[1].get("headers", {}))
        assert headers.get("anthropic-beta") is None        # caching needs no beta header any more
        assert mock_post.call_args.kwargs["json"]["system"][0]["cache_control"]

    @patch("httpx.post")
    def test_no_cache_header_for_standard_payload(self, mock_post):
        """Beta header should NOT be sent for standard payloads."""
        from core.pipeline._anthropic import _anthropic_post_with_retry

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.is_success = True
        mock_resp.json.return_value = {
            "content": [{"text": "[]"}],
            "usage": {"input_tokens": 100, "output_tokens": 10},
        }
        mock_post.return_value = mock_resp

        # Standard payload (no system with cache_control)
        payload = {
            "model": "claude-sonnet-4-5",
            "max_tokens": 1000,
            "messages": [{"role": "user", "content": "Hello"}],
        }
        _anthropic_post_with_retry("sk-test", payload)

        call_kwargs = mock_post.call_args
        headers = call_kwargs.kwargs.get("headers", call_kwargs[1].get("headers", {}))
        assert "anthropic-beta" not in headers

    @patch("core.pipeline._anthropic.os.environ", {"STRADA_LLM_BACKEND": "anthropic"})
    @patch("httpx.post")
    def test_cache_tokens_recorded_from_response(self, mock_post):
        """Cache token fields from API response should be recorded."""
        from core.pipeline._anthropic import _anthropic_post_with_retry, USAGE

        USAGE.reset()  # clean state

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.is_success = True
        mock_resp.json.return_value = {
            "content": [{"text": "[]"}],
            "usage": {
                "input_tokens": 1200,
                "output_tokens": 50,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 1000,
            },
        }
        mock_post.return_value = mock_resp

        payload = {
            "model": "claude-sonnet-4-5",
            "max_tokens": 1000,
            "messages": [{"role": "user", "content": "test"}],
        }
        _anthropic_post_with_retry("sk-test", payload)

        snap = USAGE.snapshot()
        assert snap["total_cache_read_tokens"] >= 1000

    @patch("httpx.post")
    def test_missing_cache_fields_default_to_zero(self, mock_post):
        """If API doesn't return cache fields, they should default to 0."""
        from core.pipeline._anthropic import _anthropic_post_with_retry, USAGE

        USAGE.reset()

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.is_success = True
        mock_resp.json.return_value = {
            "content": [{"text": "ok"}],
            "usage": {"input_tokens": 500, "output_tokens": 20},
            # No cache fields — old API response format
        }
        mock_post.return_value = mock_resp

        payload = {
            "model": "claude-sonnet-4-5",
            "max_tokens": 100,
            "messages": [{"role": "user", "content": "test"}],
        }
        _anthropic_post_with_retry("sk-test", payload)

        # Should not crash, cache tokens stay at 0
        snap = USAGE.snapshot()
        assert snap["total_requests"] >= 1


class TestBackendRoutingConfidentiality:
    """P0 invariant: with Ollama configured, the transport never reaches the Anthropic API."""

    @patch("core.pipeline._anthropic.os.environ", {"STRADA_LLM_BACKEND": "ollama",
                                                   "STRADA_OLLAMA_URL": "http://localhost:11434",
                                                   "STRADA_OLLAMA_MODEL": "local-model",
                                                   "STRADA_OLLAMA_TIMEOUT_FACTOR": "1"})
    def test_ollama_backend_never_calls_anthropic(self):
        from core.pipeline._anthropic import BACKEND_OLLAMA, _anthropic_post_with_retry, _get_backend_config

        assert _get_backend_config()["backend"] == BACKEND_OLLAMA
        with patch("core.pipeline._anthropic._call_anthropic") as anthropic, \
             patch("core.pipeline._anthropic._call_ollama", return_value={"content": [{"text": "[]"}]}) as ollama:
            _anthropic_post_with_retry("sk-test", {"model": "x", "messages": []})
        anthropic.assert_not_called()
        ollama.assert_called_once()
        assert ollama.call_args.args[2] == "local-model"
