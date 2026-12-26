"""
core/ai_json.py — Robust JSON extraction from AI responses.

LLMs sometimes return JSON surrounded by:
  - markdown fences (```json ... ```)
  - preamble text ("Here is the result: [...]")
  - trailing text or comments after the closing bracket
  - trailing commas before } or ] (invalid JSON)
  - single-quoted strings instead of double-quoted

This module provides safe_parse_ai_json() which handles all these cases.
"""

import json
import re
import logging

logger = logging.getLogger("strada.ai_json")


def safe_parse_ai_json(raw: str, expect_type=None):
    """
    Robustly parse a JSON value from an AI response string.

    Args:
        raw:         Raw text returned by the LLM.
        expect_type: Optional type to validate (list, dict).
                     Returns None if parsed value is not of this type.

    Returns:
        Parsed Python object, or None on failure.
    """
    if not raw:
        return None

    text = raw.strip()

    # 1. Strip markdown fences — handles ```json, ```JSON, ``` alone
    text = re.sub(r'^```[a-zA-Z]*\s*', '', text)
    text = re.sub(r'\s*```\s*$', '', text)
    text = text.strip()

    # 2. Extract first JSON array or object if surrounded by prose
    #    Find the outermost [ ] or { }
    first_bracket = -1
    first_char = None
    for i, ch in enumerate(text):
        if ch in ('[', '{'):
            first_bracket = i
            first_char = ch
            break

    if first_bracket > 0:
        # There's preamble text — strip it
        text = text[first_bracket:]

    if not text:
        return None

    # 3. Find the matching closing bracket
    close_char = ']' if first_char == '[' else '}'
    if first_char:
        depth = 0
        end_pos = -1
        in_string = False
        escape_next = False
        for i, ch in enumerate(text):
            if escape_next:
                escape_next = False
                continue
            if ch == '\\' and in_string:
                escape_next = True
                continue
            if ch == '"' and not escape_next:
                in_string = not in_string
                continue
            if not in_string:
                if ch in ('[', '{'):
                    depth += 1
                elif ch in (']', '}'):
                    depth -= 1
                    if depth == 0:
                        end_pos = i
                        break
        if end_pos >= 0:
            text = text[:end_pos + 1]

    # 4. Remove trailing commas before ] or } (common LLM mistake)
    text = re.sub(r',\s*([}\]])', r'\1', text)

    # 5. Remove JavaScript-style // comments (another common LLM mistake)
    text = re.sub(r'//[^\n]*', '', text)

    # 6. Attempt parse — with truncation recovery for arrays
    try:
        result = json.loads(text)
        if expect_type is not None and not isinstance(result, expect_type):
            logger.warning(
                "safe_parse_ai_json: expected %s, got %s",
                expect_type.__name__, type(result).__name__,
            )
            return None
        return result
    except json.JSONDecodeError as e:
        # Recovery: if this is a truncated JSON array, extract complete objects
        if text.lstrip().startswith('['):
            recovered = _recover_truncated_array(text)
            if recovered is not None:
                logger.warning(
                    "safe_parse_ai_json: recovered %d items from truncated array (original error: %s)",
                    len(recovered), e,
                )
                if expect_type is not None and not isinstance(recovered, expect_type):
                    return None
                return recovered
        logger.warning("safe_parse_ai_json failed: %s | text[:200]=%r", e, text[:200])
        return None


def _recover_truncated_array(text: str) -> list | None:
    """
    Extract all complete JSON objects from a truncated JSON array.

    Strategy: scan character by character tracking depth and string state.
    Collect every substring that forms a complete top-level object { }.
    """
    results = []
    i = 0
    n = len(text)

    # Skip to first [
    while i < n and text[i] != '[':
        i += 1
    i += 1  # skip [

    while i < n:
        # Skip whitespace and commas between objects
        while i < n and text[i] in ' \t\n\r,':
            i += 1
        if i >= n or text[i] == ']':
            break
        if text[i] != '{':
            break

        # Track this object
        start = i
        depth = 0
        in_string = False
        escape_next = False

        while i < n:
            ch = text[i]
            if escape_next:
                escape_next = False
                i += 1
                continue
            if ch == '\\' and in_string:
                escape_next = True
                i += 1
                continue
            if ch == '"':
                in_string = not in_string
            elif not in_string:
                if ch == '{':
                    depth += 1
                elif ch == '}':
                    depth -= 1
                    if depth == 0:
                        # Complete object found
                        obj_str = text[start:i + 1]
                        # Fix trailing commas inside this object
                        obj_str = re.sub(r',\s*([}\]])', r'\1', obj_str)
                        try:
                            obj = json.loads(obj_str)
                            results.append(obj)
                        except json.JSONDecodeError:
                            pass  # Skip malformed object
                        i += 1
                        break
            i += 1
        else:
            # Reached end of string without closing — object is incomplete, stop
            break

    return results if results else None


