"""m133 brings a v2.3.3 database to v2.3.4; no specification item or section holds two texts any more."""
import os
from collections import Counter

import rdflib
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import core.taxonomy as taxonomy
from core.database import Base
from core.models.dom import DOMSection, DOMSectionItem
from migrations import m133_dom_taxonomy_v234 as m133

OWL = os.path.join(os.path.dirname(__file__), "..", "data", "dom-v2_1-complete.owl")
DOM = rdflib.Namespace("http://strategic-advisory.com/ontology/dom/2.0#")


def _items(session, dc, number):
    return session.query(DOMSectionItem).join(DOMSection, DOMSectionItem.section_id == DOMSection.id).filter(
        DOMSection.dom_node_id == dc, DOMSection.section_number == number).order_by(DOMSectionItem.item_order).all()


def test_m133_refreshes_a_v233_database_and_is_idempotent(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        taxonomy.load_taxonomy(s, OWL)
        s.commit()
        total = s.query(DOMSectionItem).count()
        added = _items(s, "MANAGE.L2.2.L3.1", 3)[-1]
        assert added.item_text.startswith("Access request and approval workflow")
        s.delete(added)
        _items(s, "MANAGE.L2.2.L3.1", 14)[0].item_text = "Orphaned account rate — old text"
        s.commit()

    for _ in range(2):
        out = m133.run(engine)
        assert out["migration"] == "m133_dom_taxonomy_v234" and out["section_items"] == total
        with Session(engine) as s:
            assert len(_items(s, "MANAGE.L2.2.L3.1", 3)) == 6
            assert _items(s, "MANAGE.L2.2.L3.1", 14)[0].item_text.startswith("Leaver access revocation timeliness")
            assert s.query(DOMSectionItem).count() == total


def test_every_item_and_section_holds_one_text():
    g = rdflib.Graph()
    g.parse(OWL, format="xml")
    for prop in (DOM.itemText, DOM.textContent, DOM.itemOrder, DOM.kpiTarget):
        assert [str(s) for s, n in Counter(g.subjects(prop)).items() if n > 1] == []
    assert len(set(g.subjects(rdflib.RDF.type, DOM.KPIItem))) == 516


def test_the_gdpr_ceiling_is_never_presented_as_a_usual_fine():
    g = rdflib.Graph()
    g.parse(OWL, format="xml")
    assert [str(s) for s, o in g.subject_objects(DOM.textContent) if "regularly reach" in str(o)] == []
