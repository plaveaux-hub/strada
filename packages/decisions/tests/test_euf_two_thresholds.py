"""DOM-DL §5.5 — every sub-criterion carries an eliminatory AND a sufficiency threshold."""
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from packages.decisions.services.euf_service import (
    BELOW_SUFFICIENCY_FLAG,
    criteria_below_eliminatory,
    run_euf_pipeline,
    set_below_sufficiency_flag,
)


def test_floor_default_and_override():
    subs = {"a": 0.10, "b": 0.30, "c": None}
    assert criteria_below_eliminatory(subs, 0.15) == ["a"]
    assert criteria_below_eliminatory(subs, 0.15, {"b": 0.5}) == ["a", "b"]
    assert criteria_below_eliminatory(subs, 0.15, {"b": "bad"}) == ["a"]


def test_flag_roundtrip():
    opt = SimpleNamespace(conflict_flags=None)
    assert set_below_sufficiency_flag(opt, "usability", True) is True
    assert json.loads(opt.conflict_flags) == [f"{BELOW_SUFFICIENCY_FLAG}:usability"]
    assert set_below_sufficiency_flag(opt, "usability", True) is False
    assert set_below_sufficiency_flag(opt, "usability", False) is True
    assert json.loads(opt.conflict_flags) == []


def _run(usa_subs, usa_total, fea_subs, fea_total):
    opt = MagicMock()
    opt.id, opt.status, opt.conflict_flags, opt.case = 1, "generated", None, None
    opt.reversibility_score = None
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = opt
    eli = MagicMock(result="passed", id=1)
    usa = SimpleNamespace(id=1, total_score=usa_total, meets_threshold=usa_total >= 0.45,
                          threshold_used=0.45, value_deficits="[]", **usa_subs)
    fea = SimpleNamespace(id=1, total_score=fea_total, meets_threshold=fea_total >= 0.45,
                          threshold_used=0.45, fragility_flags="[]", **fea_subs)
    thr = {"usability_eliminatory": 0.15, "feasibility_eliminatory": 0.15,
           "usability_threshold": 0.45, "feasibility_threshold": 0.45,
           "reversibility_sensitivity": 0.5}
    base = "packages.decisions.services.euf_service."
    with patch(base + "compute_eligibility", return_value=eli), \
         patch(base + "compute_usability", return_value=usa), \
         patch(base + "compute_feasibility", return_value=fea), \
         patch(base + "_load_thresholds", return_value=thr), \
         patch(base + "_apply_reversibility_score", return_value=0.7):
        return opt, run_euf_pipeline(db, option_id=1, user_id=1)


_U_OK = dict(reusability=0.5, governability=0.5, cost_value_ratio=0.5, feature_unlock_potential=0.5)
_F_OK = dict(dependencies_bound=0.5, data_prerequisites_met=0.5, skill_prerequisites_met=0.5,
             budget_available=0.5, effort_absorbable=0.5)


def test_sufficient_option_is_feasible_without_zone_flag():
    opt, res = _run(_U_OK, 0.5, _F_OK, 0.5)
    assert opt.status == "feasible" and res.option_is_viable and res.satisficing_zone == []


def test_usability_below_sufficiency_is_kept_in_zone():
    opt, res = _run(dict(_U_OK, reusability=0.3), 0.40, _F_OK, 0.5)
    assert opt.status == "feasible" and res.option_is_viable
    assert res.satisficing_zone == ["usability"]
    assert "below_sufficiency:usability" in json.loads(opt.conflict_flags)


def test_usability_sub_criterion_under_floor_eliminates():
    opt, res = _run(dict(_U_OK, governability=0.05), 0.40, _F_OK, 0.5)
    assert opt.status == "unusable" and not res.option_is_viable
    assert res.eliminated_by == ["governability"]


def test_feasibility_zone_and_floor():
    opt, res = _run(_U_OK, 0.5, dict(_F_OK, budget_available=0.3), 0.40)
    assert opt.status == "feasible" and res.satisficing_zone == ["feasibility"]
    opt, res = _run(_U_OK, 0.5, dict(_F_OK, budget_available=0.05), 0.40)
    assert opt.status == "infeasible" and res.eliminated_by == ["budget_available"]
