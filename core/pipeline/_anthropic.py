"""
_anthropic.py — v0.46: Multi-backend LLM support.

Backends (controlled by AppSetting "llm.backend"):
  anthropic  — Anthropic API (production)
  ollama     — Local Ollama server (http://localhost:11434)
  mock       — Static JSON response (zero-cost, CI/unit tests)

All callers use _anthropic_post_with_retry() unchanged — the backend
switch is transparent. Only the api_key parameter is ignored for
ollama and mock backends.

AppSettings keys:
  llm.backend          : "anthropic" | "ollama" | "mock"  (no default: when it is missing, unreadable or unknown,
                         no call is made — LLMBackendUnavailable)
  llm.ollama_url       : Ollama base URL  (default: http://localhost:11434)
  llm.anthropic_model  : Anthropic model id (default: claude-sonnet-5-6)
  llm.ollama_model     : Ollama model tag (default: mistral)

v0.45: Prompt caching support (FR-03-01).
v0.44-revised: in-process USAGE counter tracks all API calls.
"""

import contextvars
import json as _json
import logging
import os
import re
import threading
import time as _time
from collections import deque

import httpx

from core.errors import LLMBackendUnavailable

logger = logging.getLogger("strada.inference")

ANTHROPIC_API_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_MODELS_URL = "https://api.anthropic.com/v1/models"
ANTHROPIC_MODEL   = "claude-sonnet-5-6"      # default; the model in use is the setting llm.anthropic_model

_USAGE_SETTING_KEY = "anthropic_usage_counter"

# ── Backend constants ─────────────────────────────────────────────────────────

BACKEND_ANTHROPIC = "anthropic"
BACKEND_OLLAMA    = "ollama"
BACKEND_MOCK      = "mock"
BACKENDS          = (BACKEND_ANTHROPIC, BACKEND_OLLAMA, BACKEND_MOCK)

_DEFAULT_OLLAMA_URL   = "http://localhost:11434"
_DEFAULT_OLLAMA_MODEL = "mistral"


def _backend_problem(backend: str, from_env: bool, unreadable: bool) -> str:
    """Why this backend value cannot be used ("" when it can)."""
    if backend in BACKENDS:
        return ""
    if unreadable:
        return ("STRADA cannot read which AI engine to use, so nothing was sent. "
                "Check the database, then Settings → LLM Backend.")
    if not backend:
        return ("No AI engine is chosen, so nothing was sent. "
                "An administrator chooses one in Settings → LLM Backend.")
    # a value that does not look like a name may be a key pasted in the wrong place: it is not repeated
    name = f" '{backend}'" if re.fullmatch(r"(?!sk-)[a-z0-9_.-]{1,20}", backend) else ""
    where = "the STRADA_LLM_BACKEND environment variable" if from_env else "Settings → LLM Backend"
    return f"Unknown AI engine{name} in {where}, so nothing was sent. Use anthropic, ollama or mock."


def _get_backend_config(db=None) -> dict:
    """
    Read backend configuration from AppSetting or environment variables.

    Priority: env var > AppSetting. The models and the Ollama URL have a default, the backend has none.

    Env vars:
      STRADA_LLM_BACKEND      : anthropic | ollama | mock
      STRADA_ANTHROPIC_MODEL   : claude-sonnet-5-6 | …
      STRADA_OLLAMA_URL        : http://localhost:11434
      STRADA_OLLAMA_MODEL      : mistral | llama3 | phi3 | …

    Returns dict with keys: backend, problem, anthropic_model, ollama_url, ollama_model

    SECURITY: the backend is never guessed. When it is missing, unreadable or unknown, ``backend`` is "" and
    ``problem`` says why; the dispatcher then refuses the call.

    Without ``db`` the settings are read through a short-lived session of their own, so every
    caller sees the backend the dispatcher actually uses (signal provenance used to be stamped
    "anthropic" on Ollama runs because it called this without a session).
    """
    backend     = os.environ.get("STRADA_LLM_BACKEND", "").strip().lower()
    from_env, unreadable = bool(backend), False
    ollama_url  = os.environ.get("STRADA_OLLAMA_URL",  "")
    ollama_model = os.environ.get("STRADA_OLLAMA_MODEL", "")
    cloud_model  = os.environ.get("STRADA_ANTHROPIC_MODEL", "").strip()

    if not all([backend, ollama_url, ollama_model, cloud_model]):
        own = None
        try:
            from core.models import get_setting
            if db is None:
                from core.database import SessionLocal
                db = own = SessionLocal()
            if not backend:
                backend      = (get_setting(db, "llm.backend", "") or "").strip().lower()
            if not ollama_url:
                ollama_url   = get_setting(db, "llm.ollama_url",   _DEFAULT_OLLAMA_URL)
            if not ollama_model:
                ollama_model = get_setting(db, "llm.ollama_model", _DEFAULT_OLLAMA_MODEL)
            if not cloud_model:
                cloud_model  = (get_setting(db, "llm.anthropic_model", ANTHROPIC_MODEL) or "").strip()
        except Exception as _exc:
            unreadable = not backend
            logger.log(logging.WARNING if unreadable else logging.DEBUG, "LLM settings could not be read: %s", _exc)
        finally:
            if own is not None:
                own.close()
    problem = _backend_problem(backend, from_env, unreadable)
    return {
        "backend":      "" if problem else backend,
        "problem":      problem,
        "anthropic_model": cloud_model or ANTHROPIC_MODEL,
        "ollama_url":   ollama_url   or _DEFAULT_OLLAMA_URL,
        "ollama_model": ollama_model or _DEFAULT_OLLAMA_MODEL,
    }


