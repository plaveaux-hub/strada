"""
core/pipeline/vocab_loader.py — VOCAB-01: Runtime vocabulary loader.

Loads ENTITY_KEYWORDS from data/anchor_keywords.yaml when the file exists,
falling back to the hardcoded Python dicts in anchor_keywords.py.

Consumers import via:
    from core.pipeline.vocab_loader import load_entity_keywords
    ENTITY_KEYWORDS = load_entity_keywords()

The YAML file can be edited by an admin through the Settings UI without
touching Python code.  A server restart is required to pick up changes.

YAML structure (mirrors ENTITY_KEYWORDS):
    dc_people:
      fr:
        - "steward"
        - "data steward"
      en:
        - "steward"
        - ...
    dc_process:
      ...

Languages currently supported: fr, en (de, nl are extension placeholders).
"""

from __future__ import annotations

import logging
import os
from typing import Optional

logger = logging.getLogger("strada.vocab_loader")

# Path to the editable YAML vocabulary file
_YAML_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "data",
    "anchor_keywords.yaml",
)

# Module-level cache — loaded once at first import
_cached: Optional[dict] = None


def _load_yaml(path: str) -> dict:
    """Load and parse the YAML file. Returns dict with sets (not lists)."""
    try:
        import yaml  # pyyaml
    except ImportError:
        # Minimal YAML parser for our simple structure (no pyyaml dep at runtime)
        return _parse_yaml_minimal(path)

    with open(path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f)

    if not isinstance(raw, dict):
        raise ValueError("anchor_keywords.yaml must be a YAML mapping at root level")

    # Convert lists back to sets (YAML emits lists, pipeline expects sets)
    result = {}
    for cat, langs in raw.items():
        if not isinstance(langs, dict):
            continue
        result[cat] = {}
        for lang, terms in langs.items():
            if isinstance(terms, list):
                result[cat][lang] = set(str(t).lower().strip() for t in terms if t)
            elif isinstance(terms, set):
                result[cat][lang] = terms
    return result


def _parse_yaml_minimal(path: str) -> dict:
    """
    Zero-dependency YAML parser for the anchor_keywords.yaml format.
    Handles: top-level keys, two-level indented keys, list items (- item).
    Does NOT handle: anchors, aliases, multiline scalars, flow style.
    """
    result: dict = {}
    current_cat: Optional[str] = None
    current_lang: Optional[str] = None

    with open(path, "r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.rstrip()
            if not line or line.lstrip().startswith("#"):
                continue

            indent = len(line) - len(line.lstrip())
            content = line.strip()

            if indent == 0 and content.endswith(":"):
                # Top-level category key
                current_cat = content[:-1]
                current_lang = None
                result.setdefault(current_cat, {})

            elif indent == 2 and content.endswith(":") and current_cat:
                # Language key
                current_lang = content[:-1]
                result[current_cat].setdefault(current_lang, set())

            elif indent == 4 and content.startswith("- ") and current_cat and current_lang:
                # Term list item
                term = content[2:].strip().strip('"').strip("'").lower()
                if term:
                    result[current_cat][current_lang].add(term)

    return result


def load_entity_keywords(force_reload: bool = False) -> dict:
    """
    Return ENTITY_KEYWORDS dict.

    Priority:
      1. data/anchor_keywords.yaml (if exists and parseable)
      2. anchor_keywords.ENTITY_KEYWORDS (Python hardcoded fallback)

    Result is cached after first call. Pass force_reload=True to bust cache
    (used by the admin settings UI after a save).
    """
    global _cached

    if _cached is not None and not force_reload:
        return _cached

    if os.path.isfile(_YAML_PATH):
        try:
            loaded = _load_yaml(_YAML_PATH)
            if loaded:
                logger.info(
                    "vocab_loader: loaded %d categories from %s",
                    len(loaded),
                    _YAML_PATH,
                )
                _cached = loaded
                return _cached
            else:
                logger.warning("vocab_loader: YAML file is empty — using Python defaults")
        except Exception as exc:
            logger.error(
                "vocab_loader: failed to parse %s (%s) — using Python defaults",
                _YAML_PATH,
                exc,
            )

    # Fallback: hardcoded Python constants
    from core.pipeline.anchor_keywords import ENTITY_KEYWORDS as _PY_KEYWORDS
    _cached = _PY_KEYWORDS
    logger.debug("vocab_loader: using hardcoded Python ENTITY_KEYWORDS")
    return _cached


def reload_keywords() -> dict:
    """Force reload from YAML. Called by admin settings after saving edits."""
    return load_entity_keywords(force_reload=True)


def get_yaml_path() -> str:
    """Return absolute path to the YAML vocabulary file."""
    return _YAML_PATH


def yaml_exists() -> bool:
    """Return True if the YAML override file is present."""
    return os.path.isfile(_YAML_PATH)


def save_yaml(content: str) -> None:
    """
    Write new YAML content to the vocabulary file and bust the cache.

    Validates the content can be parsed before writing to avoid
    corrupting the file with invalid YAML.
    """
    import tempfile

    # Validate by trying to parse
    tmp = tempfile.NamedTemporaryFile(
        mode="w", suffix=".yaml", delete=False, encoding="utf-8"
    )
    try:
        tmp.write(content)
        tmp.close()
        parsed = _load_yaml(tmp.name)
        if not parsed:
            raise ValueError("YAML parsed to empty dict — check structure")
    finally:
        os.unlink(tmp.name)

    # Write validated content
    with open(_YAML_PATH, "w", encoding="utf-8") as f:
        f.write(content)

    # Bust cache so next request picks up changes
    reload_keywords()
    logger.info("vocab_loader: saved and reloaded %s (%d bytes)", _YAML_PATH, len(content))
