"""Expert diagnosis X-5: risk scale, register, 5 × 5 scoring, override, acceptance link, inheritance."""
import json
from datetime import date, timedelta

import pytest

from core.models import DiagRisk
from core.models.readiness import RiskAcceptance
from core.models.citizenship.stakeholders import Stakeholder
from packages.diagnosis.services import diagnosis_service as dsv
from packages.diagnosis.services import risk_service as rk
from packages.integration.tests.test_diagnosis import world  # noqa: F401  (fixture)


def test_bands_and_scale_versions(db_session, world):
    pid = world["pid"]
    p = rk.scale(db_session, pid)["params"]
    assert [rk.band(s, p) for s in (4, 5, 12, 18, 25)] == ["low", "medium", "high", "high", "critical"]
    with pytest.raises(ValueError):
        rk.update_scale(db_session, pid, appetite=12, evidence_window_months=6, why="")
    with pytest.raises(ValueError):
        rk.update_scale(db_session, pid, appetite=12, evidence_window_months=6, bands=[[1, 5, "a"], [5, 9, "b"]], why="x")
    rk.update_scale(db_session, pid, appetite=12, evidence_window_months=6, why="ExCom decision")
    s = rk.scale(db_session, pid)
    assert (s["version"], s["params"]["appetite"], s["params"]["evidence_window_months"]) == (1, 12, 6)


def test_generate_scores_with_formula_and_keeps_override(db_session, world):
    pid, t, e1 = world["pid"], world["t"], world["e1"]
    dsv.run(db_session, pid)
    res = rk.generate(db_session, pid)
    assert res["created"] >= 2
    r = db_session.query(DiagRisk).filter_by(project_id=pid, key=f"D-01|{t}").one()
    c = json.loads(r.components)
    assert r.nature == "regulatory" and r.due_date is not None
    assert c["P_gap"] == 3 and c["I_nature"] == 4 and r.impact >= 4              # absent → on par; due date floor
    assert c["P_dependency"] == 1                                                 # e1 at 80 % below threshold
    assert r.probability == max(1, min(5, c["P_gap"] + c["P_dependency"] + c["P_pattern"] - c["P_evidence"]))
    assert "clamp" in c["formula"]
    with pytest.raises(ValueError):
        rk.override(db_session, pid, r.id, probability=2, impact=None, why="")
    rk.override(db_session, pid, r.id, probability=2, impact=None, why="Partner already certified")
    rk.generate(db_session, pid)
    db_session.refresh(r)
    assert r.probability_override == 2 and r.probability != 2 and rk.effective(r)[0] == 2
    reg = rk.register(db_session, pid)
    assert any(it["r"].id == r.id for it in reg["items"]) and sum(map(sum, reg["grid"])) >= 1


def test_acceptance_link_and_manual_risk(db_session, world):
    pid, e1 = world["pid"], world["e1"]
    with pytest.raises(ValueError):
        rk.add_manual(db_session, pid, statement="", nature="other", dc_anchor_id=None)
    m = rk.add_manual(db_session, pid, statement="Key supplier exits", nature="financial", dc_anchor_id=e1)
    with pytest.raises(ValueError):
        rk.update(db_session, pid, m.id, status="accepted")                       # needs an acceptance
    sh = Stakeholder(project_id=pid, full_name="CDO")
    db_session.add(sh)
    db_session.commit()
    acc = RiskAcceptance(project_id=pid, dc_anchor_id=e1, statement="accepted", nature="financial",
                         accepted_by_stakeholder_id=sh.id, accepted_on=date.today(),
                         valid_until=date.today() + timedelta(days=90))
    db_session.add(acc)
    db_session.commit()
    rk.update(db_session, pid, m.id, acceptance_id=acc.id)
    db_session.refresh(m)
    assert (m.status, m.acceptance_id) == ("accepted", acc.id)
    with pytest.raises(LookupError):
        rk.update(db_session, pid + 999, m.id, status="closed")


def test_risk_page(auth_client, db_session, world):
    pid = world["pid"]
    assert auth_client.post(f"/projects/{pid}/diagnosis/run", follow_redirects=False).status_code == 303
    assert auth_client.post(f"/projects/{pid}/diagnosis/risks/generate", follow_redirects=False).status_code == 303
    page = auth_client.get(f"/projects/{pid}/diagnosis/risks")
    assert page.status_code == 200 and "Heat map" in page.text and "clamp" in page.text
    r = auth_client.post(f"/projects/{pid}/diagnosis/risks/scale",
                         data={"appetite": "9", "evidence_window_months": "12", "bands": "1-4:low,5-9:medium,10-16:high,17-25:critical",
                               "why": "aligned on the ERM"}, follow_redirects=False)
    assert r.status_code == 303 and "error" not in r.headers["location"]
    assert rk.scale(db_session, pid)["params"]["bands"][-1] == [17, 25, "critical"]
