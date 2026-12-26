"""
passage_enrichment_service -- Phase 4: Semantic enrichment of passages.

Introduced in v0.44 (SPEC-semantic-segmentation §4, §5.6).

Public API:
    build_ou_index(db, project_id) -> OUIndex
    enrich_passage(passage, ou_index, glossary_collection) -> PassageContext
    build_passage_prompt_context(...) -> str   [Phase D -- assembled prompt sections]
"""

import logging
from dataclasses import dataclass

logger = logging.getLogger("strada.inference")


# -- Data classes -------------------------------------------------------------

@dataclass
class OUMention:
    ou_id: int
    ou_name: str
    osu_name: object  # str | None
    dc_mapping_ids: list
    match_score: float


@dataclass
class OUIndex:
    """
    In-memory index of OU/OSU -> DCMapping -> DOMNode relationships.
    Built once per corpus run, shared across all passages.

    dc_graph (ARCH-01): NetworkX DiGraph built by dc_graph_service.build_dc_graph().
    dc_neighbors is kept for backward compat but derived from dc_graph on construction.
    """
    ou_by_name: dict        # {ou_name_lower: [{"id":int, "name":str, ...}]}
    osu_by_name: dict       # {osu_name_lower: [{"id":int, "name":str, ...}]}
    dc_mappings_by_ou: dict # {ou_id: [DCMapping.id]}
    dom_dc_by_mapping: dict # {dc_mapping_id: dom_dc_id}
    dc_neighbors: dict      # legacy flat dict — derived from dc_graph; kept for compat
    dc_graph: object = None # DCGraph (NetworkX) — authoritative source for traversal


@dataclass
class AnchorCandidate:
    dom_dc_id: str
    dom_dc_label: str
    via_ou_name: str
    via_osu_name: object  # str | None
    confidence: float


@dataclass
class DCSubgraph:
    center_dc_ids: list   # list[str]
    relations: list       # list[dict]


@dataclass
class PassageContext:
    context_before:       str
    anchor_candidates:    list   # list[AnchorCandidate] — via OU→DCMapping
    dc_subgraph:          DCSubgraph
    ou_context:           str
    # v0.44-revised: anchor annotation context (defaults for backward compat)
    anchor_context:       str  = ""   # human-readable primary entity + dimension
    signal_hints:         list = None  # list[str] — budget/roadmap/decision hints
    stakeholder_context:  str  = ""   # stakeholder events for People dimension
    transitivity_hints:   str  = ""   # RE/BP/CC→DC transitivity hints


# -- OUIndex construction -----------------------------------------------------

def build_ou_index(db, project_id: int) -> OUIndex:
    """
    Load OU/OSU, DCMappings and DCDOMEdges into an in-memory index.
    Called once per corpus run. Never raises -- returns empty OUIndex on error.
    """
    ou_by_name = {}
    osu_by_name = {}
    dc_mappings_by_ou = {}
    dom_dc_by_mapping = {}
    dc_neighbors = {}

    try:
        from core.models import OrgUnit, DCMapping

        # Load OrgUnits
        org_units = (
            db.query(OrgUnit)
            .filter(OrgUnit.project_id == project_id)
            .all()
        )
        for ou in org_units:
            key = (ou.name or "").lower().strip()
            if key:
                ou_by_name.setdefault(key, []).append({
                    "id": ou.id,
                    "name": ou.name,
                    "type": ou.type,
                })
            osu = getattr(ou, "sub_name", None) or getattr(ou, "short_name", None)
            if osu:
                osu_key = osu.lower().strip()
                osu_by_name.setdefault(osu_key, []).append({
                    "id": ou.id,
                    "name": ou.name,
                    "osu_name": osu,
                })

        # Load DCMappings
        mappings = (
            db.query(DCMapping)
            .filter(
                DCMapping.project_id == project_id,
                DCMapping.status.in_(["validated", "proposed"]),
            )
            .all()
        )
        for m in mappings:
            ou_key = (m.ou_name or "").lower().strip()
            matching = ou_by_name.get(ou_key, [])
            ou_id = matching[0]["id"] if matching else None
            if ou_id:
                dc_mappings_by_ou.setdefault(ou_id, []).append(m.id)
            else:
                dc_mappings_by_ou.setdefault("name:" + ou_key, []).append(m.id)
            dom_dc_by_mapping[m.id] = m.dom_dc_id

        # ARCH-01: Build NetworkX DiGraph from validated DCDOMEdge rows.
        # dc_neighbors dict is derived from the graph for backward compat.
        from core.pipeline.dc_graph_service import build_dc_graph as _build_dc_graph
        _dc_graph = _build_dc_graph(db, project_id)
        dc_neighbors = _dc_graph.to_dc_neighbors()

        logger.debug(
            "build_ou_index: project=%d ou=%d mappings=%d dc_graph(nodes=%d edges=%d)",
            project_id, len(ou_by_name), len(dom_dc_by_mapping),
            _dc_graph.node_count, _dc_graph.edge_count,
        )

    except Exception as e:
        logger.warning("build_ou_index failed for project %d: %s", project_id, e)
        _dc_graph = None

    return OUIndex(
        ou_by_name=ou_by_name,
        osu_by_name=osu_by_name,
        dc_mappings_by_ou=dc_mappings_by_ou,
        dom_dc_by_mapping=dom_dc_by_mapping,
        dc_neighbors=dc_neighbors,
        dc_graph=_dc_graph,
    )


