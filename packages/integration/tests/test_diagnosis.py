"""Expert diagnosis, lots X-2 (catalogue, assessment, hypotheses) and X-3 (rule base, run, findings)."""
import json
from datetime import date, timedelta

import pytest

from core.models import DiagFinding, DiagRule, DOMNode, Project, User
from core.models.citizenship.dc_state import DCStateIndicator
from packages.diagnosis.services import diagnosis_service as dsv
from packages.diagnosis.services import intake_service as intake
from packages.readiness.services import relations_service as rel


@pytest.fixture
def world(client, db_session):                      # the client loads the DOM taxonomy at startup
    admin = db_session.query(User).filter(User.username == "admin").first()
    p = Project(name="Diagnosis", client="ACME", description="", owner_id=admin.id)
    db_session.add(p)
    db_session.commit()
    t, e1, e2, x = [n.id for n in db_session.query(DOMNode).filter(DOMNode.level == "l3_sub_capability")
                    .order_by(DOMNode.id).limit(4)]
    for src, tgt, pct in ((e1, t, 80), (e2, t, 65), (t, e1, 70)):
        rel.save_refinement(db_session, p.id, source=src, target=tgt, relation_type="enabled_by", action="add",
                            weight=pct, why="test")
    for dim in ("people", "process", "system", "data"):
        db_session.add(DCStateIndicator(project_id=p.id, dc_anchor_id=x, dimension="ppsd", ppsd_sub=dim,
                                        current_value="leading", current_level="leading"))
    db_session.commit()
    nis2 = intake.save_pattern(db_session, p.id, kind="external_change", name="NIS2", source_note="Directive")
    intake.save_obligation(db_session, p.id, nis2.id, obligation="Incident reporting", target_anchors=[t],
                           required_level="on_par", due_date=date.today() + timedelta(days=90))
    legacy = intake.save_pattern(db_session, p.id, kind="starting_position", name="Legacy estate")
    intake.add_signature(db_session, p.id, legacy.id, dc_anchor_id=e1, role="typically_weak", why="no catalogue")
    intake.add_signature(db_session, p.id, legacy.id, dc_anchor_id=x, role="typically_solid", why="mature ops")
    a = intake.new_assessment(db_session, p.id, name="2026")
    intake.select_pattern(db_session, p.id, a.id, nis2.id, "We are an essential entity")
    intake.select_pattern(db_session, p.id, a.id, legacy.id, "Mainframe core")
    return {"pid": p.id, "t": t, "e1": e1, "e2": e2, "x": x, "a": a.id, "admin": admin, "legacy": legacy.id}


def _keys(db, run):
    return {f.key: f for f in db.query(DiagFinding).filter(DiagFinding.run_id == run.id)}


def test_catalogue_starts_empty_and_validates(db_session, world):
    other = Project(name="Empty", client="", description="", owner_id=world["admin"].id)
    db_session.add(other)
    db_session.commit()
    assert intake.catalogue(db_session, other.id) == []
    with pytest.raises(ValueError):
        intake.add_signature(db_session, world["pid"], world["legacy"], dc_anchor_id="NOPE", role="typically_weak", why="x")
    with pytest.raises(ValueError):                                   # only an external change has obligations
        intake.save_obligation(db_session, world["pid"], world["legacy"], obligation="x", target_anchors=[world["t"]])
    with pytest.raises(ValueError):                                   # one starting position per assessment
        s2 = intake.save_pattern(db_session, world["pid"], kind="starting_position", name="Greenfield")
        intake.select_pattern(db_session, world["pid"], world["a"], s2.id, "why")


def test_hypotheses_and_verdicts(db_session, world):
    assert intake.generate_hypotheses(db_session, world["pid"], world["a"]) == 2
    assert intake.generate_hypotheses(db_session, world["pid"], world["a"]) == 0          # idempotent
    h = next(h for h in intake.hypotheses(db_session, world["a"]) if h.dc_anchor_id == world["x"])
    with pytest.raises(ValueError):                                                       # a verdict rests on something
        intake.set_verdict(db_session, world["pid"], h.id, verdict="refuted")
    intake.set_verdict(db_session, world["pid"], h.id, verdict="refuted", note="Audit 2026 found gaps")
    assert db_session.query(DCStateIndicator).filter_by(project_id=world["pid"], dc_anchor_id=world["x"],
                                                        ppsd_sub="data").one().current_level == "leading"   # untouched
    intake.confirm(db_session, world["pid"], world["a"])
    with pytest.raises(ValueError):
        intake.set_verdict(db_session, world["pid"], h.id, verdict="unknown")              # confirmed: frozen
    b = intake.new_assessment(db_session, world["pid"], name="2027")                     # starts from the previous one
    assert len(intake.selection(b)) == 2 and len(intake.hypotheses(db_session, b.id)) == 2


