"""
embedding_service.py — Embedding model catalogue, shared encoder cache and warm-up management.

Responsibilities:
    - EMBEDDING_MODELS : catalogue of supported sentence-transformer models
    - get_active_model_id()  : read current selection from AppSetting
    - set_active_model_id()  : persist selection + trigger warm-up
    - get_encoder()          : process-wide cached SentenceTransformer (one load per model)
    - encode_documents() / encode_queries() : the ONLY place that turns text into vectors
    - encoding_signature()   : fingerprint of everything that shapes stored vectors
    - warm_up_model()        : download + cache model in background thread
    - get_model_status()     : return download/ready state for the UI

Setting key: "rag.embedding_model"
Default:     "paraphrase-multilingual-mpnet-base-v2"

Catalogue fields
----------------
id              HuggingFace model id (also the value persisted in AppSetting).
dim             Output vector dimension. Verified against the loaded model at runtime.
max_seq_length  Token cap applied to the encoder. For the three original models this
                equals the library default they always ran with (256 / 128 / 128), so
                existing vectors stay valid. Never change it for a model that projects
                may already be pinned to: it alters the stored vectors.
doc_prefix /    Text prepended to indexed documents / queries (E5- and Qwen3-style
query_prefix    instruction models). ``doc_prefix`` shapes stored vectors, so it is
                part of the encoding signature; ``query_prefix`` is not.
encoding_rev    Bump manually when a change to this entry alters stored vectors in a
                way the other fields do not capture. Forces "re-index mandatory".
"""

import hashlib
import json
import logging
import re
import threading
import warnings
from collections import OrderedDict
from typing import Any, Optional

from sqlalchemy.orm import Session

# ── Suppress noisy HuggingFace / transformers startup warnings ────────────────
# These must be applied at module level (before sentence_transformers is ever
# imported) because transformers emits FutureWarning and symlink advisories
# during its own module initialisation — i.e. before our worker thread runs.
warnings.filterwarnings("ignore", category=FutureWarning, module="transformers")
warnings.filterwarnings("ignore", category=UserWarning,   module="transformers")
warnings.filterwarnings("ignore", category=FutureWarning, module="huggingface_hub")
warnings.filterwarnings("ignore", category=UserWarning,   module="huggingface_hub")
logging.getLogger("sentence_transformers").setLevel(logging.ERROR)
logging.getLogger("huggingface_hub").setLevel(logging.ERROR)
logging.getLogger("transformers").setLevel(logging.ERROR)
# ─────────────────────────────────────────────────────────────────────────────

logger = logging.getLogger("strada.embedding")

# ── Model catalogue ───────────────────────────────────────────────────────────