# -- Passage enrichment -------------------------------------------------------

def enrich_passage(
    passage: dict,
    ou_index: OUIndex,
    glossary_collection: list,
) -> PassageContext:
    """
    Build semantic context for a passage (Phase D — v0.44-revised).

    Sources:
      - anchor_annotation (from Passe B) → anchor_context, signal_hints,
        stakeholder_context, transitivity_hints
      - ou_mentions + ou_index → anchor_candidates, dc_subgraph, ou_context
    """
    context_before    = passage.get("context_before", "")
    ou_mentions       = passage.get("ou_mentions", [])
    ann               = passage.get("anchor_annotation") or {}

    # From AnchorAnnotation (Passe B)
    anchor_context       = _build_anchor_context(ann)
    signal_hints         = _build_signal_hints(ann)
    stakeholder_context  = _build_stakeholder_context(ann)
    transitivity_hints   = _build_transitivity_hints(ann)

    # From OU → DCMapping bridge (optional — if ou_index populated)
    anchor_candidates = _resolve_anchor_candidates(ou_mentions, ou_index, ann)
    dc_subgraph       = _build_dc_subgraph(anchor_candidates, ou_index)
    ou_context        = _format_ou_context(ou_mentions)

    return PassageContext(
        context_before=context_before,
        anchor_candidates=anchor_candidates,
        dc_subgraph=dc_subgraph,
        ou_context=ou_context,
        anchor_context=anchor_context,
        signal_hints=signal_hints,
        stakeholder_context=stakeholder_context,
        transitivity_hints=transitivity_hints,
    )


def _build_anchor_context(ann: dict) -> str:
    """Build a one-line description of the detected STRADA anchor."""
    entity    = ann.get("primary_entity", "unknown")
    dimension = ann.get("primary_dimension")
    confidence = ann.get("confidence", 0.0)
    if entity == "unknown" or confidence < 0.1:
        return ""
    label = entity.upper()
    if dimension:
        label = f"DC / {dimension.capitalize()}"
    return f"{label} (confidence: {confidence:.0%})"


def _build_signal_hints(ann: dict) -> list:
    """Build list of transversal signal hints for prompt injection."""
    hints = []
    if ann.get("has_data_office_budget"):
        hints.append("[Data Office Budget detected] "
                     "→ check for (DC, Budget) signal — scope to DC managed by Data Office")
    if ann.get("has_data_office_roadmap"):
        hints.append("[Data Office Roadmap detected] "
                     "→ check for (DC, Roadmap) signal — scope to DC evolution plan")
    if ann.get("has_formal_decision"):
        hints.append("[Formal decision detected] "
                     "→ assert declarative — verify COMEX/Board/steering committee context")
    return hints


def _build_stakeholder_context(ann: dict) -> str:
    """Format stakeholder events for People dimension prompt section."""
    events = ann.get("stakeholder_events", [])
    if not events:
        return ""
    lines = []
    for e in events[:5]:
        name = e.get("name", "")
        verb = e.get("verb", "")
        if name and verb:
            lines.append(f"- {name}: {verb}")
    if not lines:
        return ""
    return (
        "\n".join(lines) +
        "\nAssess (DC, People) impact: does this event affect a data role or DC ownership? "
        "Named departure/appointment of a data role is declarative."
    )


