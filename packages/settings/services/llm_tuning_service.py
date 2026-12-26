"""
packages/settings/services/llm_tuning_service.py
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Runtime tuning of the local LLM (Ollama): what can be adjusted, what each knob does,
how a change reaches the running system, and what values suit this machine and workload.

Why a service
-------------
Ollama options (context window, sampling, offloading, keep-alive…) were hard-coded in
``_call_ollama``. This service makes them settings with a catalogue that explains each one
and varies with the model family, applies them on the very next request, and measures real
traffic to recommend better values.

How a change is applied
-----------------------
  request   sent in the ``options`` of every /api/chat call → effective on the next request
            (requests already in flight finish with the old values)
  reload    also sent per request, but Ollama must reload the model when the value differs
            from the one it was loaded with (a few seconds, once) — ``warm()`` does it now
  server    environment variables of the Ollama process (flash attention, KV-cache type,
            parallelism…). They cannot be changed from here; the panel only advises them.

Values are stored per model tag (``profiles``) with a ``*`` fallback, in one AppSetting
(``llm.ollama.params``). They do NOT change which model a project is pinned to (see
model_pin_service) — but they do change outputs, so each change is audited and the active
values are shown next to the pin.

Recommendations come from: the model's metadata (/api/show), the hardware (override or
nvidia-smi on a local server), what Ollama currently has loaded (/api/ps) and measurements
of the last requests (prompt/output sizes, truncations, load time, tokens/s).

Public API
----------
  catalogue(model, db) / effective(db, model) / save(db, model, changes, user)
  runtime(url) / warm(db, ...) / unload(url, model)
  observe(...)           record one finished Ollama call (called by _call_ollama)
  recommend(db, model)   → {"items": [...], "server_advice": [...], "inputs": {...}}
"""
from __future__ import annotations

import json
import logging
import math
import re
import shutil
import subprocess
import threading
import time
from collections import deque
from typing import Any, Optional
from urllib.parse import urlparse
from core.ai_json import safe_json_field

logger = logging.getLogger("strada.llm.tuning")

SETTING_KEY = "llm.ollama.params"
HW_VRAM_KEY = "llm.hardware.vram_gb"
HW_RAM_KEY = "llm.hardware.ram_gb"
FALLBACK_PROFILE = "*"

# ── Families ─────────────────────────────────────────────────────────────────

FAMILIES: dict = {
    "qwen3": {
        "label": "Qwen3", "think": True,
        "notes": [
            "Reasoning model: it can emit a long thinking phase before the answer. For STRADA's strict JSON "
            "extraction, switch thinking off — it saves tokens and time and avoids truncated answers.",
            "Vendor sampling advice for thinking mode is temperature 0.6 / top_p 0.95 / top_k 20 "
            "(greedy decoding tends to loop in that mode); for non-thinking chat 0.7 / 0.8 / 20.",
        ],
    },
    "deepseek-r1": {
        "label": "DeepSeek-R1", "think": True,
        "notes": ["Always reasons first. Keep temperature between 0.5 and 0.7 when thinking is on; "
                  "reserve a large num_predict, the reasoning counts against it."],
    },
    "llama3": {"label": "Llama 3", "think": False,
               "notes": ["Plain instruct model; follows JSON mode well. Llama 3.0 has an 8k native context, 3.1+ up to 128k."]},
    "mistral": {"label": "Mistral", "think": False,
                "notes": ["Compact and fast; sensitive to repeat_penalty above ~1.2 (it starts avoiding legitimate repeated terms)."]},
    "phi3": {"label": "Phi-3", "think": False,
             "notes": ["Small model: keep prompts compact. The 4k variants have a 4096-token native context."]},
    "gemma": {"label": "Gemma", "think": False,
              "notes": ["Instruct model with a modest native context; prefer a short system prompt."]},
    "generic": {"label": "Generic model", "think": False, "notes": []},
}


def family_of(model: str) -> str:
    m = (model or "").lower()
    for key, needles in (("qwen3", ("qwen3",)), ("deepseek-r1", ("deepseek-r1", "r1")),
                         ("llama3", ("llama3", "llama-3")), ("mistral", ("mistral", "mixtral")),
                         ("phi3", ("phi3", "phi-3", "phi4", "phi-4")), ("gemma", ("gemma",))):
        if any(n in m for n in needles):
            return key
    return "generic"


# ── Parameter catalogue ──────────────────────────────────────────────────────

