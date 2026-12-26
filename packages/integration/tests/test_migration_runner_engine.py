"""The migration runner must hand migrations the real Engine, never the core.database proxy.

A Session bound to the proxy can open two SQLite connections and lock itself out
("database is locked" on DELETE FROM dom_sections in m106, 25 November 2026).
"""
from sqlalchemy.engine import Engine

from core.database import engine as proxy
from migrations.runner import _real_engine


def test_proxy_is_unwrapped():
    assert not isinstance(proxy, Engine)
    assert isinstance(_real_engine(proxy), Engine)


def test_real_engine_passes_through():
    real = _real_engine(proxy)
    assert _real_engine(real) is real
