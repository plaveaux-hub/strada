"""m131 refreshes a database loaded with the former ontology; the v2.3.2 consistency rules hold in the OWL file."""
import os
import re

import pytest
import rdflib
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

import core.taxonomy as taxonomy
from core.database import Base
from core.models.dom import DOMNode, DOMSection, DOMSectionItem
from migrations import m131_dom_taxonomy_v232 as m131

OWL = os.path.join(os.path.dirname(__file__), "..", "data", "dom-v2_1-complete.owl")
DOM = rdflib.Namespace("http://strategic-advisory.com/ontology/dom/2.0#")


@pytest.fixture(scope="module")
def graph():
    g = rdflib.Graph()
    g.parse(OWL, format="xml")
    return g


def _texts(session, dc, section):
    return [t for (t,) in session.query(DOMSectionItem.item_text).join(
        DOMSection, DOMSectionItem.section_id == DOMSection.id).filter(
        DOMSection.dom_node_id == dc, DOMSection.section_number == section).order_by(DOMSectionItem.item_order)]


def test_m131_refreshes_former_content_and_is_idempotent(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        taxonomy.load_taxonomy(s, OWL)
        s.commit()
        reference = s.query(DOMSectionItem).count()
        # what a v2.3.1 database holds
        s.query(DOMNode).filter_by(id="MANAGE.L2.5.L3.4").one().definition_en = "Maturity progression closing the loop."
        item = s.query(DOMSectionItem).join(DOMSection, DOMSectionItem.section_id == DOMSection.id).filter(
            DOMSection.dom_node_id == "BUILD.L2.1.L3.1", DOMSection.section_number == 10, DOMSectionItem.item_order == 2).one()
        item.item_text = "Operate the orchestration platform"
        s.commit()

    for _ in range(2):
        out = m131.run(engine)
        assert out["added"] == 0 and out["section_items"] == reference
        with Session(engine) as s:
            assert "Maturity" not in s.query(DOMNode).filter_by(id="MANAGE.L2.5.L3.4").one().definition_en
            assert _texts(s, "BUILD.L2.1.L3.1", 10)[1].startswith("Engineer the orchestration platform")
            assert any(t.startswith("Operate storage platforms") for t in _texts(s, "RUN.L2.3.L3.1", 10))
            assert s.query(DOMSectionItem).count() == reference


def test_m131_skips_an_empty_database():
    engine = create_engine("sqlite://")
    assert "skipped" in m131.run(engine)
    with engine.connect() as c:
        assert c.execute(text("SELECT 1")).scalar() == 1


def test_every_dom_reference_is_declared(graph):
    declared = set(graph.subjects())
    missing = {str(o) for o in graph.objects() if isinstance(o, rdflib.URIRef) and str(o).startswith(str(DOM)) and o not in declared}
    assert missing == set()


def test_build_activities_do_not_operate_production(graph):
    """Production operation belongs to RUN.L2.3."""
    operating = re.compile(r"^(Operate|Monitor|Respond|Manage failure|Conduct capacity|Platform operations)\b")
    found = [str(o) for s, o in graph.subject_objects(DOM.itemText)
             if re.search(r"#SPEC_BUILD.*_S10_", str(s)) and operating.match(str(o))]
    assert found == []


def test_section_items_are_numbered_without_gap(graph):
    for section in graph.subjects(rdflib.RDF.type, DOM.SectionContent):
        orders = sorted(int(n) for i in graph.objects(section, DOM.hasItem) for n in graph.objects(i, DOM.itemOrder))
        assert orders == list(range(1, len(orders) + 1)), section
