"""
core/write_lock_guard.py — detect LLM calls made while the calling thread holds SQLite's write lock.

SQLite has one writer at a time. A session that has flushed a write keeps the lock until it commits
or rolls back. If it then waits on the LLM (seconds to minutes on a local model), every other user
is locked out — "database is locked" on login, 25 Nov 2026. Commit before calling the LLM.

The tracker is per thread: SQLAlchemy session events mark a session as "holding writes" after a
flush that wrote something, and clear it on commit / rollback. llm_call() asks
``held_write_sessions()`` and logs a warning naming the call site, so offenders show up in the logs.
"""
from __future__ import annotations

import logging
import threading

from sqlalchemy import event
from sqlalchemy.orm import Session

logger = logging.getLogger("strada.write_lock")
_local = threading.local()
_warned: set = set()


def _held() -> set:
    if not hasattr(_local, "sessions"):
        _local.sessions = set()
    return _local.sessions


@event.listens_for(Session, "after_flush")
def _after_flush(session, flush_context):
    if session.new or session.dirty or session.deleted or flush_context:
        _held().add(id(session))


def _release(session, *args):
    _held().discard(id(session))


for _name in ("after_commit", "after_rollback", "after_soft_rollback"):
    event.listen(Session, _name, _release)


def held_write_sessions() -> int:
    """Number of sessions of this thread that hold uncommitted writes."""
    return len(_held())


def warn_if_holding_writes(what: str = "llm_call") -> None:
    """Log once per call site when ``what`` runs while this thread holds the write lock."""
    if not held_write_sessions():
        return
    import traceback
    frames = [f for f in traceback.extract_stack()[:-2] if "write_lock_guard" not in f.filename]
    site = next((f"{f.filename}:{f.lineno} {f.name}" for f in reversed(frames)
                 if "_anthropic.py" not in f.filename), "unknown")
    if site in _warned:
        return
    _warned.add(site)
    logger.warning("%s called while holding an uncommitted database write (SQLite write lock) — "
                   "other users are blocked until it commits. Commit before the call. Site: %s", what, site)