PARAMS: list = [
    {"key": "num_ctx", "group": "context", "label": "Context window (num_ctx)", "kind": "int",
     "default": 8192, "min": 1024, "max": 131072, "step": 1024, "scope": "reload",
     "effect": "Maximum tokens (prompt + answer) the model sees at once. STRADA truncates the passage "
               "when the prompt would not fit, so a window that is too small loses evidence.",
     "tradeoff": {"vram": "Grows linearly: each token costs KV-cache memory.",
                  "speed": "Larger windows slow prompt processing; if VRAM overflows layers move to CPU and speed collapses.",
                  "quality": "More context keeps more evidence; beyond the model's native length quality degrades.",
                  "determinism": "—"}},
    {"key": "num_predict", "group": "context", "label": "Output budget (num_predict)", "kind": "int",
     "default": 1024, "min": 128, "max": 16384, "step": 128, "scope": "request",
     "effect": "Hard cap on generated tokens. STRADA answers are compact JSON; a cap hit mid-answer gives invalid JSON.",
     "tradeoff": {"vram": "None.", "speed": "Only bounds the worst case.", "quality": "Too low truncates the JSON; too high only wastes time on runaway output.",
                  "determinism": "—"}},
    {"key": "temperature", "group": "sampling", "label": "Temperature", "kind": "float",
     "default": 0.2, "min": 0.0, "max": 1.5, "step": 0.05, "scope": "request",
     "effect": "Randomness of word choice. Low values give stable, repeatable extraction; high values vary and can invent.",
     "tradeoff": {"vram": "None.", "speed": "None.", "quality": "0–0.3 best for structured extraction; above 0.7 JSON validity drops.",
                  "determinism": "At 0 outputs are near-identical between runs (with a fixed seed: reproducible)."}},
    {"key": "top_p", "group": "sampling", "label": "Top-p", "kind": "float",
     "default": 0.9, "min": 0.1, "max": 1.0, "step": 0.05, "scope": "request",
     "effect": "Samples only among the most probable words whose cumulative probability reaches p. Lower = more conservative.",
     "tradeoff": {"vram": "None.", "speed": "None.", "quality": "0.8–0.95 is the usual range; little effect when temperature is already low.",
                  "determinism": "Lower values reduce variation."}},
    {"key": "top_k", "group": "sampling", "label": "Top-k", "kind": "int",
     "default": 40, "min": 1, "max": 200, "step": 1, "scope": "request",
     "effect": "Samples only among the k most probable words. Smaller is more conservative.",
     "tradeoff": {"vram": "None.", "speed": "None.", "quality": "20–40 suits most models.", "determinism": "Lower values reduce variation."}},
    {"key": "repeat_penalty", "group": "sampling", "label": "Repeat penalty", "kind": "float",
     "default": 1.1, "min": 1.0, "max": 1.5, "step": 0.05, "scope": "request",
     "effect": "Discourages repeating recent words. Useful against loops, harmful for JSON that legitimately repeats keys and terms.",
     "tradeoff": {"vram": "None.", "speed": "None.", "quality": "1.0–1.1 for JSON; raise only if you observe loops.", "determinism": "—"}},
    {"key": "seed", "group": "sampling", "label": "Seed (0 = random)", "kind": "int",
     "default": 0, "min": 0, "max": 2147483647, "step": 1, "scope": "request",
     "effect": "A fixed seed makes sampling repeatable. Combine with a low temperature to compare two runs fairly.",
     "tradeoff": {"vram": "None.", "speed": "None.", "quality": "—", "determinism": "Non-zero gives reproducible output for identical input and settings."}},
    {"key": "num_gpu", "group": "performance", "label": "GPU layers (num_gpu, -1 = auto)", "kind": "int",
     "default": -1, "min": -1, "max": 200, "step": 1, "scope": "reload",
     "effect": "How many model layers run on the GPU. Auto lets Ollama fit as many as VRAM allows. Lower it to leave VRAM for other applications.",
     "tradeoff": {"vram": "Fewer layers = less VRAM used.", "speed": "Every layer moved to CPU slows generation noticeably.",
                  "quality": "None.", "determinism": "—"}},
    {"key": "num_thread", "group": "performance", "label": "CPU threads (0 = auto)", "kind": "int",
     "default": 0, "min": 0, "max": 128, "step": 1, "scope": "reload",
     "effect": "Threads used for CPU work (layers not on the GPU). Auto is usually right; set to the number of physical cores if the machine is shared.",
     "tradeoff": {"vram": "None.", "speed": "Matters only when layers run on CPU.", "quality": "None.", "determinism": "—"}},
    {"key": "keep_alive", "group": "performance", "label": "Keep loaded for", "kind": "choice",
     "default": "5m", "choices": ["0", "5m", "30m", "2h", "-1"], "scope": "request",
     "effect": "How long the model stays in memory after the last request. 0 unloads at once, -1 never unloads.",
     "tradeoff": {"vram": "Longer keeps VRAM occupied while idle.", "speed": "Avoids reloading (several seconds) between batches.",
                  "quality": "None.", "determinism": "—"}},
    {"key": "think", "group": "reasoning", "label": "Thinking", "kind": "choice",
     "default": "auto", "choices": ["auto", "off", "on"], "scope": "request", "families": ["qwen3", "deepseek-r1"],
     "effect": "Lets the model reason before answering. Off is faster and keeps the answer pure JSON; on can help on difficult arbitrations but costs many tokens. Auto = off while JSON output is forced (STRADA's extraction), the model's own default otherwise.",
     "tradeoff": {"vram": "Longer outputs use a little more KV-cache.", "speed": "On can multiply latency several times.",
                  "quality": "Off for extraction; on for ambiguous judgement — measure before generalising.", "determinism": "Thinking adds variability."}},
    {"key": "json_mode", "group": "reasoning", "label": "Force JSON output", "kind": "bool",
     "default": True, "scope": "request",
     "effect": "Constrains the model to emit valid JSON. STRADA's parsers expect it; turn off only to debug.",
     "tradeoff": {"vram": "None.", "speed": "Slight overhead.", "quality": "Prevents narrative answers.", "determinism": "—"}},
]
PARAM_BY_KEY = {p["key"]: p for p in PARAMS}
DEFAULTS = {p["key"]: p["default"] for p in PARAMS}
GROUPS = [("context", "Context & output"), ("sampling", "Sampling"), ("performance", "Performance & memory"),
          ("reasoning", "Reasoning & format")]

