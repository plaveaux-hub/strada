"""The Semantic Engineer's journey (REVIEW-semantic-engineer-journey-2026-12-14, S1–S10): alignment rights,
re-anchoring without arbitrating, the calibration sample, the vocabulary work page and its health, the effect of a
SKOS mapping, governed thresholds, unrecognised terms, relations proposed from definitions, landing and navigation."""
from types import SimpleNamespace

import pytest

from core import auth
from core.auth import hash_password
from core.models import (
    DocumentPassage, DOMActivation, DOMNode, GlossaryDefinition, GlossaryRelation, GlossaryTerm, ProjectDocument,
    ProjectGlossaryDomain, ProjectMember, Signal, SKOSInterMapping, User,
)
from packages.decisions.services.signal_calibration_service import log_decision
from packages.documents.services import semantic_service as svc
from packages.integration.tests.test_temporality import _signal, _world

DQ, MD = "SJ.L3.DQ", "SJ.L3.MD"
X = {"X-Requested-With": "XMLHttpRequest"}
DOMAIN = "SJTEST"


@pytest.fixture
def w(client, db_session):
    for i, label in ((DQ, "Data Quality Management"), (MD, "Master Data Management")):
        if db_session.get(DOMNode, i) is None:
            db_session.add(DOMNode(id=i, level="l3_sub_capability", label_en=label, label_fr=label))
    db_session.commit()
    p, passage, run, admin = _world(db_session, "Semantic", coverage_start="2025")
    for i in (DQ, MD):
        db_session.add(DOMActivation(project_id=p.id, dom_node_id=i, active=True))
    db_session.add(ProjectGlossaryDomain(project_id=p.id, domain=DOMAIN))
    u = db_session.query(User).filter_by(username="sj_semantic").first()
    if u is None:
        u = User(username="sj_semantic", display_name="Nadia", password_hash=hash_password("password123"),
                 role="semantic_engineer", language="en")
        db_session.add(u)
        db_session.commit()
    db_session.add(ProjectMember(project_id=p.id, user_id=u.id, role="semantic_engineer"))
    db_session.commit()
    return {"p": p, "pid": p.id, "passage": passage, "run": run, "admin": admin, "u": u}


def _login(client, username):
    client.get("/login")
    tok = client.cookies.get("csrf_token")
    client.post("/login", data={"username": username, "password": "password123"},
                headers={"X-CSRF-Token": tok}, follow_redirects=False)
    return client.cookies.get("csrf_token")


def _post(client, url, data=None, headers=None, json=None):
    tok = client.cookies.get("csrf_token")
    h = {"X-CSRF-Token": tok, **(headers or {})}
    if json is not None:
        return client.post(url, json=json, headers=h, follow_redirects=False)
    return client.post(url, data={"_csrf_token": tok, **(data or {})}, headers=h, follow_redirects=False)


def test_the_guard_opens_alignment_not_arbitration(monkeypatch):
    monkeypatch.setattr(auth, "get_project_role", lambda db, u, p: "semantic_engineer")
    monkeypatch.setattr(auth, "_project_exists", lambda db, p: True)
    u = SimpleNamespace(role="semantic_engineer")
    for ok in ("/projects/1/dc-matrix/mappings", "/projects/1/dc-matrix/mappings/3/arbitrate",
               "/projects/1/dc-matrix/mappings/3", "/projects/1/whatif/natives", "/projects/1/whatif/natives/2/unmap",
               "/projects/1/documents/signals/5/re-anchor", "/projects/1/documents/signals/5/convert-to-native",
               "/projects/1/calibration/thresholds", "/projects/1/lexicon/promote", "/projects/1/vocab/relations/accept"):
        assert auth.project_route_guard(None, u, "POST", ok) is None, ok
    for no in ("/projects/1/documents/signals/5/validate", "/projects/1/documents/signals/5/reject",
               "/projects/1/documents/signals/5/reformulate", "/projects/1/whatif/natives/2/realizations",
               "/projects/1/dc-matrix/dom-edges", "/projects/1/decisions/new"):
        assert auth.project_route_guard(None, u, "POST", no)[0] == 403, no


