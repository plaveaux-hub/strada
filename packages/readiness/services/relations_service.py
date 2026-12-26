"""
DC-DC relations by layer (F-06 R-3, SPEC-dc-readiness.md §5).

The taxonomy layer is the validated ``DCDOMEdge`` rows (universal, no project); each project refines
it (``DCRelationRefinement``: add / remove / reweight, always with a why). Every relation type
belongs to a layer with its own semantics:

  precedence   depends_on            the source relies on the target; must be acyclic
  flow         feeds                 the target relies on the source; cycles allowed
  governance   conditions / governs  the target is framed by the source
  influence    improves              weighted, never blocking
  contribution enabled_by            the target's success depends on the source for a share (1-100 %,
                                     dom:EnablerContribution); weighted, never blocking, cycles allowed
  substitution substitutes(_partial) an alternative, symmetric; not a dependency
Since OWL v2.3 the taxonomy layer is loaded from the DOM OWL (``sync_taxonomy_from_owl``): typed
dom:DCRelation individuals and dom:EnablerContribution. AI extraction and drift learning only ever
*propose* project refinements (status "proposed"), which an analyst accepts or rejects.

``reliance`` turns a relation into (upstream, downstream) — who must be there for whom — which is
what risk inheritance and readiness conditions follow. Note: for ``depends_on`` the dependent DC is
the *source* of the edge, the reverse of ``feeds``.
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy.orm import Session

from core.models import DCDOMEdge, DCRelationRefinement, DOMNode, RELATION_ACTIONS, READINESS_LEVELS

LAYERS = {
    "depends_on": "precedence",
    "feeds": "flow",
    "conditions": "governance",
    "governs": "governance",
    "improves": "influence",
    "enabled_by": "contribution",
    "substitutes": "substitution",
    "substitutes_partial": "substitution",
}
LAYER_ORDER = ("precedence", "flow", "governance", "influence", "contribution", "substitution")
OWL_SECTIONS = ("OWL", "OWL-EC")      # DCDOMEdge.source_section of the rows loaded from the OWL
TRANSMITTING = ("precedence", "flow", "governance")        # risk and readiness follow these


def reliance(rel: dict) -> list:
    """[(upstream, downstream)] pairs of a relation: who must be there for whom."""
    layer = LAYERS.get(rel["type"])
    if layer not in TRANSMITTING:
        return []
    pairs = [(rel["target"], rel["source"])] if layer == "precedence" else [(rel["source"], rel["target"])]
    if rel.get("direction") == "bidirectional":
        pairs += [(b, a) for a, b in pairs]
    return pairs


def effective(db: Session, project_id: int) -> list:
    """The relations in force for a project: validated taxonomy relations, minus those the project
    removes, with its reweights, plus those it adds."""
    refinements = {(r.source_dc_id, r.target_dc_id, r.relation_type): r for r in db.query(DCRelationRefinement)
                   .filter(DCRelationRefinement.project_id == project_id).all()
                   if (r.status or "accepted") == "accepted"}
    out = []
    for e in db.query(DCDOMEdge).filter(DCDOMEdge.status == "validated").order_by(DCDOMEdge.id).all():
        key = (e.source_dc_id, e.target_dc_id, e.relation_type or "depends_on")
        ref = refinements.pop(key, None)
        if ref is not None and ref.action == "remove":
            continue
        out.append({"source": e.source_dc_id, "target": e.target_dc_id, "type": key[2],
                    "layer": LAYERS.get(key[2], "influence"), "direction": e.direction or "unidirectional",
                    "weight": ref.weight if ref is not None and ref.weight else (e.weight or 3),
                    "origin": "taxonomy", "refinement": ref,
                    "for_level": ref.for_level if ref is not None else None,
                    "min_source_level": ref.min_source_level if ref is not None else None,
                    "why": ref.why if ref is not None else (e.excerpt or "")})
    for (src, tgt, typ), ref in refinements.items():
        if ref.action != "add":
            continue
        out.append({"source": src, "target": tgt, "type": typ, "layer": LAYERS.get(typ, "influence"),
                    "direction": "unidirectional", "weight": ref.weight or 3, "origin": "project", "refinement": ref,
                    "for_level": ref.for_level, "min_source_level": ref.min_source_level, "why": ref.why})
    return out


def removed(db: Session, project_id: int) -> list:
    return (db.query(DCRelationRefinement)
            .filter(DCRelationRefinement.project_id == project_id, DCRelationRefinement.action == "remove")
            .order_by(DCRelationRefinement.id).all())


def conditions(rels: list) -> list:
    """Readiness conditions: (dependent, upstream, for_level, min_source_level)."""
    out = []
    for r in rels:
        if r["layer"] == "precedence" and r["for_level"] and r["min_source_level"]:
            out.append((r["source"], r["target"], r["for_level"], r["min_source_level"]))
    return out


def precedence_cycles(rels: list) -> list:
    """Cycles of the precedence layer: a modelling error, reported, never resolved."""
    import networkx as nx
    g = nx.DiGraph()
    for r in rels:
        if r["layer"] == "precedence":
            for up, down in reliance(r):
                g.add_edge(up, down)
    try:
        return [c for c in nx.simple_cycles(g)][:20]
    except nx.NetworkXException:
        return []


def dsm(rels: list, labels: dict, layers: Optional[tuple] = None) -> dict:
    """Design Structure Matrix of the relations of the chosen layers: DCs ordered so that what a DC
    relies on comes first, mutually dependent DCs grouped in blocks (strongly connected components)."""
    import networkx as nx
    layers = layers or LAYER_ORDER
    kept = [r for r in rels if r["layer"] in layers]
    g = nx.DiGraph()
    for r in kept:
        g.add_node(r["source"])
        g.add_node(r["target"])
        for up, down in reliance(r):
            g.add_edge(up, down)
    cond = nx.condensation(g) if g.number_of_nodes() else nx.DiGraph()
    order, blocks = [], []
    if g.number_of_nodes():
        members = nx.get_node_attributes(cond, "members")
        for c in nx.lexicographical_topological_sort(cond, key=lambda c: min(members[c])):
            group = sorted(members[c])
            if len(group) > 1:
                blocks.append(group)
            order += group
    index = {dc: i for i, dc in enumerate(order)}
    cells: dict = {}
    for r in kept:
        # row = the DC that relies, column = the DC it relies on (substitution / influence: as written)
        pairs = reliance(r) or [(r["target"], r["source"])]
        for up, down in pairs:
            if up in index and down in index:
                cells.setdefault((down, up), []).append(r)
    return {"order": order, "labels": {d: labels.get(d, d) for d in order}, "cells": cells, "blocks": blocks,
            "block_of": {d: i for i, b in enumerate(blocks) for d in b}}


def save_refinement(db: Session, project_id: int, *, source: str, target: str, relation_type: str,
                    action: str, why: str, weight=None, for_level: Optional[str] = None,
                    min_source_level: Optional[str] = None, user_id: Optional[int] = None) -> DCRelationRefinement:
    """Add, remove or reweight a relation for the project (the caller commits)."""
    why = (why or "").strip()
    if not why:
        raise ValueError("Say why the relation is refined")
    if action not in RELATION_ACTIONS:
        raise ValueError(f"Unknown action: {action}")
    if relation_type not in LAYERS:
        raise ValueError(f"Unknown relation type: {relation_type}")
    if not source or not target or source == target:
        raise ValueError("Choose two different data capabilities")
    for dc in (source, target):
        if db.get(DOMNode, dc) is None:
            raise ValueError("Unknown data capability")
    w = None
    if weight not in (None, ""):
        w = int(weight)
        top = 100 if LAYERS[relation_type] == "contribution" else 5
        if not 1 <= w <= top:
            raise ValueError("The contribution goes from 1 to 100 %" if top == 100 else "The weight goes from 1 to 5")
    for_level = (for_level or "").strip() or None
    min_source_level = (min_source_level or "").strip() or None
    if (for_level or min_source_level):
        if LAYERS[relation_type] != "precedence":
            raise ValueError("A readiness condition belongs to a precedence relation (depends_on)")
        if for_level not in READINESS_LEVELS or min_source_level not in READINESS_LEVELS:
            raise ValueError("Give both levels of the readiness condition")
    exists_in_taxonomy = db.query(DCDOMEdge).filter_by(source_dc_id=source, target_dc_id=target,
                                                        relation_type=relation_type, status="validated").first()
    if action in ("remove", "reweight") and exists_in_taxonomy is None:
        raise ValueError("The taxonomy has no such validated relation to remove or reweight")
    if action == "reweight" and w is None and not for_level:
        raise ValueError("Give the new weight, or a readiness condition")
    row = db.query(DCRelationRefinement).filter_by(project_id=project_id, source_dc_id=source,
                                                    target_dc_id=target, relation_type=relation_type).first()
    if row is None:
        row = DCRelationRefinement(project_id=project_id, source_dc_id=source, target_dc_id=target,
                                   relation_type=relation_type, created_by=user_id)
        db.add(row)
    row.action, row.weight, row.why = action, w, why
    row.status = "accepted"
    row.for_level, row.min_source_level = (for_level, min_source_level) if action != "remove" else (None, None)
    return row


def propose(db: Session, project_id: int, *, source: str, target: str, relation_type: str, why: str,
            weight=None, excerpt: str = "", origin: str = "ai_extraction", user_id: Optional[int] = None):
    """A proposed project relation (AI extraction, drift learning): never in force until an analyst
    accepts it. Returns the refinement, or None when the relation is already known — in force, already
    proposed, or rejected before (a rejection is not proposed again). The caller commits."""
    if relation_type not in LAYERS or not source or not target or source == target:
        return None
    if db.get(DOMNode, source) is None or db.get(DOMNode, target) is None:
        return None
    if any(r["source"] == source and r["target"] == target and r["type"] == relation_type
           for r in effective(db, project_id)):
        return None
    if db.query(DCRelationRefinement).filter_by(project_id=project_id, source_dc_id=source, target_dc_id=target,
                                                relation_type=relation_type).first() is not None:
        return None
    top = 100 if LAYERS[relation_type] == "contribution" else 5
    w = max(1, min(top, int(weight))) if weight not in (None, "") else None
    row = DCRelationRefinement(project_id=project_id, source_dc_id=source, target_dc_id=target,
                               relation_type=relation_type, action="add", weight=w,
                               why=(why or "Proposed")[:2000], status="proposed", origin=origin,
                               excerpt=(excerpt or "")[:1000], created_by=user_id)
    db.add(row)
    return row


def arbitrate(db: Session, project_id: int, refinement_id, decision: str, *, weight=None,
              relation_type: Optional[str] = None, why: Optional[str] = None) -> DCRelationRefinement:
    """Accept or reject a proposed relation (the caller commits)."""
    row = db.query(DCRelationRefinement).filter_by(id=int(refinement_id), project_id=project_id).first()
    if row is None:
        raise ValueError("Unknown relation")
    if row.status != "proposed":
        raise ValueError("Only a proposed relation can be accepted or rejected")
    if decision == "reject":
        row.status = "rejected"
        return row
    if decision != "accept":
        raise ValueError("Unknown decision")
    if relation_type:
        if relation_type not in LAYERS:
            raise ValueError(f"Unknown relation type: {relation_type}")
        row.relation_type = relation_type
    if weight not in (None, ""):
        top = 100 if LAYERS[row.relation_type] == "contribution" else 5
        row.weight = max(1, min(top, int(weight)))
    if why:
        row.why = why.strip()
    row.status = "accepted"
    return row


def sync_taxonomy_from_owl(db: Session, relations=None, contributions=None) -> dict:
    """Make the taxonomy layer (validated DCDOMEdge rows from the OWL) equal to the DOM OWL: typed
    dom:DCRelation individuals and dom:EnablerContribution (as ``enabled_by``, weight = %).
    Rows that left the OWL are superseded, never deleted. Idempotent; the caller commits."""
    from core.taxonomy_prerequisites import default_dc_relations, default_enabler_contributions
    relations = list(default_dc_relations() if relations is None else relations)
    contributions = list(default_enabler_contributions() if contributions is None else contributions)
    known = {n.id for n in db.query(DOMNode.id).all()}
    wanted = {}
    for r in relations:
        if r["source"] in known and r["target"] in known:
            wanted[(r["source"], r["target"], r["type"])] = dict(
                weight=r["weight"], section="OWL",
                excerpt=(r.get("excerpt") or "")[:1000], notes=r.get("basis") or "")
    for c in contributions:
        if c["source"] in known and c["target"] in known:
            # enabler -> enabled: the target (enabled) relies on the source (enabler)
            wanted[(c["source"], c["target"], "enabled_by")] = dict(
                weight=c["pct"], section="OWL-EC", excerpt=(c.get("rationale") or "")[:1000],
                notes=f"{c.get('basis') or ''}; sources: {c.get('sources') or 'expert judgement'}")
    every = {(e.source_dc_id, e.target_dc_id, e.relation_type or "depends_on"): e for e in db.query(DCDOMEdge).all()}
    rows = {k: e for k, e in every.items() if e.source_section in OWL_SECTIONS}
    added = updated = superseded = 0
    for key, v in wanted.items():
        e = rows.pop(key, None) or every.get(key)   # a pre-v2.3 row with the same key becomes the OWL one
        if e is not None and e.source_section not in OWL_SECTIONS:
            e.source_section = v["section"]
            updated += 1
        if e is None:
            db.add(DCDOMEdge(source_dc_id=key[0], target_dc_id=key[1], relation_type=key[2], weight=v["weight"],
                             direction="unidirectional", source_section=v["section"], excerpt=v["excerpt"],
                             notes=v["notes"], status="validated"))
            added += 1
        elif (e.weight, e.status, e.excerpt or "", e.notes or "") != (v["weight"], "validated", v["excerpt"], v["notes"]):
            e.weight, e.status, e.excerpt, e.notes = v["weight"], "validated", v["excerpt"], v["notes"]
            updated += 1
    for e in rows.values():                      # left the OWL
        if e.status != "superseded":
            e.status = "superseded"
            superseded += 1
    return {"relations": len(relations), "contributions": len(contributions), "added": added,
            "updated": updated, "superseded": superseded}


def delete_refinement(db: Session, project_id: int, refinement_id) -> None:
    row = db.query(DCRelationRefinement).filter_by(id=int(refinement_id), project_id=project_id).first()
    if row is None:
        raise ValueError("Unknown refinement")
    db.delete(row)
