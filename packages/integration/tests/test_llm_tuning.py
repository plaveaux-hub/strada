"""
Local-LLM tuning: catalogue per model family, validation, per-model profiles applied on the next
Ollama request, measurements, recommendations and the admin routes.

Ollama itself is never contacted: HTTP helpers are monkeypatched.
"""
import json

import pytest

from core.models import User
from packages.settings.services import llm_tuning_service as svc

XHR = {"X-Requested-With": "XMLHttpRequest"}


@pytest.fixture(autouse=True)
def _clean(db_session):
    from core.models import set_setting
    admin = db_session.query(User).filter(User.username == "admin").first()
    set_setting(db_session, svc.SETTING_KEY, "", admin.id)
    set_setting(db_session, svc.HW_VRAM_KEY, "", admin.id)
    set_setting(db_session, svc.HW_RAM_KEY, "", admin.id)
    db_session.commit()
    svc.invalidate_cache()
    svc.reset_observations()
    yield
    svc.invalidate_cache()
    svc.reset_observations()


@pytest.fixture
def admin(db_session):
    return db_session.query(User).filter(User.username == "admin").first()


# ── Catalogue & validation ────────────────────────────────────────────────────

class TestCatalogue:
    def test_family_detection(self):
        assert svc.family_of("qwen3:8b") == "qwen3"
        assert svc.family_of("deepseek-r1:7b") == "deepseek-r1"
        assert svc.family_of("llama3.1:8b") == "llama3"
        assert svc.family_of("phi3:mini") == "phi3"
        assert svc.family_of("unknown-model") == "generic"

    def test_thinking_only_for_reasoning_families(self, db_session):
        keys = lambda m: {p["key"] for p in svc.catalogue(db_session, m)["params"]}
        assert "think" in keys("qwen3:8b") and "think" in keys("deepseek-r1:7b")
        assert "think" not in keys("mistral") and "think" not in keys("phi3:mini")

    def test_every_parameter_explains_itself(self):
        for p in svc.PARAMS:
            assert p["effect"] and set(p["tradeoff"]) == {"vram", "speed", "quality", "determinism"}
            assert p["scope"] in ("request", "reload")

    def test_family_notes_vary(self, db_session):
        assert svc.catalogue(db_session, "qwen3:8b")["notes"] != svc.catalogue(db_session, "phi3:mini")["notes"]

    def test_defaults_keep_the_former_behaviour(self, db_session):
        v = svc.effective(db_session, "phi3:mini")
        assert (v["num_ctx"], v["num_predict"], v["temperature"], v["json_mode"]) == (8192, 1024, 0.2, True)


class TestValidation:
    def test_values_are_clamped(self):
        assert svc.validate({"num_ctx": 999999999})["num_ctx"] == 131072
        assert svc.validate({"temperature": -3})["temperature"] == 0.0

    def test_unknown_parameter_and_bad_choice_are_refused(self):
        with pytest.raises(ValueError):
            svc.validate({"nope": 1})
        with pytest.raises(ValueError):
            svc.validate({"keep_alive": "forever"})
        with pytest.raises(ValueError):
            svc.validate({"num_ctx": "abc"})

    def test_bool_strings(self):
        assert svc.validate({"json_mode": "false"})["json_mode"] is False


# ── Storage: per-model profiles ───────────────────────────────────────────────

class TestProfiles:
    def test_save_applies_immediately_and_reports_reload(self, db_session, admin):
        r = svc.save(db_session, model="qwen3:8b", changes={"num_ctx": 4096, "temperature": 0.1}, user=admin)
        assert r["changed"]["num_ctx"] == [8192, 4096]
        assert r["reload_required"] == ["num_ctx"] and r["takes_effect"] == "next request"
        assert svc.effective(None, "qwen3:8b")["num_ctx"] == 4096

    def test_profiles_are_per_model_with_a_global_fallback(self, db_session, admin):
        svc.save(db_session, model="*", changes={"temperature": 0.3}, user=admin)
        svc.save(db_session, model="qwen3:8b", changes={"temperature": 0.05}, user=admin)
        assert svc.effective(db_session, "qwen3:8b")["temperature"] == 0.05
        assert svc.effective(db_session, "phi3:mini")["temperature"] == 0.3

    def test_reset_returns_to_defaults(self, db_session, admin):
        svc.save(db_session, model="m", changes={"top_k": 10}, user=admin)
        svc.save(db_session, model="m", changes={}, user=admin, reset=True)
        assert svc.effective(db_session, "m")["top_k"] == 40

    def test_no_change_is_reported(self, db_session, admin):
        assert svc.save(db_session, model="m", changes={"top_k": 40}, user=admin)["takes_effect"] == "no change"

    def test_build_options_omits_automatic_knobs(self):
        v = dict(svc.DEFAULTS)
        o = svc.build_options(v)
        assert "num_gpu" not in o and "seed" not in o and "num_thread" not in o
        v.update(num_gpu=20, seed=7, num_thread=6)
        o = svc.build_options(v)
        assert (o["num_gpu"], o["seed"], o["num_thread"]) == (20, 7, 6)

    def test_keep_alive_numbers_stay_numbers(self):
        assert svc.keep_alive_value("-1") == -1 and svc.keep_alive_value("0") == 0 and svc.keep_alive_value("30m") == "30m"