# Server-level knobs: advisory only.
SERVER_KNOBS = [
    {"env": "OLLAMA_FLASH_ATTENTION", "value": "1",
     "effect": "Faster attention and a smaller memory footprint at long contexts; required for a quantised KV-cache."},
    {"env": "OLLAMA_KV_CACHE_TYPE", "value": "q8_0",
     "effect": "Stores the KV-cache in 8 bits: about half the memory of f16 for a negligible quality loss (q4_0: a quarter, more loss)."},
    {"env": "OLLAMA_NUM_PARALLEL", "value": "1",
     "effect": "Each parallel slot multiplies the KV-cache. Keep at 1 on a small GPU."},
    {"env": "OLLAMA_MAX_LOADED_MODELS", "value": "1",
     "effect": "Models kept in memory simultaneously. Keep at 1 when VRAM is tight."},
]


# ── Validation & storage ─────────────────────────────────────────────────────

def _coerce(spec: dict, value: Any):
    kind = spec["kind"]
    if kind == "bool":
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        return bool(value)
    if kind == "choice":
        v = str(value).strip()
        if v not in spec["choices"]:
            raise ValueError(f"{spec['key']}: choose one of {', '.join(spec['choices'])}.")
        return v
    try:
        num = float(value) if kind == "float" else int(float(value))
    except (TypeError, ValueError):
        raise ValueError(f"{spec['key']}: a number is required.")
    clamped = min(max(num, spec["min"]), spec["max"])
    return round(clamped, 4) if kind == "float" else int(clamped)


def validate(changes: dict) -> dict:
    out = {}
    for key, value in (changes or {}).items():
        spec = PARAM_BY_KEY.get(key)
        if spec is None:
            raise ValueError(f"Unknown parameter: {key}")
        out[key] = _coerce(spec, value)
    return out


_cache_lock = threading.Lock()
_cache: dict = {"at": 0.0, "data": None}
_CACHE_TTL = 3.0


