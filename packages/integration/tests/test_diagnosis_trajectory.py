"""Trajectory page (30 Nov 2026): paths chosen and possible, risks grid, timeline with milestones, costs."""
import json
from datetime import date, timedelta

import pytest

from core.models import DOMNode, Project, ProjectNode, User
from packages.diagnosis.services import diagnosis_service as dsv
from packages.diagnosis.services import intake_service as intake
from packages.diagnosis.services import risk_service as rsk
from packages.diagnosis.services import sequence_service as seq
from packages.diagnosis.services import trajectory_service as trj
from packages.matrices.services import re_milestone_service as ms
from packages.matrices.services import re_plan_service as rps
from packages.readiness.services import relations_service as rel


@pytest.fixture
def world(client, db_session):
    admin = db_session.query(User).filter(User.username == "admin").first()
    p = Project(name="Trajectory", client="ACME", description="", owner_id=admin.id)
    db_session.add(p)
    db_session.commit()
    t, e1 = [n.id for n in db_session.query(DOMNode).filter(DOMNode.level == "l3_sub_capability")
             .order_by(DOMNode.id).offset(10).limit(2)]
    rel.save_refinement(db_session, p.id, source=e1, target=t, relation_type="enabled_by", action="add",
                        weight=80, why="test")
    pat = intake.save_pattern(db_session, p.id, kind="external_change", name="DORA", source_note="Regulation")
    intake.save_obligation(db_session, p.id, pat.id, obligation="ICT risk register", target_anchors=[t],
                           required_level="on_par", due_date=date.today() + timedelta(days=200))
    a = intake.new_assessment(db_session, p.id, name="2026")
    intake.select_pattern(db_session, p.id, a.id, pat.id, "Financial entity")
    res = []
    for i, (lc, s, e) in enumerate((("approved", "2026-Q1", "2026-Q4"), ("proposed", "2027-Q1", "2027-Q2"))):
        n = ProjectNode(project_id=p.id, level="realization", name=f"RE{i}", node_subtype="programme")
        db_session.add(n)
        db_session.commit()
        rps.upsert_plan(db_session, project_id=p.id, re_node_id=n.id, grain="quarter", start=s, end=e,
                        currency="EUR", build_budget=120000 if i == 0 else 60000,
                        running_cost=36000 if i == 0 else None, running_cost_years=3 if i == 0 else None,
                        running_cost_source="pmo" if i == 0 else None)
        if lc == "approved":
            rps.transition(db_session, project_id=p.id, re_node_id=n.id, to="approved")
        res.append(n.id)
    ms.add(db_session, project_id=p.id, re_node_id=res[0], name="Go-live", kind="go_live", date_label="2026-Q3")
    return {"pid": p.id, "t": t, "e1": e1, "res": res}


def test_build_assembles_the_four_views(db_session, world):
    pid = world["pid"]
    dsv.run(db_session, pid)
    rsk.generate(db_session, pid)
    seq.sequence(db_session, pid)
    d = trj.build(db_session, pid, with_variants=True)
    assert set(d["paths"]) >= {"chosen", "now", "feeds_blocking", "threshold_50", "without_extensions"}
    rows = {r["dc"]: r for r in d["paths"]["chosen"]["rows"]}
    assert world["t"] in rows and rows[world["t"]]["target"]
    assert any(s["critical"] for s in rows[world["t"]]["steps"])
    assert len(d["risks"]["cells"]) == 25
    g = d["timeline"]
    assert [r["id"] for r in g["res"]] == world["res"] and g["milestones"][0]["name"] == "Go-live"
    c = d["costs"]
    assert c["currency"] == "EUR"
    assert round(c["totals"]["build_committed"]) == 120000 and round(c["totals"]["build_proposed"]) == 60000
    assert round(c["totals"]["running"]) == 36000
    assert c["months"][-1]["cumulative"] == pytest.approx(216000, abs=1)


def test_page_renders_without_a_sequence_and_with_variants(auth_client, db_session, world):
    client = auth_client
    pid = world["pid"]
    r = client.get(f"/projects/{pid}/diagnosis/trajectory")
    assert r.status_code == 200 and "No sequence computed yet." in r.text and "Roadmap timeline" in r.text
    seq.sequence(db_session, pid)
    r = client.get(f"/projects/{pid}/diagnosis/trajectory?variants=1")
    assert r.status_code == 200 and "Capability paths" in r.text and 'nonce="' in r.text
    assert "onclick=" not in r.text


def test_perturbations_and_resequence(auth_client, db_session, world):
    from core.models import DiagSequence, WhatIfScenario
    from packages.diagnosis.services import perturbation_service as prt
    pid = world["pid"]
    assert prt.detect(db_session, pid)["sequence_id"] is None
    s = seq.sequence(db_session, pid)
    d = prt.detect(db_session, pid)
    assert d["sequence_id"] == s.id and not [e for e in d["events"] if e["kind"] != "progress"]
    # a new obligation on a capability the sequence does not contain
    other = [n.id for n in db_session.query(DOMNode).filter(DOMNode.level == "l3_sub_capability")
             .order_by(DOMNode.id).offset(30).limit(1)][0]
    pat = intake.save_pattern(db_session, pid, kind="external_change", name="NIS2", source_note="Regulation")
    intake.save_obligation(db_session, pid, pat.id, obligation="Incident reporting", target_anchors=[other],
                           required_level="basic", due_date=date.today() + timedelta(days=60))
    a = intake.current_assessment(db_session, pid)
    intake.select_pattern(db_session, pid, a.id, pat.id, "Essential entity")
    db_session.commit()
    d = prt.detect(db_session, pid)
    assert any(e["kind"] == "new_requirement" and e["dc"] == other for e in d["events"])
    assert d["disturbing"] >= 1 and d["impact"]["required_end_after"]
    page = auth_client.get(f"/projects/{pid}/diagnosis/trajectory")
    assert page.status_code == 200 and "Perturbations since the sequence" in page.text and "New requirement" in page.text
    r = auth_client.post(f"/projects/{pid}/diagnosis/trajectory/resequence", follow_redirects=False)
    assert r.status_code == 303 and "/whatif/" in r.headers["location"]
    db_session.expire_all()
    assert db_session.query(DiagSequence).filter(DiagSequence.project_id == pid).count() == 2
    new = seq.latest(db_session, pid)
    assert json.loads(new.summary)["resequenced_from"]["sequence_id"] == s.id
    assert db_session.query(WhatIfScenario).filter(WhatIfScenario.project_id == pid).count() == 1


def test_progress_guides_the_next_step(auth_client, db_session, world):
    from packages.diagnosis.services import diagnosis_service as dsv
    pid = world["pid"]
    steps = {s["key"]: s for s in dsv.progress(db_session, pid)}
    assert steps["catalogue"]["done"] and steps["assessment"]["done"] and steps["findings"]["next"]
    dsv.run(db_session, pid)
    rsk.generate(db_session, pid)
    seq.sequence(db_session, pid)
    steps = {s["key"]: s for s in dsv.progress(db_session, pid)}
    assert steps["trajectory"]["done"] and steps["proposal"]["next"]
    page = auth_client.get(f"/projects/{pid}/diagnosis/risks")
    assert 'class="dg-steps"' in page.text and "Next step" in page.text