# ── The Ollama call really uses the profile ───────────────────────────────────

class _Resp:
    is_success = True
    def __init__(self, body): self._b = body
    def json(self): return self._b


def _fake_post(captured, body=None):
    def post(url, json=None, timeout=None):                   # noqa: A002
        captured.update(json)
        return _Resp(body or {"message": {"content": "{}"}, "prompt_eval_count": 100, "eval_count": 10,
                              "done_reason": "stop", "load_duration": 3_000_000_000,
                              "eval_duration": 500_000_000, "total_duration": 4_000_000_000})
    return post


class TestCallOllama:
    def _call(self, monkeypatch, model, user_text="hello", max_tokens=4096):
        from core.pipeline import _anthropic as a
        cap = {}
        monkeypatch.setattr(a.httpx, "post", _fake_post(cap))
        a._call_ollama({"system": "sys", "messages": [{"role": "user", "content": user_text}], "max_tokens": max_tokens},
                       "http://localhost:11434", model, 30.0)
        return cap

    def test_saved_values_reach_the_request(self, db_session, admin, monkeypatch):
        svc.save(db_session, model="qwen3:8b", changes={"num_ctx": 4096, "temperature": 0.05, "top_k": 20,
                                                        "seed": 5, "keep_alive": "30m", "think": "off"}, user=admin)
        cap = self._call(monkeypatch, "qwen3:8b")
        assert cap["options"]["num_ctx"] == 4096 and cap["options"]["temperature"] == 0.05
        assert cap["options"]["top_k"] == 20 and cap["options"]["seed"] == 5
        assert cap["keep_alive"] == "30m" and cap["think"] is False and cap["format"] == "json"

    def test_defaults_match_the_former_hardcoded_values(self, monkeypatch):
        cap = self._call(monkeypatch, "phi3:mini")
        assert cap["options"]["num_ctx"] == 8192 and cap["options"]["num_predict"] == 1024
        assert cap["options"]["temperature"] == 0.2 and "think" not in cap

    def test_json_mode_can_be_disabled(self, db_session, admin, monkeypatch):
        svc.save(db_session, model="phi3:mini", changes={"json_mode": False}, user=admin)
        assert "format" not in self._call(monkeypatch, "phi3:mini")

    def test_truncation_follows_num_ctx_and_is_measured(self, db_session, admin, monkeypatch):
        svc.save(db_session, model="phi3:mini", changes={"num_ctx": 2048, "num_predict": 512}, user=admin)
        cap = self._call(monkeypatch, "phi3:mini", user_text="x" * 40000)
        assert len(cap["messages"][-1]["content"]) < 8000
        assert svc.observed_stats("phi3:mini")["truncated_prompts"] == 1

    def test_calls_are_measured(self, monkeypatch):
        self._call(monkeypatch, "phi3:mini")
        s = svc.observed_stats("phi3:mini")
        assert s["n"] == 1 and s["prompt_p95"] == 100 and s["reloads"] == 1 and s["tokens_per_s"] == 20.0


# ── Recommendations ───────────────────────────────────────────────────────────

INFO = {"available": True, "layers": 28, "kv_heads": 8, "head_dim": 128, "native_context": 32768}
RUN_IDLE = {"reachable": True, "installed": [{"name": "qwen3:8b", "size": int(4.9 * 1024 ** 3)}], "loaded": []}


def _rec(db, model="qwen3:8b", **kw):
    kw.setdefault("info", INFO); kw.setdefault("run", RUN_IDLE)
    kw.setdefault("hw", {"vram_gb": None, "ram_gb": None, "source": None}); kw.setdefault("stats", {"n": 0})
    return svc.recommend(db, model, **kw)


def _by_key(rec, key):
    return [i for i in rec["items"] if i["key"] == key]


