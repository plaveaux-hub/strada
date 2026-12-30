"""Adding and removing a vocabulary (glossary domain) of a project, as often as wanted, has no lasting effect."""
import pytest

from core.models import GlossaryDefinition, GlossaryTerm, Project, User
from packages.glossary.models import GlossaryRelation
from packages.glossary.services.domain_service import get_project_domains, share_between_domains

BIG = "A big / vocabulary"          # sorts before DOM, larger than every limit, and holds a slash


@pytest.fixture
def pid(client, db_session):
    db, uid = db_session, db_session.query(User).first().id
    project = Project(name="Vocabularies", owner_id=uid)
    terms = [GlossaryTerm(term=f"Aa {i:04d}", domain=BIG, status="validated", abbreviation=f"X{i}", created_by=uid)
             for i in range(700)]
    db.add_all([project, *terms])
    for i in range(20):                       # the DOM terms come last in alphabetical order
        db.add(GlossaryTerm(term=f"Zz own {i:02d}", domain="DOM", status="validated", created_by=uid))
    db.flush()
    db.add_all([GlossaryDefinition(term_id=t.id, language="en", definition="d") for t in terms])
    db.add_all([GlossaryRelation(source_term_id=a.id, target_term_id=terms[0].id, relation_type="broader",
                                 source="auto_ontology") for a in terms[1:]])
    db.commit()
    return project.id


def _switch(client, pid, domain, action):
    from urllib.parse import quote
    return client.post(f"/api/v1/glossary/projects/{pid}/domains/{quote(domain, safe='')}/{action}")


def test_switching_a_vocabulary_leaves_everything_as_it_was(auth_client, db_session, pid):
    from core.pipeline.signal_service import build_glossary_index

    def state():
        db_session.expire_all()
        return (get_project_domains(db_session, pid), db_session.query(GlossaryTerm).count(),
                db_session.query(GlossaryDefinition).count(), db_session.query(GlossaryRelation).count(),
                build_glossary_index(db_session, project_id=pid)["en"],
                auth_client.get(f"/api/glossary-tooltips?project_id={pid}").json())

    assert _switch(auth_client, pid, "DOM", "activate").status_code == 200
    before = state()
    for _ in range(3):
        assert _switch(auth_client, pid, BIG, "activate").json()["data"]["activated"] is True
        assert get_project_domains(db_session, pid) == sorted([BIG, "DOM"])
        assert _switch(auth_client, pid, BIG, "deactivate").json()["data"]["deactivated"] is True
    assert state() == before
    again = _switch(auth_client, pid, BIG, "deactivate")       # already removed: not an error
    assert again.status_code == 200 and again.json()["data"]["deactivated"] is False
    assert _switch(auth_client, pid, "DOM", "deactivate").status_code == 403


def test_a_large_vocabulary_never_replaces_the_dom_terms(auth_client, db_session, pid):
    from core.pipeline.signal_service import build_glossary_index
    for domain in ("DOM", BIG):
        _switch(auth_client, pid, domain, "activate")
    dom = db_session.query(GlossaryTerm.term).distinct().filter(GlossaryTerm.domain == "DOM", GlossaryTerm.status == "validated",
                                                GlossaryTerm.principal_term_id.is_(None)).count()
    assert 20 <= dom < 200
    for terms, limit in ((build_glossary_index(db_session, project_id=pid, max_terms=200)["en"], 200),
                         (auth_client.get(f"/api/glossary-tooltips?project_id={pid}").json(), 300)):
        assert len(terms) == limit
        assert sum(t["domain"] == "DOM" for t in terms) == dom


def test_the_other_vocabularies_share_what_dom_leaves():
    items = [("A", i) for i in range(50)] + [("B", i) for i in range(3)] + [("DOM", i) for i in range(4)]
    got = share_between_domains(items, 12, lambda x: x[0])
    assert got == [("DOM", 0), ("DOM", 1), ("DOM", 2), ("DOM", 3), ("A", 0), ("B", 0), ("A", 1), ("B", 1),
                   ("A", 2), ("B", 2), ("A", 3), ("A", 4)]
    assert len(share_between_domains(items, 3, lambda x: x[0])) == 3
    assert share_between_domains(items, 100, lambda x: x[0]).__len__() == 57
