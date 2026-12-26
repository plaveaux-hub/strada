"""
core/taxonomy_prerequisites.py — defaults of the DOM taxonomy read from the OWL: prerequisites
(What-If, F-04) and readiness profiles (F-06, backlog C-08).

Read from the OWL (the ultimate reference), immutable at runtime: individuals of class
dom:Prerequisite with dom:prerequisiteSource / dom:prerequisiteTarget (Data Capabilities),
dom:prerequisiteDimension (people / process / system / data / all), dom:prerequisiteMinLevel
(a dom:CommitmentLevel) and dom:prerequisiteRationale. Projects refine them (DCPrerequisite).
The authored content is backlog item C-07: until then the list is empty.
"""
from __future__ import annotations

import logging
import os
from functools import lru_cache

logger = logging.getLogger("strada.taxonomy")

DOM = "http://strategic-advisory.com/ontology/dom/2.0#"
_LEVELS = {"CommitmentLevel_Basic": "basic", "CommitmentLevel_OnPar": "on_par", "CommitmentLevel_Leading": "leading"}


def parse_prerequisites(graph) -> list:
    from rdflib import RDF, URIRef
    out = []
    dom = lambda local: URIRef(DOM + local)  # noqa: E731

    def cap_id(node):
        v = graph.value(node, dom("capabilityId"))
        return str(v) if v is not None else None

    for p in graph.subjects(RDF.type, dom("Prerequisite")):
        src, tgt = graph.value(p, dom("prerequisiteSource")), graph.value(p, dom("prerequisiteTarget"))
        lvl = graph.value(p, dom("prerequisiteMinLevel"))
        dim = str(graph.value(p, dom("prerequisiteDimension")) or "all").strip().lower()
        level = _LEVELS.get(str(lvl).rsplit("#", 1)[-1]) if lvl is not None else None
        s_id, t_id = (cap_id(src) if src is not None else None), (cap_id(tgt) if tgt is not None else None)
        if not (s_id and t_id and level) or dim not in ("people", "process", "system", "data", "all"):
            logger.warning("OWL prerequisite %s skipped: incomplete", p)
            continue
        out.append({"source": f"a:{s_id}", "target": f"a:{t_id}", "dimension": dim, "min_level": level,
                    "why": str(graph.value(p, dom("prerequisiteRationale")) or ""), "layer": "taxonomy"})
    return out


@lru_cache(maxsize=1)
def taxonomy_graph():
    """The OWL graph, parsed once for the taxonomy defaults (prerequisites, readiness profiles).
    None when the file is missing or unreadable: the defaults are then empty."""
    try:
        from rdflib import Graph
        from packages.core.config import get_config
        path = get_config().owl_path
        if not os.path.exists(path):
            return None
        g = Graph()
        g.parse(path, format="xml")
        return g
    except Exception as exc:  # noqa: BLE001 — the features work without defaults
        logger.error("Could not read the taxonomy defaults: %s", exc)
        return None


@lru_cache(maxsize=1)
def default_prerequisites() -> tuple:
    """The taxonomy defaults, loaded once."""
    g = taxonomy_graph()
    return tuple(parse_prerequisites(g)) if g is not None else ()


def parse_readiness_profiles(graph) -> list:
    """Individuals of dom:ReadinessProfile: per Data Capability and readiness level (a commitment
    level), the minimum level on each PPSD dimension (absent property = no minimum)."""
    from rdflib import RDF, URIRef
    dom = lambda local: URIRef(DOM + local)  # noqa: E731
    out = []
    for p in graph.subjects(RDF.type, dom("ReadinessProfile")):
        cap = graph.value(p, dom("readinessCapability"))
        cap_id = graph.value(cap, dom("capabilityId")) if cap is not None else None
        lvl = graph.value(p, dom("readinessLevel"))
        level = _LEVELS.get(str(lvl).rsplit("#", 1)[-1]) if lvl is not None else None
        if not (cap_id and level):
            logger.warning("OWL readiness profile %s skipped: incomplete", p)
            continue
        mins = {}
        for d in ("People", "Process", "System", "Data"):
            v = graph.value(p, dom(f"readinessMin{d}"))
            mins[d.lower()] = _LEVELS.get(str(v).rsplit("#", 1)[-1]) if v is not None else None
        out.append({"dc": str(cap_id), "level": level, "mins": mins, "layer": "taxonomy",
                    "why": str(graph.value(p, dom("readinessRationale")) or "")})
    return out


