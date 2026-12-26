"""Realization actors: pick stakeholders / users / new people, several per role, AI proposals, notifications."""
import json
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from core.auth import hash_password
from core.models import (
    Base, DocumentPassage, Project, ProjectDocument, ProjectMember, ProjectNode, RealizationActor,
    Stakeholder, User,
)
from packages.matrices.services import re_actor_service as svc
from packages.matrices.services import re_ai_service as ai

H = {"X-Requested-With": "XMLHttpRequest"}


@pytest.fixture()
def api(auth_client, storage):
    from packages.matrices.api import v1

    def _db():
        s = storage._session_factory()
        try:
            yield s
        finally:
            s.close()
    app = auth_client._c.app
    app.dependency_overrides[v1._get_db] = _db
    yield auth_client
    app.dependency_overrides.pop(v1._get_db, None)


@pytest.fixture()
def world(auth_client, db_session):
    auth_client.post("/projects/new", data={"name": "Actors", "client": "ACME", "description": "d",
                                            "version_label": "v0.1"}, follow_redirects=False)
    db_session.expire_all()
    pid = db_session.query(Project).order_by(Project.id.desc()).first().id
    u = User(username=f"annie_{uuid.uuid4().hex[:8]}", display_name="Annie Reviewer", email=f"a{uuid.uuid4().hex[:6]}@x.org",
             password_hash=hash_password("x" * 10), role="analyst", language="en")
    db_session.add(u)
    db_session.commit()
    db_session.add(ProjectMember(project_id=pid, user_id=u.id, role="analyst"))
    node = ProjectNode(project_id=pid, level="realization", name="Smart Meter Rollout",
                       description="The Smart Meter Rollout replaces legacy meters across the whole distribution grid.")
    sk = [Stakeholder(project_id=pid, full_name=n, job_title=t, department=d, data_role="Other", status="active", email=e)
          for n, t, d, e in (("Marc Delambre", "Directeur", "Direction générale", None),
                             ("Éric Santoni", "Responsable", "Direction technique", "eric@x.org"))]
    db_session.add_all([node, *sk])
    db_session.commit()
    return {"pid": pid, "nid": node.id, "uid": u.id, "marc": sk[0].id, "eric": sk[1].id}


def _api(w):
    return f"/api/v1/projects/{w['pid']}/realizations/{w['nid']}/actors"


def test_page_renders_the_actor_component(auth_client, world):
    r = auth_client.get(f"/projects/{world['pid']}/nodes/realization/{world['nid']}")
    assert r.status_code == 200 and 're-actors-body' in r.text


def test_candidates_are_stakeholders_and_members(api, world):
    d = api.get(_api(world)).json()["data"]
    names = {s["name"] for s in d["candidates"]["stakeholders"]}
    assert {"Marc Delambre", "Éric Santoni"} <= names
    assert any(u["id"] == world["uid"] for u in d["candidates"]["users"])


def test_several_people_per_role_with_one_primary(api, db_session, world):
    w = world
    a = api.post(_api(w), headers=H, json={"role": "project_manager", "stakeholder_id": w["marc"]})
    b = api.post(_api(w), headers=H, json={"role": "project_manager", "stakeholder_id": w["eric"]})
    c = api.post(_api(w), headers=H, json={"role": "project_manager", "user_id": w["uid"]})
    assert a.status_code == b.status_code == c.status_code == 200
    actors = api.get(_api(w)).json()["data"]["actors"]
    assert [x["is_primary"] for x in actors] == [True, False, False]
    dup = api.post(_api(w), headers=H, json={"role": "project_manager", "stakeholder_id": w["marc"]})
    assert dup.status_code == 400
    # make the second primary, then remove it: the oldest remaining is promoted
    second = actors[1]["id"]
    api.post(f"{_api(w)}/{second}/primary", headers=H)
    now = api.get(_api(w)).json()["data"]["actors"]
    assert [x["is_primary"] for x in now] == [False, True, False]
    api.delete(f"{_api(w)}/{second}", headers=H)
    now = api.get(_api(w)).json()["data"]["actors"]
    assert len(now) == 2 and now[0]["is_primary"] is True


def test_new_person_becomes_a_reusable_stakeholder(api, db_session, world):
    w = world
    r = api.post(_api(w), headers=H, json={"role": "architect",
                                                   "new_person": {"full_name": "Zoé Externe", "email": "zoe@ext.com"}})
    assert r.status_code == 200, r.text
    db_session.expire_all()
    sk = db_session.query(Stakeholder).filter(Stakeholder.project_id == w["pid"], Stakeholder.full_name == "Zoé Externe").one()
    assert sk.email == "zoe@ext.com" and sk.source == "manual"


def test_bad_role_and_non_member_are_refused(api, world):
    w = world
    assert api.post(_api(w), headers=H, json={"role": "boss", "stakeholder_id": w["marc"]}).status_code == 400
    assert api.post(_api(w), headers=H, json={"role": "sponsor", "user_id": 999999}).status_code == 400


# ── AI proposals ────────────────────────────────────────────────────────────────

def _passage(db_session, w, text_):
    admin = db_session.query(User).filter(User.username == "admin").first()
    doc = ProjectDocument(project_id=w["pid"], uploaded_by=admin.id, filename="status.docx")
    db_session.add(doc)
    db_session.flush()
    db_session.add(DocumentPassage(document_id=doc.id, content=text_))
    db_session.commit()


