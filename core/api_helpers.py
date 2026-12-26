"""
core/api_helpers.py
===================
Shared helpers for STRADA API routes.

Centralises patterns repeated across multiple route files to avoid duplication
(F-MAINT-02 from ISO 25010 Audit v0.64).
"""
from __future__ import annotations

import os
import logging

logger = logging.getLogger("strada.api_helpers")


def get_api_key(db=None) -> str:
    """
    Resolve the Anthropic API key.

    Resolution order:
      1. ANTHROPIC_API_KEY environment variable
      2. DB setting 'anthropic_api_key' (if db session provided)
      3. Empty string (caller should treat as "no key configured")

    This is the single source of truth for API key resolution across all
    STRADA routes and services. Replaces the inline pattern:
        api_key = os.environ.get("ANTHROPIC_API_KEY", "")
        if not api_key and db:
            api_key = get_setting(db, "anthropic_api_key", "")
    """
    api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not api_key and db is not None:
        try:
            from core.models import get_setting
            api_key = get_setting(db, "anthropic_api_key", "")
        except Exception as e:
            logger.debug("get_api_key: could not read DB setting: %s", e)
    return api_key or ""


# ── Values read from a request body: a wrong type is a refused request, never a server error ──

def body_text(value) -> str:
    """The text of a body field, whatever its JSON type ("" when absent)."""
    return "" if value is None else str(value).strip()


def body_int(value, default: int = 0) -> int:
    """The integer of a body field, or the default when it is not a number."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def body_rows(value) -> list:
    """The objects of a list sent in a body; anything else is left out."""
    return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


def body_ids(value) -> list:
    """The integer ids of a list sent in a body; anything else is left out."""
    return [int(i) for i in value if str(i).isdigit()] if isinstance(value, list) else []


def body_map(value) -> dict:
    """An object sent in a body, or an empty one."""
    return value if isinstance(value, dict) else {}
