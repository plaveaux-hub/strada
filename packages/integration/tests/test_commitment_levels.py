"""Decision of November 2026: Leading / On Par / Basic are the commitment wanted by management on a
Data Capability, nothing else; there is no 1-to-5 maturity scale. See IA Markdowns/CONTEXT-commitment-levels.md."""
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from core.models import (
    Base, DCStateHistory, DCStateIndicator, DecisionCase, DOMNode, GlossaryDefinition, GlossaryTerm,
    Project, ProjectEdge, ProjectNode, User,
)

X = {"X-Requested-With": "XMLHttpRequest"}


@pytest.fixture()
def engine():
    e = create_engine("sqlite://")
    Base.metadata.create_all(e)
    return e


@pytest.fixture()
def db(engine):
    s = sessionmaker(bind=engine)()
    s.add(User(id=1, username="a", display_name="A", email="a@x.org", password_hash="x", role="admin"))
    s.add(Project(id=1, name="P"))
    s.add_all([DOMNode(id=f"DC.{i}", level="L3", label_en=f"Capability {i}") for i in range(4)])
    s.commit()
    return s


# ── migration m094 ─────────────────────────────────────────────────────────────

def test_migration_turns_observed_levels_into_commitment_level_and_status(engine, db):
    from migrations import m094_commitment_levels as m094
    bp = ProjectNode(project_id=1, level="business_process", name="BP")
    db.add(bp)
    db.commit()
    for dc, target in (("DC.0", "on_par"), ("DC.1", "leading"), ("DC.2", "basic")):
        db.add(ProjectEdge(project_id=1, matrix_type="ICT", source_type="project_node", source_id=str(bp.id),
                           target_type="dom_node", target_id=dc, impact="critical", target_level=target))
    observed = {("DC.0", "people"): "leading", ("DC.0", "data"): "basic", ("DC.1", "system"): "basic",
                ("DC.2", "process"): "absent", ("DC.3", "data"): "on_par"}            # DC.3 has no commitment
    for (dc, sub), value in observed.items():
        db.add(DCStateIndicator(project_id=1, dc_anchor_id=dc, dimension="ppsd", ppsd_sub=sub, current_value=value))
    db.add(DCStateIndicator(project_id=1, dc_anchor_id="DC.0", dimension="budget", current_value="funded"))
    term = GlossaryTerm(term="On par (maturity)", domain="DOM", status="validated", term_type="maturity_level")
    db.add(term)
    db.commit()
    db.add(GlossaryDefinition(term_id=term.id, language="en",
                              definition="PPSD maturity level 3/4. The capability dimension meets industry standards and is consistently applied across the organisation."))
    db.add(GlossaryDefinition(term_id=term.id, language="fr", definition="Texte réécrit par l'organisation."))
    db.commit()

    first = m094.run(engine)
    assert any("5 PPSD" in d for d in first["done"])
    db.expire_all()
    got = {(i.dc_anchor_id, i.ppsd_sub): (i.commitment_level, i.current_value)
           for i in db.query(DCStateIndicator).filter_by(dimension="ppsd")}
    assert got == {("DC.0", "people"): ("on_par", "met"), ("DC.0", "data"): ("on_par", "partially_met"),
                   ("DC.1", "system"): ("leading", "not_met"), ("DC.2", "process"): ("basic", "not_met"),
                   ("DC.3", "data"): (None, "unknown")}
    assert db.query(DCStateIndicator).filter_by(dimension="budget").one().current_value == "funded"
    journal = db.query(DCStateHistory).filter_by(dc_anchor_id="DC.1").one()
    assert (journal.previous_value, journal.new_value, journal.changed_by) == ("basic", "not_met", "migration m094")
    assert "leading" in journal.change_reason                      # the journal keeps what was observed, and why
    db.refresh(term)
    assert term.term == "On Par (commitment level)" and term.term_type == "commitment_level"
    defs = {d.language: d.definition for d in db.query(GlossaryDefinition).filter_by(term_id=term.id)}
    assert "maturity" not in defs["en"] and defs["fr"] == "Texte réécrit par l'organisation."   # edited text is kept

    assert m094.run(engine)["done"] == []                          # idempotent
    assert db.query(DCStateHistory).count() == 5

    # m095: the level observed before m094 is the current level; nothing that was entered is lost
    from migrations import m095_current_and_target_levels as m095
    with engine.begin() as conn:                                   # as in a database that predates m095
        conn.execute(text("UPDATE dc_state_indicators SET current_level = NULL"))
    assert any("5 PPSD" in d for d in m095.run(engine)["done"])
    db.expire_all()
    levels = {(i.dc_anchor_id, i.ppsd_sub): (i.current_level, i.commitment_level, i.current_value)
              for i in db.query(DCStateIndicator).filter_by(dimension="ppsd")}
    assert levels[("DC.0", "data")] == ("basic", "on_par", "partially_met")
    assert levels[("DC.1", "system")] == ("basic", "leading", "not_met")
    assert levels[("DC.3", "data")] == ("on_par", None, "unknown")
    assert m095.run(engine)["done"] == []


