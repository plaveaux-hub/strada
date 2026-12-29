"""When STRADA is not sure which AI engine to use, nothing leaves: it stops, says why, and never picks one itself.

Before 28 Dec 2026 an unreadable setting or an unknown name fell through to the Anthropic API.
No test here reaches a network: httpx.post is replaced and must stay unused.
"""
import pytest

from core.pipeline import _anthropic as llm

PAYLOAD = {"model": "x", "max_tokens": 10, "messages": [{"role": "user", "content": "confidential corpus text"}]}


@pytest.fixture()
def wire(monkeypatch):
    """Every outgoing request, recorded instead of sent."""
    sent = []

    def record(*args, **kwargs):
        sent.append(args)
        raise AssertionError("a request left STRADA")
    for verb in ("post", "get", "request"):
        monkeypatch.setattr(llm.httpx, verb, record)
    monkeypatch.delenv("STRADA_LLM_BACKEND", raising=False)
    return sent


@pytest.fixture()
def settings(monkeypatch, in_memory_db):
    """The dispatcher opens its own session: give it this test's database."""
    import core.database
    monkeypatch.setattr(core.database, "SessionLocal", lambda: in_memory_db)
    monkeypatch.setattr(in_memory_db, "close", lambda: None)

    def choose(value):
        from core.models import set_setting
        set_setting(in_memory_db, "llm.backend", value, None)
        in_memory_db.flush()
    return choose


def _unreadable(monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("database is unreadable")
    monkeypatch.setattr("core.models.get_setting", broken)


def _refused(wire, match):
    with pytest.raises(llm.LLMBackendUnavailable, match=match) as err:
        llm.llm_call(PAYLOAD, api_key="k")
    assert wire == [] and "nothing was sent" in str(err.value)
    return str(err.value)


@pytest.mark.parametrize("name", ["vllm", "openai", "anthropic-eu", "olama"])
def test_an_unknown_name_in_the_environment_stops_the_call(monkeypatch, wire, settings, name):
    settings("ollama")                                # not used either: the environment was meant to decide
    monkeypatch.setenv("STRADA_LLM_BACKEND", name)
    assert name in _refused(wire, "STRADA_LLM_BACKEND")


def test_an_unknown_name_in_the_settings_stops_the_call(wire, settings):
    settings("vllm")
    _refused(wire, "Settings")


def test_a_missing_or_empty_setting_stops_the_call(wire, settings):
    _refused(wire, "No AI engine is chosen")
    settings("  ")
    _refused(wire, "No AI engine is chosen")


def test_an_unreadable_setting_stops_the_call(monkeypatch, wire):
    _unreadable(monkeypatch)
    _refused(wire, "cannot read")


def test_a_value_that_is_not_a_plain_name_is_not_repeated(monkeypatch, wire):
    monkeypatch.setenv("STRADA_LLM_BACKEND", "sk-ant-pasted-by-mistake-0123456789")
    assert "sk-ant" not in _refused(wire, "STRADA_LLM_BACKEND")


def test_the_low_level_entry_and_the_readiness_probe_stop_too(monkeypatch, wire, in_memory_db):
    monkeypatch.setenv("STRADA_LLM_BACKEND", "vllm")
    with pytest.raises(llm.LLMBackendUnavailable):
        llm._anthropic_post_with_retry("k", PAYLOAD)
    assert "vllm" in llm.check_backend_ready(in_memory_db, "k")
    assert "vllm" in llm.unavailable_reason(in_memory_db, "k")
    assert wire == []


@pytest.mark.parametrize("where", ["env", "setting"])
def test_an_explicit_choice_keeps_working(monkeypatch, wire, settings, where):
    seen = []
    monkeypatch.setattr(llm, "_call_anthropic", lambda *a, **k: seen.append("anthropic") or {"content": []})
    monkeypatch.setattr(llm, "_call_ollama", lambda *a, **k: seen.append("ollama") or {"content": []})
    for name in ("anthropic", "ollama", "Anthropic "):
        monkeypatch.setenv("STRADA_LLM_BACKEND", name) if where == "env" else settings(name)
        llm.llm_call(PAYLOAD, api_key="k")
    assert seen == ["anthropic", "ollama", "anthropic"]


def test_only_anthropic_needs_a_key(monkeypatch, in_memory_db):
    for name, blocked in (("anthropic", True), ("ollama", False), ("mock", False)):
        monkeypatch.setenv("STRADA_LLM_BACKEND", name)
        assert bool(llm.unavailable_reason(in_memory_db, "")) is blocked


# ── The user reads why ──

def test_the_reason_replaces_the_error_reference():
    from core.errors import internal_error_ref
    assert internal_error_ref(llm.LLMBackendUnavailable("No AI engine is chosen")) == "No AI engine is chosen"
    assert "reference" in internal_error_ref(RuntimeError("secret path"))


def test_a_run_does_not_finish_empty_when_the_engine_is_lost_midway(monkeypatch, wire):
    """These calls answer 'nothing found' to any other error: an uncertain engine must not look like an empty document."""
    from types import SimpleNamespace as NS
    from core.pipeline import score_service, signal_service
    monkeypatch.setenv("STRADA_LLM_BACKEND", "vllm")
    passage = NS(id=1, content="text", page_number=1)
    with pytest.raises(llm.LLMBackendUnavailable):
        score_service.extract_evidence_for_passage(passage, NS(title="t", filename="f"), {}, "k")
    with pytest.raises(llm.LLMBackendUnavailable):
        signal_service.classify_chunk_metadata([passage], api_key="k")
    assert wire == []


def test_a_project_is_never_pinned_to_an_uncertain_engine(monkeypatch, in_memory_db):
    from packages.settings.services import model_pin_service as pins
    monkeypatch.setenv("STRADA_LLM_BACKEND", "vllm")
    assert pins.current_llm(in_memory_db)["backend"] == ""
    with pytest.raises(ValueError, match="vllm"):
        monkeypatch.setattr(pins, "_load", lambda db, pid: {"embedding_model": "m", "llm": {"backend": "ollama", "model": "q"}})
        pins.unlock_llm(in_memory_db, 1, reason="test")