def active_model(cfg: dict | None = None) -> str:
    """Name of the model the active backend uses — what provenance, pins and manifests record ("" when the backend
    is uncertain)."""
    cfg = _get_backend_config() if cfg is None else cfg
    backend = cfg.get("backend")
    if backend == BACKEND_OLLAMA:
        return cfg.get("ollama_model") or ""
    if backend == BACKEND_MOCK:
        return BACKEND_MOCK
    if backend == BACKEND_ANTHROPIC:
        return cfg.get("anthropic_model") or ANTHROPIC_MODEL
    return ""


def unavailable_reason(db, api_key: str | None) -> str | None:
    """Why no AI call can be made now, in words for the user, else None. Sends nothing.

    An uncertain engine comes first; then the key, which only the Anthropic backend needs."""
    cfg = _get_backend_config(db)
    if cfg.get("problem"):
        return cfg["problem"]
    if cfg["backend"] == BACKEND_ANTHROPIC and not (api_key or "").strip():
        return "No Anthropic API key configured. Set it in Settings → API Key."
    return None


# ── Per-run meter and replay sampling (V75-1 step 3) ─────────────────────────
# RUN_METER: a dict the run loop sets for the thread of one run — every call adds its tokens there, and a
# degenerate-output retry (temperature raised) is counted, so a run records its own usage and a replay can
# separate the retries' effect. REPLAY_GREEDY: a replay sets temperature 0 for every call (§7).
RUN_METER: contextvars.ContextVar = contextvars.ContextVar("strada_run_meter", default=None)
REPLAY_GREEDY: contextvars.ContextVar = contextvars.ContextVar("strada_replay_greedy", default=False)


def _meter(input_tokens: int = 0, output_tokens: int = 0, retry: bool = False) -> None:
    m = RUN_METER.get()
    if m is None:
        return
    if retry:
        m["retries"] = m.get("retries", 0) + 1
        return
    m["calls"] = m.get("calls", 0) + 1
    m["tokens_in"] = m.get("tokens_in", 0) + (input_tokens or 0)
    m["tokens_out"] = m.get("tokens_out", 0) + (output_tokens or 0)


# ── In-process usage counter ──────────────────────────────────────────────────

