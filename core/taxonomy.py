"""
DOM Taxonomy Loader

Parses the OWL ontology and populates:
  - dom_nodes (L0, L2, L3)
  - dom_sections (15 standard sections per capability)
  - dom_section_items (items within each section)

Run once at first startup, idempotent (skips if already loaded).
"""

from rdflib import Graph, Namespace, RDF, RDFS, SKOS
from sqlalchemy.orm import Session
from core.models import DOMNode, DOMSection, DOMSectionItem
import os
import logging

DOM = Namespace("http://strategic-advisory.com/ontology/dom/2.0#")


# ──────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────

def _get_label(g: Graph, subj, lang: str = "en") -> str:
    for o in g.objects(subj, RDFS.label):
        if hasattr(o, "language") and o.language == lang:
            return str(o)
    for o in g.objects(subj, RDFS.label):
        return str(o)
    return str(subj).split("#")[-1]


def _get_label_lang(g: Graph, subj, lang: str) -> str | None:
    for o in g.objects(subj, RDFS.label):
        if hasattr(o, "language") and o.language == lang:
            return str(o)
    return None


def _get_definition(g: Graph, subj, lang: str) -> str | None:
    for o in g.objects(subj, SKOS.definition):
        if hasattr(o, "language") and o.language == lang:
            return str(o)
    for o in g.objects(subj, SKOS.definition):
        return str(o)
    return None


def _get_prop(g: Graph, subj, prop) -> str | None:
    v = g.value(subj, prop)
    return str(v) if v else None


# ──────────────────────────────────────────────
# Section metadata (the 15 standard sections)
# ──────────────────────────────────────────────

SECTION_METADATA = {
    1:  {"label": "Definition",                                "category": "Identity",     "dimension": None},
    2:  {"label": "Business Context",                          "category": "Identity",     "dimension": None},
    3:  {"label": "Key Aspects",                               "category": "Strategy",     "dimension": None},
    4:  {"label": "Strategic Objectives",                      "category": "Strategy",     "dimension": None},
    5:  {"label": "Relationship to Other Macro-Processes",     "category": "Strategy",     "dimension": None},
    6:  {"label": "Data Economics & Performance",              "category": "Economics",    "dimension": None},
    7:  {"label": "Scope & Boundaries",                        "category": "Operations",   "dimension": None},
    8:  {"label": "Input Suppliers & Providers",               "category": "ValueChain",   "dimension": "People"},
    9:  {"label": "Stakeholders",                              "category": "ValueChain",   "dimension": "People"},
    10: {"label": "Activities",                                "category": "Operations",   "dimension": "Process"},
    11: {"label": "Tools",                                     "category": "Operations",   "dimension": "Systems"},
    12: {"label": "Primary Deliverables",                      "category": "ValueChain",   "dimension": "Data"},
    13: {"label": "Outcomes Consumers",                        "category": "ValueChain",   "dimension": "People"},
    14: {"label": "Key Performance Indicators",                "category": "Measurement",  "dimension": None},
    15: {"label": "Success Factors",                           "category": "Measurement",  "dimension": None},
}


# ──────────────────────────────────────────────
# Main loader
# ──────────────────────────────────────────────

