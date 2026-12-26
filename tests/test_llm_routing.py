"""Invariant 2: every LLM call is routed by the active backend; a local backend never reaches the cloud."""
import pytest

from core.pipeline import _anthropic as llm

PAYLOAD = {"model": "x", "max_tokens": 10, "messages": [{"role": "user", "content": "confidential corpus text"}]}


@pytest.fixture()
def spies(monkeypatch):
    seen = {"ollama": [], "anthropic": []}
    monkeypatch.setattr(llm, "_call_ollama", lambda payload, url, model, timeout: seen["ollama"].append((url, model)) or {"content": [{"text": "ok"}]})
    monkeypatch.setattr(llm, "_call_anthropic", lambda *a, **k: seen["anthropic"].append(a) or {"content": [{"text": "ok"}]})
    return seen


@pytest.mark.parametrize("with_db", [False, True])
def test_ollama_backend_gets_the_configured_url_and_model_and_nothing_goes_to_the_cloud(monkeypatch, spies, with_db):
    monkeypatch.setenv("STRADA_LLM_BACKEND", "ollama")
    monkeypatch.setenv("STRADA_OLLAMA_URL", "http://gpu-box:11434")
    monkeypatch.setenv("STRADA_OLLAMA_MODEL", "qwen3:8b")
    llm.llm_call(PAYLOAD, api_key="sk-should-not-be-used", db=object() if with_db else None)
    assert spies["ollama"] == [("http://gpu-box:11434", "qwen3:8b")] and spies["anthropic"] == []


def test_anthropic_backend_uses_the_cloud_call(monkeypatch, spies):
    monkeypatch.setenv("STRADA_LLM_BACKEND", "anthropic")
    llm.llm_call(PAYLOAD, api_key="sk-test")
    assert len(spies["anthropic"]) == 1 and spies["ollama"] == []


def test_mock_backend_calls_nobody(monkeypatch, spies):
    monkeypatch.setenv("STRADA_LLM_BACKEND", "mock")
    out = llm.llm_call(PAYLOAD)
    assert out.get("content") and spies == {"ollama": [], "anthropic": []}


# ── Ollama: thinking and loops (UAT, 17 November 2026: "token repeat limit reached") ──

class _Resp:
    def __init__(self, status, body):
        self.status_code, self._body = status, body
        self.text = body if isinstance(body, str) else ""
        self.is_success = status < 400

    def json(self):
        return self._body

    def raise_for_status(self):
        import httpx
        raise httpx.HTTPStatusError("err", request=None, response=None)


def _ollama(monkeypatch, responses, think="auto", json_mode=True):
    from packages.settings.services import llm_tuning_service as tuning
    vals = dict(tuning.DEFAULTS, think=think, json_mode=json_mode)
    monkeypatch.setattr(tuning, "effective", lambda db, model: vals)
    sent = []

    def fake_post(url, json=None, timeout=None):
        import copy
        sent.append(copy.deepcopy(json))
        return responses.pop(0)

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    return sent


def test_auto_thinking_is_off_for_json_extraction(monkeypatch):
    sent = _ollama(monkeypatch, [_Resp(200, {"message": {"content": "{}"}})])
    llm._call_ollama(PAYLOAD, "http://x", "qwen3-strada", 10)
    assert sent[0]["think"] is False and sent[0]["format"] == "json"
    sent = _ollama(monkeypatch, [_Resp(200, {"message": {"content": "{}"}})], think="on")
    llm._call_ollama(PAYLOAD, "http://x", "qwen3-strada", 10)
    assert sent[0]["think"] is True
    sent = _ollama(monkeypatch, [_Resp(200, {"message": {"content": "{}"}})])
    llm._call_ollama(PAYLOAD, "http://x", "llama3.1:8b", 10)
    assert "think" not in sent[0]                       # not a reasoning model: nothing sent


def test_a_looping_generation_is_retried_once_with_safer_settings(monkeypatch):
    loop = '{"error":"prediction aborted, token repeat limit reached"}'
    sent = _ollama(monkeypatch, [_Resp(500, loop), _Resp(200, {"message": {"content": '{"ok": 1}'}})], think="on")
    out = llm._call_ollama(PAYLOAD, "http://x", "qwen3-strada", 10)
    assert out["content"][0]["text"] == '{"ok": 1}' and len(sent) == 2
    assert sent[0]["think"] is True and sent[1]["think"] is False
    assert sent[1]["options"]["repeat_penalty"] >= 1.15 and sent[1]["options"]["temperature"] >= 0.4

    import httpx
    sent = _ollama(monkeypatch, [_Resp(500, loop), _Resp(500, loop)])
    with pytest.raises(httpx.HTTPStatusError):
        llm._call_ollama(PAYLOAD, "http://x", "qwen3-strada", 10)
    assert len(sent) == 2                                # one retry, not a loop of retries
    sent = _ollama(monkeypatch, [_Resp(500, '{"error":"model not found"}')])
    with pytest.raises(httpx.HTTPStatusError):
        llm._call_ollama(PAYLOAD, "http://x", "qwen3-strada", 10)
    assert len(sent) == 1                                # other errors are not retried
