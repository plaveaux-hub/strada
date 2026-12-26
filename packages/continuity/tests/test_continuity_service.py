"""Doctrine-continuity objects: epochs/ruptures, sediment, frameworks, ExCom decision, CDO gate."""
from datetime import date, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import (
    Base, DecisionCase, DOMNode, Project, ProjectMember, User,
)
from packages.continuity.services import continuity_service as svc


@pytest.fixture()
def db():
    e = create_engine("sqlite://")
    Base.metadata.create_all(e)
    s = sessionmaker(bind=e)()
    s.add(User(id=1, username="cdo", display_name="Cdo", email="c@x.org", password_hash="x", role="analyst"))
    s.add(User(id=2, username="ana", display_name="Ana", email="a@x.org", password_hash="x", role="analyst"))
    s.add(Project(id=1, name="P"))
    s.add(DOMNode(id="RUN.L2.3", level="l2_capability", label_en="DataOps", sort_order=1))
    s.commit()
    return s


def _case(db, created, status):
    c = DecisionCase(project_id=1, title="c", status=status, created_at=created)
    db.add(c)
    db.commit()
    return c


def test_new_epoch_closes_previous_and_records_rupture(db):
    a = svc.open_epoch(db, 1, 1, mode_observed="centralized", started_on=date(2020, 1, 1))
    b = svc.open_epoch(db, 1, 1, mode_observed="federated", started_on=date(2023, 6, 1),
                       rupture_trigger="cdo_change")
    assert a.ended_on == date(2023, 6, 1) and a.rupture_trigger is None
    assert b.rupture_trigger == "cdo_change" and b.ended_on is None


def test_epoch_validation(db):
    with pytest.raises(svc.ContinuityError):
        svc.open_epoch(db, 1, 1, mode_observed="chaotic", started_on=date(2020, 1, 1))
    svc.open_epoch(db, 1, 1, mode_observed="shared", started_on=date(2022, 1, 1))
    with pytest.raises(svc.ContinuityError):
        svc.open_epoch(db, 1, 1, mode_observed="federated", started_on=date(2021, 1, 1))


def test_continuity_report_counts_cases_carried_across_a_rupture(db):
    svc.open_epoch(db, 1, 1, mode_observed="centralized", started_on=date(2020, 1, 1))
    _case(db, datetime(2021, 1, 1), "executing")
    _case(db, datetime(2021, 2, 1), "abandoned")
    svc.open_epoch(db, 1, 1, mode_observed="federated", started_on=date(2023, 1, 1),
                   rupture_trigger="reorganisation")
    rep = svc.continuity_report(db, 1)
    second = rep["epochs"][1]
    assert rep["ruptures"] == 1
    assert second["earlier_cases"] == 2 and second["earlier_cases_carried"] == 1
    assert second["invariance_ratio"] == 0.5 and second["earlier_cases_still_operative"] == 1


def test_legacy_debt_groups_alive_items_by_dc(db):
    svc.add_legacy_item(db, 1, 1, kind="platform", label="Old Hadoop", dc_anchor_id="RUN.L2.3",
                        status="decommission", annual_cost=120000)
    svc.add_legacy_item(db, 1, 1, kind="vocabulary", label="Legacy KPI names")
    done = svc.add_legacy_item(db, 1, 1, kind="asset", label="Retired cube", annual_cost=5000)
    svc.set_legacy_status(db, done, "decommissioned")
    debt = svc.legacy_debt(db, 1)
    assert debt["total_items"] == 2 and debt["total_annual_cost"] == 120000.0
    assert debt["by_dc"][0]["dc_anchor_id"] == "RUN.L2.3" and debt["by_dc"][0]["to_decommission"] == 1


def test_framework_coverage_upsert(db):
    fw = svc.add_framework(db, 1, 1, name="DAMA-DMBOK", version="2")
    svc.set_framework_coverage(db, fw.id, "RUN.L2.3", "useful")
    cov = svc.set_framework_coverage(db, fw.id, "RUN.L2.3", "indispensable", "core")
    assert cov.rating == "indispensable"
    with pytest.raises(svc.ContinuityError):
        svc.add_framework(db, 1, 1, name="DAMA-DMBOK")
    with pytest.raises(svc.ContinuityError):
        svc.set_framework_coverage(db, fw.id, "NOPE", "useful")


def test_excom_decision_gate_uses_latest_decision(db):
    case = _case(db, datetime(2024, 1, 1), "options_ready")
    assert not svc.has_excom_approval(db, case.id)
    svc.record_excom_decision(db, 1, case.id, 1, outcome="approved", decided_by="ExCom",
                              decided_on=date(2024, 2, 1))
    assert svc.has_excom_approval(db, case.id)
    svc.record_excom_decision(db, 1, case.id, 1, outcome="deferred", decided_by="ExCom",
                              decided_on=date(2024, 3, 1))
    assert not svc.has_excom_approval(db, case.id)


def test_level3_needs_excom_record_and_level2_needs_designated_cdo(db):
    from packages.decisions.services.validation_service import can_validate

    real = _case(db, datetime(2024, 1, 1), "options_ready")

    def view(level):
        return SimpleNamespace(id=real.id, project_id=1, status="options_ready", no_option_detected=False,
                               impact_triage=SimpleNamespace(authority_level=level))

    admin = SimpleNamespace(id=9, role="admin")
    ok, why = can_validate(db, view("level_3"), admin, "approve")
    assert not ok and "Executive Committee" in why

    # level 2: once a CDO is designated, another analyst cannot carry the sign-off
    db.add(ProjectMember(project_id=1, user_id=1, role="analyst", is_cdo=True))
    db.commit()
    ok, why = can_validate(db, view("level_2"), SimpleNamespace(id=2, role="analyst"), "reject")
    assert not ok
    ok, why = can_validate(db, view("level_2"), SimpleNamespace(id=1, role="admin"), "reject")
    assert ok, why
    # the designated CDO signs level 2 with their project role, without being a STRADA admin (journey review RC1)
    ok, why = can_validate(db, view("level_2"), SimpleNamespace(id=1, role="analyst"), "reject")
    assert ok, why
    ok, why = can_validate(db, view("level_3"), SimpleNamespace(id=1, role="analyst"), "reject")
    assert not ok and "Executive Committee" in why       # level 3 stays with the project admin / STRADA admin
