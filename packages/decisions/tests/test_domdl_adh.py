"""
Tests for DOM-DL adherence ADH-01 / ADH-02 (audit remediation, P2.E).

ADH-01: EUF precondition provenance — compute_feasibility records, per
        precondition, whether the value was assessed / derived / defaulted.
ADH-02: Delta of Perfection as the DF (§5.5) cost-ratio, and the geometric
        Pareto distance stored separately as pareto_distance.
"""
import json
import pytest

from packages.decisions.services.pareto_service import (
    _option_cost,
    _delta_of_perfection_cost_ratio,
    OptionPoint,
)


# ── ADH-02 unit tests (pure functions, no DB) ───────────────────────────────────

class _FakeLever:
    def __init__(self, effort_days):
        self.effort_days = effort_days


class _FakeOption:
    def __init__(self, effort_list):
        self.lever_actions = [_FakeLever(e) for e in effort_list]


def test_option_cost_sums_effort():
    opt = _FakeOption([2.0, 3.0, 5.0])
    assert _option_cost(opt) == 10.0


def test_option_cost_floor_when_no_effort():
    # No effort recorded → small positive floor so the ratio stays defined.
    assert _option_cost(_FakeOption([])) == 0.5
    assert _option_cost(_FakeOption([None, 2])) == 0.5        # one effort unknown: the total is unknown


def _point(option, u, f, r):
    return OptionPoint(option_id=id(option), option=option,
                       usability=u, feasibility=f, reversibility=r)


def test_delta_of_perfection_cost_ratio_basic():
    # Optimal = best score (first), costs 10 days.
    # Sufficient = cheapest satisficing option, costs 4 days.
    # ΔP = 10/4 - 1 = 1.5
    thresholds = {"usability": 0.45, "feasibility": 0.45, "reversibility": 0.30}
    optimal    = _FakeOption([10.0])   # high score, expensive
    sufficient = _FakeOption([4.0])    # good-enough, cheap
    front = [
        (0.10, _point(optimal,    0.9, 0.9, 0.8)),   # best, satisficing
        (0.30, _point(sufficient, 0.5, 0.5, 0.4)),   # satisficing, cheaper
    ]
    dp = _delta_of_perfection_cost_ratio(front, thresholds)
    assert dp == pytest.approx(1.5, abs=1e-3)


def test_delta_of_perfection_zero_when_optimal_is_cheapest():
    thresholds = {"usability": 0.45, "feasibility": 0.45, "reversibility": 0.30}
    optimal    = _FakeOption([3.0])   # best AND cheapest
    other      = _FakeOption([9.0])
    front = [
        (0.10, _point(optimal, 0.9, 0.9, 0.8)),
        (0.40, _point(other,   0.6, 0.6, 0.5)),
    ]
    # optimal is also the cheapest satisficing → ratio floors at 0
    dp = _delta_of_perfection_cost_ratio(front, thresholds)
    assert dp == 0.0


def test_delta_of_perfection_none_without_satisficing():
    thresholds = {"usability": 0.9, "feasibility": 0.9, "reversibility": 0.9}
    weak = _FakeOption([5.0])
    front = [(0.5, _point(weak, 0.3, 0.3, 0.2))]  # fails thresholds
    assert _delta_of_perfection_cost_ratio(front, thresholds) is None


def test_delta_of_perfection_empty_front():
    assert _delta_of_perfection_cost_ratio([], {}) is None


# ── ADH-01 provenance (model-level) ─────────────────────────────────────────────

class TestPreconditionProvenance:
    def test_assessed_when_input_supplied(self, in_memory_db):
        """When the analyst supplies a precondition, provenance is 'assessed'."""
        from packages.decisions.services import euf_service
        from core.models import (
            Project, DecisionCase, DecisionOption, User,
        )
        # Minimal fixture
        u = User(username="a", display_name="A", password_hash="x",
                 role="admin", language="en")
        in_memory_db.add(u); in_memory_db.flush()
        proj = Project(name="P", client="C"); in_memory_db.add(proj); in_memory_db.flush()
        case = DecisionCase(project_id=proj.id, title="case", status="qualified")
        in_memory_db.add(case); in_memory_db.flush()
        opt = DecisionOption(case_id=case.id, title="opt", variant="medium",
                             status="feasible")
        in_memory_db.add(opt); in_memory_db.commit()

        score = euf_service.compute_feasibility(
            in_memory_db, opt, user_id=u.id,
            feasibility_inputs={"dependencies_bound": 0.7},
        )
        in_memory_db.commit()
        prov = json.loads(score.precondition_provenance)
        assert prov["dependencies_bound"] == "assessed"
        # The other two were not supplied: no value is invented for them
        assert prov["data_prerequisites_met"] == prov["skill_prerequisites_met"] == "not_assessed"
        assert score.data_prerequisites_met is None and score.total_score == 0.7

    def test_nothing_known_gives_no_score(self, in_memory_db):
        """With no analyst input and no DC/RE links, there is no score."""
        from packages.decisions.services import euf_service
        from core.models import Project, DecisionCase, DecisionOption, User
        u = User(username="b", display_name="B", password_hash="x",
                 role="admin", language="en")
        in_memory_db.add(u); in_memory_db.flush()
        proj = Project(name="P2", client="C"); in_memory_db.add(proj); in_memory_db.flush()
        case = DecisionCase(project_id=proj.id, title="c2", status="qualified")
        in_memory_db.add(case); in_memory_db.flush()
        opt = DecisionOption(case_id=case.id, title="o2", variant="medium",
                             status="feasible")
        in_memory_db.add(opt); in_memory_db.commit()

        score = euf_service.compute_feasibility(in_memory_db, opt, user_id=u.id)
        in_memory_db.commit()
        prov = json.loads(score.precondition_provenance)
        assert set(prov.values()) == {"not_assessed"} and score.total_score is None and not score.meets_threshold