@lru_cache(maxsize=1)
def default_readiness_profiles() -> tuple:
    """Readiness profiles of the taxonomy (backlog C-08: empty until authored)."""
    g = taxonomy_graph()
    return tuple(parse_readiness_profiles(g)) if g is not None else ()


# ── Typed DC-DC relations and enabler contributions (OWL v2.3) ────────────────

OWL_RELATION_TYPES = ("depends_on", "feeds", "conditions", "governs", "improves", "substitutes",
                      "substitutes_partial")


def parse_dc_relations(graph) -> list:
    """Individuals of dom:DCRelation: typed relations between Data Capabilities with weight and evidence."""
    from rdflib import RDF, URIRef
    dom = lambda local: URIRef(DOM + local)  # noqa: E731
    out = []
    for r in graph.subjects(RDF.type, dom("DCRelation")):
        src, tgt = graph.value(r, dom("relationSource")), graph.value(r, dom("relationTarget"))
        s_id = graph.value(src, dom("capabilityId")) if src is not None else None
        t_id = graph.value(tgt, dom("capabilityId")) if tgt is not None else None
        typ = str(graph.value(r, dom("relationType")) or "").strip()
        if not (s_id and t_id) or typ not in OWL_RELATION_TYPES:
            logger.warning("OWL DC relation %s skipped: incomplete", r)
            continue
        try:
            weight = max(1, min(5, int(graph.value(r, dom("relationWeight")) or 3)))
        except (TypeError, ValueError):
            weight = 3
        out.append({"source": str(s_id), "target": str(t_id), "type": typ, "weight": weight,
                    "section": str(graph.value(r, dom("relationEvidenceSection")) or ""),
                    "excerpt": str(graph.value(r, dom("relationExcerpt")) or ""),
                    "basis": str(graph.value(r, dom("relationBasis")) or "")})
    return sorted(out, key=lambda x: (x["source"], x["type"], x["target"]))


def parse_enabler_contributions(graph) -> list:
    """Individuals of dom:EnablerContribution: enabler -> enabled capability, 1-100 %, with sources."""
    from rdflib import RDF, URIRef
    dom = lambda local: URIRef(DOM + local)  # noqa: E731
    out = []
    for c in graph.subjects(RDF.type, dom("EnablerContribution")):
        src, tgt = graph.value(c, dom("enablerSource")), graph.value(c, dom("enablerTarget"))
        s_id = graph.value(src, dom("capabilityId")) if src is not None else None
        t_id = graph.value(tgt, dom("capabilityId")) if tgt is not None else None
        try:
            pct = int(graph.value(c, dom("contributionPct")))
        except (TypeError, ValueError):
            pct = 0
        if not (s_id and t_id) or not 1 <= pct <= 100:
            logger.warning("OWL enabler contribution %s skipped: incomplete", c)
            continue
        out.append({"source": str(s_id), "target": str(t_id), "pct": pct,
                    "basis": str(graph.value(c, dom("contributionBasis")) or ""),
                    "sources": str(graph.value(c, dom("contributionSources")) or ""),
                    "rationale": str(graph.value(c, dom("contributionRationale")) or "")})
    return sorted(out, key=lambda x: (x["target"], -x["pct"], x["source"]))


@lru_cache(maxsize=1)
def default_dc_relations() -> tuple:
    g = taxonomy_graph()
    return tuple(parse_dc_relations(g)) if g is not None else ()


@lru_cache(maxsize=1)
def default_enabler_contributions() -> tuple:
    g = taxonomy_graph()
    return tuple(parse_enabler_contributions(g)) if g is not None else ()