# ── decisions: drift and feasibility read the status ──────────────────────────

def test_a_decision_projects_a_better_status_and_drift_is_a_worse_one(db):
    from core.models import CausalNode, CausalTree
    from packages.decisions.services import consequence_service as cs
    case = DecisionCase(project_id=1, title="Fix data quality")
    db.add(case)
    db.commit()
    tree = CausalTree(case_id=case.id, is_current=True, version=1)
    db.add(tree)
    db.commit()
    db.add(CausalNode(tree_id=tree.id, node_type="capability_impact", label="DQ", ref_dc_anchor_id="DC.0"))
    db.add(DCStateIndicator(project_id=1, dc_anchor_id="DC.0", dimension="ppsd", ppsd_sub="data",
                            current_value="not_met", commitment_level="leading"))
    db.commit()
    proj = cs.auto_project_from_case(db, case.id, user_id=1)
    db.commit()
    cap = cs.serialise_projection(proj)["capability_maturity"]
    assert cap["DC.0"]["before"] == "not_met" and cap["DC.0"]["projected"] == "partially_met"

    assert cs.check_drift(db, proj.id, 1, {}) == []                # a draft is not followed
    proj.is_active = True
    assert cs.check_drift(db, proj.id, 1, {}) == []                # expected in 90 days: not a drift yet
    proj.capability_maturity = proj.capability_maturity.replace(cap["DC.0"]["by"], "2020-01-01")
    events = cs.check_drift(db, proj.id, 1, {})                    # still not_met: one step below the projection
    drift = [e for e in events if e.affected_entity_id == "DC.0"]
    assert drift and drift[0].observed_value == "not_met" and "commitment status" in drift[0].description
    ind = db.query(DCStateIndicator).filter_by(dc_anchor_id="DC.0").one()
    assert ind.commitment_level == "leading"                       # a decision never changes the commitment level


# ── screens and API ───────────────────────────────────────────────────────────

def test_a_bt_cc_or_bp_carries_its_own_assessment(auth_client, db_session):
    p = Project(name="Assessed nodes")
    db_session.add(p)
    db_session.commit()
    cc = ProjectNode(project_id=p.id, level="critical_capability", name="Pricing", status="validated")
    re_ = ProjectNode(project_id=p.id, level="realization", name="Hub", status="validated")
    db_session.add_all([cc, re_])
    db_session.commit()
    url = f"/projects/{p.id}/nodes/critical_capability/{cc.id}"
    page = auth_client.get(url, headers=X).text
    assert 'name="current_level"' in page and 'name="target_level"' in page and 'name="target_note"' in page
    assert 'name="current_level"' not in auth_client.get(f"/projects/{p.id}/nodes/realization/{re_.id}", headers=X).text
    form = {"name": "Pricing", "description": "", "assessment_form": "1", "current_level": "basic", "current_note": "Spreadsheets",
            "target_level": "on_par", "target_note": "Needed to reach the margin target"}
    assert auth_client.post(f"{url}/update", data=form, headers=X, follow_redirects=False).status_code in (200, 303)
    db_session.expire_all()
    cc = db_session.get(ProjectNode, cc.id)
    assert (cc.current_level, cc.current_note, cc.target_level, cc.target_note) == (
        "basic", "Spreadsheets", "on_par", "Needed to reach the margin target")
    assert "Needed to reach the margin target" in auth_client.get(url, headers=X).text
    assert auth_client.post(f"{url}/update", data={**form, "target_level": "5"}, headers=X,
                            follow_redirects=False).status_code == 400          # no 1-to-5 scale
    # a form without the assessment fields (the list page) leaves the assessment untouched
    auth_client.post(f"{url}/update", data={"name": "Pricing", "description": "x"}, headers=X, follow_redirects=False)
    db_session.expire_all()
    assert db_session.get(ProjectNode, cc.id).target_level == "on_par"
    # the detail form can clear a level
    auth_client.post(f"{url}/update", data={**form, "target_level": "", "target_note": ""}, headers=X, follow_redirects=False)
    db_session.expire_all()
    assert (db_session.get(ProjectNode, cc.id).target_level, db_session.get(ProjectNode, cc.id).target_note) == (None, None)