def _fake(monkeypatch, items):
    seen = []

    def fake(system, prompt, db, max_tokens=1500):
        seen.append(prompt)
        return json.dumps({"items": items})
    monkeypatch.setattr(ai, "_call_llm", fake)
    return seen


def test_ai_reads_passages_that_name_the_realization_and_proposes_actors(db_session, world, monkeypatch):
    w = world
    _passage(db_session, w, "The Smart Meter Rollout is led by Marc Delambre as sponsor, with Claire Vandenberg "
                            "acting as project manager from the operations side.")
    seen = _fake(monkeypatch, [
        {"full_name": "Marc Delambre", "role": "sponsor", "quote": "led by Marc Delambre as sponsor", "confidence": "high"},
        {"full_name": "Claire Vandenberg", "role": "project_manager", "job_title": "Ops",
         "quote": "Claire Vandenberg acting as project manager", "confidence": "high"},
        {"full_name": "Ghost Person", "role": "architect", "quote": "never written in the evidence at all", "confidence": "high"},
        {"full_name": "The IT team", "role": "sponsor", "quote": "Smart Meter Rollout is led", "confidence": "low"},
    ])
    out = ai.propose(db_session, project_id=w["pid"], re_node_id=w["nid"], kinds=["actors"])
    assert "Claire Vandenberg" in seen[0] and out["evidence_tier"] == "documents"
    names = {c["payload"]["full_name"] for c in out["created"]}
    assert names == {"Marc Delambre", "Claire Vandenberg"}
    assert out["dropped"]["unverifiable_quote"] == 1
    by = {c["payload"]["full_name"]: c for c in out["created"]}
    assert by["Marc Delambre"]["payload"]["stakeholder_id"] == w["marc"]       # matched in the registry
    assert by["Claire Vandenberg"]["payload"]["stakeholder_id"] is None        # unknown: would be created


def test_accepting_a_proposal_creates_the_person_and_the_actor(db_session, world, monkeypatch):
    w = world
    _passage(db_session, w, "Smart Meter Rollout architect: Claire Vandenberg will design the target platform.")
    _fake(monkeypatch, [{"full_name": "Claire Vandenberg", "role": "architect",
                         "quote": "architect: Claire Vandenberg will design", "confidence": "high"}])
    out = ai.propose(db_session, project_id=w["pid"], re_node_id=w["nid"], kinds=["actors"])
    pid_ = out["created"][0]["id"]
    admin = db_session.query(User).filter(User.username == "admin").first()
    ai.accept(db_session, project_id=w["pid"], proposal_id=pid_, user_id=admin.id)
    sk = db_session.query(Stakeholder).filter(Stakeholder.project_id == w["pid"],
                                              Stakeholder.full_name == "Claire Vandenberg").one()
    assert sk.source == "ai"
    actor = db_session.query(RealizationActor).filter(RealizationActor.re_node_id == w["nid"]).one()
    assert actor.role == "architect" and actor.stakeholder_id == sk.id and actor.source == "ai_proposal" and actor.is_primary
    # a second run does not propose the same person again
    out2 = ai.propose(db_session, project_id=w["pid"], re_node_id=w["nid"], kinds=["actors"])
    assert out2["created"] == []


def test_default_proposal_kinds_do_not_include_actors(db_session, world, monkeypatch):
    seen = _fake(monkeypatch, [])
    ai.propose(db_session, project_id=world["pid"], re_node_id=world["nid"], kinds=["dates"])
    assert all("NAMED PEOPLE" not in p for p in seen)


# ── notifications ───────────────────────────────────────────────────────────────

def test_audience_includes_user_actors_and_emails_of_stakeholders(db_session, world):
    from packages.notifications.services.re_stakeholder_service import _resolve_re_audience
    w = world
    svc.add_actor(db_session, w["pid"], w["nid"], "project_manager", user_id=w["uid"])
    svc.add_actor(db_session, w["pid"], w["nid"], "architect", stakeholder_id=w["eric"])
    svc.add_actor(db_session, w["pid"], w["nid"], "sponsor", stakeholder_id=w["marc"])     # no email, no account
    db_session.commit()
    audience, external = _resolve_re_audience(db_session, project_id=w["pid"], re_node_ids=[w["nid"]],
                                              event_type="roadmap_change", context={"new_status": "x", "old_status": "y"})
    assert w["uid"] in audience and audience[w["uid"]]["role"] == "project_manager"
    assert [e["email"] for e in external] == ["eric@x.org"]


# ── migration ───────────────────────────────────────────────────────────────────

def test_m092_carries_legacy_columns_over_once():
    from migrations import m092_re_actors as m
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with engine.begin() as c:
        c.execute(text("DROP TABLE re_actors"))
    S = sessionmaker(bind=engine)()
    S.add(User(id=1, username="u", display_name="U", email="u@x.org", password_hash="x", role="analyst"))
    S.add(Project(id=1, name="P"))
    S.commit()
    S.add(ProjectNode(id=1, project_id=1, level="realization", name="R", re_project_manager_id=1,
                      re_external_arch_email="arch@ext.com"))
    S.commit()
    m.run(engine)
    m.run(engine)                                                   # idempotent
    S.expire_all()
    rows = S.query(RealizationActor).order_by(RealizationActor.role).all()
    assert [(r.role, r.party_type, r.source) for r in rows] == [("architect", "stakeholder", "legacy"),
                                                               ("project_manager", "user", "legacy")]
    assert S.query(Stakeholder).filter(Stakeholder.email == "arch@ext.com").count() == 1
