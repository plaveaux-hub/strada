"""The Planning Gantt reads and writes the dates of a realization in its plan (m108), and a DC→RE
reliance carries the level the realization needs."""
import json
import re

import pytest

from core.models import DCRELink, DOMNode, Project, ProjectNode, REPlan, User
from packages.matrices.services import dc_re_link_service as links
from packages.matrices.services import re_plan_service as svc


@pytest.fixture
def world(db_session):
    admin = db_session.query(User).filter(User.username == "admin").first()
    p = Project(name="Planning dates", client="ACME", description="", owner_id=admin.id)
    db_session.add(p)
    db_session.flush()
    res = [ProjectNode(project_id=p.id, level="realization", name=f"RE{i}", node_subtype="programme") for i in range(3)]
    db_session.add_all(res)
    db_session.commit()
    return {"admin": admin, "pid": p.id, "res": res}


def _rows(html):
    m = re.search(r"const RM_ROWS = (\[.*?\]);\n", html, re.S)
    return {r["id"]: r for r in json.loads(m.group(1)) if "id" in r}


class TestLabels:
    @pytest.mark.parametrize("label,grain,end,expected", [
        ("2026-03", "quarter", False, "2026-Q1"), ("2026-Q2", "month", True, "2026-06"),
        ("2026-Q2", "month", False, "2026-04"), ("2027", "quarter", True, "2027-Q4"),
        ("2027", "month", False, "2027-01"), ("2026-11", "year", True, "2026"),
    ])
    def test_convert(self, label, grain, end, expected):
        assert svc.convert_label(label, grain, end=end) == expected

    @pytest.mark.parametrize("label,expected", [
        ("Q3 2026", ("quarter", "2026-Q3")), ("2026 q1", ("quarter", "2026-Q1")), ("T2 2027", ("quarter", "2027-Q2")),
        ("03/2026", ("month", "2026-03")), ("2026-03-15", ("month", "2026-03")), ("FY2026", ("year", "2026")),
    ])
    def test_spellings(self, label, expected):
        assert svc.label_grain(label) == expected

    def test_unreadable(self):
        assert svc.label_grain("Q5 2026") is None and svc.label_grain("next year") is None


class TestGantt:
    def test_gantt_shows_the_plan_dates(self, auth_client, db_session, world):
        re0 = world["res"][0]
        svc.upsert_plan(db_session, project_id=world["pid"], re_node_id=re0.id, grain="quarter",
                        start="2026-Q2", end="2027-Q1")
        rows = _rows(auth_client.get(f"/projects/{world['pid']}/nodes/roadmap").text)
        r = rows[re0.id]
        assert (r["start"], r["end"], r["barStart"], r["barEnd"]) == ("2026-Q2", "2027-Q1", "2026-04", "2027-03")

    def test_gantt_edit_updates_the_plan_not_the_node(self, auth_client, db_session, world):
        re0 = world["res"][0]
        svc.upsert_plan(db_session, project_id=world["pid"], re_node_id=re0.id, grain="quarter",
                        start="2026-Q2", end="2027-Q1")
        r = auth_client.post(f"/projects/{world['pid']}/nodes/realization/{re0.id}/roadmap",
                             json={"roadmap_status": None, "roadmap_start": "2026-07", "roadmap_end": "2027-Q1"})
        assert r.status_code == 200 and r.json()["start"] == "2026-Q3" and r.json()["barStart"] == "2026-07"
        db_session.expire_all()
        plan = db_session.query(REPlan).filter(REPlan.re_node_id == re0.id).one()
        assert plan.forecast_start_label == "2026-Q3"
        assert db_session.get(ProjectNode, re0.id).roadmap_start is None

    def test_gantt_creates_a_plan_at_the_finest_grain(self, auth_client, db_session, world):
        re1 = world["res"][1]
        r = auth_client.post(f"/projects/{world['pid']}/nodes/realization/{re1.id}/roadmap",
                             json={"roadmap_start": "2026-Q3", "roadmap_end": "2027"})
        assert r.status_code == 200
        db_session.expire_all()
        plan = db_session.query(REPlan).filter(REPlan.re_node_id == re1.id).one()
        assert (plan.grain, plan.forecast_start_label, plan.forecast_end_label) == ("quarter", "2026-Q3", "2027-Q4")

    def test_bad_label_is_refused(self, auth_client, world):
        re2 = world["res"][2]
        r = auth_client.post(f"/projects/{world['pid']}/nodes/realization/{re2.id}/roadmap",
                             json={"roadmap_start": "next spring"})
        assert r.status_code == 400 and "label" in r.json()["error"]