class _UsageCounter:
    """
    Thread-safe LLM usage tracker.
    v0.45: tracks cache_creation_input_tokens and cache_read_input_tokens.
    v0.46: backend field added to snapshot.
    """

    FLUSH_INTERVAL_S = 300

    def __init__(self):
        self._lock            = threading.Lock()
        self.total_requests   = 0
        self.total_input_tok  = 0
        self.total_output_tok = 0
        self.total_cache_creation_tok = 0
        self.total_cache_read_tok     = 0
        self.started_at       = _time.time()
        self._timestamps: deque = deque(maxlen=300)
        self._flush_thread: threading.Thread | None = None

    def record(self, input_tokens: int = 0, output_tokens: int = 0,
               cache_creation_input_tokens: int = 0,
               cache_read_input_tokens: int = 0):
        _meter(input_tokens, output_tokens)
        with self._lock:
            self.total_requests   += 1
            self.total_input_tok  += input_tokens
            self.total_output_tok += output_tokens
            self.total_cache_creation_tok += cache_creation_input_tokens
            self.total_cache_read_tok     += cache_read_input_tokens
            self._timestamps.append(_time.time())

    def requests_per_minute(self) -> float:
        now    = _time.time()
        cutoff = now - 60.0
        with self._lock:
            return float(sum(1 for t in self._timestamps if t >= cutoff))

    def snapshot(self) -> dict:
        rpm = self.requests_per_minute()
        with self._lock:
            return {
                "total_requests":               self.total_requests,
                "total_input_tokens":           self.total_input_tok,
                "total_output_tokens":          self.total_output_tok,
                "total_cache_creation_tokens":  self.total_cache_creation_tok,
                "total_cache_read_tokens":      self.total_cache_read_tok,
                "cache_hit_rate":               round(
                    self.total_cache_read_tok /
                    max(self.total_cache_read_tok + self.total_cache_creation_tok, 1),
                    3,
                ),
                "requests_per_minute":          rpm,
                "uptime_seconds":               int(_time.time() - self.started_at),
            }

    def reset(self):
        with self._lock:
            self.total_requests   = 0
            self.total_input_tok  = 0
            self.total_output_tok = 0
            self.total_cache_creation_tok = 0
            self.total_cache_read_tok     = 0
            self.started_at       = _time.time()
            self._timestamps.clear()

    def load_from_db(self, db):
        try:
            from core.models import get_setting
            raw = get_setting(db, _USAGE_SETTING_KEY, "")
            if not raw:
                return
            data = _json.loads(raw)
            with self._lock:
                self.total_requests   = int(data.get("total_requests",   0))
                self.total_input_tok  = int(data.get("total_input_tokens",  0))
                self.total_output_tok = int(data.get("total_output_tokens", 0))
                self.total_cache_creation_tok = int(data.get("total_cache_creation_tokens", 0))
                self.total_cache_read_tok     = int(data.get("total_cache_read_tokens", 0))
            logger.info(
                "api_usage: restored — %d req, %d in, %d out, %d cache_cr, %d cache_rd",
                self.total_requests, self.total_input_tok, self.total_output_tok,
                self.total_cache_creation_tok, self.total_cache_read_tok,
            )
        except Exception as e:
            logger.debug("api_usage: could not restore: %s", e)

    def flush_to_db(self, db):
        try:
            from core.models import set_setting
            snap = self.snapshot()
            payload = _json.dumps({
                "total_requests":              snap["total_requests"],
                "total_input_tokens":          snap["total_input_tokens"],
                "total_output_tokens":         snap["total_output_tokens"],
                "total_cache_creation_tokens": snap["total_cache_creation_tokens"],
                "total_cache_read_tokens":     snap["total_cache_read_tokens"],
            })
            set_setting(db, _USAGE_SETTING_KEY, payload)
            db.commit()
        except Exception as e:
            logger.debug("api_usage: flush failed: %s", e)

    def start_flush_thread(self):
        if self._flush_thread and self._flush_thread.is_alive():
            return

        def _loop():
            while True:
                _time.sleep(self.FLUSH_INTERVAL_S)
                try:
                    from core.database import SessionLocal
                    db = SessionLocal()
                    try:
                        self.flush_to_db(db)
                    finally:
                        db.close()
                except Exception as e:
                    logger.debug("api_usage flush thread error: %s", e)

        self._flush_thread = threading.Thread(
            target=_loop, daemon=True, name="api-usage-flush"
        )
        self._flush_thread.start()
        logger.info("api_usage: flush thread started (every %ds)", self.FLUSH_INTERVAL_S)


USAGE = _UsageCounter()


# ── Prompt caching helpers (FR-03-01) ─────────────────────────────────────────