EMBEDDING_MODELS: list[dict] = [
    {
        "id":          "all-MiniLM-L6-v2",
        "label":       "MiniLM L6 v2",
        "size_mb":     80,
        "dim":         384,
        "max_seq_length": 256,
        "multilingual": False,
        "languages":   ["en"],
        "quality":     "basic",
        "description": "Fast and lightweight. English only. Suitable for prototyping or English-only deployments.",
        "tooltip":     (
            "Fastest model (80 MB). English only — poor quality on French, Dutch, Portuguese. "
            "Not recommended for STRADA deployments with multilingual documents."
        ),
        "recommended": False,
    },
    {
        "id":          "paraphrase-multilingual-MiniLM-L12-v2",
        "label":       "Multilingual MiniLM L12 v2",
        "size_mb":     470,
        "dim":         384,
        "max_seq_length": 128,
        "multilingual": True,
        "languages":   ["en", "fr", "nl", "pt", "de", "es", "it", "+45"],
        "quality":     "good",
        "description": "Good multilingual quality across 50+ languages. Balanced speed/accuracy. Suitable for most STRADA deployments.",
        "tooltip":     (
            "470 MB — supports 50+ languages including FR, EN, NL, PT-BR. "
            "Good trade-off between speed and embedding quality. "
            "Recommended for deployments where corpus run speed is a priority."
        ),
        "recommended": False,
    },
    {
        "id":          "paraphrase-multilingual-mpnet-base-v2",
        "label":       "Multilingual MPNet Base v2",
        "size_mb":     1100,
        "dim":         768,
        "max_seq_length": 128,
        "multilingual": True,
        "languages":   ["en", "fr", "nl", "pt", "de", "es", "it", "+43"],
        "quality":     "best",
        "description": "Best multilingual quality. Handles long strategic document passages. Recommended for STRADA.",
        "tooltip":     (
            "1.1 GB — best semantic quality across all STRADA locales (FR, EN, NL, PT-BR). "
            "MPNet architecture outperforms MiniLM on longer sentences — better suited "
            "for strategic document passages. Downloaded once, cached locally. "
            "Recommended default for STRADA Data Office deployments."
        ),
        "recommended": True,
    },
    {
        "id":          "BAAI/bge-m3",
        "label":       "BGE-M3",
        "size_mb":     2270,
        "dim":         1024,
        "max_seq_length": 512,
        "multilingual": True,
        "languages":   ["en", "fr", "nl", "pt", "de", "es", "it", "+90"],
        "quality":     "best",
        "description": "Retrieval-oriented multilingual model, 100+ languages, long-context capable. Larger and slower than MPNet.",
        "tooltip":     (
            "2.3 GB — trained for retrieval rather than sentence similarity. 100+ languages and a "
            "context window of up to 8,192 tokens (STRADA caps it at 512 for speed). Vectors have "
            "1,024 dimensions, so switching to or from another model requires re-indexing. "
            "Not benchmarked on your data yet: compare it with the RAG quality check."
        ),
        "recommended": False,
    },
    {
        "id":          "Qwen/Qwen3-Embedding-0.6B",
        "label":       "Qwen3 Embedding 0.6B",
        "size_mb":     1190,
        "dim":         1024,
        "max_seq_length": 512,
        "multilingual": True,
        "languages":   ["en", "fr", "nl", "pt", "de", "es", "it", "+90"],
        "quality":     "best",
        "description": "Instruction-aware multilingual embedding model, 100+ languages, compact. Needs recent transformers.",
        "tooltip":     (
            "About 1.2 GB — instruction-aware: queries are sent with a task instruction. 100+ "
            "languages, 1,024 dimensions. Requires transformers >= 4.51 and sentence-transformers "
            ">= 2.7; if the status turns to Error, check those versions. "
            "Not benchmarked on your data yet: compare it with the RAG quality check."
        ),
        "recommended": False,
        "query_prefix": (
            "Instruct: Given a passage from a strategic document, retrieve the glossary "
            "terms and data capabilities it relates to\nQuery: "
        ),
    },
]

DEFAULT_MODEL_ID = "paraphrase-multilingual-mpnet-base-v2"
SETTING_KEY      = "rag.embedding_model"

# Defaults for optional catalogue fields.
_SPEC_DEFAULTS = {
    "max_seq_length": None,
    "doc_prefix":     "",
    "query_prefix":   "",
    "encoding_rev":   1,
}


def get_model_spec(model_id: str) -> Optional[dict]:
    """Return the catalogue entry for ``model_id`` (with optional fields defaulted), or None."""
    for m in EMBEDDING_MODELS:
        if m["id"] == model_id:
            return {**_SPEC_DEFAULTS, **m}
    return None


def model_slug(model_id: str) -> str:
    """DOM/JS-safe identifier for a model id (e.g. 'BAAI/bge-m3' -> 'BAAI_bge_m3')."""
    return re.sub(r"[^A-Za-z0-9_]", "_", model_id)


# ── In-process warm-up state ──────────────────────────────────────────────────
# Tracks download/init progress so the UI can display a live status.

_warm_up_state: dict = {
    # model_id → "idle" | "loading" | "ready" | "error"
}
_warm_up_errors: dict = {
    # model_id → last load error message (cleared on success)
}
_warm_up_lock = threading.Lock()


def get_model_status(model_id: str) -> str:
    """Return current warm-up state for a model: idle | loading | ready | error."""
    return _warm_up_state.get(model_id, "idle")


def get_model_error(model_id: str) -> str:
    """Return the last load error for a model ('' when none)."""
    return _warm_up_errors.get(model_id, "")


def get_all_model_statuses() -> dict[str, str]:
    """Return status dict for all catalogue models."""
    return {m["id"]: get_model_status(m["id"]) for m in EMBEDDING_MODELS}