class _JsonInvalid:
    """Sentinel for ``safe_json_field(..., default=JSON_INVALID)``: lets a caller tell "missing or
    malformed" apart from any real JSON value, including an empty list or object."""
    __slots__ = ()

    def __repr__(self):
        return "JSON_INVALID"

    def __bool__(self):
        return False


JSON_INVALID = _JsonInvalid()


def safe_json_field(value, default=None, expect_type=None):
    """
    Safe json.loads for DB-stored JSON fields.

    Replaces the common pattern:
        json.loads(field or "[]")   →  safe_json_field(field, default=[])
        json.loads(field or "{}")   →  safe_json_field(field, default={})

    Returns `default` on None, empty string, or parse error.
    If expect_type is given (list, dict), returns default if the parsed
    value is not of that type.

    Special case: if expect_type=list and parsed is a dict, attempt to
    coerce by wrapping values() — handles Ollama phi3 fallback responses
    where the model returns {"0": {...}, "1": {...}} instead of [{...}, {...}].
    """
    if value is None or value == "" or value == b"":
        return default if default is not None else []
    try:
        # Already decoded (a JSON column read back as dict/list): use it as is.
        # Anything else that is not text is not JSON: same outcome as a parse error.
        if isinstance(value, (dict, list)):
            parsed = value
        elif isinstance(value, (str, bytes, bytearray)):
            parsed = json.loads(value)
        else:
            raise TypeError(f"not JSON text: {type(value).__name__}")
        if expect_type is not None and not isinstance(parsed, expect_type):
            # Coerce dict → list when a list is expected (Ollama phi3 quirk)
            if expect_type is list and isinstance(parsed, dict):
                # An empty object means "nothing found": JSON mode (Ollama format=json) forces an
                # object, so a model with nothing to return answers {} instead of [].
                if not parsed:
                    return []
                values = list(parsed.values())
                # Envelope with one list, e.g. {"business_targets": [...]} or {"items": [...]}.
                if len(values) == 1 and isinstance(values[0], list):
                    return values[0]
                if all(isinstance(v, (dict, list)) for v in values):
                    # Index-keyed collection, e.g. {"0": {...}, "1": {...}}
                    # — genuine Ollama phi3 quirk, each value IS an item.
                    logger.warning(
                        "safe_json_field: coerced dict→list (%d items) — "
                        "likely Ollama JSON format issue",
                        len(values),
                    )
                    return values
                # Flat object (values are scalars, e.g. {"name":..,"confidence":..}): the model
                # returned a single item without the wrapping array. Wrap it, unless every value
                # is empty — an object of blanks is "nothing found", not an item.
                if all(v in (None, "", [], {}) for v in values):
                    return []
                logger.warning(
                    "safe_json_field: got a single flat JSON object where a list "
                    "was expected — wrapping as one-item list instead of "
                    "shredding into scalar values"
                )
                return [parsed]
            logger.warning("safe_json_field: expected %s, got %s", expect_type, type(parsed))
            return default if default is not None else []
        return parsed
    except (ValueError, TypeError) as e:
        logger.warning("safe_json_field: parse error on %r: %s", str(value)[:50], e)
        return default if default is not None else []


# ──────────────────────────────────────────────────────────────────────────────
# API key resolution — single source of truth
# ──────────────────────────────────────────────────────────────────────────────

import os as _os
import logging as _logging

_log = _logging.getLogger("strada.api_key")


def get_api_key(db) -> str:
    """Resolve the Anthropic API key: env var first, DB setting fallback.

    This is the single canonical implementation. All routes and services
    should import from here instead of defining their own _get_api_key().

    Args:
        db: SQLAlchemy Session (used only for the DB fallback).

    Returns:
        The API key string, or "" if not configured.
    """
    key = _os.environ.get("ANTHROPIC_API_KEY", "")
    if not key:
        try:
            from core.models import get_setting
            key = get_setting(db, "anthropic_api_key", "")
        except Exception as e:
            _log.debug("get_api_key: could not read from settings: %s", e)
    return key or ""


def complete_objects(raw: str) -> list:
    """The complete top-level objects of a JSON array cut by the output limit ("Unterminated string…"): the last,
    unfinished object is dropped, the others are kept. [] when nothing complete can be read. 16 Dec 2026: cutting
    at the last "}" closed an inner object and lost every signal of the answer."""
    import json as _json
    text = (raw or "").strip()
    start = text.find("[")
    if start < 0:
        return []
    decoder, out, i = _json.JSONDecoder(), [], start + 1
    while i < len(text):
        while i < len(text) and text[i] in " \t\r\n,":
            i += 1
        if i >= len(text) or text[i] != "{":
            break
        try:
            obj, i = decoder.raw_decode(text, i)
        except ValueError:
            break
        if isinstance(obj, dict):
            out.append(obj)
    return out
