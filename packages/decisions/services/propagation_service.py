"""Which capabilities a disruption reaches (DOM-DL §4.2): the typed DC-DC relations of the project, not the matrices.

A capability is reached when it relies on an affected one through a relation that transmits (precedence, flow,
governance) with a weight of at least MIN_WEIGHT. Influence and contribution relations never transmit.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

MIN_WEIGHT = 4
MAX_DEPTH = 2


def primary_dcs(db: Session, case) -> list:
    """The DCs the case is about: the anchors of its signal and tension, else those of its causal tree."""
    anchors = [case.signal.dc_anchor_id if case.signal else None, case.tension.dc_anchor_id if case.tension else None]
    return [d for d in dict.fromkeys(anchors) if d] or tree_dcs(db, case)


def current_tree(db: Session, case):
    from core.models import CausalTree
    return db.query(CausalTree).filter(CausalTree.case_id == case.id, CausalTree.is_current.is_(True)).first()


def tree_dcs(db: Session, case) -> list:
    tree = current_tree(db, case)
    return list(dict.fromkeys(n.ref_dc_anchor_id for n in tree.nodes if n.node_type == "capability_impact"
                              and n.ref_dc_anchor_id)) if tree else []


def _neighbours(db: Session, project_id: int, forward: bool) -> dict:
    from packages.readiness.services import relations_service as rs
    out: dict = {}
    for rel in rs.effective(db, project_id):
        if (rel.get("weight") or 3) < MIN_WEIGHT:
            continue
        for up, down in rs.reliance(rel):
            a, b = (up, down) if forward else (down, up)
            out.setdefault(a, {}).setdefault(b, {"type": rel["type"], "weight": rel["weight"]})
    return out


def dependents(db: Session, project_id: int, dc_ids, depth: int = MAX_DEPTH) -> list:
    """[{dc, via, type, weight, depth}] of the capabilities that rely on dc_ids, nearest first."""
    links = _neighbours(db, project_id, forward=True)
    seen, frontier, out = set(dc_ids), list(dc_ids), []
    for level in range(1, depth + 1):
        following = []
        for origin in frontier:
            for dc, rel in sorted(links.get(origin, {}).items(), key=lambda kv: (-kv[1]["weight"], kv[0])):
                if dc not in seen:
                    seen.add(dc)
                    following.append(dc)
                    out.append({"dc": dc, "via": origin, "depth": level, **rel})
        frontier = following
    return out


def providers(db: Session, project_id: int, dc_ids) -> list:
    """The capabilities dc_ids rely on directly (their endogenous preconditions, §5.3)."""
    links, known = _neighbours(db, project_id, forward=False), set(dc_ids)
    return sorted({p for d in dc_ids for p in links.get(d, {}) if p not in known})


def reach(db: Session, case) -> dict:
    """{primary, affected, dependents, count}: the capabilities, and only them, a case reaches.
    affected = what the case is about plus what its causal tree names; dependents = what relies on the primary ones."""
    primary = primary_dcs(db, case)
    affected = list(dict.fromkeys([*primary, *tree_dcs(db, case)]))
    down = dependents(db, case.project_id, primary, depth=1) if primary else []
    count = len({*affected, *(d["dc"] for d in down)})
    return {"primary": primary, "affected": affected, "dependents": down, "count": max(1, count)}