def test_a_semantic_engineer_anchors_a_signal_without_arbitrating_it(client, db_session, w):
    s = _signal(db_session, w["p"], w["passage"], w["run"], dc_anchor_id=None, status="validated",
                target_level="DC", action_type="create", proposed_name="Supplier data quality",
                direction="degradation")
    other = _signal(db_session, w["p"], w["passage"], w["run"], dc_anchor_id=DQ, status="proposed")
    work = svc.work(db_session, w["pid"])
    assert [x["id"] for x in work["unanchored"]] == [s.id] and work["unanchored_total"] == 1
    _login(client, "sj_semantic")
    r = _post(client, f"/projects/{w['pid']}/documents/signals/{s.id}/re-anchor", {"anchor_ids": DQ}, X)
    assert r.status_code == 200 and r.json()["ok"]
    db_session.expire_all()
    s = db_session.get(Signal, s.id)
    assert (s.dc_anchor_id, s.status, s.action_type) == (DQ, "validated", "enrich")
    assert svc.work(db_session, w["pid"])["unanchored_total"] == 0
    assert _post(client, f"/projects/{w['pid']}/documents/signals/{other.id}/validate").status_code == 403
    page = client.get(f"/projects/{w['pid']}/vocabulary-work")
    assert page.status_code == 200 and "My vocabulary work" in page.text


def test_calibration_sample_and_governed_thresholds(auth_client, db_session, w):
    assert not svc.calibration_sample(db_session, w["pid"])["enough"]
    with pytest.raises(ValueError, match="Not enough evidence"):
        svc.change_threshold(db_session, w["pid"], key="threshold_alert", value=80,
                             reason="Analysts reject a third of alerts", user=w["admin"])
    for i in range(32):
        s = _signal(db_session, w["p"], w["passage"], w["run"], status="rejected" if i < 6 else "validated")
        log_decision(db_session, s.id, w["pid"], "rejected" if i < 6 else "validated")
    sample = svc.calibration_sample(db_session, w["pid"])
    assert sample["enough"] and sample["rejected"] == 6 and sample["precision"] == 81
    with pytest.raises(ValueError, match="Say why"):
        svc.change_threshold(db_session, w["pid"], key="threshold_alert", value=80, reason="hm", user=w["admin"])
    with pytest.raises(ValueError, match="above"):
        svc.change_threshold(db_session, w["pid"], key="threshold_suggest", value=90,
                             reason="Too many suggestions are rejected", user=w["admin"])
    r = svc.change_threshold(db_session, w["pid"], key="threshold_alert", value=80,
                             reason="Analysts reject a third of the alerts", user=w["admin"])
    assert (r["before"], r["after"]) == (75, 80) and svc.thresholds(db_session)["threshold_alert"] == 80
    assert "Analysts reject a third" in svc.threshold_history(db_session)[0].description
    svc.change_threshold(db_session, w["pid"], key="threshold_alert", value=75,
                         reason="Back to the default after the test", user=w["admin"])
    page = auth_client.get(f"/projects/{w['pid']}/calibration")
    assert page.status_code == 200 and "Precision: 81" in page.text
    quality = auth_client.get(f"/projects/{w['pid']}/decisions/quality")
    assert quality.status_code == 200 and "32 arbitrations logged" in quality.text


def test_a_skos_mapping_says_what_it_changed(auth_client, db_session, w):
    _signal(db_session, w["p"], w["passage"], w["run"], dc_anchor_id=DQ, status="validated")
    m = SKOSInterMapping(project_id=w["pid"], source_type="dom_node", source_id=DQ, source_label="DQ",
                         target_type="free_concept", target_id="qualite-donnees", target_label="Qualité des données",
                         relation_type="exactMatch", confidence=0.9)
    db_session.add(m)
    db_session.commit()
    h0 = svc.health(db_session, w["pid"])
    assert h0["skos_covered"] == 0 and h0["discount"] == 0.5
    r = auth_client.post(f"/api/v1/projects/{w['pid']}/skos-mappings/{m.id}/arbitrate", json={"action": "accept"},
                         headers=X)
    assert r.status_code == 200
    panel = r.json()["panel"]
    assert "discount 0.5 →" in panel["lines"][0]["text"] and "1 validated signals" in panel["lines"][1]["text"]
    assert svc.health(db_session, w["pid"])["skos_covered"] == 1