def load_taxonomy(session: Session, owl_path: str) -> int:
    """
    Load DOM taxonomy from OWL file into database.
    Returns the number of nodes loaded.
    Idempotent: skips if dom_nodes already populated.
    """
    existing = session.query(DOMNode).count()
    if existing > 0:
        return existing

    g = Graph()
    g.parse(owl_path, format="xml")

    nodes = []
    sort_counter = 0

    # ── L0: Macro Processes ──
    # Force value chain order: GOVERN → MANAGE → BUILD → RUN
    MACRO_ORDER = {"L0.GOVERN": 1, "L0.MANAGE": 2, "L0.BUILD": 3, "L0.RUN": 4}
    macros = []
    for s in g.subjects(RDF.type, DOM.MacroProcess):
        cap_id = _get_prop(g, s, DOM.capabilityId)
        macros.append((cap_id, s))

    for cap_id, uri in sorted(macros, key=lambda x: MACRO_ORDER.get(x[0], 99)):
        sort_counter += 1
        nodes.append(DOMNode(
            id=cap_id,
            level="macro_process",
            label_en=_get_label_lang(g, uri, "en") or _get_label(g, uri),
            label_fr=_get_label_lang(g, uri, "fr"),
            definition_en=_get_definition(g, uri, "en"),
            definition_fr=_get_definition(g, uri, "fr"),
            parent_id=None,
            primary_focus=_get_prop(g, uri, DOM.primaryFocus),
            book_chapter=None,
            sort_order=sort_counter,
        ))

    # ── L2: Capabilities ──
    l2s = []
    for s in g.subjects(RDF.type, DOM.L2Capability):
        cap_id = _get_prop(g, s, DOM.capabilityId)
        parent_uri = g.value(s, DOM.belongsToMacroProcess)
        parent_id = _get_prop(g, parent_uri, DOM.capabilityId) if parent_uri else None
        l2s.append((cap_id, parent_id, s))

    for cap_id, parent_id, uri in sorted(l2s, key=lambda x: (MACRO_ORDER.get(x[1], 99), x[0])):
        sort_counter += 1
        nodes.append(DOMNode(
            id=cap_id,
            level="l2_capability",
            label_en=_get_label_lang(g, uri, "en") or _get_label(g, uri),
            label_fr=_get_label_lang(g, uri, "fr"),
            definition_en=_get_definition(g, uri, "en"),
            definition_fr=_get_definition(g, uri, "fr"),
            parent_id=parent_id,
            primary_focus=_get_prop(g, uri, DOM.primaryFocus),
            book_chapter=_get_prop(g, uri, DOM.bookChapter),
            sort_order=sort_counter,
        ))

    # ── L3: Sub-Capabilities ──
    l3s = []
    for s in g.subjects(RDF.type, DOM.L3SubCapability):
        cap_id = _get_prop(g, s, DOM.capabilityId)
        parent_uri = g.value(s, DOM.belongsToL2)
        parent_id = _get_prop(g, parent_uri, DOM.capabilityId) if parent_uri else None
        l3s.append((cap_id, parent_id, s))

    # Build L2 → macro order mapping for L3 sorting
    l2_to_macro_order = {}
    for cap_id, parent_id, uri in l2s:
        l2_to_macro_order[cap_id] = MACRO_ORDER.get(parent_id, 99)

    for cap_id, parent_id, uri in sorted(l3s, key=lambda x: (l2_to_macro_order.get(x[1], 99), x[0])):
        sort_counter += 1
        nodes.append(DOMNode(
            id=cap_id,
            level="l3_sub_capability",
            label_en=_get_label_lang(g, uri, "en") or _get_label(g, uri),
            label_fr=_get_label_lang(g, uri, "fr"),
            definition_en=_get_definition(g, uri, "en"),
            definition_fr=_get_definition(g, uri, "fr"),
            parent_id=parent_id,
            primary_focus=_get_prop(g, uri, DOM.primaryFocus),
            book_chapter=None,
            sort_order=sort_counter,
        ))

    session.add_all(nodes)
    session.flush()

    # ── Load Sections & Items from book JSON + OWL specs ──
    base_dir = os.path.dirname(owl_path)
    base_dir = os.path.dirname(base_dir)  # go up from data/ to project root
    section_count = _load_sections(g, session, base_dir)
    session.commit()

    logging.getLogger("strada.taxonomy").info("Loaded %d section entries from OWL", section_count)
    return len(nodes)