def test_run_finds_the_rules(db_session, world):
    intake.generate_hypotheses(db_session, world["pid"], world["a"])
    h = next(h for h in intake.hypotheses(db_session, world["a"]) if h.dc_anchor_id == world["x"])
    intake.set_verdict(db_session, world["pid"], h.id, verdict="refuted", note="Audit 2026 found gaps")
    run = dsv.run(db_session, world["pid"], user_id=world["admin"].id)
    k = _keys(db_session, run)
    t, e1, e2, x = world["t"], world["e1"], world["e2"], world["x"]
    assert json.loads(k[f"D-01|{t}"].facts)["required_from"] == "obligation"
    d2 = json.loads(k[f"D-02|{t}|{e1}"].facts)
    assert (d2["start_threshold"], k[f"D-02|{t}|{e1}"].severity) == ("basic", "high")    # one below On Par, not On Par
    assert k[f"D-02|{t}|{e2}"].severity == "medium"
    assert f"D-03|{e1}" in k and f"D-04|{x}|{h.id}" in k
    assert any(key.startswith(f"D-05|") and key.endswith(t) and f.severity == "critical" for key, f in k.items())
    assert any(key.startswith("D-07|") and e1 in key and t in key for key in k)
    assert json.loads(run.rules)["D-01"] == 1


def test_dismissed_stays_dismissed_and_rules_are_versioned(db_session, world):
    run = dsv.run(db_session, world["pid"])
    f = _keys(db_session, run)[f"D-01|{world['t']}"]
    with pytest.raises(ValueError):
        dsv.decide(db_session, world["pid"], f.id, "dismissed")
    dsv.decide(db_session, world["pid"], f.id, "dismissed", "Accepted at the ExCom", user_id=world["admin"].id)
    dsv.update_rule(db_session, world["pid"], "D-02", enabled=False, severity=None, params={}, why="noise for now")
    run2 = dsv.run(db_session, world["pid"])
    k2 = _keys(db_session, run2)
    assert k2[f"D-01|{world['t']}"].status == "dismissed" and k2[f"D-01|{world['t']}"].status_why == "Accepted at the ExCom"
    assert not any(key.startswith("D-02|") for key in k2)
    assert [r.version for r in dsv.history(db_session, world["pid"], "D-02")] == [2, 1]
    with pytest.raises(ValueError):
        dsv.update_rule(db_session, world["pid"], "D-07", enabled=True, severity=None, params={"threshold_pct": 0}, why="x")


def test_pages_and_rights(auth_client, db_session, world):
    pid = world["pid"]
    assert auth_client.post(f"/projects/{pid}/diagnosis/run", follow_redirects=False).status_code == 303
    for path in ("", "/assessment", "/catalogue", f"/catalogue/{world['legacy']}", "/rules"):
        r = auth_client.get(f"/projects/{pid}/diagnosis{path}")
        assert r.status_code == 200, path
    assert "Hidden dependency on an enabler" in auth_client.get(f"/projects/{pid}/diagnosis").text
    r = auth_client.post(f"/projects/{pid}/diagnosis/rules/D-01", data={"enabled": "1", "why": "check"},
                         follow_redirects=False)
    assert r.status_code == 303 and db_session.query(DiagRule).filter_by(project_id=pid, rule_id="D-01").count() == 2


def test_natives_are_diagnosed_on_their_own(db_session, world):
    """V75-7: the obligation on t reaches each native of t; t itself gets no finding of its own."""
    from core.models import DCMapping, DCNative
    pid, t = world["pid"], world["t"]
    natives = {}
    for name, lv in (("Third-party DQ", "basic"), ("Product DQ", "leading")):
        n = DCNative(project_id=pid, name=name)
        db_session.add(n)
        db_session.flush()
        db_session.add(DCMapping(project_id=pid, ou_name=name, dom_dc_id=t, native_id=n.id, coverage="full"))
        for d in ("people", "process", "system", "data"):
            db_session.add(DCStateIndicator(project_id=pid, native_id=n.id, dimension="ppsd", ppsd_sub=d,
                                            current_value="unknown", current_level=lv))
        natives[name] = n
    db_session.commit()
    k = _keys(db_session, dsv.run(db_session, pid, user_id=world["admin"].id))
    weak, strong = (f"n:{natives['Third-party DQ'].id}", f"n:{natives['Product DQ'].id}")
    assert f"D-01|{weak}" in k and f"D-01|{strong}" not in k and f"D-01|{t}" not in k
    assert "Third-party DQ" in k[f"D-01|{weak}"].message
