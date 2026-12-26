"""The DOM OWL file is the reference: counts and section coverage must stay consistent."""
import json
import os

import rdflib

_BASE = os.path.join(os.path.dirname(__file__), "..", "data")
_OWL = os.path.join(_BASE, "dom-v2_1-complete.owl")
_SECTIONS = os.path.join(_BASE, "dom_sections.json")

# Capabilities of the taxonomy that have no section text yet, neither in the OWL
# specifications nor in dom_sections.json. Must stay empty.
_KNOWN_WITHOUT_SECTIONS: set[str] = set()


def _capability_ids():
    g = rdflib.Graph()
    g.parse(_OWL)
    return {str(o) for _, p, o in g if str(p).endswith("#capabilityId")}


def _owl_spec_ids():
    g = rdflib.Graph()
    g.parse(_OWL)
    cid = {str(s): str(o) for s, p, o in g if str(p).endswith("#capabilityId")}
    return {cid[str(o)] for _, p, o in g
            if str(p).endswith("#specifiesCapability") and str(o) in cid}


def test_owl_capability_counts():
    ids = _capability_ids()
    l2 = {i for i in ids if ".L2." in i and ".L3." not in i}
    l3 = {i for i in ids if ".L3." in i}
    assert len(l2) == 14
    assert len(l3) == 84  # v2.2.0: 69 + 15 AI L3


def test_every_capability_has_section_text_or_is_known_gap():
    ids = {i for i in _capability_ids() if ".L2." in i}
    with open(_SECTIONS, encoding="utf-8") as f:
        book = set(json.load(f))
    covered = book | _owl_spec_ids()
    missing = ids - covered
    assert missing == _KNOWN_WITHOUT_SECTIONS, sorted(missing ^ _KNOWN_WITHOUT_SECTIONS)