def _build_transitivity_hints(ann: dict) -> str:
    """Build transitivity hint when RE/BP/CC entity detected."""
    entity = ann.get("primary_entity", "unknown")
    secondary = ann.get("secondary_entities", [])
    hints = []
    if entity == "re" or "re" in secondary:
        hints.append("RE detected → check DC-RE matrix: "
                     "this initiative may link to a DC and signal (DC, Roadmap).")
    if entity in ("bp", "cc") or any(e in secondary for e in ("bp", "cc")):
        hints.append("BP/CC detected → check CC→BP→DC matrices: "
                     "this process/capability may impact a DC upstream.")
    if entity == "bt" or "bt" in secondary:
        hints.append("BT detected → remember: BT depends on DC, not the reverse. "
                     "Identify which DCs this BT relies on and assess their state.")
    return "\n".join(hints)


def _resolve_anchor_candidates(ou_mentions: list, ou_index: OUIndex, ann: dict = None) -> list:
    """
    Resolve OU mentions to AnchorCandidates via DCMapping bridge.
    Falls back to ann["dc_anchor_id"] when ou_mentions is empty (Passe B direct anchor).
    Returns list of AnchorCandidate (deduplicated by dom_dc_id, highest confidence).
    """
    by_dc = {}  # dom_dc_id -> AnchorCandidate (keep highest confidence)

    for mention in ou_mentions:
        ou_id = mention.get("ou_id")
        match_score = mention.get("match_score", 1.0)
        mapping_ids = mention.get("dc_mapping_ids", [])

        for mapping_id in mapping_ids:
            dom_dc_id = ou_index.dom_dc_by_mapping.get(mapping_id)
            if not dom_dc_id:
                continue

            candidate = AnchorCandidate(
                dom_dc_id=dom_dc_id,
                dom_dc_label=dom_dc_id,  # label = id until DOMNode lookup in Phase D
                via_ou_name=mention.get("ou_name", ""),
                via_osu_name=mention.get("osu_name"),
                confidence=round(match_score, 2),
            )
            if dom_dc_id not in by_dc or by_dc[dom_dc_id].confidence < match_score:
                by_dc[dom_dc_id] = candidate

    # Fallback: use Passe B dc_anchor_id directly when no OU bridge resolved a candidate
    if not by_dc and ann:
        dc_anchor_id = ann.get("dc_anchor_id") or ann.get("primary_dc_id")
        if dc_anchor_id:
            confidence = ann.get("confidence", 0.5)
            by_dc[dc_anchor_id] = AnchorCandidate(
                dom_dc_id=dc_anchor_id,
                dom_dc_label=dc_anchor_id,
                via_ou_name="",
                via_osu_name=None,
                confidence=round(confidence, 2),
            )

    # Sort by confidence descending
    return sorted(by_dc.values(), key=lambda c: c.confidence, reverse=True)