def build_cached_payload(
    *,
    system_prompt: str,
    user_content: str,
    model: str = ANTHROPIC_MODEL,
    max_tokens: int = 4096,
    use_cache: bool = True,
) -> dict:
    """
    Build an Anthropic API payload with prompt caching on the system prompt.
    For non-Anthropic backends the cache_control key is ignored gracefully.
    """
    if use_cache:
        return {
            "model":      model,
            "max_tokens": max_tokens,
            "system": [
                {
                    "type": "text",
                    "text": system_prompt,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            "messages": [
                {"role": "user", "content": user_content},
            ],
        }
    else:
        return {
            "model":      model,
            "max_tokens": max_tokens,
            "messages": [
                {"role": "user", "content": system_prompt + "\n\n" + user_content},
            ],
        }


# ── Backend implementations ───────────────────────────────────────────────────

def check_backend_ready(db, api_key: str | None) -> str | None:
    """Return an error message when the active backend cannot serve calls, else None.

    Only the Anthropic backend needs a key, and only it is probed (a 5-token request): with
    Ollama or the mock backend nothing leaves the machine (P0 invariant — every provider
    request goes through this module).
    """
    reason = unavailable_reason(db, api_key)
    if reason:
        return reason
    cfg = _get_backend_config(db)
    if cfg["backend"] != BACKEND_ANTHROPIC:
        return None
    model = active_model(cfg)
    try:
        probe = httpx.post(
            ANTHROPIC_API_URL,
            headers={"x-api-key": api_key.strip(), "anthropic-version": "2023-06-01",
                     "content-type": "application/json"},
            json={"model": model, "max_tokens": 5,
                  "messages": [{"role": "user", "content": "ping"}]},
            timeout=10.0,
        )
        if probe.status_code == 401:
            return "API key invalid or expired (401 Unauthorized). Please update it in Settings → API Key."
        if probe.status_code == 404:
            return (f"The Anthropic model '{model}' is not available: it was retired or its name is wrong. "
                    "Choose another one in Settings → LLM Backend.")
    except Exception as e:  # network trouble: let the real calls report it
        logger.debug("API key probe failed: %s", e)
    return None


def list_anthropic_models(api_key: str) -> list[dict]:
    """Models the API key can use, most recent first: [{"id", "name"}]. Raises ValueError with a readable reason."""
    if not (api_key or "").strip():
        raise ValueError("No Anthropic API key configured. Set it in Settings → API Key.")
    try:
        r = httpx.get(ANTHROPIC_MODELS_URL, params={"limit": 100}, timeout=10.0,
                      headers={"x-api-key": api_key.strip(), "anthropic-version": "2023-06-01"})
    except httpx.HTTPError as exc:
        raise ValueError(f"The Anthropic API cannot be reached: {type(exc).__name__}") from exc
    if r.status_code == 401:
        raise ValueError("API key invalid or expired (401 Unauthorized).")
    if r.status_code >= 400:
        raise ValueError(f"The Anthropic API answered {r.status_code}.")
    return [{"id": m["id"], "name": m.get("display_name") or m["id"]} for m in r.json().get("data", []) if m.get("id")]


# ── Differences between model generations ────────────────────────────────────
# Up to 4.6 a model takes a temperature and thinks only when asked. Later ones refuse sampling parameters and think by
# default: the thinking counts in max_tokens and comes first in the answer. Callers keep writing one kind of payload and
# reading content[0]["text"]; the two functions below absorb the difference.
_CLASSIC_MODEL = re.compile(r"^claude-(3|(opus|sonnet|haiku)-4(-[0-6])?(-\d{8})?$)")
_THINKING_ROOM = 6000                      # output tokens added for the thinking (a ceiling, not a cost)
_REFUSED_FIELDS: dict[str, set] = {}       # model → optional fields the API refused, learned at the first 400


def _fit_payload(payload: dict, model: str) -> dict:
    """The payload as this model accepts it."""
    out = {k: v for k, v in payload.items() if k != "json_schema"}   # json_schema: local-model hint only
    out["model"] = model
    if not _CLASSIC_MODEL.match(model):
        for field in ("temperature", "top_p", "top_k"):
            out.pop(field, None)
        out.setdefault("output_config", {"effort": "low"})
        # the recent tokenizer produces about 30 % more tokens for the same text
        out["max_tokens"] = int(out.get("max_tokens", 1024) * 1.3) + _THINKING_ROOM
    for field in _REFUSED_FIELDS.get(model, ()):
        out.pop(field, None)
    return out


def _learn_refusal(model: str, payload: dict, message: str) -> bool:
    """Note the optional field a 400 complains about. True when the call is worth sending again without it."""
    text = (message or "").lower()
    for field, words in (("output_config", ("output_config", "effort")), ("temperature", ("temperature",))):
        if field in payload and any(w in text for w in words):
            _REFUSED_FIELDS.setdefault(model, set()).add(field)
            return True
    return False


def _text_only(body: dict) -> dict:
    """Keep the text blocks: a thinking block may come before the answer."""
    blocks = [b for b in body.get("content") or [] if b.get("type", "text") == "text"]
    if not blocks:
        logger.warning("Anthropic answer without text (stop_reason=%s)", body.get("stop_reason"))
        blocks = [{"type": "text", "text": ""}]
    return {**body, "content": blocks}


def _call_anthropic(api_key: str, payload: dict, timeout: float,
                    max_retries: int, task_id: int | None) -> dict:
    """Call Anthropic API with exponential backoff on 429."""
    _uses_cache = (
        isinstance(payload.get("system"), list)
        and any(
            isinstance(s, dict) and "cache_control" in s
            for s in payload.get("system", [])
        )
    )

    headers = {
        "x-api-key":         api_key,
        "anthropic-version": "2023-06-01",
        "content-type":      "application/json",
    }
    model = active_model({**_get_backend_config(), "backend": BACKEND_ANTHROPIC})
    asked, payload = payload, _fit_payload(payload, model)
    if not _CLASSIC_MODEL.match(model):
        timeout = max(timeout, 180.0)       # the model thinks before it answers
    wait = 20
    for attempt in range(max_retries + 1):
        response = httpx.post(
            ANTHROPIC_API_URL,
            headers=headers,
            json=payload,
            timeout=timeout,
        )

        if response.status_code == 429:
            if attempt < max_retries:
                logger.warning(
                    "Rate limit (attempt %d/%d) — waiting %ds…",
                    attempt + 1, max_retries, wait,
                )
                _time.sleep(wait)
                wait = min(wait * 2, 320)
                continue
            else:
                logger.error("Rate limit: max retries exhausted")
                response.raise_for_status()

        if not response.is_success:
            if response.status_code == 400 and attempt < max_retries and _learn_refusal(model, payload, response.text):
                logger.info("Model %s refuses an optional parameter — sent again without it", model)
                payload = _fit_payload(asked, model)
                continue
            if response.status_code == 404:
                logger.error("Anthropic model '%s' is not available (retired, or wrong name). "
                             "Choose another one in Settings → LLM Backend.", model)
            if response.status_code == 400:
                logger.error(
                    "Anthropic API 400 — Body: %s", response.text[:500]
                )
            response.raise_for_status()

        body  = response.json()
        usage = body.get("usage", {})
        _in   = usage.get("input_tokens",  0)
        _out  = usage.get("output_tokens", 0)
        _cc   = usage.get("cache_creation_input_tokens", 0)
        _cr   = usage.get("cache_read_input_tokens", 0)
        USAGE.record(input_tokens=_in, output_tokens=_out,
                     cache_creation_input_tokens=_cc,
                     cache_read_input_tokens=_cr)

        if _uses_cache and _cr > 0:
            logger.debug("Prompt cache HIT: %d tokens read (creation=%d)", _cr, _cc)

        return _text_only(body)

    return {}


def _is_repeat_loop(response) -> bool:
    """Ollama's answer when it aborted a generation stuck repeating the same token."""
    return response.status_code >= 500 and "repeat limit" in (getattr(response, "text", "") or "").lower()


_ARRAY_SCHEMA = {"type": "array", "items": {"type": "object"}}


def _json_format_for(prompt: str):
    """Ollama ``format`` for JSON mode: an array schema when the prompt asks for a JSON array
    (and not for an object), else "json" (any object)."""
    import re as _re
    text = (prompt or "")[-4000:]              # the output instructions sit at the end of the prompt
    wants_array = bool(_re.search(r"json\s+array|return\s+\[\]|array\s+of\s+(json\s+)?objects", text, _re.I))
    wants_object = bool(_re.search(r"(return|respond with|output)\s+(only\s+)?(a\s+|one\s+)?(valid\s+)?json\s+object", text, _re.I))
    insists_array = bool(_re.search(r"(only|with|one)\s+(a\s+|the\s+|valid\s+|one\s+)*json\s+array", text, _re.I))
    if insists_array:
        return _ARRAY_SCHEMA
    return _ARRAY_SCHEMA if wants_array and not wants_object else "json"


def _dump_exchange(request_payload: dict, response_body: dict) -> None:
    """Diagnostics: with STRADA_DUMP_PROMPTS=<n>, the first n Ollama exchanges of the process are written
    to logs/prompts/ (request and answer, as sent and received). Off by default: prompts carry corpus text."""
    import os as _os
    limit = _os.environ.get("STRADA_DUMP_PROMPTS", "")
    if not limit.isdigit() or _DUMPED[0] >= int(limit):
        return
    try:
        import datetime as _dt
        folder = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))),
                               "logs", "prompts")
        _os.makedirs(folder, exist_ok=True)
        _DUMPED[0] += 1
        name = f"{_dt.datetime.now():%Y%m%d-%H%M%S}-{_DUMPED[0]:03d}.json"
        with open(_os.path.join(folder, name), "w", encoding="utf-8") as fh:
            _json.dump({"request": request_payload, "response": response_body}, fh, ensure_ascii=False, indent=1)
    except Exception as exc:  # diagnostics never break a call
        logger.debug("prompt dump failed: %s", exc)


