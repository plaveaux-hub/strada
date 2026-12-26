"""
Shared utility functions for STRADA.

Pure functions with no dependencies on SQLAlchemy, FastAPI, or domain models.
"""
from core.timeutil import utcnow

import json
import re
import unicodedata
from datetime import datetime
from typing import Any, Optional


def safe_json_loads(value: Optional[str], default: Any = None) -> Any:
    """
    Safely parse a JSON string, returning default on failure.

    Used throughout STRADA for parsing JSON stored in Text columns
    (tags, conflicts, evidence_link_ids, etc.).
    """
    if not value:
        return default if default is not None else []
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return default if default is not None else []


def slugify(text: str, max_length: int = 200) -> str:
    """
    Convert text to a URL-safe slug.

    Used for generating clean identifiers from term names, project names, etc.
    """
    # Normalize unicode characters
    text = unicodedata.normalize("NFKD", text)
    text = text.encode("ascii", "ignore").decode("ascii")
    # Lowercase, replace non-alphanumeric with hyphens
    text = re.sub(r"[^\w\s-]", "", text.lower())
    text = re.sub(r"[-\s]+", "-", text).strip("-")
    return text[:max_length]


def truncate(text: str, length: int = 100, suffix: str = "…") -> str:
    """Truncate text to a maximum length, appending suffix if truncated."""
    if not text or len(text) <= length:
        return text or ""
    return text[: length - len(suffix)] + suffix


def now_utc() -> datetime:
    """Return the current UTC datetime. Centralizes timestamp creation for consistency."""
    return utcnow()
