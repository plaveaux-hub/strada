"""Automated impact triage (Decision Layer: impact level 1 / 2 / 3), on a real schema."""
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import Base, DecisionCase, ImpactTriage, Project, User
from packages.decisions.services import auto_triage_service as svc


@pytest.fixture()
def db():
    e = create_engine("sqlite://")
    Base.metadata.create_all(e)
    s = sessionmaker(bind=e)()
    s.add(User(id=1, username="a", display_name="A", email="a@x.org", password_hash="x", role="admin"))
    s.add(Project(id=1, name="P"))
    s.commit()
    return s


@pytest.mark.parametrize("caps,depth,reg,budget,roadmap,reversible,expected", [
    (0, 0, False, False, False, True,  "level_1"),
    (3, 0, False, False, False, True,  "level_2"),     # capabilities threshold
    (0, 2, False, False, False, True,  "level_2"),     # cascade threshold
    (0, 0, False, True,  False, True,  "level_2"),     # budget consequence
    (0, 0, False, False, True,  True,  "level_2"),     # roadmap impact
    (6, 0, False, False, False, True,  "level_3"),     # DOM-DL §4.4: six capabilities and more
    (5, 0, False, False, False, True,  "level_2"),
    (0, 3, False, False, False, True,  "level_3"),
    (0, 0, True,  False, False, True,  "level_3"),     # regulatory implication
    (0, 0, False, False, False, False, "level_3"),     # irreversible
])
def test_authority_level_matrix(caps, depth, reg, budget, roadmap, reversible, expected):
    assert svc._derive_authority_level(caps, depth, reg, budget, roadmap, reversible) == expected


def test_regulatory_suggestion_is_a_scored_heuristic():
    risky = SimpleNamespace(signal=SimpleNamespace(id=1, motivation="risk", signal_class="risk", direction="degradation"))
    mild = SimpleNamespace(signal=SimpleNamespace(id=2, motivation="value_capture", signal_class="opportunity", direction="improvement"))
    assert svc._compute_regulatory_suggestion(risky)[:2] == (True, 4)
    assert svc._compute_regulatory_suggestion(mild)[:2] == (False, 0)
    assert svc._compute_regulatory_suggestion(SimpleNamespace(signal=None))[0] is False


def test_confidence_follows_the_evidence():
    tree = SimpleNamespace(nodes=[object()])
    assert svc._compute_confidence(tree, ["DC"], True) == "high"
    assert svc._compute_confidence(None, ["DC"], True) == "medium"
    assert svc._compute_confidence(None, [], False) == "low"


def test_compute_on_a_bare_case_is_low_confidence_and_asks_for_confirmation(db):
    case = DecisionCase(project_id=1, title="Manual case", status="draft")
    db.add(case)
    db.commit()
    res = svc.compute_auto_triage(db, case.id)
    assert res.confidence == "low"
    assert res.authority_level in ("level_1", "level_2", "level_3")
    assert "has_regulatory_implication" in res.analyst_confirmation_required
    assert res.to_dict()["authority_level"] == res.authority_level
    with pytest.raises(ValueError):
        svc.compute_auto_triage(db, 9999)


def test_apply_writes_the_triage_and_the_analyst_has_the_last_word(db):
    case = DecisionCase(project_id=1, title="Manual case", status="draft")
    db.add(case)
    db.commit()
    triage = svc.apply_auto_triage(db, case.id, user_id=1, confirm_regulatory=True)
    db.commit()
    assert isinstance(triage, ImpactTriage) and triage.case_id == case.id
    assert triage.has_regulatory_implication is True and triage.authority_level == "level_3"
    again = svc.apply_auto_triage(db, case.id, user_id=1, confirm_regulatory=False,
                                  analyst_overrides={"cascade_depth": 0, "affected_capabilities_count": 0,
                                                     "has_budget_consequence": False, "has_roadmap_impact": False,
                                                     "reversibility_flag": True})
    db.commit()
    assert again.authority_level == "level_1" and db.query(ImpactTriage).filter_by(case_id=case.id).count() == 1