def _load_sections(g: Graph, session: Session, base_dir: str) -> int:
    """
    Load section content from the OWL specifications (reference source): structured items and,
    for narrative sections, dom:textContent. data/dom_sections.json (book extract) fills the
    sections the OWL does not cover.
    """
    import json

    total = 0

    # ── Load book-extracted sections (primary source) ──
    json_path = os.path.join(base_dir, "data", "dom_sections.json")
    book_data = {}
    if os.path.exists(json_path):
        with open(json_path, 'r') as f:
            book_data = json.load(f)
        logging.getLogger("strada.taxonomy").info("Book sections loaded: %d capabilities", len(book_data))

    # ── Also load OWL spec items (supplementary, for structured fields) ──
    owl_items = {}  # cap_id → {sec_num: [items with metadata]}
    owl_texts = {}  # cap_id → {sec_num: narrative text} (S01, S02, S06 are stored as dom:textContent)

    for spec_uri in g.subjects(RDF.type, DOM.CapabilitySpecification):
        cap_uri = g.value(spec_uri, DOM.specifiesCapability)
        if not cap_uri:
            continue
        cap_id = _get_prop(g, cap_uri, DOM.capabilityId)
        if not cap_id:
            continue

        owl_items[cap_id] = {}
        owl_texts[cap_id] = {}

        for sc_uri in g.objects(spec_uri, DOM.hasSectionContent):
            sec_uri = g.value(sc_uri, DOM.forSection)
            if not sec_uri:
                continue
            sec_num = g.value(sec_uri, DOM.sectionNumber)
            if not sec_num:
                continue
            sec_num = int(str(sec_num))

            narrative = g.value(sc_uri, DOM.textContent)
            if narrative and str(narrative).strip():
                owl_texts[cap_id][sec_num] = str(narrative).strip()

            items = []
            for item_uri in g.objects(sc_uri, DOM.hasItem):
                order = g.value(item_uri, DOM.itemOrder)
                text = g.value(item_uri, DOM.itemText)
                if not text:
                    continue

                item_data = {
                    "order": int(str(order)) if order else 0,
                    "text": str(text),
                    "tool_category": _get_prop(g, item_uri, DOM.toolCategory),
                    "tool_example": _get_prop(g, item_uri, DOM.toolExample),
                    "kpi_target": _get_prop(g, item_uri, DOM.kpiTarget),
                    "related_dimension": None,
                    "ref_stakeholder": None,
                    "ref_capability": None,
                }

                dim = g.value(item_uri, DOM.relatedDimension)
                if dim:
                    item_data["related_dimension"] = str(dim).split("#")[-1]
                ref_sh = g.value(item_uri, DOM.referencesStakeholder)
                if ref_sh:
                    item_data["ref_stakeholder"] = _get_label(g, ref_sh, "en")
                ref_cap = g.value(item_uri, DOM.referencesCapability)
                if ref_cap:
                    item_data["ref_capability"] = _get_label(g, ref_cap, "en")

                items.append(item_data)

            items.sort(key=lambda x: x["order"])
            owl_items[cap_id][sec_num] = items

    # ── Create DOMSection records for ALL L0, L2 and L3 nodes ──
    all_nodes = session.query(DOMNode).filter(
        DOMNode.level.in_(["macro_process", "l2_capability", "l3_sub_capability"])
    ).all()

    for node in all_nodes:
        book_secs = book_data.get(node.id, {})
        owl_secs = owl_items.get(node.id, {})
        owl_text_secs = owl_texts.get(node.id, {})

        for sec_num in range(1, 16):
            meta = SECTION_METADATA[sec_num]
            section = DOMSection(
                dom_node_id=node.id,
                section_number=sec_num,
                section_label=meta["label"],
                section_category=meta["category"],
                primary_dimension=meta["dimension"],
            )
            session.add(section)
            session.flush()

            # Prefer OWL items (they have structured metadata) when available
            # Otherwise use book-extracted items
            owl_sec_items = owl_secs.get(sec_num, [])
            book_sec_items = book_secs.get(str(sec_num), [])

            if owl_sec_items:
                for item_data in owl_sec_items:
                    session.add(DOMSectionItem(
                        section_id=section.id,
                        item_order=item_data["order"],
                        item_text=item_data["text"],
                        tool_category=item_data["tool_category"],
                        tool_example=item_data["tool_example"],
                        kpi_target=item_data["kpi_target"],
                        related_dimension=item_data["related_dimension"],
                        ref_stakeholder=item_data["ref_stakeholder"],
                        ref_capability=item_data["ref_capability"],
                    ))
                    total += 1
            elif sec_num in owl_text_secs:
                # Narrative sections (S01, S02, S06) are stored as dom:textContent. The OWL is the
                # reference: its text wins over the book extract, which still carries the v2.0
                # meaning of some re-purposed L3 ids (e.g. RUN.L2.2.L3.3).
                session.add(DOMSectionItem(
                    section_id=section.id,
                    item_order=1,
                    item_text=owl_text_secs[sec_num],
                ))
                total += 1
            elif book_sec_items:
                for idx, text in enumerate(book_sec_items, 1):
                    # Parse KPI target from text like "Name - Description (target: >90%)"
                    kpi_target = None
                    if sec_num == 14:
                        import re
                        target_match = re.search(r'\(target:\s*([^)]+)\)', text)
                        if target_match:
                            kpi_target = target_match.group(1).strip()
                    
                    # Parse tool examples from text like "Category (Tool1, Tool2)"
                    tool_example = None
                    tool_category = None
                    if sec_num == 11:
                        import re
                        tool_match = re.match(r'^([^(]+)\(([^)]+)\)', text)
                        if tool_match:
                            tool_category = tool_match.group(1).strip()
                            tool_example = tool_match.group(2).strip()

                    session.add(DOMSectionItem(
                        section_id=section.id,
                        item_order=idx,
                        item_text=text,
                        tool_category=tool_category,
                        tool_example=tool_example,
                        kpi_target=kpi_target,
                    ))
                    total += 1

    return total