class TestRecommendations:
    def test_kv_cache_size_formula(self):
        assert svc.kv_bytes_per_token(INFO) == 2 * 28 * 8 * 128 * 2
        assert svc.kv_bytes_per_token(INFO, "q8_0") == svc.kv_bytes_per_token(INFO) // 2
        assert svc.kv_bytes_per_token({}) is None

    def test_thinking_model_in_json_mode_gets_think_off(self, db_session):
        item = _by_key(_rec(db_session), "think")[0]
        assert item["recommended"] == "off" and item["severity"] == "warn"

    def test_no_think_advice_for_other_families(self, db_session):
        assert not _by_key(_rec(db_session, "mistral"), "think")

    def test_context_follows_measured_prompts(self, db_session):
        stats = {"n": 20, "prompt_p95": 3000, "output_p95": 400, "output_max": 600, "length_stops": 0, "truncated_prompts": 0}
        item = _by_key(_rec(db_session, stats=stats), "num_ctx")[0]
        assert item["recommended"] == 5120          # (3000+1024)*1.15 = 4628, rounded up to 1024

    def test_context_is_capped_by_vram(self, db_session):
        stats = {"n": 20, "prompt_p95": 30000, "output_p95": 400, "output_max": 600, "length_stops": 0, "truncated_prompts": 0}
        rec = _rec(db_session, stats=stats, hw={"vram_gb": 8.0, "ram_gb": 16, "source": "configured"})
        item = _by_key(rec, "num_ctx")[0]
        assert item["severity"] == "warn" and item["recommended"] < 30000
        assert rec["inputs"]["max_context_fully_on_gpu"] == item["recommended"]

    def test_quantised_kv_cache_lifts_the_ceiling(self, db_session):
        hw = {"vram_gb": 8.0, "ram_gb": 16, "source": "configured"}
        a = _rec(db_session, hw=hw)["inputs"]["max_context_fully_on_gpu"]
        b = _rec(db_session, hw=hw, kv_type="q8_0")["inputs"]["max_context_fully_on_gpu"]
        assert b > a

    def test_weights_larger_than_vram_is_critical(self, db_session):
        rec = _rec(db_session, hw={"vram_gb": 4.0, "ram_gb": 16, "source": "configured"})
        assert _by_key(rec, "num_ctx")[0]["severity"] == "critical"

    def test_output_cap_hits_raise_the_budget(self, db_session):
        stats = {"n": 10, "prompt_p95": 1000, "output_p95": 1000, "output_max": 1024, "length_stops": 3, "truncated_prompts": 0}
        item = _by_key(_rec(db_session, stats=stats), "num_predict")[0]
        assert item["recommended"] > 1024 and item["severity"] == "warn"

    def test_partial_offload_is_flagged(self, db_session):
        run = {**RUN_IDLE, "loaded": [{"name": "qwen3:8b", "size": 100, "size_vram": 60, "gpu_share": 0.6, "context_length": 8192}]}
        assert _by_key(_rec(db_session, run=run), "num_gpu")[0]["severity"] == "warn"

    def test_frequent_reloads_suggest_a_longer_keep_alive(self, db_session):
        stats = {"n": 10, "prompt_p95": 1000, "output_p95": 100, "output_max": 200, "length_stops": 0,
                 "truncated_prompts": 0, "reloads": 4, "avg_load_ms": 5000}
        assert _by_key(_rec(db_session, stats=stats), "keep_alive")[0]["recommended"] == "30m"

    def test_server_advice_is_listed_and_flagged_when_memory_is_tight(self, db_session):
        stats = {"n": 20, "prompt_p95": 30000, "output_p95": 400, "output_max": 600, "length_stops": 0, "truncated_prompts": 0}
        rec = _rec(db_session, stats=stats, hw={"vram_gb": 8.0, "ram_gb": 16, "source": "configured"})
        flagged = {a["env"] for a in rec["server_advice"] if a["priority"] == "recommended"}
        assert flagged == {"OLLAMA_FLASH_ATTENTION", "OLLAMA_KV_CACHE_TYPE"}

    def test_apply_recommendations_saves_them(self, db_session, admin):
        rec = _rec(db_session)
        r = svc.apply_recommendations(db_session, model="qwen3:8b", keys=["think"], user=admin, recs=rec)
        assert r["effective"]["think"] == "off"


# ── Routes ────────────────────────────────────────────────────────────────────

@pytest.fixture
def fake_ollama(monkeypatch):
    calls = []
    def http(method, url, path, body=None, timeout=5.0):
        calls.append((method, path, body))
        if path == "/api/version": return {"version": "0.12.0"}
        if path == "/api/tags": return {"models": [{"name": "qwen3:8b", "size": 5_000_000_000, "details": {"parameter_size": "8B"}}]}
        if path == "/api/ps": return {"models": [{"name": "qwen3:8b", "size": 6_000_000_000, "size_vram": 6_000_000_000, "context_length": 8192}]}
        if path == "/api/show":
            return {"model_info": {"general.architecture": "qwen3", "qwen3.block_count": 36, "qwen3.attention.head_count": 32,
                                   "qwen3.attention.head_count_kv": 8, "qwen3.embedding_length": 4096, "qwen3.context_length": 40960},
                    "details": {"parameter_size": "8B"}}
        return {}
    monkeypatch.setattr(svc, "_http", http)
    return calls