def test_dc_commitment_can_be_set_and_matrices_keep_current_and_target_levels(auth_client, db_session):
    p = Project(name="Commitments")
    db_session.add(p)
    db_session.commit()
    if db_session.get(DOMNode, "TCOM.L2.1") is None:
        db_session.add(DOMNode(id="TCOM.L2.1", level="l2_capability", label_en="Commit capability"))
        db_session.commit()
    base = f"/api/v1/projects/{p.id}/dc-dashboard/TCOM.L2.1"
    put = lambda path, body: auth_client.put(f"{base}/{path}", json=body, headers=X)
    assert put("commitment", {"ppsd_sub": "data", "which": "target", "level": "on_par",
                              "analyst_note": "Needed for the 2027 target"}).status_code == 200
    r = put("commitment", {"ppsd_sub": "data", "which": "current", "level": "basic", "analyst_note": "Manual today"})
    assert r.status_code == 200 and r.json()["data"]["status"] == "partially_met"       # computed, not entered
    # the generic state route records a level as the current level; a status or a number is refused
    assert put("state", {"dimension": "ppsd", "ppsd_sub": "people", "new_value": "leading"}).status_code == 200
    assert put("state", {"dimension": "ppsd", "ppsd_sub": "data", "new_value": "met"}).status_code == 400
    assert put("commitment", {"ppsd_sub": "data", "which": "target", "level": "4"}).status_code == 400
    unknown = f"/api/v1/projects/{p.id}/dc-dashboard/NOT.A.CAPABILITY"
    assert auth_client.put(f"{unknown}/commitment", json={"ppsd_sub": "data", "level": "basic"}, headers=X).status_code == 404
    db_session.expire_all()
    ind = db_session.query(DCStateIndicator).filter_by(project_id=p.id, dc_anchor_id="TCOM.L2.1", ppsd_sub="data").one()
    assert (ind.current_level, ind.current_note, ind.commitment_level, ind.commitment_note, ind.current_value) == (
        "basic", "Manual today", "on_par", "Needed for the 2027 target", "partially_met")

    page = auth_client.get(f"/projects/{p.id}/dc-dashboard/TCOM.L2.1", headers=X)
    assert page.status_code == 200 and "Maturity" not in page.text
    for expected in ("Current level", "Target level", "Manual today", "Needed for the 2027 target", "Partially met"):
        assert expected in page.text, expected

    # matrices keep both the assessment of today and the level wanted for the future, each with its "why"
    cc = ProjectNode(project_id=p.id, level="critical_capability", name="CC", status="validated")
    bp = ProjectNode(project_id=p.id, level="business_process", name="BP", status="validated")
    db_session.add_all([cc, bp])
    db_session.commit()
    bt = ProjectNode(project_id=p.id, level="business_target", name="BT", status="validated")
    db_session.add(bt)
    db_session.commit()
    assert 'id="f-current"' in auth_client.get(f"/projects/{p.id}/matrix/bt_cc", headers=X).text   # BT→CC too
    matrix = auth_client.get(f"/projects/{p.id}/matrix/cc_bp", headers=X).text
    for expected in ("Current level", "Target level", 'id="f-current"', 'id="f-current-note"', 'id="f-target-note"'):
        assert expected in matrix, expected
    saved = auth_client.post(f"/projects/{p.id}/matrix/cc_bp/score", headers=X, data={
        "source_type": "project_node", "source_id": str(cc.id), "target_type": "project_node", "target_id": str(bp.id),
        "impact": "critical", "current_level": "basic", "current_note": "Manual today",
        "target_level": "on_par", "target_note": "Needed for the target"})
    assert saved.status_code == 200, saved.text[:200]
    db_session.expire_all()
    edge = db_session.query(ProjectEdge).filter_by(project_id=p.id, source_id=str(cc.id), target_id=str(bp.id)).one()
    assert (edge.current_level, edge.current_note, edge.target_level, edge.target_note) == (
        "basic", "Manual today", "on_par", "Needed for the target")


