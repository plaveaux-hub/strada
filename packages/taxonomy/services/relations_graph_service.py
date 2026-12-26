"""Data of the DC-DC relations graph: the DOM reference, or the relations in force for one project.

Both return {"nodes": [...], "links": [...], ...} in the shape the graph page reads:
  node: id, label, dom (macro-process), lvl ("L2" | "L3"), l2label, def, rolled (L2 shown for its L3s)
  link: s, t, type, w (1-5), sec (S08 | S13 | ""), ex (excerpt or why), pct (enabler %), cyc (cycle break),
        origin ("taxonomy" | "project"), reweighted, n (number of relations merged into this link)

Only the relation types that read as a network are drawn (depends_on, feeds, conditions, governs, improves);
enabler contributions and substitutions have their own views (Readiness DSM, DC-DC Matrix).
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from core.models import DOMActivation, DOMNode

DRAWN = ("depends_on", "feeds", "conditions", "governs", "improves")


def _reference_index():
    from core.taxonomy_prerequisites import default_dc_relations, default_enabler_contributions
    ref = {(r["source"], r["target"], r["type"]): r for r in default_dc_relations()}
    pct = {(c["source"], c["target"]): c["pct"] for c in default_enabler_contributions()}
    return ref, pct


def _pct(pct: dict, s: str, t: str, typ: str):
    """Enabler contribution behind a relation: for "A depends on B", B is the enabler of A."""
    first = pct.get((t, s)) if typ == "depends_on" else pct.get((s, t))
    return first if first is not None else (pct.get((s, t)) or pct.get((t, s)))


def _nodes(db: Session, ids, rolled=frozenset()) -> list:
    ids = set(ids)
    if not ids:
        return []
    found = {n.id: n for n in db.query(DOMNode).filter(DOMNode.id.in_(ids)).all()}
    parent_ids = {n.parent_id for n in found.values() if n.parent_id}
    parents = {n.id: n for n in db.query(DOMNode).filter(DOMNode.id.in_(parent_ids)).all()} if parent_ids else {}
    out = []
    for nid in sorted(ids):
        n = found.get(nid)
        is_l3 = bool(n and n.level == "l3_sub_capability")
        parent = parents.get(n.parent_id) if (n and is_l3) else None
        out.append({
            "id": nid, "label": n.label_en if n else nid, "dom": nid.split(".")[0],
            "lvl": "L3" if is_l3 else "L2", "l2label": parent.label_en if parent else "",
            "def": (n.definition_en or "") if n else "", "rolled": nid in rolled,
        })
    return out


def reference_graph(db: Session) -> dict:
    """The reference relations of the DOM ontology, read-only."""
    ref, pct = _reference_index()
    links = []
    for (s, t, typ), r in ref.items():
        if typ not in DRAWN:
            continue
        links.append({"s": s, "t": t, "type": typ, "w": r["weight"], "sec": r.get("section") or "",
                      "ex": r.get("excerpt") or "", "pct": _pct(pct, s, t, typ),
                      "cyc": "cycle broken" in (r.get("basis") or ""), "origin": "taxonomy",
                      "reweighted": False, "n": 1})
    ids = {x["s"] for x in links} | {x["t"] for x in links}
    return {"scope": "reference", "nodes": _nodes(db, ids), "links": links}


def project_scope(db: Session, project_id: int) -> dict:
    """{dom_node_id: node shown for it in the project}, or no entry when it is not selected.

    An L3 selected in the project is shown as itself. An L3 that is not selected, under an L2 that is,
    is shown through its L2 (the project works at L2 granularity there), so that its relations still count.
    """
    active = {a.dom_node_id for a in db.query(DOMActivation)
              .filter(DOMActivation.project_id == project_id, DOMActivation.active.is_(True)).all()}
    nodes = {n.id: n for n in db.query(DOMNode)
             .filter(DOMNode.level.in_(("l2_capability", "l3_sub_capability"))).all()}
    scope = {}
    for nid, n in nodes.items():
        if n.level == "l2_capability":
            if nid in active:
                scope[nid] = nid
        elif nid in active:
            scope[nid] = nid
        elif n.parent_id in active:
            scope[nid] = n.parent_id
    return scope


def project_graph(db: Session, project_id: int) -> dict:
    """The relations in force for a project, drawn between the capabilities the project selected."""
    from packages.readiness.services import relations_service as rs

    ref, pct = _reference_index()
    scope = project_scope(db, project_id)
    shown = set(scope.values())
    rolled = {v for k, v in scope.items() if k != v}
    merged: dict = {}
    for r in rs.effective(db, project_id):
        typ = r["type"]
        if typ not in DRAWN:
            continue
        s, t = scope.get(r["source"]), scope.get(r["target"])
        if not s or not t or s == t:
            continue
        base = ref.get((r["source"], r["target"], typ)) or {}
        refm = r.get("refinement")
        origin = r.get("origin") or "taxonomy"
        ex = (base.get("excerpt") or r.get("why") or "") if origin == "taxonomy" else (r.get("why") or "")
        key = (s, t, typ)
        cur = merged.get(key)
        item = {"w": int(r["weight"] or 3), "sec": base.get("section") or "", "ex": ex,
                "pct": _pct(pct, r["source"], r["target"], typ), "cyc": "cycle broken" in (base.get("basis") or ""),
                "origin": origin, "reweighted": bool(origin == "taxonomy" and refm is not None and refm.weight),
                "pair": f'{r["source"]} → {r["target"]}'}
        if cur is None:
            merged[key] = {"s": s, "t": t, "type": typ, **item, "n": 1, "pairs": [item["pair"]]}
        else:
            cur["n"] += 1
            cur["pairs"].append(item["pair"])
            if item["w"] > cur["w"]:
                cur.update({k: item[k] for k in ("w", "sec", "ex", "pct")})
            cur["cyc"] = cur["cyc"] or item["cyc"]
            cur["reweighted"] = cur["reweighted"] or item["reweighted"]
            if item["origin"] == "project":
                cur["origin"] = "project"
    links = list(merged.values())
    for x in links:
        x.pop("pair", None)
    removed = []
    labels = {n.id: n.label_en for n in db.query(DOMNode).all()}
    for r in rs.removed(db, project_id):
        if r.relation_type in DRAWN and scope.get(r.source_dc_id) and scope.get(r.target_dc_id):
            removed.append({"s": r.source_dc_id, "t": r.target_dc_id, "type": r.relation_type,
                            "sl": labels.get(r.source_dc_id, r.source_dc_id),
                            "tl": labels.get(r.target_dc_id, r.target_dc_id), "why": r.why or ""})
    return {"scope": "project", "nodes": _nodes(db, shown, frozenset(rolled)), "links": links,
            "removed": removed, "rolled": sorted(rolled)}
