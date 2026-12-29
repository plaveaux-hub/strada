"""Under the test suite no periodic thread runs: it would share the in-memory connection and cut a test at random."""
import threading

import pytest

from packages.integration.tests.conftest import client, db_session, engine, storage  # noqa: F401


@pytest.fixture
def starts(monkeypatch, client):  # noqa: F811
    """Names of the threads that the start of the application launches; none of them really runs."""
    seen = []
    monkeypatch.setattr(threading.Thread, "start", lambda self: seen.append(self.name))
    return seen


def test_no_periodic_thread_when_schedulers_are_disabled(starts, monkeypatch):
    from api import main
    from core.pipeline._anthropic import USAGE
    monkeypatch.setenv("STRADA_DISABLE_SCHEDULERS", "1")
    monkeypatch.setattr(USAGE, "_flush_thread", None)
    main._start_background_services()
    assert "api-usage-flush" not in starts and not [n for n in starts if "scheduler" in n]


def test_the_usage_of_the_ai_is_saved_by_a_real_server(starts, monkeypatch):
    from api import main
    from core.pipeline._anthropic import USAGE
    monkeypatch.setenv("STRADA_DISABLE_SCHEDULERS", "")
    monkeypatch.setattr(USAGE, "_flush_thread", None)
    monkeypatch.setattr("packages.documents.services.ingestion_queue.resume_at_startup", lambda: 0)
    main._start_background_services()
    assert starts.count("api-usage-flush") == 1
