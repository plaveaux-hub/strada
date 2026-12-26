"""DOM v2.2.0 — AI capabilities: OWL completeness, segregation re-centring, and section loading."""
import os

import pytest
import rdflib
from rdflib.namespace import RDF, RDFS

_ROOT = os.path.join(os.path.dirname(__file__), "..")
_OWL = os.path.join(_ROOT, "data", "dom-v2_1-complete.owl")
D = rdflib.Namespace("http://strategic-advisory.com/ontology/dom/2.0#")

NEW_AI_L3 = [
    "GOVERN.L2.1.L3.4", "GOVERN.L2.1.L3.5", "GOVERN.L2.2.L3.6", "GOVERN.L2.2.L3.7", "GOVERN.L2.2.L3.8",
    "GOVERN.L2.2.L3.9", "MANAGE.L2.2.L3.7", "MANAGE.L2.2.L3.8", "MANAGE.L2.4.L3.6", "MANAGE.L2.4.L3.7",
    "MANAGE.L2.5.L3.5", "BUILD.L2.3.L3.5", "BUILD.L2.3.L3.6", "RUN.L2.3.L3.7", "RUN.L2.3.L3.8",
]


@pytest.fixture(scope="module")
def g():
    graph = rdflib.Graph()
    graph.parse(_OWL)
    return graph


def _by_cid(g):
    return {str(g.value(s, D.capabilityId)): s for s in g.subjects(D.capabilityId, None)}


def test_version_is_2_2_0_or_later(g):
    onto = rdflib.URIRef("http://strategic-advisory.com/ontology/dom/2.0")
    version = tuple(int(x) for x in str(g.value(onto, rdflib.OWL.versionInfo)).split("."))
    assert version >= (2, 2, 0)          # v2.3 (typed DC relations) and v2.3.1 keep the 2.2 AI capabilities


def test_every_capability_has_fifteen_sections(g):
    numbered = {s: int(g.value(s, D.sectionNumber)) for s in g.subjects(D.sectionNumber, None)}
    incomplete = []
    for kind in (D.MacroProcess, D.L2Capability, D.L3SubCapability):
        for cap in g.subjects(RDF.type, kind):
            spec = next(g.subjects(D.specifiesCapability, cap), None)
            secs = set()
            for sc in g.objects(spec, D.hasSectionContent) if spec else []:
                if g.value(sc, D.textContent) or next(g.objects(sc, D.hasItem), None):
                    secs.add(numbered.get(g.value(sc, D.forSection)))
            if secs != set(range(1, 16)):
                incomplete.append(str(g.value(cap, D.capabilityId)))
    assert incomplete == []


def test_new_ai_l3_are_bilingual_and_attached(g):
    caps = _by_cid(g)
    for cid in NEW_AI_L3:
        cap = caps[cid]
        langs = {l.language for l in g.objects(cap, RDFS.label)}
        defs = {l.language for l in g.objects(cap, rdflib.SKOS.definition)}
        assert {"en", "fr"} <= langs and {"en", "fr"} <= defs, cid
        l2 = g.value(cap, D.belongsToL2)
        assert (l2, D.hasL3SubCapability, cap) in g, cid


def test_l2_counts_match_children(g):
    for l2 in g.subjects(RDF.type, D.L2Capability):
        children = set(g.objects(l2, D.hasL3SubCapability))
        assert int(g.value(l2, D.l3Count)) == len(children) == len(set(g.subjects(D.belongsToL2, l2)))


def test_genai_applications_no_longer_own_validation_or_runtime(g):
    cap = _by_cid(g)["RUN.L2.2.L3.3"]
    spec = next(g.subjects(D.specifiesCapability, cap))
    s07 = next(sc for sc in g.objects(spec, D.hasSectionContent)
               if str(g.value(sc, D.forSection)).endswith("Section_07_ScopeBoundaries"))
    texts = [str(g.value(i, D.itemText)) for i in g.objects(s07, D.hasItem)]
    assert not any("LLM evaluation, safety guardrails, prompt management" in t for t in texts)
    for owner in ("BUILD L2.3.L3.5", "BUILD L2.3.L3.6", "MANAGE L2.5.L3.5"):
        assert any(t.startswith("OUT-OF-SCOPE") and owner in t for t in texts), owner


def test_sections_loaded_from_owl_text_and_items(in_memory_db):
    from core.models.dom import DOMSection, DOMSectionItem
    from core.taxonomy import load_taxonomy

    load_taxonomy(in_memory_db, _OWL)

    def first_item(node_id, num):
        sec = in_memory_db.query(DOMSection).filter_by(dom_node_id=node_id, section_number=num).one()
        return (in_memory_db.query(DOMSectionItem).filter_by(section_id=sec.id)
                .order_by(DOMSectionItem.item_order).first())

    # new AI L3: narrative (S01) and structured items (S14 with KPI target) both visible
    assert first_item("GOVERN.L2.2.L3.8", 1).item_text.startswith("Defines, for each AI system")
    assert first_item("GOVERN.L2.2.L3.8", 14).kpi_target == "100%"
    # OWL narrative wins over the stale v2.0 book text for a re-purposed id
    assert first_item("RUN.L2.2.L3.3", 1).item_text.startswith("Generative AI and LLM Applications")


def test_every_l3_has_a_french_label(g):
    missing = [str(g.value(c, D.capabilityId)) for c in g.subjects(RDF.type, D.L3SubCapability)
               if not any(l.language == "fr" for l in g.objects(c, RDFS.label))]
    assert missing == []