def test_no_one_to_five_scale_is_left_in_the_ontology_or_the_screens():
    import pathlib
    import rdflib
    from rdflib.namespace import RDF
    g = rdflib.Graph()
    g.parse("data/dom-v2_1-complete.owl")
    D = rdflib.Namespace("http://strategic-advisory.com/ontology/dom/2.0#")
    assert sorted(str(s).split("#")[1] for s in g.subjects(RDF.type, D.CommitmentLevel)) == [
        "CommitmentLevel_Basic", "CommitmentLevel_Leading", "CommitmentLevel_OnPar"]
    for gone in (D.maturityScore, D.targetMaturityScore, D.typicalMaturityEntry):
        assert not list(g.triples((None, gone, None)))
    assert not list(g.subjects(RDF.type, D.MaturityLevel))
    assert len(list(g.triples((None, D.requiredCMMI_IT, None)))) == 12      # prerequisites of the frameworks are kept
    assert {str(o) for o in g.objects(None, D.commitmentStatus)} <= {"met", "partially_met", "not_met"}

    # no screen offers a level as a status, shows a "x/4" score or names a "maturity level"
    import re
    for path in pathlib.Path("web/templates").rglob("*.html"):
        html = path.read_text(encoding="utf-8")
        assert not re.search(r"maturity level|Maturity level|PPSD Maturity|maturity_avg|\}\}/4\b", html), path


def test_a_bt_cc_or_bp_is_carried_by_a_stakeholder_or_a_member(auth_client, db_session):
    from core.models import ProjectMember, Stakeholder
    from packages.stakeholders.services.stakeholder_crud_service import delete_stakeholder
    p = Project(name="Carried")
    other = Project(name="Other")
    db_session.add_all([p, other])
    db_session.commit()
    head = Stakeholder(project_id=p.id, full_name="Ann Head", job_title="Head of Claims", data_role="Other", status="active")
    stranger = Stakeholder(project_id=other.id, full_name="Not Here", data_role="Other", status="active")
    bt = ProjectNode(project_id=p.id, level="business_target", name="Grow", status="validated")
    db_session.add_all([head, stranger, bt])
    db_session.commit()
    url = f"/projects/{p.id}/nodes/business_target/{bt.id}"
    page = auth_client.get(url, headers=X).text
    assert 'name="carried_by"' in page and f'value="stakeholder:{head.id}"' in page and "Not Here" not in page

    post = lambda v: auth_client.post(f"{url}/update", data={"name": "Grow", "description": "", "assessment_form": "1", "carried_by": v},
                                      headers=X, follow_redirects=False)
    assert post(f"stakeholder:{head.id}").status_code in (200, 303)
    db_session.expire_all()
    assert (db_session.get(ProjectNode, bt.id).carried_by_stakeholder_id, db_session.get(ProjectNode, bt.id).carried_by_user_id) == (head.id, None)
    assert f'value="stakeholder:{head.id}" selected' in auth_client.get(url, headers=X).text

    assert post(f"stakeholder:{stranger.id}").status_code == 400          # another project's person
    assert post("user:999999").status_code == 400                          # not a member
    from core.models import User
    someone = db_session.query(User).first()
    db_session.add(ProjectMember(project_id=p.id, user_id=someone.id, role="analyst"))
    db_session.commit()
    member = db_session.query(ProjectMember).filter_by(project_id=p.id).one()
    if True:
        assert post(f"user:{member.user_id}").status_code in (200, 303)
        db_session.expire_all()
        assert db_session.get(ProjectNode, bt.id).carried_by_user_id == member.user_id
        assert db_session.get(ProjectNode, bt.id).carried_by_stakeholder_id is None
    assert post("").status_code in (200, 303)
    db_session.expire_all()
    assert db_session.get(ProjectNode, bt.id).carried_by_user_id is None

    # deleting the stakeholder clears "carried by" instead of failing
    post(f"stakeholder:{head.id}")
    assert delete_stakeholder(db_session, project_id=p.id, stakeholder_id=head.id)
    db_session.commit()
    db_session.expire_all()
    assert db_session.get(ProjectNode, bt.id).carried_by_stakeholder_id is None
