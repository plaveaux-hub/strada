"""
packages/ticket_ingestion/tests/test_ticket_ingestion_smoke.py
===============================================================
Smoke tests for ticket ingestion (Jira/ServiceNow/Azure DevOps connectors).
"""


def test_ticket_service_importable():
    from packages.ticket_ingestion.services.ticket_service import ingest_ticket
    assert callable(ingest_ticket)


def test_connectors_importable():
    from packages.ticket_ingestion.services.connectors import (
        poll_jira, poll_servicenow, poll_ado, poll_all_projects,
    )
    for fn in (poll_jira, poll_servicenow, poll_ado, poll_all_projects):
        assert callable(fn)


def test_signal_extractor_importable():
    from packages.ticket_ingestion.services.signal_extractor import (
        extract_signals_from_ticket,
    )
    assert callable(extract_signals_from_ticket)


def test_ppsd_mapping_completeness():
    """All four PPSD dimensions must be reachable through the ticket→signal map."""
    from packages.ticket_ingestion.services.signal_extractor import (
        _TICKET_TO_SIGNAL, _DEFAULT_SIGNAL,
    )
    covered = {m["ppsd"] for m in _TICKET_TO_SIGNAL.values()}
    required = {"people", "process", "system", "data"}
    assert required.issubset(covered), f"Missing PPSD dimensions: {required - covered}"
    # Every mapping is well-formed
    for m in list(_TICKET_TO_SIGNAL.values()) + [_DEFAULT_SIGNAL]:
        assert set(m.keys()) == {"ppsd", "direction", "intensity"}


def test_scheduler_importable():
    from packages.ticket_ingestion.services.scheduler import start_scheduler
    assert callable(start_scheduler)