def _load_store(db=None) -> dict:
    """{"profiles": {model: {key: value}}} — cached for a few seconds, invalidated on save."""
    now = time.time()
    with _cache_lock:
        if _cache["data"] is not None and now - _cache["at"] < _CACHE_TTL and db is None:
            return _cache["data"]
    raw = ""
    try:
        from core.models import get_setting
        if db is not None:
            raw = get_setting(db, SETTING_KEY, "")
        else:
            from core.database import SessionLocal
            s = SessionLocal()
            try:
                raw = get_setting(s, SETTING_KEY, "")
            finally:
                s.close()
    except Exception as exc:                                  # noqa: BLE001 — never break an LLM call
        logger.debug("llm tuning: store unreadable (%s)", exc)
    try:
        data = safe_json_field(raw, default={}) if raw else {}
    except ValueError:
        data = {}
    if not isinstance(data.get("profiles"), dict):
        data = {"profiles": {}}
    with _cache_lock:
        _cache.update(at=now, data=data)
    return data


def invalidate_cache() -> None:
    with _cache_lock:
        _cache.update(at=0.0, data=None)


def effective(db=None, model: str = "") -> dict:
    """Values to use for ``model``: defaults ← '*' profile ← model profile."""
    store = _load_store(db)["profiles"]
    values = dict(DEFAULTS)
    for name in (FALLBACK_PROFILE, model):
        prof = store.get(name) if name else None
        if isinstance(prof, dict):
            for k, v in prof.items():
                if k in PARAM_BY_KEY:
                    try:
                        values[k] = _coerce(PARAM_BY_KEY[k], v)
                    except ValueError:
                        pass
    return values


def stored_profile(db, model: str) -> dict:
    prof = _load_store(db)["profiles"].get(model or FALLBACK_PROFILE)
    return dict(prof) if isinstance(prof, dict) else {}


def save(db, *, model: str, changes: dict, user=None, reset: bool = False) -> dict:
    """Store ``changes`` (or clear the profile with ``reset``) for ``model``; effective on the next request."""
    from core.models import set_setting
    model = (model or FALLBACK_PROFILE).strip()
    clean = validate(changes)
    store = _load_store(db)
    profiles = dict(store["profiles"])
    before = effective(db, model if model != FALLBACK_PROFILE else "")
    if reset:
        profiles.pop(model, None)
    else:
        prof = dict(profiles.get(model) or {})
        prof.update(clean)
        profiles[model] = prof
    set_setting(db, SETTING_KEY, json.dumps({"profiles": profiles}, sort_keys=True), getattr(user, "id", None))
    db.commit()
    invalidate_cache()
    after = effective(db, model if model != FALLBACK_PROFILE else "")
    diff = {k: [before[k], after[k]] for k in after if before.get(k) != after[k]}
    try:
        if user is not None:
            from core.auth import log_action
            log_action(db, user, "updated", f"LLM tuning of {model}: {json.dumps({'changed': diff, 'reset': reset})}",
                       entity_type="settings", entity_id=f"{SETTING_KEY}:{model}"[:50])
            db.commit()
    except Exception as exc:                                  # noqa: BLE001
        logger.debug("llm tuning: audit failed (%s)", exc)
    reload_keys = [k for k in diff if PARAM_BY_KEY[k]["scope"] == "reload"]
    return {"changed": diff, "reload_required": reload_keys, "effective": after,
            "takes_effect": "next request" if diff else "no change"}


# ── Building the Ollama request ──────────────────────────────────────────────

def resolve_think(think: str, json_mode: bool):
    """Value of Ollama's "think" flag for a reasoning model, or None to leave the model's default.

    "auto" means off while JSON output is forced: STRADA expects compact JSON, and a reasoning phase
    at extraction temperatures burns the output budget and tends to loop ("token repeat limit")."""
    if think == "on":
        return True
    if think == "off":
        return False
    return False if json_mode else None


def build_options(values: dict) -> dict:
    """The ``options`` dict of /api/chat for these values (unset knobs are omitted)."""
    opts = {"num_ctx": values["num_ctx"], "num_predict": values["num_predict"],
            "temperature": values["temperature"], "top_p": values["top_p"], "top_k": values["top_k"],
            "repeat_penalty": values["repeat_penalty"]}
    if values.get("seed"):
        opts["seed"] = values["seed"]
    if values.get("num_gpu", -1) >= 0:
        opts["num_gpu"] = values["num_gpu"]
    if values.get("num_thread", 0) > 0:
        opts["num_thread"] = values["num_thread"]
    return opts


def keep_alive_value(raw: str):
    """Ollama accepts a duration string or a number; "0" and "-1" must be numbers."""
    return int(raw) if re.fullmatch(r"-?\d+", str(raw)) else str(raw)