_DUMPED = [0]


_CHARS_PER_TOKEN = 4.0          # measured on Qwen3 with STRADA prompts (FR/EN mix): 4.3–4.7; 4 keeps a margin
_TRUNC_MARK = "\n…[passage truncated for context window]…\n"


def _closing_sections(text: str, max_chars: int) -> str:
    """The longest run of closing '## ' sections (instructions, schema) that fits in max_chars."""
    import re as _re
    for m in _re.finditer(r"\n## ", text):
        if len(text) - m.start() <= max_chars:
            return text[m.start():]
    return text[-int(max_chars / 3):] if max_chars > 0 else ""


def fit_prompt_to_context(system_text: str, user_text: str, in_budget_tokens: int, num_ctx: int) -> tuple:
    """Fit system + user into the input budget of an Ollama context window. Returns (user_text, truncated).

    The system prompt is never cut (it carries the rules and the catalogues). The user part keeps its
    beginning (the passage) and its last section (the instructions and the output schema); the middle
    (enrichment context) goes first. When even that does not fit, the overflow is logged loudly: Ollama
    would otherwise drop the oldest tokens silently, i.e. part of the system prompt.
    """
    budget_chars = int(in_budget_tokens * _CHARS_PER_TOKEN) - len(system_text or "")
    if len(user_text) <= budget_chars:
        return user_text, False
    need = int((len(system_text or "") + len(user_text)) / _CHARS_PER_TOKEN) + (num_ctx - in_budget_tokens)
    tail = _closing_sections(user_text, int(max(budget_chars, 0) * 0.6))
    head_room = budget_chars - len(tail) - len(_TRUNC_MARK)
    if head_room < 500:
        logger.error(
            "Ollama prompt does not fit: ~%d tokens needed, num_ctx=%d — part of the prompt will be lost. "
            "Raise num_ctx in Settings → LLM tuning.", need, num_ctx)
        return user_text, False
    fitted = user_text[:head_room] + _TRUNC_MARK + tail
    logger.warning("Ollama prompt truncated: %d → %d chars (num_ctx=%d, ~%d tokens needed)",
                   len(user_text), len(fitted), num_ctx, need)
    return fitted, True


