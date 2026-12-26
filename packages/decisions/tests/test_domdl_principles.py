"""The five DOM-DL principles (domdl_service) on a real schema: the service swallows its own errors,
so only a database-backed test shows whether a check actually runs."""
import json
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import Base, DecisionCase, DecisionOption, Project, User
from packages.decisions.services import domdl_service as svc


@pytest.fixture()
def db():
    e = create_engine("sqlite://")
    Base.metadata.create_all(e)
    s = sessionmaker(bind=e)()
    s.add(User(id=1, username="cdo", display_name="CDO", email="c@x.org", password_hash="x", role="admin"))
    s.add(Project(id=1, name="P"))
    s.commit()
    return s


def _case(db, **kw):
    c = DecisionCase(project_id=1, title=kw.pop("title", "Case"), status=kw.pop("status", "options_ready"), **kw)
    db.add(c)
    db.commit()
    return c


def _opt(db, case, title, **kw):
    o = DecisionOption(case_id=case.id, title=title, status=kw.pop("status", "eligible"), **kw)
    db.add(o)
    db.commit()
    return o


def _flags(o):
    return json.loads(o.conflict_flags or "[]")


def test_p1_hitl_validation_is_recorded_and_audited(db):
    silent = _case(db, title="Validated without a human", status="validated")
    signed = _case(db, title="Signed", status="validated")
    assert svc.record_hitl_validation(db, case_id=signed.id, project_id=1, user_id=1) is True
    db.commit()
    assert signed.hitl_validated_by == 1 and signed.hitl_validated_at is not None
    assert [r["case_id"] for r in svc.check_hitl_audit(db, 1)] == [silent.id]
    assert svc.record_hitl_validation(db, case_id=9999, project_id=1, user_id=1) is False


def test_p2_orphan_decision_is_flagged_after_the_delay(db):
    old = _case(db, title="Old", status="validated")
    recent = _case(db, title="Recent", status="validated")
    old.status_changed_at = datetime.utcnow() - timedelta(days=svc._ORPHAN_DAYS + 5)
    recent.status_changed_at = datetime.utcnow() - timedelta(days=1)
    db.commit()
    res = svc.check_artefact_utility(db, project_id=1, case_id=old.id)
    assert res["has_action"] is False and res["warning"] and "Artefact Utility" in res["warning"]
    assert svc.check_artefact_utility(db, project_id=1, case_id=recent.id)["warning"] is None
    assert [r["case_id"] for r in svc.warn_orphan_decisions(db, 1)] == [old.id]


def test_p3_option_below_the_satisficing_threshold_is_marked_once(db):
    case = _case(db, satisficing_threshold=0.5)
    weak = _opt(db, case, "Weak", reversibility_score=0.3)
    good = _opt(db, case, "Good", reversibility_score=0.8)
    assert svc.mark_suboptimal_options(db, case_id=case.id, project_id=1) == 1
    db.commit()
    assert _flags(weak) == ["sub_optimal:0.50"] and _flags(good) == []
    assert svc.mark_suboptimal_options(db, case_id=case.id, project_id=1) == 0          # idempotent


def test_p4_high_contingency_is_flagged(db):
    case = _case(db)
    ext = _opt(db, case, "Depends on a vendor", contingency_score=svc._HIGH_CONTINGENCY_THRESHOLD + 0.1)
    own = _opt(db, case, "In-house", contingency_score=0.1)
    out = svc.flag_external_dependencies(db, case_id=case.id, project_id=1)
    db.commit()
    assert [o["option_id"] for o in out] == [ext.id] and "Contingency of Means" in out[0]["warning"]
    assert any(f.startswith("high_contingency:") for f in _flags(ext)) and _flags(own) == []


def test_p5_irreversible_option_needs_a_justification_and_reversible_ones_come_first(db):
    case = _case(db)
    hard = _opt(db, case, "Hard to undo", reversibility_score=0.1)
    justified = _opt(db, case, "Justified", reversibility_score=0.1, reversibility_justification="Regulatory deadline")
    easy = _opt(db, case, "Easy to undo", reversibility_score=0.9)
    issues = {i["option_id"]: i for i in svc.flag_irreversible_options(db, case_id=case.id, project_id=1)}
    assert set(issues) == {hard.id, justified.id}
    assert issues[hard.id]["justification_missing"] is True and issues[justified.id]["justification_missing"] is False
    assert svc.sort_options_by_reversibility([hard, easy, justified])[0] is easy


def test_run_all_checks_returns_the_five_sections(db):
    case = _case(db)
    out = svc.run_domdl_checks(db, case_id=case.id, project_id=1)
    assert set(out) == {"p1_hitl", "p2_utility", "p3_satisficing", "p4_contingency", "p5_reversibility"}