# ── Measurements ─────────────────────────────────────────────────────────────

_obs_lock = threading.Lock()
_obs: deque = deque(maxlen=200)


def observe(*, model: str, prompt_tokens: int = 0, output_tokens: int = 0, num_ctx: int = 0, num_predict: int = 0,
            done_reason: str = "", truncated_prompt: bool = False, load_ms: float = 0.0,
            eval_ms: float = 0.0, total_ms: float = 0.0) -> None:
    with _obs_lock:
        _obs.append({"t": time.time(), "model": model, "prompt": prompt_tokens, "output": output_tokens,
                     "num_ctx": num_ctx, "num_predict": num_predict, "length_stop": done_reason == "length",
                     "truncated": bool(truncated_prompt), "load_ms": load_ms, "eval_ms": eval_ms, "total_ms": total_ms})


def reset_observations() -> None:
    with _obs_lock:
        _obs.clear()


def _pct(values: list, q: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    return float(s[min(len(s) - 1, math.ceil(q * len(s)) - 1)])


def observed_stats(model: str = "") -> dict:
    with _obs_lock:
        rows = [r for r in _obs if not model or r["model"] == model]
    if not rows:
        return {"n": 0}
    gen = [r for r in rows if r["eval_ms"] > 0 and r["output"] > 0]
    loads = [r["load_ms"] for r in rows if r["load_ms"] > 0]
    return {
        "n": len(rows),
        "prompt_p50": _pct([r["prompt"] for r in rows], 0.5), "prompt_p95": _pct([r["prompt"] for r in rows], 0.95),
        "prompt_max": max(r["prompt"] for r in rows),
        "output_p50": _pct([r["output"] for r in rows], 0.5), "output_p95": _pct([r["output"] for r in rows], 0.95),
        "output_max": max(r["output"] for r in rows),
        "length_stops": sum(1 for r in rows if r["length_stop"]),
        "truncated_prompts": sum(1 for r in rows if r["truncated"]),
        "reloads": len(loads), "avg_load_ms": round(sum(loads) / len(loads), 0) if loads else 0.0,
        "tokens_per_s": round(sum(r["output"] for r in gen) / (sum(r["eval_ms"] for r in gen) / 1000.0), 1) if gen else 0.0,
        "avg_total_ms": round(sum(r["total_ms"] for r in rows) / len(rows), 0),
    }


# ── Talking to Ollama ────────────────────────────────────────────────────────

def _http(method: str, url: str, path: str, body: Optional[dict] = None, timeout: float = 5.0):
    import httpx
    full = url.rstrip("/") + path
    resp = httpx.request(method, full, json=body, timeout=timeout)
    resp.raise_for_status()
    return resp.json() if resp.content else {}


def ollama_url(db=None) -> str:
    import os
    env = os.environ.get("STRADA_OLLAMA_URL")
    if env:
        return env
    try:
        from core.models import get_setting
        if db is not None:
            return get_setting(db, "llm.ollama_url", "http://localhost:11434")
    except Exception as _exc:                                         # noqa: BLE001
        logging.getLogger(__name__).debug("ignored: %s", _exc)
    return "http://localhost:11434"


def is_local(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1", "0.0.0.0")


def runtime(url: str) -> dict:
    """What Ollama reports right now: reachability, version, installed and loaded models."""
    out: dict = {"reachable": False, "url": url, "loaded": [], "installed": [], "version": None}
    try:
        out["version"] = _http("GET", url, "/api/version").get("version")
        out["reachable"] = True
        tags = _http("GET", url, "/api/tags").get("models", [])
        out["installed"] = [{"name": m.get("name"), "size": m.get("size", 0),
                             "parameter_size": (m.get("details") or {}).get("parameter_size"),
                             "quantization": (m.get("details") or {}).get("quantization_level")} for m in tags]
        ps = _http("GET", url, "/api/ps").get("models", [])
        out["loaded"] = [{"name": m.get("name"), "size": m.get("size", 0), "size_vram": m.get("size_vram", 0),
                          "context_length": m.get("context_length"), "expires_at": m.get("expires_at"),
                          "gpu_share": round(m.get("size_vram", 0) / m["size"], 2) if m.get("size") else None}
                         for m in ps]
    except Exception as exc:                                  # noqa: BLE001
        out["error"] = str(exc)[:160]
    return out


def model_info(url: str, model: str) -> dict:
    """Architecture facts from /api/show used to size the KV-cache."""
    info: dict = {"model": model, "available": False}
    try:
        show = _http("POST", url, "/api/show", {"model": model}, timeout=8.0)
    except Exception as exc:                                  # noqa: BLE001
        info["error"] = str(exc)[:160]
        return info
    mi = show.get("model_info") or {}
    arch = mi.get("general.architecture") or (show.get("details") or {}).get("family") or ""

    def g(suffix, default=None):
        return mi.get(f"{arch}.{suffix}", default)

    layers, heads, kv_heads, emb = g("block_count"), g("attention.head_count"), g("attention.head_count_kv"), g("embedding_length")
    head_dim = g("attention.key_length") or (emb // heads if emb and heads else None)
    info.update(available=True, architecture=arch, layers=layers, kv_heads=kv_heads or heads, head_dim=head_dim,
                native_context=g("context_length"),
                parameter_size=(show.get("details") or {}).get("parameter_size"),
                quantization=(show.get("details") or {}).get("quantization_level"),
                capabilities=show.get("capabilities") or [])
    return info


def kv_bytes_per_token(info: dict, kv_type: str = "f16") -> Optional[int]:
    if not (info.get("layers") and info.get("kv_heads") and info.get("head_dim")):
        return None
    width = {"f16": 2, "q8_0": 1, "q4_0": 0.5}.get(kv_type, 2)
    return int(2 * info["layers"] * info["kv_heads"] * info["head_dim"] * width)


def detect_hardware(db=None, url: str = "") -> dict:
    """VRAM/RAM in GB: manual override first, nvidia-smi only if Ollama runs on this machine."""
    hw: dict = {"vram_gb": None, "ram_gb": None, "source": None}
    try:
        from core.models import get_setting
        if db is not None:
            for key, field in ((HW_VRAM_KEY, "vram_gb"), (HW_RAM_KEY, "ram_gb")):
                raw = get_setting(db, key, "")
                if raw:
                    hw[field] = float(raw)
                    hw["source"] = "configured"
    except Exception as _exc:                                         # noqa: BLE001
        logging.getLogger(__name__).debug("ignored: %s", _exc)
    if hw["vram_gb"] is None and (not url or is_local(url)) and shutil.which("nvidia-smi"):
        try:
            out = subprocess.run(["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
                                 capture_output=True, text=True, timeout=4).stdout.strip().splitlines()
            if out:
                hw["vram_gb"] = round(max(float(x) for x in out) / 1024.0, 1)
                hw["source"] = "nvidia-smi"
        except Exception as exc:                              # noqa: BLE001
            logger.debug("nvidia-smi failed: %s", exc)
    return hw


def warm(db, *, model: str, url: str) -> dict:
    """Load the model now with the configured options (so the next request does not pay for it)."""
    values = effective(db, model)
    started = time.time()
    _http("POST", url, "/api/generate",
          {"model": model, "prompt": "", "stream": False, "options": build_options(values),
           "keep_alive": keep_alive_value(values["keep_alive"])}, timeout=120.0)
    return {"loaded": True, "seconds": round(time.time() - started, 1), "num_ctx": values["num_ctx"]}


def unload(url: str, model: str) -> dict:
    _http("POST", url, "/api/generate", {"model": model, "prompt": "", "keep_alive": 0, "stream": False}, timeout=30.0)
    return {"unloaded": True}


# ── Recommendations ──────────────────────────────────────────────────────────

_OVERHEAD_GB = 0.6          # compute buffers + CUDA context
_VRAM_MARGIN = 0.92         # leave headroom for the desktop / other apps


def _round_up(value: float, step: int) -> int:
    return int(math.ceil(value / step) * step)


def _item(key, current, recommended, severity, reason, impact=""):
    return {"key": key, "current": current, "recommended": recommended, "severity": severity,
            "reason": reason, "impact": impact, "differs": current != recommended}


def recommend(db, model: str, *, info: Optional[dict] = None, run: Optional[dict] = None,
              hw: Optional[dict] = None, stats: Optional[dict] = None, kv_type: str = "f16") -> dict:
    """Evidence-based suggestions for ``model``; each carries the reason so the admin can judge."""
    url = ollama_url(db)
    cur = effective(db, model)
    fam = family_of(model)
    info = info if info is not None else model_info(url, model)
    run = run if run is not None else runtime(url)
    hw = hw if hw is not None else detect_hardware(db, url)
    stats = stats if stats is not None else observed_stats(model)

    items: list = []
    inputs = {"family": fam, "hardware": hw, "observed": stats, "model": info, "kv_cache_type": kv_type}

    weights_gb = None
    for m in run.get("installed", []):
        if m.get("name") == model or (":" not in model and m.get("name") == f"{model}:latest"):
            weights_gb = (m.get("size") or 0) / 1024 ** 3
    kv_tok = kv_bytes_per_token(info, kv_type)
    native = info.get("native_context")

    # ── Output budget ────────────────────────────────────────────────────────
    out_budget = cur["num_predict"]
    if stats.get("n"):
        if stats["length_stops"]:
            out_budget = max(out_budget, _round_up(stats["output_max"] * 1.5, 128))
            items.append(_item("num_predict", cur["num_predict"], out_budget, "warn",
                               f"{stats['length_stops']} of the last {stats['n']} answers stopped on the output cap — "
                               "truncated JSON cannot be parsed.", "More headroom; no VRAM cost."))
        elif stats["output_p95"] and cur["num_predict"] > max(512, stats["output_p95"] * 4):
            rec = max(512, _round_up(stats["output_p95"] * 2, 128))
            items.append(_item("num_predict", cur["num_predict"], rec, "info",
                               f"Answers peak at {int(stats['output_max'])} tokens; a cap of {rec} still leaves a wide margin "
                               "and stops runaway output sooner.", "Bounds worst-case latency."))
            out_budget = rec

    # ── Context window ───────────────────────────────────────────────────────
    need = None
    if stats.get("n"):
        need = _round_up((stats["prompt_p95"] + out_budget) * 1.15, 1024)
    rec_ctx = need or cur["num_ctx"]
    reason = []
    if need:
        reason.append(f"The 95th-percentile prompt is {int(stats['prompt_p95'])} tokens + {out_budget} for the answer, with 15 % margin.")
    if native and rec_ctx > native:
        rec_ctx = int(native // 1024 * 1024)
        reason.append(f"Capped at the model's native context ({native}).")
    sev = "info"
    fit_ctx = None
    if hw.get("vram_gb") and weights_gb is not None and kv_tok:
        budget = hw["vram_gb"] * _VRAM_MARGIN - weights_gb - _OVERHEAD_GB
        fit_ctx = int(max(0, budget * 1024 ** 3) // kv_tok // 1024 * 1024)
        inputs["max_context_fully_on_gpu"] = fit_ctx
        if fit_ctx < 1024:
            items.append(_item("num_ctx", cur["num_ctx"], 1024, "critical",
                               f"The weights ({weights_gb:.1f} GB) leave no room in {hw['vram_gb']} GB of VRAM: layers will run "
                               "on CPU. Prefer a smaller or more quantised model.", "Large speed gain from a smaller model."))
        elif rec_ctx > fit_ctx:
            reason.append(f"Only {fit_ctx} tokens of KV-cache fit on the GPU next to the {weights_gb:.1f} GB of weights "
                          f"({hw['vram_gb']} GB VRAM) — beyond that layers spill to CPU.")
            rec_ctx = fit_ctx
            sev = "warn"
    if not need and not fit_ctx:
        reason.append("No traffic measured yet and hardware not known — keeping the current window.")
    if reason and not (fit_ctx is not None and fit_ctx < 1024):
        items.append(_item("num_ctx", cur["num_ctx"], rec_ctx, sev if rec_ctx != cur["num_ctx"] else "info", " ".join(reason),
                           "KV-cache ≈ %.0f MB at the recommended size." % (rec_ctx * kv_tok / 1024 ** 2) if kv_tok else ""))
    if stats.get("truncated_prompts"):
        items.append(_item("num_ctx", cur["num_ctx"], max(rec_ctx, cur["num_ctx"]), "warn",
                           f"{stats['truncated_prompts']} prompt(s) were cut to fit the window — evidence was lost.", ""))

    # ── Offloading as seen right now ─────────────────────────────────────────
    for m in run.get("loaded", []):
        if m.get("name") == model and m.get("gpu_share") is not None and m["gpu_share"] < 0.98:
            items.append(_item("num_gpu", cur["num_gpu"], -1, "warn",
                               f"Only {int(m['gpu_share'] * 100)} % of the loaded model is in VRAM. Lower num_ctx first "
                               "(KV-cache competes with the weights); the server-side options below shrink it too.",
                               "Full GPU residency is typically several times faster."))
        if m.get("name") == model and m.get("context_length") and m["context_length"] != cur["num_ctx"]:
            items.append(_item("num_ctx", cur["num_ctx"], cur["num_ctx"], "info",
                               f"The model is currently loaded with a {m['context_length']} window; it will be reloaded "
                               "at the next request (or press “Load now”).", "One-off reload of a few seconds."))

    # ── Thinking & sampling ──────────────────────────────────────────────────
    if FAMILIES[fam]["think"]:
        if cur["json_mode"] and cur["think"] != "off":
            items.append(_item("think", cur["think"], "off", "warn",
                               "This model reasons before answering. STRADA expects compact JSON: thinking burns the output budget "
                               "and multiplies latency.", "Typically several times faster, fewer truncated answers."))
        elif cur["think"] == "on" and cur["temperature"] < 0.5:
            items.append(_item("temperature", cur["temperature"], 0.6, "warn",
                               "Reasoning models loop at near-greedy temperatures; vendors advise about 0.6 when thinking.", ""))
    if cur["temperature"] > 0.5 and cur["json_mode"] and cur["think"] != "on":
        items.append(_item("temperature", cur["temperature"], 0.2, "info",
                           "Structured extraction is most reliable at low temperature.", "More stable, repeatable signals."))
    if cur["repeat_penalty"] > 1.2:
        items.append(_item("repeat_penalty", cur["repeat_penalty"], 1.1, "info",
                           "A strong repeat penalty fights JSON that legitimately repeats keys and domain terms.", ""))

    # ── Keep-alive ───────────────────────────────────────────────────────────
    if stats.get("reloads", 0) >= 2 and stats.get("avg_load_ms", 0) > 2000 and cur["keep_alive"] in ("0", "5m"):
        items.append(_item("keep_alive", cur["keep_alive"], "30m", "info",
                           f"The model was reloaded {stats['reloads']} times (≈ {stats['avg_load_ms'] / 1000:.1f} s each) during the "
                           "last requests.", "Removes the reload delay between batches, at the cost of idle VRAM."))

    # ── Server-level advice ──────────────────────────────────────────────────
    advice = []
    tight = fit_ctx is not None and need is not None and fit_ctx < need
    for knob in SERVER_KNOBS:
        pri = "recommended" if tight and knob["env"] in ("OLLAMA_FLASH_ATTENTION", "OLLAMA_KV_CACHE_TYPE") else "optional"
        advice.append({**knob, "priority": pri,
                       "command": f'setx {knob["env"]} {knob["value"]}   (then restart Ollama)'})
    if tight and kv_type == "f16":
        q8 = kv_bytes_per_token(info, "q8_0")
        if q8:
            fit_q8 = int(max(0, (hw["vram_gb"] * _VRAM_MARGIN - weights_gb - _OVERHEAD_GB) * 1024 ** 3) // q8 // 1024 * 1024)
            inputs["max_context_with_q8_kv"] = fit_q8
    items = [i for i in items if i["differs"] or i["severity"] != "info" or i["key"] == "num_ctx"]
    return {"items": items, "server_advice": advice, "inputs": inputs}


def apply_recommendations(db, *, model: str, keys: Optional[list], user=None, recs: Optional[dict] = None) -> dict:
    recs = recs if recs is not None else recommend(db, model)
    changes = {}
    for it in recs["items"]:
        if it["differs"] and (not keys or it["key"] in keys):
            changes[it["key"]] = it["recommended"]
    if not changes:
        return {"changed": {}, "reload_required": [], "effective": effective(db, model), "takes_effect": "no change"}
    return save(db, model=model, changes=changes, user=user)


# ── Catalogue for the panel ──────────────────────────────────────────────────

def catalogue(db, model: str) -> dict:
    """Everything the panel needs for ``model``: only the parameters that apply, with values and effects."""
    fam = family_of(model)
    values = effective(db, model)
    saved = stored_profile(db, model)
    params = []
    for spec in PARAMS:
        if spec.get("families") and fam not in spec["families"]:
            continue
        params.append({**spec, "value": values[spec["key"]], "customised": spec["key"] in saved})
    return {"model": model, "family": fam, "family_label": FAMILIES[fam]["label"], "notes": FAMILIES[fam]["notes"],
            "groups": [{"id": g, "label": label} for g, label in GROUPS], "params": params, "values": values}