def _call_ollama(payload: dict, ollama_url: str, ollama_model: str,
                 timeout: float) -> dict:
    """
    Call a local Ollama server using its /api/chat endpoint.

    Ollama accepts OpenAI-style messages. We extract the prompt from the
    Anthropic-format payload and convert it transparently.

    Returns a dict shaped like an Anthropic response so all callers
    work without modification.
    """
    # Extract text from Anthropic payload
    system_text = ""
    system = payload.get("system", "")
    if isinstance(system, list):
        system_text = "\n".join(
            s["text"] for s in system if isinstance(s, dict) and "text" in s
        )
    elif isinstance(system, str):
        system_text = system

    messages_raw = payload.get("messages", [])
    user_text = ""
    for m in messages_raw:
        if m.get("role") == "user":
            c = m.get("content", "")
            user_text = c if isinstance(c, str) else str(c)
            break

    # Build Ollama /api/chat request
    ollama_messages = []
    if system_text:
        ollama_messages.append({"role": "system",    "content": system_text})
    ollama_messages.append(    {"role": "user",      "content": user_text})

    # ── Tunable runtime parameters ───────────────────────────────────────────
    # num_ctx, output budget, sampling, offloading, keep-alive and thinking come from the
    # settings panel (packages/settings/services/llm_tuning_service.py) and are read on every
    # call, so a change applies to the next request. Defaults reproduce the former constants
    # (num_ctx 8192, 1024 output tokens, temperature 0.2) — sized for phi3 on a 4 GB GPU.
    from packages.settings.services import llm_tuning_service as _tuning
    _vals       = _tuning.effective(None, ollama_model)
    _NUM_CTX    = _vals["num_ctx"]
    _OUT_BUDGET = min(payload.get("max_tokens", _vals["num_predict"]), _vals["num_predict"])
    _IN_BUDGET  = max(512, _NUM_CTX - _OUT_BUDGET)

    fitted, _truncated = fit_prompt_to_context(system_text, user_text, _IN_BUDGET, _NUM_CTX)
    if _truncated:
        ollama_messages[-1]["content"] = fitted

    ollama_payload = {
        "model":    ollama_model,
        "messages": ollama_messages,
        "stream":   False,
        "options":  {**_tuning.build_options(_vals), "num_predict": _OUT_BUDGET,
                     **({"temperature": 0.0} if REPLAY_GREEDY.get() else {})},
        "keep_alive": _tuning.keep_alive_value(_vals["keep_alive"]),
    }
    if _vals["json_mode"]:
        # "json" constrains the answer to a JSON *object*: a prompt asking for a JSON array then
        # gets {} or its first item only (every "Discover from documents" returned nothing, 25 Nov
        # 2026). Such prompts get a schema whose root is an array (Ollama structured outputs).
        # A caller may give the exact schema (payload["json_schema"]): Ollama then constrains the
        # answer to it, which small models need — given only a JSON template in the prompt they
        # tend to copy it ({"name": "string", ...}).
        ollama_payload["format"] = payload.get("json_schema") or \
            _json_format_for(user_text if isinstance(user_text, str) else "")
    _thinks = _tuning.FAMILIES[_tuning.family_of(ollama_model)]["think"]
    _think = _tuning.resolve_think(_vals["think"], _vals["json_mode"]) if _thinks else None
    if _think is not None:
        ollama_payload["think"] = _think

    url = ollama_url.rstrip("/") + "/api/chat"
    logger.debug("Ollama request → %s  model=%s", url, ollama_model)

    response = httpx.post(url, json=ollama_payload, timeout=timeout)
    if not response.is_success and _is_repeat_loop(response):
        # The model looped (Ollama aborts on a long run of the same token). Typical of a reasoning
        # model at a near-greedy temperature, or of JSON mode padding with whitespace. Retry once
        # without thinking, with a firmer repeat penalty and a little more temperature.
        _opts = ollama_payload["options"]
        ollama_payload["options"] = {**_opts, "repeat_penalty": max(_opts.get("repeat_penalty") or 1.0, 1.15),
                                     "temperature": max(_opts.get("temperature") or 0.0, 0.4)}
        if _thinks:
            ollama_payload["think"] = False
        _meter(retry=True)
        logger.warning("Ollama: the model looped (token repeat limit); retrying once with thinking off, "
                       "repeat_penalty %.2f, temperature %.2f", ollama_payload["options"]["repeat_penalty"],
                       ollama_payload["options"]["temperature"])
        response = httpx.post(url, json=ollama_payload, timeout=timeout)
    if not response.is_success:
        logger.error("Ollama %s error: %s", response.status_code, response.text[:300])
        response.raise_for_status()

    body = response.json()
    content_text = body.get("message", {}).get("content", "")
    _dump_exchange(ollama_payload, body)

    # Estimate token counts from Ollama stats (prompt_eval_count / eval_count)
    _in  = body.get("prompt_eval_count", 0)
    _out = body.get("eval_count",        0)
    USAGE.record(input_tokens=_in, output_tokens=_out)

    logger.debug("Ollama response: %d in / %d out tokens", _in, _out)
    try:
        _tuning.observe(
            model=ollama_model, prompt_tokens=_in, output_tokens=_out, num_ctx=_NUM_CTX,
            num_predict=_OUT_BUDGET, done_reason=body.get("done_reason", ""), truncated_prompt=_truncated,
            load_ms=body.get("load_duration", 0) / 1e6, eval_ms=body.get("eval_duration", 0) / 1e6,
            total_ms=body.get("total_duration", 0) / 1e6,
        )
    except Exception as _exc:  # noqa: BLE001 — measurements must never break a call
        logging.getLogger(__name__).debug("ignored: %s", _exc)

    # Return Anthropic-shaped response
    return {
        "id":      "ollama-local",
        "type":    "message",
        "role":    "assistant",
        "model":   ollama_model,
        "content": [{"type": "text", "text": content_text}],
        "usage":   {"input_tokens": _in, "output_tokens": _out},
        "stop_reason": "end_turn",
    }


