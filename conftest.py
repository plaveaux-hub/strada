"""
STRADA root conftest.py

Configures sys.path so all packages are importable from any test,
and provides shared fixtures used across multiple test modules.
"""

import os
import sys
import pytest

# Ensure project root is on sys.path so all imports resolve correctly
PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

# No periodic scheduler thread during tests: they poll the shared test connection from another
# thread and make unrelated tests fail at random ("cannot commit transaction - SQL statements in progress").
os.environ.setdefault("STRADA_DISABLE_SCHEDULERS", "1")
os.environ.setdefault("STRADA_NER_BACKEND", "off")        # F-08: tests never load a local NER model
# No test may read or write the real database (db/strada.db): code that opens its own SessionLocal (the LLM
# dispatcher reading llm.backend, background tasks) would otherwise follow the live settings — e.g. route
# every "Anthropic" test to Ollama once the user switched to a local model.
os.environ.setdefault("STRADA_DB_URL", "sqlite:///:memory:")
# The AI engine has no default: like CI, the tests choose the mock; a test about another engine sets it itself.
os.environ.setdefault("STRADA_LLM_BACKEND", "mock")


# ── Optional dependency markers ──────────────────────────────────────────────

def pytest_configure(config):
    """Register custom markers."""
    config.addinivalue_line(
        "markers",
        "requires_rdflib: mark test as requiring the rdflib package",
    )
    config.addinivalue_line(
        "markers",
        "requires_network: mark test as requiring network access",
    )
    config.addinivalue_line(
        "markers",
        "requires_anthropic: mark test as requiring a live Anthropic API key",
    )


def pytest_collection_modifyitems(config, items):
    """
    Automatically skip tests whose markers signal missing optional deps.
    This runs without requiring the user to pass -m flags.
    """
    try:
        import rdflib  # noqa: F401
        rdflib_available = True
    except ImportError:
        rdflib_available = False

    anthropic_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()

    for item in items:
        if "requires_rdflib" in item.keywords and not rdflib_available:
            item.add_marker(
                pytest.mark.skip(reason="rdflib not installed (pip install rdflib)")
            )
        if "requires_anthropic" in item.keywords and not anthropic_key:
            item.add_marker(
                pytest.mark.skip(reason="ANTHROPIC_API_KEY not set")
            )


# ── Shared fixtures ───────────────────────────────────────────────────────────

@pytest.fixture
def anthropic_backend(monkeypatch):
    """The Anthropic branch of the dispatcher, whatever STRADA_LLM_BACKEND says (CI sets ``mock``, which answers
    before any HTTP call). For tests that replace httpx.post and read the request."""
    monkeypatch.setenv("STRADA_LLM_BACKEND", "anthropic")


@pytest.fixture(scope="function")
def in_memory_db():
    """
    Provide a fully initialised in-memory SQLite session (function-scoped).

    Creates all STRADA ORM tables using StaticPool so that every query
    within the same test hits the same in-memory database.

    Yields a SQLAlchemy Session; rolls back and disposes on teardown.
    """
    from packages.core.database.provider import StorageProvider
    from packages.core.config.settings import reset_config
    from core.models import Base

    reset_config()
    storage = StorageProvider(db_url="sqlite:///:memory:")
    storage.init_schema(Base)

    session = storage.session_no_autocommit()
    try:
        yield session
    finally:
        session.close()
        storage.dispose()
        reset_config()


@pytest.fixture(scope="function")
def in_memory_storage():
    """
    Provide a StorageProvider backed by in-memory SQLite (function-scoped).

    Initialises the full STRADA schema. Use when you need the storage object
    rather than a raw session (e.g. to test context-manager behaviour).
    """
    from packages.core.database.provider import StorageProvider
    from packages.core.config.settings import reset_config
    from core.models import Base

    reset_config()
    storage = StorageProvider(db_url="sqlite:///:memory:")
    storage.init_schema(Base)
    yield storage
    storage.dispose()
    reset_config()