class TestRoutes:
    def test_catalogue_route_varies_with_the_model(self, auth_client):
        a = auth_client.get("/api/v1/admin/llm-tuning?model=qwen3:8b", headers=XHR).json()
        b = auth_client.get("/api/v1/admin/llm-tuning?model=phi3:mini", headers=XHR).json()
        assert a["ok"] and "think" in {p["key"] for p in a["params"]} and "think" not in {p["key"] for p in b["params"]}

    def test_save_and_reset_route(self, auth_client):
        r = auth_client.post("/api/v1/admin/llm-tuning", data={"model": "m1", "values": json.dumps({"temperature": 0.4})}, headers=XHR).json()
        assert r["ok"] and r["effective"]["temperature"] == 0.4
        r = auth_client.post("/api/v1/admin/llm-tuning", data={"model": "m1", "values": "{}", "reset": "1"}, headers=XHR).json()
        assert r["effective"]["temperature"] == 0.2

    def test_bad_values_are_a_400(self, auth_client):
        r = auth_client.post("/api/v1/admin/llm-tuning", data={"model": "m1", "values": json.dumps({"bogus": 1})}, headers=XHR)
        assert r.status_code == 400 and r.json()["ok"] is False

    def test_runtime_route(self, auth_client, fake_ollama):
        d = auth_client.get("/api/v1/admin/llm-tuning/runtime", headers=XHR).json()
        assert d["reachable"] and d["loaded"][0]["gpu_share"] == 1.0 and d["installed"][0]["name"] == "qwen3:8b"

    def test_runtime_when_ollama_is_down(self, auth_client, monkeypatch):
        def boom(*a, **k): raise ConnectionError("refused")
        monkeypatch.setattr(svc, "_http", boom)
        d = auth_client.get("/api/v1/admin/llm-tuning/runtime", headers=XHR).json()
        assert d["ok"] and d["reachable"] is False

    def test_recommendation_and_apply_routes(self, auth_client, fake_ollama):
        d = auth_client.get("/api/v1/admin/llm-tuning/recommendations?model=qwen3:8b", headers=XHR).json()
        assert d["ok"] and any(i["key"] == "think" for i in d["items"])
        r = auth_client.post("/api/v1/admin/llm-tuning/apply-recommendations", data={"model": "qwen3:8b", "keys": "think"}, headers=XHR).json()
        assert r["ok"] and r["effective"]["think"] == "off"

    def test_hardware_override_feeds_the_sizing(self, auth_client, fake_ollama):
        assert auth_client.post("/api/v1/admin/llm-tuning/hardware", data={"vram_gb": "4", "ram_gb": "64"}, headers=XHR).json()["ok"]
        d = auth_client.get("/api/v1/admin/llm-tuning/recommendations?model=qwen3:8b", headers=XHR).json()
        assert d["inputs"]["hardware"]["vram_gb"] == 4.0
        assert auth_client.post("/api/v1/admin/llm-tuning/hardware", data={"vram_gb": "-3"}, headers=XHR).status_code == 400

    def test_warm_and_unload(self, auth_client, fake_ollama):
        assert auth_client.post("/api/v1/admin/llm-tuning/warm", data={"model": "qwen3:8b"}, headers=XHR).json()["loaded"]
        assert auth_client.post("/api/v1/admin/llm-tuning/unload", data={"model": "qwen3:8b"}, headers=XHR).json()["unloaded"]
        paths = [(m, p) for m, p, _ in fake_ollama]
        assert ("POST", "/api/generate") in paths
        assert [b for _, p, b in fake_ollama if p == "/api/generate"][-1]["keep_alive"] == 0

    def test_routes_require_admin(self, client):
        client.cookies.clear()
        for method, path in (("get", "/api/v1/admin/llm-tuning"), ("get", "/api/v1/admin/llm-tuning/runtime"),
                             ("post", "/api/v1/admin/llm-tuning/unload")):
            r = getattr(client, method)(path, headers=XHR)
            assert r.status_code in (401, 403) or r.json().get("ok") is False

    def test_settings_page_contains_the_panel(self, auth_client):
        html = auth_client.get("/admin/settings").text
        for needle in ('id="llm-tuning"', "ltRefresh", "lt-recs", "Local LLM tuning"):
            assert needle in html