def _call_mock(payload: dict) -> dict:
    """
    Return a minimal valid Anthropic-shaped response without any network call.
    Used for CI, unit tests, and offline UI development.

    The mock returns a JSON string that satisfies the schema expected by
    signal_service, score_service, and tif_agent_service parsers.
    """
    mock_text = _json.dumps({
        "signals": [],
        "score_proposal": None,
        "projection": None,
        "_mock": True,
        "_note": "STRADA mock backend — no LLM call made",
    })
    USAGE.record(input_tokens=0, output_tokens=0)
    logger.debug("Mock backend: returning empty response")
    return {
        "id":      "mock-0000",
        "type":    "message",
        "role":    "assistant",
        "model":   "mock",
        "content": [{"type": "text", "text": mock_text}],
        "usage":   {"input_tokens": 0, "output_tokens": 0},
        "stop_reason": "end_turn",
    }


# ── Public entry point (unchanged signature) ──────────────────────────────────

def _anthropic_post_with_retry(
    api_key: str,
    payload: dict,
    timeout: float = 45.0,
    max_retries: int = 5,
    task_id: int | None = None,
) -> dict:
    """
    Unified LLM call — dispatches to the configured backend.

    Backend is read at call time from AppSetting "llm.backend"
    (or env var STRADA_LLM_BACKEND).  No server restart needed.

    Backends:
      anthropic  — Anthropic API (production)
      ollama     — Local Ollama server (development, zero cost)
      mock       — Static response  (CI / offline UI work)

    Raises LLMBackendUnavailable, before anything is sent, when the backend is missing, unreadable or unknown.
    """
    # Backend config: one resolver for the dispatcher and for signal provenance.
    _cfg = _get_backend_config()
    backend = _cfg["backend"]
    if backend not in BACKENDS:
        raise LLMBackendUnavailable(_cfg.get("problem") or _backend_problem(backend, False, False))

    # ── Dispatch ──────────────────────────────────────────────────────────────
    # For local backends (ollama), multiply timeout to account for GPU/CPU speed.
    # Anthropic API: keep original timeout (fast, remote).
    # Ollama: multiply by OLLAMA_TIMEOUT_FACTOR (env var > AppSetting > default 3x).
    if backend == BACKEND_OLLAMA:
        _factor_str = os.environ.get("STRADA_OLLAMA_TIMEOUT_FACTOR", "")
        if not _factor_str:
            try:
                from core.database import SessionLocal as _SL
                from core.models import get_setting
                _db = _SL()
                try:
                    _factor_str = get_setting(_db, "llm.ollama_timeout_factor", "3")
                finally:
                    _db.close()
            except Exception:
                _factor_str = "3"
        try:
            _factor = max(1.0, float(_factor_str))
        except ValueError:
            _factor = 3.0
        timeout = timeout * _factor

    if REPLAY_GREEDY.get() and backend != BACKEND_OLLAMA:
        payload = {**payload, "temperature": 0}        # a replay samples greedily (§7)

    if backend == BACKEND_MOCK:
        logger.info("LLM backend: MOCK (no API call)")
        return _call_mock(payload)

    elif backend == BACKEND_OLLAMA:
        ollama_url, ollama_model = _cfg["ollama_url"], _cfg["ollama_model"]
        logger.info("LLM backend: OLLAMA  url=%s  model=%s", ollama_url, ollama_model)
        return _call_ollama(payload, ollama_url, ollama_model, timeout)

    elif backend == BACKEND_ANTHROPIC:            # only when it is the explicit choice, never as a fallback
        if not api_key:
            logger.error("Anthropic backend selected but no API key provided")
        return _call_anthropic(api_key, payload, timeout, max_retries, task_id)

    raise LLMBackendUnavailable(_backend_problem(backend, False, False))