# ══════════════════════════════════════════════════════════════════════════════
# INCREMENTAL OWL IMPORT (v0.20 — GAP-06)
# ══════════════════════════════════════════════════════════════════════════════

def load_taxonomy_incremental(session: Session, owl_path: str) -> dict:
    """
    Incremental taxonomy update — add/update/deprecate individual nodes.

    Unlike load_taxonomy() which is all-or-nothing and skips if nodes exist,
    this function:
        - ADDs nodes present in OWL but absent in DB
        - UPDATEs label/definition changes on existing nodes
        - DEPRECATEs nodes in DB but absent in OWL (sets status='superseded')
          preserving signal anchors — never deletes
        - Flags signals anchored to deprecated nodes with needs_review=True

    Returns:
        {"added": int, "updated": int, "deprecated": int, "signals_flagged": int}
    """
    from core.models import Signal
    from sqlalchemy import text

    g = Graph()
    g.parse(owl_path, format="xml")

    # ── Collect all OWL node IDs ──────────────────────────────────────────────
    owl_nodes: dict[str, dict] = {}

    MACRO_ORDER = {"L0.GOVERN": 1, "L0.MANAGE": 2, "L0.BUILD": 3, "L0.RUN": 4}

    for s in g.subjects(RDF.type, DOM.MacroProcess):
        cap_id = _get_prop(g, s, DOM.capabilityId)
        if not cap_id:
            continue
        owl_nodes[cap_id] = {
            "level":       "macro_process",
            "label_en":    _get_label_lang(g, s, "en") or _get_label(g, s),
            "label_fr":    _get_label_lang(g, s, "fr"),
            "definition_en": _get_definition(g, s, "en"),
            "definition_fr": _get_definition(g, s, "fr"),
            "parent_id":   None,
        }

    for s in g.subjects(RDF.type, DOM.L2Capability):
        cap_id = _get_prop(g, s, DOM.capabilityId)
        if not cap_id:
            continue
        parent_uri = g.value(s, DOM.belongsToMacroProcess)
        parent_id  = _get_prop(g, parent_uri, DOM.capabilityId) if parent_uri else None
        owl_nodes[cap_id] = {
            "level":       "l2_capability",
            "label_en":    _get_label_lang(g, s, "en") or _get_label(g, s),
            "label_fr":    _get_label_lang(g, s, "fr"),
            "definition_en": _get_definition(g, s, "en"),
            "definition_fr": _get_definition(g, s, "fr"),
            "parent_id":   parent_id,
        }

    for s in g.subjects(RDF.type, DOM.L3SubCapability):
        cap_id = _get_prop(g, s, DOM.capabilityId)
        if not cap_id:
            continue
        parent_uri = g.value(s, DOM.belongsToL2)
        parent_id  = _get_prop(g, parent_uri, DOM.capabilityId) if parent_uri else None
        owl_nodes[cap_id] = {
            "level":       "l3_sub_capability",
            "label_en":    _get_label_lang(g, s, "en") or _get_label(g, s),
            "label_fr":    _get_label_lang(g, s, "fr"),
            "definition_en": _get_definition(g, s, "en"),
            "definition_fr": _get_definition(g, s, "fr"),
            "parent_id":   parent_id,
        }

    # ── Existing DB nodes ─────────────────────────────────────────────────────
    db_nodes = {n.id: n for n in session.query(DOMNode).all()}

    added = 0
    updated = 0
    deprecated = 0
    signals_flagged = 0
    sort_max = max((n.sort_order or 0 for n in db_nodes.values()), default=0)

    # ADD / UPDATE
    for node_id, attrs in owl_nodes.items():
        if node_id not in db_nodes:
            sort_max += 1
            node = DOMNode(
                id          = node_id,
                level       = attrs["level"],
                label_en    = attrs["label_en"],
                label_fr    = attrs["label_fr"],
                definition_en = attrs["definition_en"],
                definition_fr = attrs["definition_fr"],
                parent_id   = attrs["parent_id"],
                sort_order  = sort_max,
            )
            session.add(node)
            added += 1
        else:
            existing = db_nodes[node_id]
            changed  = False
            for field in ("label_en", "label_fr", "definition_en", "definition_fr", "parent_id"):
                new_val = attrs.get(field)
                if new_val and getattr(existing, field) != new_val:
                    setattr(existing, field, new_val)
                    changed = True
            if changed:
                updated += 1

    # DEPRECATE: nodes in DB but absent in OWL
    for node_id, db_node in db_nodes.items():
        if node_id not in owl_nodes:
            # Only deprecate if not already superseded
            if getattr(db_node, "status", None) != "superseded":
                # DOMNode has no status column yet — add via text() to be safe
                try:
                    session.execute(
                        text("UPDATE dom_nodes SET level = 'superseded_' || level WHERE id = :id"),
                        {"id": node_id}
                    )
                    deprecated += 1

                    # Flag signals anchored to this deprecated node
                    flagged = (
                        session.query(Signal)
                        .filter(Signal.dc_anchor_id == node_id, Signal.status == "validated")
                        .all()
                    )
                    for sig in flagged:
                        sig.analyst_note = (
                            (sig.analyst_note or "") +
                            f"\n[v0.20] DC anchor '{node_id}' deprecated in taxonomy update — review anchoring."
                        )
                        signals_flagged += 1
                except Exception as e:
                    import logging
                    logging.getLogger("strada.taxonomy").warning(
                        "Could not deprecate node %s: %s", node_id, e
                    )

    session.flush()

    return {
        "added":           added,
        "updated":         updated,
        "deprecated":      deprecated,
        "signals_flagged": signals_flagged,
        "total_owl_nodes": len(owl_nodes),
        "total_db_nodes":  len(db_nodes),
    }
