"""LLM calls must not run while the thread holds an uncommitted write ("database is locked", 25 Nov 2026)."""
import logging

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import Base, User
import core.write_lock_guard as g


def test_guard_tracks_flush_and_commit(caplog):
    eng = create_engine("sqlite://")
    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng)()
    # relative to what this thread already holds: module-scoped test sessions of earlier tests may
    # still hold a flushed write when the whole suite runs in one process
    base = g.held_write_sessions()
    s.add(User(username="u", display_name="U", password_hash="x")); s.flush()
    assert g.held_write_sessions() == base + 1
    g._warned.clear()
    with caplog.at_level(logging.WARNING, logger="strada.write_lock"):
        g.warn_if_holding_writes("llm_call")
    assert "uncommitted database write" in caplog.text
    s.commit()
    assert g.held_write_sessions() == base
    s.close()
