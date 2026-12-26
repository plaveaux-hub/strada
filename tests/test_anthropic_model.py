"""The Anthropic model is a setting; recent models get a payload they accept and an answer callers can read."""
import httpx
import pytest

from core.pipeline import _anthropic as llm


@pytest.fixture(autouse=True)
def cloud(monkeypatch):
    monkeypatch.setenv("STRADA_LLM_BACKEND", "anthropic")
    monkeypatch.setattr(llm, "_REFUSED_FIELDS", {})


def _api(monkeypatch, *answers):
    sent, queue = [], list(answers)

    def post(url, headers=None, json=None, timeout=None):
        sent.append(json)
        status, body = queue.pop(0)
        return httpx.Response(status, json=body, request=httpx.Request("POST", url))
    monkeypatch.setattr(llm.httpx, "post", post)
    return sent


OK = (200, {"content": [{"type": "thinking", "thinking": "", "signature": "x"}, {"type": "text", "text": "answer"}], "usage": {}})
ASK = {"model": "llama3", "max_tokens": 1000, "messages": [{"role": "user", "content": "q"}]}


def test_the_setting_decides_the_model_whatever_the_caller_wrote(monkeypatch, in_memory_db):
    from core.models import set_setting
    set_setting(in_memory_db, "llm.anthropic_model", "claude-haiku-5-5", None)
    in_memory_db.flush()
    assert llm.active_model(llm._get_backend_config(in_memory_db)) == "claude-haiku-5-5"
    monkeypatch.setenv("STRADA_ANTHROPIC_MODEL", "claude-opus-5-6")                 # the environment wins
    sent = _api(monkeypatch, OK)
    llm.llm_call(ASK, api_key="k")
    assert sent[0]["model"] == "claude-opus-5-6"


def test_recent_model_no_sampling_room_to_think_and_text_first(monkeypatch):
    monkeypatch.setenv("STRADA_ANTHROPIC_MODEL", "claude-sonnet-5-6")
    sent = _api(monkeypatch, OK)
    token = llm.REPLAY_GREEDY.set(True)
    try:
        out = llm.llm_call(ASK, api_key="k")
    finally:
        llm.REPLAY_GREEDY.reset(token)
    assert out["content"][0]["text"] == "answer"
    assert "temperature" not in sent[0] and sent[0]["output_config"] == {"effort": "low"} and sent[0]["max_tokens"] > 6000


@pytest.mark.parametrize("model", ["claude-sonnet-4-6", "claude-haiku-4-5-20251001", "claude-opus-4-20250514"])
def test_classic_model_keeps_the_payload_as_written(monkeypatch, model):
    monkeypatch.setenv("STRADA_ANTHROPIC_MODEL", model)
    sent = _api(monkeypatch, OK)
    llm.llm_call({**ASK, "temperature": 0}, api_key="k")
    assert sent[0] == {**ASK, "model": model, "temperature": 0}


def test_an_optional_field_the_model_refuses_is_dropped_and_remembered(monkeypatch):
    monkeypatch.setenv("STRADA_ANTHROPIC_MODEL", "claude-next-9")
    sent = _api(monkeypatch, (400, {"error": {"message": "output_config.effort is not supported"}}), OK, OK)
    assert llm.llm_call(ASK, api_key="k")["content"][0]["text"] == "answer"
    llm.llm_call(ASK, api_key="k")
    assert ["output_config" in s for s in sent] == [True, False, False]


def test_a_retired_model_is_said_plainly(monkeypatch, in_memory_db):
    monkeypatch.setenv("STRADA_ANTHROPIC_MODEL", "claude-sonnet-4-5")
    _api(monkeypatch, (404, {"error": {"type": "not_found_error"}}))
    assert "claude-sonnet-4-5" in llm.check_backend_ready(in_memory_db, "k")


def test_answer_without_text_is_empty_not_an_error():
    assert llm._text_only({"content": [], "stop_reason": "refusal"})["content"][0]["text"] == ""


def test_the_list_of_models_reads_the_api_and_explains_a_bad_key(monkeypatch):
    def get(status, body):
        monkeypatch.setattr(llm.httpx, "get", lambda url, **k: httpx.Response(status, json=body, request=httpx.Request("GET", url)))
    get(200, {"data": [{"id": "claude-a", "display_name": "A"}]})
    assert llm.list_anthropic_models("k") == [{"id": "claude-a", "name": "A"}]
    get(401, {})
    for key in ("k", ""):
        with pytest.raises(ValueError, match="API key"):
            llm.list_anthropic_models(key)
