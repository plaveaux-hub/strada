"""Stakeholder extraction never holds the validation request (local LLMs take minutes)."""
from unittest import mock

from packages.documents.services import stakeholder_service as ss


def test_wrapped_or_single_object_answers_are_accepted():
    row = {"name": "Arnaud Sevestre", "inferred_role": "CDO", "confidence": 0.9}
    assert ss._as_stakeholder_list([row]) == [row]
    assert ss._as_stakeholder_list({"stakeholders": [row]}) == [row]
    assert ss._as_stakeholder_list(row) == [row]
    assert ss._as_stakeholder_list({"result": "none"}) == []
    assert ss._as_stakeholder_list(None) == []


def test_background_extraction_starts_a_thread_and_returns_at_once():
    with mock.patch("threading.Thread") as thread:
        ss.extract_stakeholders_in_background(42, "key")
        thread.assert_called_once()
        assert thread.call_args.kwargs["daemon"] is True
        thread.return_value.start.assert_called_once()
    with mock.patch("threading.Thread") as thread:
        ss.extract_stakeholders_in_background(42, None)      # no LLM configured: nothing to do
        thread.assert_not_called()


def test_validation_route_does_not_call_the_llm_inline():
    src = open("api/routes/signal_routes.py", encoding="utf-8").read()
    assert "try_extract_stakeholders(db" not in src
    assert src.count("extract_stakeholders_in_background(") == 3   # validate, reformulate, bulk validate