def _build_dc_subgraph(anchor_candidates: list, ou_index: OUIndex) -> DCSubgraph:
    """
    Build a DC dependency subgraph centred on the anchor candidates.

    ARCH-01: delegates to DCGraph.get_subgraph() (NetworkX) when available.
    Falls back to the legacy flat-dict traversal when dc_graph is absent
    (e.g. empty corpus, unit tests that build OUIndex manually).

    Depth = 2, cap = 20 relations (unchanged from previous behaviour).
    """
    center_ids = [c.dom_dc_id for c in anchor_candidates]
    if not center_ids:
        return DCSubgraph(center_dc_ids=[], relations=[])

    # -- NetworkX path (ARCH-01) ---------------------------------------------
    if ou_index.dc_graph is not None and ou_index.dc_graph.edge_count > 0:
        relations = ou_index.dc_graph.get_subgraph(
            center_ids, depth=2, max_relations=20
        )
        return DCSubgraph(center_dc_ids=center_ids, relations=relations)

    # -- Legacy fallback: flat dict traversal --------------------------------
    # Kept for unit tests that construct OUIndex without a real DB.
    relations = []
    seen: set = set()

    def _add_edges(dc_id: str, depth: int):
        if depth > 2 or len(relations) >= 20:
            return
        for edge in ou_index.dc_neighbors.get(dc_id, []):
            if len(relations) >= 20:
                break
            tgt = edge["target_dc_id"]
            if tgt == dc_id:          # skip self-loops
                continue
            key = (dc_id, tgt, edge["relation_type"])
            if key not in seen:
                seen.add(key)
                relations.append({
                    "from_dc":       dc_id,
                    "relation_type": edge["relation_type"],
                    "to_dc":         tgt,
                    "weight":        edge["weight"],
                    "direction":     "downstream",
                })
                if depth < 2:
                    _add_edges(tgt, depth + 1)

    for dc_id in center_ids:
        _add_edges(dc_id, 1)

    for src_dc, edges in ou_index.dc_neighbors.items():
        if src_dc in center_ids:
            continue
        for edge in edges:
            if len(relations) >= 20:
                break
            tgt = edge["target_dc_id"]
            if tgt == src_dc:         # skip self-loops
                continue
            if tgt in center_ids:
                key = (src_dc, tgt, edge["relation_type"])
                if key not in seen:
                    seen.add(key)
                    relations.append({
                        "from_dc":       src_dc,
                        "relation_type": edge["relation_type"],
                        "to_dc":         tgt,
                        "weight":        edge["weight"],
                        "direction":     "upstream",
                    })

    return DCSubgraph(center_dc_ids=center_ids, relations=relations)


def _format_ou_context(ou_mentions: list) -> str:
    """Format OU mentions as a short human-readable summary for prompt injection."""
    if not ou_mentions:
        return ""
    lines = []
    for m in ou_mentions[:5]:  # cap at 5 for prompt brevity
        line = "- " + m.get("ou_name", "")
        if m.get("osu_name"):
            line += " / " + m["osu_name"]
        dc_ids = m.get("dc_mapping_ids", [])
        if dc_ids:
            line += " (mapped to " + str(len(dc_ids)) + " DC(s))"
        lines.append(line)
    return "\n".join(lines)


# -- Prompt assembly (Phase D — v0.44-revised) --------------------------------

