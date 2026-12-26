"""E/U/F filters must leave a distinguishable status on the eliminated option."""
from core.models.decisions import NON_VIABLE_OPTION_STATUSES, OPTION_STATUSES


def test_option_statuses_distinguish_the_three_filters():
    for status in ("ineligible", "usable", "unusable", "feasible", "infeasible"):
        assert status in OPTION_STATUSES


def test_non_viable_statuses_are_known_statuses():
    assert set(NON_VIABLE_OPTION_STATUSES) <= set(OPTION_STATUSES)
    assert "feasible" not in NON_VIABLE_OPTION_STATUSES


def test_euf_does_not_write_a_placeholder_delta_of_perfection():
    import inspect
    from packages.decisions.services import euf_service
    src = inspect.getsource(euf_service._apply_reversibility_score)
    assert "delta_of_perfection  = None" in src