def test_m108_copies_gantt_dates_into_the_plan(db_session, world):
    from migrations import m108_re_required_level_and_plan_dates as m108
    re0, re1 = world["res"][0], world["res"][1]
    db_session.get(ProjectNode, re0.id).roadmap_start = "2025-Q3"
    db_session.get(ProjectNode, re0.id).roadmap_end = "2026"
    db_session.get(ProjectNode, re1.id).roadmap_start = "2026"
    svc.upsert_plan(db_session, project_id=world["pid"], re_node_id=re1.id, grain="month", start="2026-05", end="2026-09")
    db_session.commit()
    m108.run(db_session.get_bind())
    m108.run(db_session.get_bind())                      # idempotent
    db_session.expire_all()
    p0 = db_session.query(REPlan).filter(REPlan.re_node_id == re0.id).one()
    assert (p0.grain, p0.baseline_start_label, p0.forecast_end_label) == ("quarter", "2025-Q3", "2026-Q4")
    assert str(p0.forecast_end) == "2026-12-31"
    p1 = db_session.query(REPlan).filter(REPlan.re_node_id == re1.id).one()
    assert p1.forecast_start_label == "2026-05"           # an existing plan wins


def test_required_level_on_a_reliance(db_session, world):
    dc = "TPLAN.L2.NEED"
    if db_session.get(DOMNode, dc) is None:
        db_session.add(DOMNode(id=dc, level="l2_capability", label_en=dc, label_fr=dc))
        db_session.commit()
    re0 = world["res"][0]
    link = links.upsert_link(db_session, project_id=world["pid"], dc_node_id=dc, re_node_id=re0.id,
                             reliance="required", required_level="on_par")
    assert link.required_level == "on_par" and links.serialize(link)["required_level"] == "on_par"
    link = links.upsert_link(db_session, project_id=world["pid"], dc_node_id=dc, re_node_id=re0.id,
                             reliance="required")                 # not sent: kept
    assert link.required_level == "on_par"
    link = links.upsert_link(db_session, project_id=world["pid"], dc_node_id=dc, re_node_id=re0.id,
                             reliance=None, dc_action="evolution")  # no reliance: no level
    assert link.required_level is None
    with pytest.raises(ValueError):
        links.upsert_link(db_session, project_id=world["pid"], dc_node_id=dc, re_node_id=re0.id,
                          reliance="required", required_level="excellent")


def test_detail_save_without_grain_takes_the_grain_of_the_dates(db_session, world):
    """Typing 2026-Q1 / 2026-Q4 and saving without choosing a grain used to fail: the grain now follows the dates."""
    re0 = world["res"][0]
    plan = svc.upsert_plan(db_session, project_id=world["pid"], re_node_id=re0.id, start="Q1 2026", end="2026-12")
    assert plan.grain == "month" and plan.forecast_start_label == "2026-01" and plan.forecast_end_label == "2026-12"
    with pytest.raises(ValueError):
        svc.upsert_plan(db_session, project_id=world["pid"], re_node_id=world["res"][1].id, start="soon", end="2026")


def test_m109_copies_dates_m108_could_not_read(db_session, world):
    from migrations import m109_re_plan_dates_any_spelling as m109
    re0 = world["res"][0]
    re0.roadmap_start, re0.roadmap_end = "Q2 2026", "Q1 2027"
    db_session.commit()
    m109.run(db_session.get_bind())
    db_session.expire_all()
    plan = db_session.query(REPlan).filter(REPlan.re_node_id == re0.id).one()
    assert (plan.grain, plan.forecast_start_label, plan.forecast_end_label) == ("quarter", "2026-Q2", "2027-Q1")


def test_critical_path_says_why_a_realization_is_left_out(auth_client, db_session, world):
    svc.upsert_plan(db_session, project_id=world["pid"], re_node_id=world["res"][1].id, build_budget=10)
    d = auth_client.get(f"/projects/{world['pid']}/critical-path/data").json()
    why = {r["id"]: r["why"] for r in d["unplanned"]}
    assert why[world["res"][0].id] == "no_plan" and why[world["res"][1].id] == "no_dates"
    assert d["res"] == [] and d["diag"] == {"needs": 0, "links": 0, "effects": 0}
