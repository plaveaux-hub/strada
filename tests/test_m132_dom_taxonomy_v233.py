"""m132 brings a v2.3.2 database to v2.3.3; every section 5 explains its relations and French labels keep their accents."""
import os
import re

import rdflib
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import core.taxonomy as taxonomy
from core.database import Base
from core.models.dom import DOMNode, DOMSection, DOMSectionItem
from migrations import m132_dom_taxonomy_v233 as m132

OWL = os.path.join(os.path.dirname(__file__), "..", "data", "dom-v2_1-complete.owl")
DOM = rdflib.Namespace("http://strategic-advisory.com/ontology/dom/2.0#")


def _section_5(session, dc):
    return session.query(DOMSectionItem).join(DOMSection, DOMSectionItem.section_id == DOMSection.id).filter(
        DOMSection.dom_node_id == dc, DOMSection.section_number == 5).order_by(DOMSectionItem.item_order).all()


def test_m132_refreshes_a_v232_database_and_is_idempotent(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        taxonomy.load_taxonomy(s, OWL)
        s.commit()
        total = s.query(DOMSectionItem).count()
        s.query(DOMNode).filter_by(id="MANAGE.L2.4").one().label_fr = "Gestion des Actifs de Donnees"
        for item, name in zip(_section_5(s, "GOVERN.L2.2.L3.1"), ("GOVERN", "MANAGE", "BUILD", "RUN")):
            item.item_text = name
        s.commit()

    for _ in range(2):
        out = m132.run(engine)
        assert out["migration"] == "m132_dom_taxonomy_v233" and out["section_items"] == total
        with Session(engine) as s:
            assert s.query(DOMNode).filter_by(id="MANAGE.L2.4").one().label_fr == "Gestion des Actifs de Données"
            assert all(" — " in i.item_text for i in _section_5(s, "GOVERN.L2.2.L3.1"))
            assert s.query(DOMSectionItem).count() == total


def test_section_5_never_stops_at_a_macro_process_name_and_french_labels_have_accents():
    g = rdflib.Graph()
    g.parse(OWL, format="xml")
    bare = [str(s) for s, o in g.subject_objects(DOM.itemText) if str(o).strip() in ("GOVERN", "MANAGE", "BUILD", "RUN")]
    assert bare == []
    unaccented = re.compile(r"\b(Donnees?|Metadonnees|Securite|Strategie|Economie|Metier|Modele|Operations|Systemes)\b")
    assert [str(o) for o in g.objects(None, rdflib.RDFS.label)
            if getattr(o, "language", None) == "fr" and unaccented.search(str(o))] == []