def build_passage_prompt_context(
    passage: dict,
    passage_context: PassageContext,
    active_dc: list,
    available_dc: list,
    glossary_json: str,
    existing_nodes_json: str,
    *,
    annotation_injection=None,   # AnnotationInjection | None — WP-C LLM enrichment
) -> str:
    """
    Assemble enriched prompt sections for NODE_DETECTION_PROMPT.

    7 conditional sections (spec SPEC-semantic-segmentation-v1.1 §4.3):
      1. Preceding context (context_before)
      2. Detected STRADA anchor (entity + dimension + confidence)
      3. Transversal signal hints (Data Office budget/roadmap/decision)
      4. Stakeholder events (People dimension)
      5. Transitivity hints (RE/BP/CC→DC)
      6. Org Units mentioned + DC anchor candidates (via DCMapping)
      7. DC dependency subgraph (upstream/downstream + ascending impact note)
      8. Expert annotation corpus (WP-C — opt-in human knowledge layer)

    Returns "" when no enrichment available (caller uses existing prompt unchanged).
    """
    import json as _json

    sections = []

    # 1. Preceding context
    if passage_context.context_before:
        sections.append(
            "**Preceding context (last 200 chars of previous passage):**\n"
            + passage_context.context_before
            + "\nUse this to understand continuity — the current passage may continue "
              "a topic or consequence from the passage above."
        )

    # 2. Detected STRADA anchor
    if passage_context.anchor_context:
        ann = passage.get("anchor_annotation") or {}
        secondary = ann.get("secondary_entities", [])
        secondary_note = ""
        if secondary:
            secondary_note = (
                "\nSecondary entities also detected: "
                + ", ".join(secondary)
                + ". Focus on the primary anchor first."
            )
        sections.append(
            "**Detected STRADA anchor for this passage:**\n"
            + passage_context.anchor_context
            + secondary_note
            + "\nFocus signal detection on this anchor first. "
              "Deviate only if the passage clearly references a different entity."
        )

    # 3. Transversal signal hints
    if passage_context.signal_hints:
        sections.append(
            "**Transversal signal hints:**\n"
            + "\n".join(passage_context.signal_hints)
        )

    # 4. Stakeholder events
    if passage_context.stakeholder_context:
        sections.append(
            "**Stakeholder events detected:**\n"
            + passage_context.stakeholder_context
        )

    # 5. Transitivity hints
    if passage_context.transitivity_hints:
        sections.append(
            "**Transitivity hints (possible indirect DC impact):**\n"
            + passage_context.transitivity_hints
        )

    # 6. Org Units + DC anchor candidates
    ou_section_parts = []
    if passage_context.ou_context:
        ou_section_parts.append(
            "Org Units mentioned:\n" + passage_context.ou_context
        )
    if passage_context.anchor_candidates:
        try:
            candidates_data = [
                {
                    "dom_dc_id":    c.dom_dc_id,
                    "dom_dc_label": c.dom_dc_label,
                    "via_ou":       c.via_ou_name
                                    + ((" / " + c.via_osu_name) if c.via_osu_name else ""),
                    "confidence":   c.confidence,
                }
                for c in passage_context.anchor_candidates[:8]
            ]
            candidates_json = _json.dumps(candidates_data, ensure_ascii=False, indent=2)
        except Exception:
            candidates_json = "[]"
        ou_section_parts.append(
            "DC anchor candidates (resolved via DCMapping):\n"
            + candidates_json
            + "\nPrefer these as dc_anchor_id. "
              "Only deviate if the passage clearly references a different DC."
        )
    if ou_section_parts:
        sections.append(
            "**Org Units + DC anchor candidates:**\n"
            + "\n\n".join(ou_section_parts)
        )

    # 7. DC dependency subgraph (AI-01)
    if passage_context.dc_subgraph.relations:
        center = passage_context.dc_subgraph.center_dc_ids
        rels   = passage_context.dc_subgraph.relations[:15]

        # Split upstream / downstream for clearer prompt framing
        downstream = [r for r in rels if r.get("direction") == "downstream"]
        upstream   = [r for r in rels if r.get("direction") == "upstream"]

        subgraph_lines = []
        if downstream:
            subgraph_lines.append("Downstream (DCs that depend on the anchor):")
            for r in downstream:
                w_label = {5:"critical",4:"strong",3:"moderate",2:"weak",1:"marginal"}.get(r.get("weight",3),"moderate")
                subgraph_lines.append(
                    f"  {r['from_dc']} —[{r['relation_type']} / {w_label}]→ {r['to_dc']}"
                )
        if upstream:
            subgraph_lines.append("Upstream (DCs that feed into the anchor):")
            for r in upstream:
                w_label = {5:"critical",4:"strong",3:"moderate",2:"weak",1:"marginal"}.get(r.get("weight",3),"moderate")
                subgraph_lines.append(
                    f"  {r['from_dc']} —[{r['relation_type']} / {w_label}]→ {r['to_dc']}"
                )

        subgraph_text = "\n".join(subgraph_lines)

        sections.append(
            f"**DC dependency graph (center: {', '.join(center)}):**\n"
            + subgraph_text
            + "\n\nUsage rules:"
            + "\n- If a signal degrades the anchor DC, downstream DCs may be impacted — "
              "propose secondary signals when the passage implies propagation."
            + "\n- Upstream DCs are prerequisites: a degraded upstream DC is a root cause "
              "context for signals on the anchor."
            + "\n- Weight indicates propagation strength (critical > strong > moderate > weak)."
            + "\n- Ascending dependency direction: a signal on a DC propagates "
              "ascending through CC \u2192 BP \u2192 BT, so a degraded DC ultimately "
              "affects the Business Targets (BT) that depend on it."
            + "\n- relation_type: 'feeds' = data flow, 'depends_on' = operational dependency, "
              "'conditions' = governance prerequisite, 'improves' = quality enhancement."
        )

    if not sections:
        return ""

    result = "\n\n---\n\n".join(sections)

    # 8. Expert annotation corpus (WP-C — opt-in human knowledge layer)
    if annotation_injection and not annotation_injection.is_empty:
        result = result.rstrip() + "\n\n---\n\n" + annotation_injection.section.strip()

    return result