# ── Shared encoder cache ──────────────────────────────────────────────────────
# One SentenceTransformer per model per process. Before this cache the pgvector
# backend re-instantiated the model on every embed call (one disk load per query).
# At most _ENCODER_CACHE_MAX models stay resident (the active one plus the one
# being evaluated); the least recently used is dropped first.

_ENCODER_CACHE_MAX = 2
_ENCODER_CACHE: "OrderedDict[str, Any]" = OrderedDict()
_RUNTIME_DIMS: dict[str, int] = {}
_cache_lock = threading.Lock()
_load_locks: dict[str, threading.Lock] = {}


def _load_encoder(model_id: str):
    """Instantiate a SentenceTransformer and apply the catalogue's max_seq_length."""
    from sentence_transformers import SentenceTransformer  # type: ignore

    logger.info("Loading embedding model %r — this may take a while on first run...", model_id)
    try:
        model = SentenceTransformer(model_id)
    except (ImportError, OSError, RuntimeError, ValueError):
        raise
    except Exception as exc:        # the HTTP errors of the download (blocked or offline hub) have their own classes
        raise OSError(f"Embedding model {model_id!r} could not be loaded: {exc}") from exc
    spec = get_model_spec(model_id)
    if spec and spec["max_seq_length"]:
        try:
            model.max_seq_length = int(spec["max_seq_length"])
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("Could not set max_seq_length for %r: %s", model_id, exc)

    try:
        runtime_dim = int(model.get_sentence_embedding_dimension())
        _RUNTIME_DIMS[model_id] = runtime_dim
        if spec and spec["dim"] != runtime_dim:
            logger.warning(
                "Catalogue dim for %r is %d but the loaded model produces %d — "
                "using the runtime value. Update EMBEDDING_MODELS.",
                model_id, spec["dim"], runtime_dim,
            )
    except Exception as _exc:  # pragma: no cover - defensive
        logging.getLogger(__name__).debug("ignored: %s", _exc)
    return model


def get_encoder(model_id: str):
    """
    Return the cached encoder for ``model_id``, loading it on first use.

    Thread-safe: concurrent callers for the same model share a single load.
    Raises whatever SentenceTransformer raises (ImportError, OSError, ...).
    """
    with _cache_lock:
        enc = _ENCODER_CACHE.get(model_id)
        if enc is not None:
            _ENCODER_CACHE.move_to_end(model_id)
            return enc
        load_lock = _load_locks.setdefault(model_id, threading.Lock())

    with load_lock:
        with _cache_lock:
            enc = _ENCODER_CACHE.get(model_id)
            if enc is not None:
                return enc
        enc = _load_encoder(model_id)          # slow: download / disk / torch init
        with _cache_lock:
            _ENCODER_CACHE[model_id] = enc
            _ENCODER_CACHE.move_to_end(model_id)
            while len(_ENCODER_CACHE) > _ENCODER_CACHE_MAX:
                evicted, _ = _ENCODER_CACHE.popitem(last=False)
                logger.info("Embedding model %r evicted from cache", evicted)
        return enc


def get_model_dim(model_id: str) -> int:
    """Vector dimension for ``model_id``: runtime value when loaded, else the catalogue's."""
    if model_id in _RUNTIME_DIMS:
        return _RUNTIME_DIMS[model_id]
    spec = get_model_spec(model_id)
    return int(spec["dim"]) if spec else 0


def _encode(model_id: str, texts: list[str], prefix: str) -> list[list[float]]:
    if not texts:
        return []
    enc = get_encoder(model_id)
    payload = [f"{prefix}{t}" for t in texts] if prefix else list(texts)
    vectors = enc.encode(payload, convert_to_numpy=True, show_progress_bar=False)
    return vectors.tolist()


def encode_documents(model_id: str, texts: list[str]) -> list[list[float]]:
    """Embed texts that will be STORED in an index (applies the model's doc_prefix)."""
    spec = get_model_spec(model_id) or _SPEC_DEFAULTS
    return _encode(model_id, texts, spec["doc_prefix"])


def encode_queries(model_id: str, texts: list[str]) -> list[list[float]]:
    """Embed texts used to QUERY an index (applies the model's query_prefix)."""
    spec = get_model_spec(model_id) or _SPEC_DEFAULTS
    return _encode(model_id, texts, spec["query_prefix"])