def test_unrecognised_terms_and_proposed_relations(auth_client, db_session, w):
    for n in range(2):
        d = ProjectDocument(project_id=w["pid"], uploaded_by=w["admin"].id, filename=f"m{n}.pdf", title="Minutes",
                            status="analysed")
        db_session.add(d)
        db_session.flush()
        db_session.add(DocumentPassage(document_id=d.id, page_number=1,
                                       content="The SRM backlog grew. SRM owners met the Supplier Hub team. "
                                               "Supplier Hub data is late; SRM again."))
    a = GlossaryTerm(tenant_id="default", term="Data Steward", domain=DOMAIN, status="validated", created_by=w["admin"].id)
    b = GlossaryTerm(tenant_id="default", term="Data Owner", domain=DOMAIN, status="validated", created_by=w["admin"].id)
    db_session.add_all([a, b])
    db_session.flush()
    db_session.add(GlossaryDefinition(term_id=a.id, language="en",
                                      definition="A role accountable to the Data Owner for the quality of a domain."))
    db_session.add(GlossaryDefinition(term_id=b.id, language="en", definition="Accountable for a data domain."))
    db_session.commit()
    terms = {t["term"]: t for t in svc.unrecognised_terms(db_session, w["pid"])}
    assert terms["SRM"]["docs"] == 2 and terms["SRM"]["kind"] == "acronym" and "Supplier Hub" in terms
    page = auth_client.get(f"/projects/{w['pid']}/lexicon")
    assert page.status_code == 200 and "SRM" in page.text
    r = auth_client.post(f"/projects/{w['pid']}/lexicon/promote", data={"term": "SRM", "kind": "acronym"},
                         follow_redirects=False)
    assert r.status_code == 303 and "notice" in r.headers["location"]
    t = db_session.query(GlossaryTerm).filter_by(term="SRM").one()
    assert (t.status, t.term_type, t.domain) == ("draft", "acronym", DOMAIN)
    props = svc.proposed_relations(db_session, w["pid"])
    p = next(x for x in props if x["source"] == "Data Steward" and x["target"] == "Data Owner")
    r = auth_client.post(f"/projects/{w['pid']}/vocab/relations/accept",
                         data={"source_id": p["source_id"], "target_id": p["target_id"],
                               "relation_type": p["relation_type"]}, follow_redirects=False)
    assert r.status_code == 303
    assert db_session.query(GlossaryRelation).filter_by(source_term_id=a.id, target_term_id=b.id).count() == 1
    assert svc.health(db_session, w["pid"])["terms_related"] > 0
    page = auth_client.get(f"/projects/{w['pid']}/vocabulary-work?propose=1")
    assert page.status_code == 200


def test_a_semantic_engineer_lands_on_vocabulary_work(client, db_session, w):
    _login(client, "sj_semantic")
    r = client.get(f"/projects/{w['pid']}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("/vocabulary-work")
    page = client.get(f"/projects/{w['pid']}/vocabulary-work")
    assert 'class="sidebar-more"' in page.text and "Unrecognised terms" in page.text and "Calibration" in page.text
    ms = {m["key"] for m in svc.milestones(db_session, w["pid"])}
    assert {"skos_half", "anchored", "grounded", "precision"} <= ms


def test_dc_dc_relations_are_read_only_for_a_semantic_engineer(client, db_session, w):
    """15 Dec 2026: Annie, semantic engineer on the project, saw the relation buttons and got "[object Object]"."""
    _login(client, "sj_semantic")
    page = client.get(f"/projects/{w['pid']}/dc-matrix").text
    assert "Read-only for your role on this project" in page and 'id="btn-extract"' not in page
    assert '<h4>Add a relation to this project</h4>' not in page
    assert ">Semantic Engineer</span>" in page                       # the header shows the role on this project
    assert "new String(e.message" in page                      # error objects are read as their message
    r = _post(client, f"/projects/{w['pid']}/dc-matrix/dom-edges/extract", headers=X)
    assert r.status_code == 403 and r.json()["error"]["message"]   # the shape the base script turns into text