# ── Unified LLM routing helper ────────────────────────────────────────────────
# Every LLM call in STRADA MUST go through this function.
# It reads _get_backend_config() and routes to Ollama or Anthropic transparently.
# Never call _anthropic_post_with_retry() or _call_ollama() directly from services.

def llm_call(
    payload: dict,
    api_key: str = "",
    timeout: float = 60.0,
    db=None,
) -> dict:
    """
    Unified LLM routing entry point for all STRADA services.

    Routes to the backend configured in admin settings:
    - Ollama (local, zero cost, confidential) — when BACKEND_OLLAMA is configured
    - Anthropic API (external) — when Anthropic backend is configured

    SECURITY: Documents are confidential. This function ensures they are NEVER
    sent to an external API when the admin has configured a local backend, and that nothing is
    sent at all when STRADA is not sure of the backend (LLMBackendUnavailable).

    Args:
        payload  : Anthropic-format payload dict (model, messages, max_tokens, system)
        api_key  : Anthropic API key (ignored when Ollama is active)
        timeout  : Request timeout in seconds
        db       : SQLAlchemy session for reading backend config (optional)

    Returns:
        Anthropic-format response dict with content[0].text
    """
    try:
        from core.write_lock_guard import warn_if_holding_writes
        warn_if_holding_writes("llm_call")
    except Exception as _exc:                          # diagnostics only, never in the way of the call
        logging.getLogger(__name__).debug("ignored: %s", _exc)
    # One dispatcher only: _anthropic_post_with_retry reads the active backend (environment, then
    # settings) at call time and routes to Ollama, the mock or Anthropic with the configured URL,
    # model and timeout factor. This function used to carry a second Ollama branch that read the
    # wrong configuration keys and always fell back to the default URL and model.
    return _anthropic_post_with_retry(
        api_key = api_key or "",
        payload = payload,
        timeout = timeout,
    )
