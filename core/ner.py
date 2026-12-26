"""
core/ner.py — F-08: named-entity recognition for people, as an optional local backend with a fallback.

Backends, tried in this order unless STRADA_NER_BACKEND names one (auto | gliner | spacy | off):
  - GLiNER (`pip install gliner`, model `urchade/gliner_multi-v2.1`, multilingual: en, fr, de, es, it,
    nl, pt and more), label "person";
  - spaCy (`pip install spacy` and a model; `xx_ent_wiki_sm` is multilingual, or a per-language
    `*_core_news_sm`), entity label PER / PERSON.
The model name can be set with STRADA_NER_MODEL. Both run on-premise: no text leaves the machine.

When no backend is installed, available() is False and the callers keep their heuristic rules
(metadata_hints_service.looks_like_person, re_actor_service.looks_like_person_name) and, where they
use one, the LLM through llm_call(). NER only ever *confirms or rejects* a candidate name; it never
creates a stakeholder by itself.
"""
from __future__ import annotations

import logging
import os
import threading
from typing import Optional

logger = logging.getLogger("strada.ner")

_LOCK = threading.Lock()
_STATE: dict = {"loaded": False, "backend": None, "model": None, "error": None}
GLINER_DEFAULT = "urchade/gliner_multi-v2.1"
SPACY_DEFAULTS = ("xx_ent_wiki_sm", "en_core_web_sm")


def _wanted() -> str:
    return (os.environ.get("STRADA_NER_BACKEND") or "auto").strip().lower()


def _load_gliner():
    from gliner import GLiNER  # noqa: PLC0415 — optional dependency
    return GLiNER.from_pretrained(os.environ.get("STRADA_NER_MODEL") or GLINER_DEFAULT)


def _load_spacy():
    import spacy  # noqa: PLC0415 — optional dependency
    names = [os.environ["STRADA_NER_MODEL"]] if os.environ.get("STRADA_NER_MODEL") else list(SPACY_DEFAULTS)
    last = None
    for n in names:
        try:
            return spacy.load(n)
        except OSError as e:          # model not downloaded
            last = e
    raise last or OSError("no spaCy model")


def _ensure() -> None:
    if _STATE["loaded"]:
        return
    with _LOCK:
        if _STATE["loaded"]:
            return
        wanted = _wanted()
        order = {"auto": ("gliner", "spacy"), "gliner": ("gliner",), "spacy": ("spacy",)}.get(wanted, ())
        for name in order:
            try:
                _STATE["model"] = _load_gliner() if name == "gliner" else _load_spacy()
                _STATE["backend"] = name
                logger.info("NER backend: %s", name)
                break
            except Exception as e:  # noqa: BLE001 — ImportError, missing model, download refused
                _STATE["error"] = f"{name}: {e}"
        _STATE["loaded"] = True


def available() -> bool:
    _ensure()
    return _STATE["backend"] is not None


def status() -> dict:
    """For the settings page: which backend runs, or why none does."""
    _ensure()
    return {"backend": _STATE["backend"], "wanted": _wanted(), "error": None if _STATE["backend"] else _STATE["error"]}


def reset() -> None:
    """Forget the loaded backend (tests, or after installing a model)."""
    with _LOCK:
        _STATE.update({"loaded": False, "backend": None, "model": None, "error": None})


def persons(text: str, threshold: float = 0.5) -> Optional[list]:
    """Person names found in the text, or None when no backend is available."""
    if not available():
        return None
    text = (text or "")[:5000]
    if not text.strip():
        return []
    m = _STATE["model"]
    try:
        if _STATE["backend"] == "gliner":
            ents = m.predict_entities(text, ["person"], threshold=threshold)
            out = [e["text"] for e in ents if e.get("label") == "person"]
        else:
            out = [e.text for e in m(text).ents if e.label_ in ("PER", "PERSON")]
    except Exception as e:  # noqa: BLE001 — a model failure falls back to the heuristic
        logger.warning("NER failed, heuristic used: %s", e)
        return None
    seen, uniq = set(), []
    for n in out:
        n = " ".join(n.split())
        if n and n.lower() not in seen:
            seen.add(n.lower())
            uniq.append(n)
    return uniq


def is_person(name: str, context: str = "") -> Optional[bool]:
    """True / False when a backend can tell; None when none is available (the caller decides alone).

    The name is checked in its context when given (a sentence of the document), else on its own."""
    found = persons(f"{context} {name}".strip() if context else name)
    if found is None:
        return None
    key = " ".join((name or "").split()).lower()
    return any(key == f.lower() or key in f.lower() or f.lower() in key for f in found)
