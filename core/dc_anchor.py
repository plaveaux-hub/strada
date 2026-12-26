"""
dc_anchor — a signal's DC anchor is always a node of the DOM taxonomy, or nothing (30 Nov 2026).

The signal-detection prompt shows the model both the project's own nodes (BT / CC / BP / RE, numeric ids) and the
DOM capabilities (taxonomy ids). Models — local ones especially — sometimes return a project node id as the
signal's `dc_anchor_id`. Such a value is not a capability: it broke every later write keyed to the anchor
(DC state, projections — foreign keys to `dom_nodes`) and grouped tensions on a meaningless key.

`resolve` keeps a taxonomy id, otherwise takes the first taxonomy id among the model's DC candidates, otherwise
leaves the signal without an anchor (the analyst anchors it). It is applied to every signal written, whatever
the code path that writes it (mapper events below), so no creator can store an invalid anchor again.
"""
from __future__ import annotations

import logging
from typing import Iterable, Optional

from sqlalchemy import event, text
from core.ai_json import safe_json_field

logger = logging.getLogger("strada.dc_anchor")

_KNOWN: set = set()          # taxonomy ids already seen to exist (the taxonomy is immutable at runtime)
_LOADED: set = set()         # engines on which the taxonomy is loaded


def _taxonomy_loaded(conn) -> bool:
    """No taxonomy loaded (a database being created): nothing to check against, the value is left alone."""
    key = id(conn.engine)
    if key in _LOADED:
        return True
    if conn.execute(text("SELECT 1 FROM dom_nodes LIMIT 1")).first() is None:
        return False
    _LOADED.add(key)
    return True


def _exists(conn, value: str) -> bool:
    if value in _KNOWN:
        return True
    hit = conn.execute(text("SELECT 1 FROM dom_nodes WHERE id = :i"), {"i": value}).first() is not None
    if hit:
        _KNOWN.add(value)
    return hit


def _candidates(raw) -> Iterable[str]:
    if not raw:
        return []
    try:
        items = safe_json_field(raw, default=[]) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return []
    out = []
    for c in items if isinstance(items, list) else []:
        if isinstance(c, dict):
            c = c.get("id") or c.get("dc_anchor_id")
        if c:
            out.append(str(c).strip())
    return out


def resolve(conn, value, candidates=None) -> Optional[str]:
    """The taxonomy id to keep as the anchor, or None."""
    value = (str(value).strip() if value is not None else "") or None
    if not _taxonomy_loaded(conn):
        return value
    if value and _exists(conn, value):
        return value
    for c in _candidates(candidates):
        if _exists(conn, c):
            return c
    return None


def _guard(mapper, connection, target) -> None:
    value = target.dc_anchor_id
    if value is None:
        return
    fixed = resolve(connection, value, getattr(target, "dc_candidates", None))
    if fixed != value:
        logger.info("Signal %s: DC anchor %r is not a DOM capability — %s", getattr(target, "id", "(new)"), value,
                    f"replaced by {fixed!r} from its candidates" if fixed else "left unanchored")
        target.dc_anchor_id = fixed


def register() -> None:
    from core.models import Signal
    if not event.contains(Signal, "before_insert", _guard):
        event.listen(Signal, "before_insert", _guard)
        event.listen(Signal, "before_update", _guard)
