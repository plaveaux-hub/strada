"""The same term in several sources: DOM (OWL, then glossary) > YAML vocabulary > own terms > imported taxonomies."""
import pytest

from core.models import DOMNode, GlossaryDefinition, GlossaryTerm, Project, ProjectGlossaryDomain, User
from packages.glossary.models import GlossaryRelation

TAX, OWN = "Some Ontology", "Company"


@pytest.fixture
def world(client, db_session, monkeypatch):
    from core.pipeline import vocab_loader
    monkeypatch.setattr(vocab_loader, "_cached", {"bp": {"en": {"work stream", "value chain"}, "fr": set()},
                                                  "dc_people": {"en": {"data keeper"}, "fr": set()}})
    db, uid = db_session, db_session.query(User).first().id
    owl = db.query(DOMNode).filter(DOMNode.level == "l3_sub_capability", DOMNode.definition_en != "").first()
    project = Project(name="Priority", owner_id=uid)
    db.add(project)
    old = [t.id for t in db.query(GlossaryTerm).filter(GlossaryTerm.domain.in_([TAX, OWN])
           | GlossaryTerm.term.in_(["Zeta Rule (ZR)", "Undefined Thing"]))]       # those of the previous test
    db.query(GlossaryRelation).filter(GlossaryRelation.source_term_id.in_(old)).delete()
    db.query(GlossaryDefinition).filter(GlossaryDefinition.term_id.in_(old)).delete()
    db.query(GlossaryTerm).filter(GlossaryTerm.id.in_(old)).delete()
    db.flush()

    def add(term, domain, definition, **kw):
        t = GlossaryTerm(term=term, domain=domain, status="validated", created_by=uid, **kw)
        db.add(t)
        db.flush()
        if definition:
            db.add(GlossaryDefinition(term_id=t.id, language="en", definition=definition))
        return t

    add("Zeta Rule (ZR)", "DOM", "zeta by DOM")
    add("Undefined Thing", "DOM", None)
    for domain, kind in ((TAX, "vocabulary"), (OWN, "vocabulary")):       # the type chosen at import does not matter
        for term in ("Zeta Rule", "Undefined Thing", owl.label_en, "Data Keeper", "Work Stream", "Shared Word", "PPSD"):
            if (domain, term) != (OWN, "Work Stream"):
                add(term, domain, f"{term} by {domain}", term_type=kind)
    a, b = add("Only There", TAX, "only"), add("Parent There", TAX, "parent")
    db.add(GlossaryRelation(source_term_id=a.id, target_term_id=b.id, relation_type="broader", source="auto_ontology"))
    db.add_all([ProjectGlossaryDomain(project_id=project.id, domain=d) for d in ("DOM", TAX, OWN)])
    db.commit()
    return {"pid": project.id, "owl": owl}


def _expected(owl):
    return {"zeta rule": "zeta by DOM",
            "undefined thing": f"Undefined Thing by {OWN}",               # DOM has no definition: the next source
            owl.label_en.lower(): owl.definition_en[:300],
            "data keeper": f"Data Capability (DC), People — Data Keeper by {OWN}",
            "work stream": "Business Process (BP)",
            "shared word": f"Shared Word by {OWN}",
            "only there": "only"}


def test_tooltips_follow_the_priority(auth_client, world):
    for url in ("/api/glossary-tooltips", "/api/lexicon"):
        rows = auth_client.get(f"{url}?project_id={world['pid']}").json()
        texts = [r["term"].lower() for r in rows]
        assert len(texts) == len(set(texts)), url
        got = {r["term"].lower(): r["definition"][:300] for r in rows}
        for term, definition in _expected(world["owl"]).items():
            assert got[term] == definition, (url, term)
        assert got["ppsd"].startswith("People / Process / System / Data"), url      # an acronym of STRADA is DOM


def test_ai_requests_follow_the_priority(db_session, world):
    from core.pipeline.signal_service import build_glossary_index
    rows = build_glossary_index(db_session, project_id=world["pid"])["en"]
    got = {r["term"].lower(): r["definition"] for r in rows if r["term"] not in ("PPSD",)}
    assert got["zeta rule (zr)"] == "zeta by DOM" and "zeta rule" not in got
    for term, definition in _expected(world["owl"]).items():
        if term != "zeta rule":
            assert got[term] == definition, term
    assert [r["term"] for r in rows].count("Shared Word") == 1
    order = [r["term"] for r in rows]
    assert order.index("Zeta Rule (ZR)") < order.index("Work Stream") < order.index("Shared Word") < order.index("Only There")


def test_a_vocabulary_out_of_the_project_is_neither_highlighted_nor_searched(auth_client, db_session, world):
    from packages.documents.services.vector_index_service import _fetch_skos_related_labels
    pid = world["pid"]
    assert _fetch_skos_related_labels(db_session, ["Only There"], pid) == ["Parent There"]
    db_session.query(ProjectGlossaryDomain).filter_by(project_id=pid, domain=TAX).delete()
    db_session.commit()
    assert _fetch_skos_related_labels(db_session, ["Only There"], pid) == []
    texts = {r["term"] for r in auth_client.get(f"/api/lexicon?project_id={pid}").json()}
    assert "Only There" not in texts and "Shared Word" in texts
    assert f"/api/lexicon?project_id={pid}" in auth_client.get(f"/projects/{pid}").text


def test_the_mapping_proposal_reads_the_terms_of_the_project(db_session, world, monkeypatch):
    from core.models import DOMActivation, OrgUnit
    from packages.glossary.services import skos_mapping_service as skos
    pid = world["pid"]
    db_session.add_all([DOMActivation(project_id=pid, dom_node_id=world["owl"].id, active=True),
                        OrgUnit(project_id=pid, name="Unit", type="department")])
    db_session.query(ProjectGlossaryDomain).filter_by(project_id=pid, domain=TAX).delete()
    db_session.commit()
    labels = skos._build_scaffold_inputs(db_session, project_id=pid, dc_ids=None, phase=1)["glossary_labels"]
    assert "Only There" not in labels and labels.count("Shared Word") == 1 and len(labels) <= 80