def encoding_signature(model_id: str) -> str:
    """
    Short hash of everything that determines the vectors stored in an index:
    model id, output dimension, document prefix and catalogue ``encoding_rev``.

    Two indexes with the same signature are comparable; different signatures are not.
    ``max_seq_length`` is deliberately excluded — it only affects texts longer than
    the cap — and is tracked separately as a minor difference.
    """
    spec = get_model_spec(model_id) or {**_SPEC_DEFAULTS, "dim": 0}
    payload = json.dumps(
        {
            "id":     model_id,
            "dim":    get_model_dim(model_id),
            "prefix": spec["doc_prefix"],
            "rev":    spec["encoding_rev"],
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


# ── Settings helpers ──────────────────────────────────────────────────────────

def get_active_model_id(db: Session, *, tenant_id: str = "default") -> str:
    """Read the active embedding model id from AppSetting. Returns default if not set."""
    from packages.settings.services.settings_service import get_setting
    return get_setting(db, tenant_id=tenant_id, key=SETTING_KEY, default=DEFAULT_MODEL_ID)


def set_active_model_id(
    db: Session,
    *,
    tenant_id: str = "default",
    model_id: str,
    updated_by: int = None,
    warm_up: bool = True,
) -> str:
    """
    Persist the selected embedding model and optionally trigger background warm-up.

    Returns the model_id that was saved.
    Raises ValueError if model_id is not in EMBEDDING_MODELS catalogue.
    """
    valid_ids = {m["id"] for m in EMBEDDING_MODELS}
    if model_id not in valid_ids:
        raise ValueError(f"Unknown embedding model: {model_id!r}")

    from packages.settings.services.settings_service import set_setting
    set_setting(
        db,
        tenant_id=tenant_id,
        key=SETTING_KEY,
        value=model_id,
        category="integration",
        description="Sentence-transformer model used for RAG glossary and DC retrieval.",
        updated_by=updated_by,
    )
    db.commit()
    logger.info("Embedding model set to %r by user %s", model_id, updated_by)

    if warm_up:
        _trigger_warm_up(model_id)

    return model_id


def _trigger_warm_up(model_id: str) -> None:
    """Start a background thread to download and cache the model."""
    with _warm_up_lock:
        current = _warm_up_state.get(model_id)
        if current in ("loading", "ready"):
            logger.debug("Warm-up skipped — model %r already %s", model_id, current)
            return
        _warm_up_state[model_id] = "loading"
        _warm_up_errors.pop(model_id, None)

    t = threading.Thread(
        target=_warm_up_worker,
        args=(model_id,),
        daemon=True,
        name=f"embedding-warmup-{model_id[:20]}",
    )
    t.start()
    logger.info("Embedding warm-up started for %r (background thread)", model_id)


def _warm_up_worker(model_id: str) -> None:
    """Background: load the sentence-transformer model (triggers download if needed)."""
    try:
        _model = get_encoder(model_id)
        # Quick smoke test — ensures the model is fully operational
        _model.encode(["STRADA embedding warm-up test"], show_progress_bar=False)
        with _warm_up_lock:
            _warm_up_state[model_id] = "ready"
            _warm_up_errors.pop(model_id, None)
        logger.info("Embedding model %r ready.", model_id)
    except Exception as exc:
        with _warm_up_lock:
            _warm_up_state[model_id] = "error"
            _warm_up_errors[model_id] = str(exc)[:300]
        logger.error("Embedding model warm-up failed for %r: %s", model_id, exc)


def warm_up_active_model(db: Session, *, tenant_id: str = "default") -> None:
    """
    Called at STRADA startup to pre-warm the configured embedding model.
    Non-blocking — spawns a background thread.
    """
    model_id = get_active_model_id(db, tenant_id=tenant_id)
    _trigger_warm_up(model_id)


def get_catalogue() -> list[dict]:
    """Return the full model catalogue with current status injected."""
    statuses = get_all_model_statuses()
    return [
        {
            **_SPEC_DEFAULTS,
            **m,
            "status": statuses.get(m["id"], "idle"),
            "error":  get_model_error(m["id"]),
            "slug":   model_slug(m["id"]),
        }
        for m in EMBEDDING_MODELS
    ]
