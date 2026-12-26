"""Eligibility rules (the E of E/U/F): project rules pre-fill the four flags, the analyst may override."""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import Base, DecisionCase, DecisionOption, EligibilityCheck, Project, User
from packages.decisions.services import eligibility_rule_engine as eng

ALWAYS_FAIL_POLICY = {"id": "r_policy", "criterion": "policy_compatibility_ok", "condition_type": "always",
                      "condition_operator": "eq", "condition_values": [], "result_when_match": False, "note": "Blocked by policy"}


@pytest.fixture()
def world():
    e = create_engine("sqlite://")
    Base.metadata.create_all(e)
    db = sessionmaker(bind=e)()
    db.add(User(id=1, username="a", display_name="A", email="a@x.org", password_hash="x", role="admin"))
    db.add(Project(id=1, name="P"))
    db.commit()
    case = DecisionCase(project_id=1, title="Case", status="options_ready")
    db.add(case)
    db.commit()
    opt = DecisionOption(case_id=case.id, title="Option A", status="generated")
    db.add(opt)
    db.commit()
    return db, opt


def test_default_rules_pass_an_option_with_no_adverse_context(world):
    db, opt = world
    assert eng.get_project_rules(db, 1)                       # conservative defaults when none configured
    res = eng.evaluate_option(db, opt.id, 1)
    assert res.suggested_result == "passed" and all(res.flags.values()) and res.rules_triggered == 0
    assert res.to_dict()["option_id"] == opt.id


def test_a_matching_rule_eliminates_and_names_its_evidence(world):
    db, opt = world
    eng.set_project_rules(db, 1, [ALWAYS_FAIL_POLICY], user_id=1)
    db.commit()
    res = eng.evaluate_option(db, opt.id, 1)
    assert res.suggested_result == "eliminated" and res.flags["policy_compatibility_ok"] is False
    assert res.evidence["policy_compatibility_ok"] == ["r_policy"] and res.rules_triggered == 1
    assert any("Blocked by policy" in n for n in res.notes)


def test_invalid_rules_are_refused_and_unknown_option_raises(world):
    db, opt = world
    with pytest.raises(ValueError):
        eng.set_project_rules(db, 1, [dict(ALWAYS_FAIL_POLICY, criterion="made_up")], user_id=1)
    with pytest.raises(ValueError):
        eng.set_project_rules(db, 1, [dict(ALWAYS_FAIL_POLICY, condition_type="guess")], user_id=1)
    with pytest.raises(ValueError):
        eng.evaluate_option(db, 9999, 1)


def test_apply_writes_the_check_and_the_analyst_override_wins(world):
    db, opt = world
    eng.set_project_rules(db, 1, [ALWAYS_FAIL_POLICY], user_id=1)
    db.commit()
    check = eng.apply_rules_to_option(db, opt.id, 1, user_id=1)
    db.commit()
    assert isinstance(check, EligibilityCheck) and check.result == "eliminated"
    check = eng.apply_rules_to_option(db, opt.id, 1, user_id=1, analyst_overrides={"policy_compatibility_ok": True})
    db.commit()
    assert check.result == "passed" and db.query(EligibilityCheck).filter_by(option_id=opt.id).count() == 1
