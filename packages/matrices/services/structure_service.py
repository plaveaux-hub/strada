"""
Partial structure (F-07, SPEC-partial-structure.md).

A DC is normally attached to a Business Process (BP → DC, ICT). When the BP model is incomplete or
missing, the analyst attaches the DC to a Critical Capability through a *dummy BP*, or to a
Business Target through a *dummy CC* carrying a dummy BP. The chain BT → CC → BP → DC stays
uniform, so every computation that climbs it (stake, ExCom exposure, causal tree, triage) works
unchanged; what passes through a dummy is flagged as a *coarse attachment*.

Links can be re-pointed on the fly (move / copy / merge). The scores travel with the link, which is
marked stale ("to review") until the analyst confirms them; every move is logged with its reason.
"""
from __future__ import annotations
from core.timeutil import utcnow

from typing import Optional

from sqlalchemy import or_
from sqlalchemy.orm import Session

from core.cascade import delete_object
from core.models import COMMITMENT_LEVELS, IMPACT_VALUES, DOMNode, EdgeMove, ProjectEdge, ProjectNode

BT, CC, BP = "business_target", "critical_capability", "business_process"
DUMMY_LEVELS = (CC, BP)
PN, DN = "project_node", "dom_node"
# matrix type and the level of each end, for the three links this module may move
LINKS = {
    (BT, CC): "IMP",
    (CC, BP): "ICT",
    (BP, "dc"): "ICT",
}
MOVE_REASON = "edge_moved"
MOVE_MODES = ("move", "copy")


def default_dummy_name(level: str, parent_name: str) -> str:
    if level == CC:
        return f"Unmodelled capabilities — {parent_name}"
    return f"Unmodelled processes — {parent_name}"


# ── reading ──────────────────────────────────────────────────────────────────

def _node(db: Session, project_id: int, node_id, level: Optional[str] = None) -> ProjectNode:
    try:
        nid = int(node_id)
    except (TypeError, ValueError):
        raise ValueError("Unknown element")
    n = db.query(ProjectNode).filter(ProjectNode.id == nid, ProjectNode.project_id == project_id).first()
    if n is None or (level and n.level != level):
        raise ValueError("Unknown element")
    return n


def _edges(db: Session, project_id: int) -> list:
    return (db.query(ProjectEdge)
            .filter(ProjectEdge.project_id == project_id, ProjectEdge.matrix_type.in_(("IMP", "ICT")))
            .order_by(ProjectEdge.id).all())


def _find(db: Session, project_id: int, st: str, sid, tt: str, tid) -> Optional[ProjectEdge]:
    return db.query(ProjectEdge).filter(
        ProjectEdge.project_id == project_id, ProjectEdge.source_type == st, ProjectEdge.source_id == str(sid),
        ProjectEdge.target_type == tt, ProjectEdge.target_id == str(tid)).first()


def _ends(edge: ProjectEdge, levels: dict) -> tuple:
    """(source level, target level) of an IMP / ICT edge; 'dc' for a DOM node end."""
    src = levels.get(edge.source_id) if edge.source_type == PN else "dc"
    tgt = levels.get(edge.target_id) if edge.target_type == PN else "dc"
    return src, tgt


def coarse_map(db: Session, project_id: int) -> dict:
    """Which DCs and BTs are reached through a dummy.

    dc[dc_id] / bt[bt_id] = "cc" when the path skips two levels (dummy CC), "bp" when it skips one
    (dummy BP). A DC also reached through a real BP is still coarse on the dummy path."""
    nodes = db.query(ProjectNode.id, ProjectNode.level, ProjectNode.is_dummy).filter(
        ProjectNode.project_id == project_id, ProjectNode.level.in_((BT, CC, BP))).all()
    dummy = {str(i) for i, _, d in nodes if d}
    cc_of_bp: dict = {}
    bp_children: dict = {}
    bt_ccs: dict = {}
    dc_bps: dict = {}
    levels = {str(i): lv for i, lv, _ in nodes}
    for e in _edges(db, project_id):
        src, tgt = _ends(e, levels)
        if (src, tgt) == (BT, CC):
            bt_ccs.setdefault(e.source_id, set()).add(e.target_id)
        elif (src, tgt) == (CC, BP):
            cc_of_bp.setdefault(e.target_id, set()).add(e.source_id)
            bp_children.setdefault(e.source_id, set()).add(e.target_id)
        elif (src, tgt) == (BP, "dc"):
            dc_bps.setdefault(e.target_id, set()).add(e.source_id)
    rank = {"bp": 1, "cc": 2}

    def worst(a, b):
        return b if a is None or (b and rank[b] > rank[a]) else a

    dc_out: dict = {}
    for dc, bps in dc_bps.items():
        level = None
        for bp in bps:
            if bp in dummy:
                level = worst(level, "cc" if cc_of_bp.get(bp, set()) & dummy else "bp")
        if level:
            dc_out[dc] = level
    bt_out: dict = {}
    for bt, ccs in bt_ccs.items():
        level = None
        for cc in ccs:
            if cc in dummy:
                level = worst(level, "cc")
            elif bp_children.get(cc, set()) & dummy:
                level = worst(level, "bp")
        if level:
            bt_out[bt] = level
    return {"dc": dc_out, "bt": bt_out, "dummy": dummy}


def links(db: Session, project_id: int, node: ProjectNode) -> dict:
    """The IMP / ICT links of a BT / CC / BP, upward and downward, with what is needed to move them."""
    nid = str(node.id)
    rows = db.query(ProjectEdge).filter(
        ProjectEdge.project_id == project_id, ProjectEdge.matrix_type.in_(("IMP", "ICT")),
        or_((ProjectEdge.source_type == PN) & (ProjectEdge.source_id == nid),
            (ProjectEdge.target_type == PN) & (ProjectEdge.target_id == nid))).order_by(ProjectEdge.id).all()
    pn_ids = {int(x) for e in rows for t, x in ((e.source_type, e.source_id), (e.target_type, e.target_id))
              if t == PN and str(x).isdigit()}
    names = {str(i): (n, lv, d) for i, n, lv, d in db.query(
        ProjectNode.id, ProjectNode.name, ProjectNode.level, ProjectNode.is_dummy).filter(ProjectNode.id.in_(pn_ids))} if pn_ids else {}
    dn_ids = {e.target_id for e in rows if e.target_type == DN}
    dc_names = {i: n for i, n in db.query(DOMNode.id, DOMNode.label_en).filter(DOMNode.id.in_(dn_ids))} if dn_ids else {}
    up, down = [], []
    for e in rows:
        upward = e.target_type == PN and e.target_id == nid
        other_t, other_id = (e.source_type, e.source_id) if upward else (e.target_type, e.target_id)
        if other_t == PN:
            nm, lv, d = names.get(other_id, (f"#{other_id}", None, False))
        else:
            nm, lv, d = dc_names.get(other_id, other_id), "dc", False
        item = {"edge": e, "other_id": other_id, "other_name": nm, "other_level": lv, "other_dummy": bool(d),
                "moved": bool(e.stale and (e.stale_reason or "").startswith(MOVE_REASON + ":")),
                "stale": bool(e.stale)}
        (up if upward else down).append(item)
    return {"up": up, "down": down}


def move_candidates(db: Session, project_id: int, level: str, exclude=None) -> list:
    q = db.query(ProjectNode).filter(ProjectNode.project_id == project_id, ProjectNode.level == level)
    if exclude is not None:
        q = q.filter(ProjectNode.id != int(exclude))
    return q.order_by(ProjectNode.is_dummy, ProjectNode.sort_order, ProjectNode.name).all()


def move_history(db: Session, project_id: int, node_id=None, limit: int = 50) -> list:
    q = db.query(EdgeMove).filter(EdgeMove.project_id == project_id)
    if node_id is not None:
        nid = str(node_id)
        q = q.filter(or_(EdgeMove.from_id == nid, EdgeMove.to_id == nid, EdgeMove.other_id == nid))
    return q.order_by(EdgeMove.moved_at.desc(), EdgeMove.id.desc()).limit(limit).all()


# ── attaching a DC through dummies ───────────────────────────────────────────

def _check_scores(impact: Optional[str], target_level: Optional[str]) -> None:
    if impact and impact not in IMPACT_VALUES:
        raise ValueError(f"Unknown impact: {impact}")
    if target_level and target_level not in COMMITMENT_LEVELS:
        raise ValueError(f"Unknown level: {target_level}")


def _new_edge(db, project_id, st, sid, tt, tid, matrix_type, impact, target_level, user_id) -> ProjectEdge:
    e = ProjectEdge(project_id=project_id, source_type=st, source_id=str(sid), target_type=tt,
                    target_id=str(tid), matrix_type=matrix_type, impact=impact or None,
                    target_level=(target_level or None) if matrix_type == "ICT" else None,
                    score_source="manual", created_by=user_id, updated_by=user_id)
    db.add(e)
    return e


def _dummy_children(db: Session, project_id: int, parent: ProjectNode, child_level: str) -> list:
    """Dummy children of a BT (dummy CCs) or of a CC (dummy BPs), linked by an IMP / ICT edge."""
    ids = [int(e.target_id) for e in db.query(ProjectEdge).filter(
        ProjectEdge.project_id == project_id, ProjectEdge.source_type == PN,
        ProjectEdge.source_id == str(parent.id), ProjectEdge.target_type == PN)
        if str(e.target_id).isdigit()]
    if not ids:
        return []
    return db.query(ProjectNode).filter(ProjectNode.id.in_(ids), ProjectNode.level == child_level,
                                        ProjectNode.is_dummy.is_(True)).order_by(ProjectNode.id).all()


def _dummy_under(db, project_id, parent: ProjectNode, child_level: str, dummy_id, name, impact,
                 target_level, user_id, created: list, label_of: Optional[str] = None) -> ProjectNode:
    """The dummy child to use under ``parent``: the one chosen, else the first existing, else a new one."""
    existing = _dummy_children(db, project_id, parent, child_level)
    if dummy_id:
        chosen = next((d for d in existing if d.id == int(dummy_id)), None)
        if chosen is None:
            raise ValueError("This dummy is not under the chosen element")
        return chosen
    if existing and not (name or "").strip():
        return existing[0]
    node = ProjectNode(project_id=project_id, level=child_level, is_dummy=True, status="draft",
                       name=((name or "").strip() or default_dummy_name(child_level, label_of or parent.name))[:500])
    db.add(node)
    db.flush()          # id needed for the edge; committed by the caller
    _new_edge(db, project_id, PN, parent.id, PN, node.id, "IMP" if child_level == CC else "ICT",
              impact, target_level, user_id)
    created.append(node)
    return node


def attach_dc(db: Session, project_id: int, *, dc_id: str, parent_id, impact: Optional[str] = None,
              target_level: Optional[str] = None, dummy_cc_id=None, dummy_bp_id=None,
              cc_name: Optional[str] = None, bp_name: Optional[str] = None,
              user_id: Optional[int] = None) -> dict:
    """Attach a DC to a CC (through a dummy BP) or to a BT (through a dummy CC and a dummy BP).

    A dummy chosen, or the first existing one, is reused; a name given creates a new dummy.
    The caller commits."""
    _check_scores(impact, target_level)
    if not dc_id or db.get(DOMNode, dc_id) is None:
        raise ValueError("Unknown data capability")
    parent = _node(db, project_id, parent_id)
    if parent.level not in (BT, CC):
        raise ValueError("A data capability is attached to a critical capability or a business target here")
    created: list = []
    cc = parent
    if parent.level == BT:
        cc = _dummy_under(db, project_id, parent, CC, dummy_cc_id, cc_name, impact, target_level, user_id, created)
    # under a dummy CC, the default name of the dummy BP refers to the business target
    bp = _dummy_under(db, project_id, cc, BP, dummy_bp_id, bp_name, impact, target_level, user_id, created,
                      label_of=parent.name if cc.is_dummy else None)
    if _find(db, project_id, PN, bp.id, DN, dc_id):
        raise ValueError("This data capability is already attached there")
    edge = _new_edge(db, project_id, PN, bp.id, DN, dc_id, "ICT", impact, target_level, user_id)
    return {"cc": cc, "bp": bp, "edge": edge, "created": created}


# ── moving links ─────────────────────────────────────────────────────────────

def move_edge(db: Session, project_id: int, edge_id, *, end: str, to_id, why: str,
              mode: str = "move", merge: bool = False, user_id: Optional[int] = None) -> dict:
    """Re-point one end of a BT–CC, CC–BP or BP–DC link to another node of the same level.

    mode "move" changes the link; "copy" leaves it and creates a copy at the new place. If a link
    already exists at the new place the operation is refused, unless ``merge``: the moved link is
    then dropped and the existing one kept (marked to review). Scores travel with the link, which
    is marked to review. The caller commits."""
    why = (why or "").strip()
    if not why:
        raise ValueError("Say why the link is moved")
    if end not in ("source", "target") or mode not in MOVE_MODES:
        raise ValueError("Unknown move")
    edge = db.query(ProjectEdge).filter(ProjectEdge.id == int(edge_id), ProjectEdge.project_id == project_id).first()
    if edge is None or edge.matrix_type not in ("IMP", "ICT"):
        raise ValueError("Unknown link")
    moving_t, moving_id = (edge.source_type, edge.source_id) if end == "source" else (edge.target_type, edge.target_id)
    if moving_t != PN:
        raise ValueError("The data capability end of a link is not moved: move its business process end")
    old = _node(db, project_id, moving_id)
    new = _node(db, project_id, to_id, level=old.level)
    if new.id == old.id:
        raise ValueError("The link is already there")
    other_t, other_id = (edge.target_type, edge.target_id) if end == "source" else (edge.source_type, edge.source_id)
    st, sid, tt, tid = (PN, str(new.id), other_t, other_id) if end == "source" else (other_t, other_id, PN, str(new.id))
    existing = _find(db, project_id, st, sid, tt, tid)
    now = utcnow()
    reason = f"{MOVE_REASON}:{new.id}"
    if existing is not None and not merge:
        raise ValueError("A link already exists there: merge it, or choose another element")
    if existing is not None:
        result = existing
        applied = "merge"
        if mode == "move":
            delete_object(db, edge)      # the period snapshots of its score keep living
    elif mode == "copy":
        result = ProjectEdge(project_id=project_id, source_type=st, source_id=sid, target_type=tt, target_id=tid,
                             matrix_type=edge.matrix_type, created_by=user_id)
        for f in ("impact", "impact_note", "current_level", "current_note", "target_level", "target_note",
                  "fulfillment", "fulfillment_note", "score_source"):
            setattr(result, f, getattr(edge, f))
        db.add(result)
        applied = "copy"
    else:
        result = edge
        if end == "source":
            edge.source_id = str(new.id)
        else:
            edge.target_id = str(new.id)
        applied = "move"
    result.stale, result.stale_since, result.stale_reason = True, now, reason
    result.updated_by = user_id
    db.flush()
    log = EdgeMove(project_id=project_id, edge_id=result.id, matrix_type=result.matrix_type, end=end,
                   mode=applied, from_type=PN, from_id=str(old.id), to_type=PN, to_id=str(new.id),
                   other_type=other_t, other_id=str(other_id), why=why, moved_by=user_id, moved_at=now)
    db.add(log)
    return {"edge": result, "mode": applied, "log": log}


def split_dummy(db: Session, project_id: int, dummy_id, assignments: list, *, why: str,
                user_id: Optional[int] = None) -> int:
    """Distribute the DC links of a dummy BP over real BPs.
    assignments: [(edge_id, to_bp_id, mode)], mode move | copy. The caller commits."""
    dummy = _node(db, project_id, dummy_id, level=BP)
    if not dummy.is_dummy:
        raise ValueError("Only a dummy is split")
    n = 0
    for edge_id, to_id, mode in assignments:
        if not to_id:
            continue
        e = db.query(ProjectEdge).filter(ProjectEdge.id == int(edge_id), ProjectEdge.project_id == project_id).first()
        if e is None or e.source_id != str(dummy.id) or e.target_type != DN:
            raise ValueError("This link does not belong to the dummy")
        move_edge(db, project_id, e.id, end="source", to_id=to_id, why=why, mode=mode or "move", user_id=user_id)
        n += 1
    return n


def confirm_scores(db: Session, project_id: int, edge_id) -> None:
    e = db.query(ProjectEdge).filter(ProjectEdge.id == int(edge_id), ProjectEdge.project_id == project_id).first()
    if e is None:
        raise ValueError("Unknown link")
    e.stale, e.stale_since, e.stale_reason = False, None, None


# ── dummy lifecycle ──────────────────────────────────────────────────────────

def promote(db: Session, project_id: int, node_id, name: Optional[str] = None) -> ProjectNode:
    """The dummy now describes a real CC / BP: keep it, as a normal node."""
    node = _node(db, project_id, node_id)
    if not node.is_dummy:
        raise ValueError("This element is not a dummy")
    node.is_dummy = False
    if (name or "").strip():
        node.name = name.strip()[:500]
    return node


def delete_node_edges(db: Session, project_id: int, node_id) -> int:
    """Remove every matrix link of a project node (used when the node is deleted)."""
    nid = str(node_id)
    rows = db.query(ProjectEdge).filter(
        ProjectEdge.project_id == project_id,
        or_((ProjectEdge.source_type == PN) & (ProjectEdge.source_id == nid),
            (ProjectEdge.target_type == PN) & (ProjectEdge.target_id == nid))).all()
    for e in rows:
        delete_object(db, e)
    return len(rows)


def dissolve(db: Session, project_id: int, node_id) -> str:
    """Delete an empty dummy (no downward link left) and its upward link. The caller commits."""
    node = _node(db, project_id, node_id)
    if not node.is_dummy:
        raise ValueError("This element is not a dummy")
    if links(db, project_id, node)["down"]:
        raise ValueError("Move its links first: a dummy is dissolved once empty")
    name = node.name
    delete_node_edges(db, project_id, node.id)
    for child in db.query(ProjectNode).filter(ProjectNode.parent_id == node.id).all():
        child.parent_id = node.parent_id
    db.flush()
    delete_object(db, node)
    return name


# ── overview ─────────────────────────────────────────────────────────────────

def overview(db: Session, project_id: int) -> dict:
    """Dummies, modelling debt, redundancies, refinement proposals and moved links to review."""
    nodes = db.query(ProjectNode).filter(ProjectNode.project_id == project_id,
                                         ProjectNode.level.in_((BT, CC, BP))).all()
    by_id = {str(n.id): n for n in nodes}
    levels = {k: n.level for k, n in by_id.items()}
    parents: dict = {}      # child id -> set of parent ids (BT for a CC, CC for a BP)
    children: dict = {}     # parent id -> set of child ids
    dc_of_bp: dict = {}     # BP id -> list of BP→DC edges
    for e in _edges(db, project_id):
        src, tgt = _ends(e, levels)
        if (src, tgt) in ((BT, CC), (CC, BP)):
            parents.setdefault(e.target_id, set()).add(e.source_id)
            children.setdefault(e.source_id, set()).add(e.target_id)
        elif (src, tgt) == (BP, "dc"):
            dc_of_bp.setdefault(e.source_id, []).append(e)
    dc_ids = {e.target_id for lst in dc_of_bp.values() for e in lst}
    dc_names = {i: n for i, n in db.query(DOMNode.id, DOMNode.label_en).filter(DOMNode.id.in_(dc_ids))} if dc_ids else {}

    def dcs_below(nid: str) -> set:
        n = by_id.get(nid)
        if n is None:
            return set()
        if n.level == BP:
            return {e.target_id for e in dc_of_bp.get(nid, [])}
        return set().union(*(dcs_below(c) for c in children.get(nid, ())))

    dummies = []
    for n in sorted((n for n in nodes if n.is_dummy), key=lambda n: (n.level, n.name)):
        k = str(n.id)
        ups = [by_id[p] for p in parents.get(k, ()) if p in by_id]
        siblings = []
        if n.level == BP:
            for cc in parents.get(k, ()):
                siblings += [by_id[c] for c in children.get(cc, ()) if c in by_id and c != k
                             and by_id[c].level == BP and not by_id[c].is_dummy]
        dummies.append({"node": n, "parents": ups, "dcs": sorted(dcs_below(k)),
                        "dc_links": dc_of_bp.get(k, []) if n.level == BP else [],
                        "children": [by_id[c] for c in children.get(k, ()) if c in by_id],
                        "real_siblings": sorted(set(siblings), key=lambda x: x.name)})
    debt = []
    for n in sorted((n for n in nodes if n.level in (BT, CC) and not n.is_dummy), key=lambda n: (n.level, n.name)):
        k = str(n.id)
        through = set()
        for c in children.get(k, ()):
            cn = by_id.get(c)
            if cn is not None and cn.is_dummy:
                through |= dcs_below(c)
            elif cn is not None and n.level == BT:
                for b in children.get(c, ()):
                    if by_id.get(b) is not None and by_id[b].is_dummy:
                        through |= dcs_below(b)
        if through:
            debt.append({"node": n, "dcs": sorted(through)})
    redundant = []
    for n in nodes:
        if n.level != CC:
            continue
        kids = [by_id[c] for c in children.get(str(n.id), ()) if c in by_id and by_id[c].level == BP]
        via_dummy = {d for b in kids if b.is_dummy for d in dcs_below(str(b.id))}
        via_real = {d for b in kids if not b.is_dummy for d in dcs_below(str(b.id))}
        for d in sorted(via_dummy & via_real):
            redundant.append({"cc": n, "dc": d})
    moved = db.query(ProjectEdge).filter(ProjectEdge.project_id == project_id, ProjectEdge.stale.is_(True),
                                         ProjectEdge.stale_reason.like(MOVE_REASON + ":%")).order_by(ProjectEdge.id).all()
    return {"dummies": dummies, "debt": debt, "redundant": redundant, "moved": moved,
            "dc_names": dc_names, "names": {k: n.name for k, n in by_id.items()}, "levels": levels}


# ── reverse navigation: which BPs rely on each DC ────────────────────────────

IMPACT_RANK = {"critical": 4, "highly_significant": 3, "significant": 2, "some_value": 1, "no_value": 0}


def dc_bp_usage(db: Session, project_id: int) -> dict:
    """BP → DC links read from the DC side: one group per DC (linked, or activated without a link),
    its BPs sorted by the impact of the link, with the CCs above each BP and the dummy flags."""
    from core.models import DOMActivation
    nodes = db.query(ProjectNode).filter(ProjectNode.project_id == project_id,
                                         ProjectNode.level.in_((CC, BP))).all()
    by_id = {str(n.id): n for n in nodes}
    ccs_of_bp: dict = {}
    links_of_dc: dict = {}
    for e in _edges(db, project_id):
        if e.matrix_type != "ICT" or e.source_type != PN:
            continue
        src = by_id.get(e.source_id)
        if src is None:
            continue
        if e.target_type == PN and src.level == CC and e.target_id in by_id:
            ccs_of_bp.setdefault(e.target_id, []).append(src)
        elif e.target_type == DN and src.level == BP:
            links_of_dc.setdefault(e.target_id, []).append(e)
    active = {a.dom_node_id for a in db.query(DOMActivation).filter(
        DOMActivation.project_id == project_id, DOMActivation.active.is_(True))}
    dom = {n.id: n for n in db.query(DOMNode).filter(DOMNode.level.in_(
        ("macro_process", "l2_capability", "l3_sub_capability"))).all()}

    def macro_of(dc_id: str):
        n = dom.get(dc_id)
        while n is not None and n.level != "macro_process":
            n = dom.get(n.parent_id)
        return n

    groups = []
    for dc_id in set(links_of_dc) | {a for a in active if a in dom and dom[a].level == "l2_capability"}:
        n = dom.get(dc_id)
        if n is None:
            continue
        macro = macro_of(dc_id)
        links = []
        for e in links_of_dc.get(dc_id, []):
            bp = by_id[e.source_id]
            ccs = sorted(ccs_of_bp.get(e.source_id, []), key=lambda c: c.name)
            links.append({"edge": e, "bp": bp, "rank": IMPACT_RANK.get(e.impact, -1), "ccs": ccs,
                          "coarse": ("cc" if any(c.is_dummy for c in ccs) else "bp") if bp.is_dummy else None})
        links.sort(key=lambda x: (-x["rank"], x["bp"].name.lower()))
        counts = {k: sum(1 for x in links if x["edge"].impact == k) for k in IMPACT_RANK}
        counts["unscored"] = sum(1 for x in links if x["rank"] < 0)
        groups.append({
            "dc_id": dc_id, "label": n.label_en, "level": "L3" if n.level == "l3_sub_capability" else "L2",
            "parent_label": dom[n.parent_id].label_en if n.level == "l3_sub_capability" and n.parent_id in dom else None,
            "macro_id": macro.id if macro else "", "macro_label": macro.label_en if macro else "",
            "links": links, "counts": counts, "max_rank": max((x["rank"] for x in links), default=-2),
            "n_dummy": sum(1 for x in links if x["bp"].is_dummy), "active": dc_id in active,
        })
    groups.sort(key=lambda g: (-g["max_rank"], -len(g["links"]), g["dc_id"]))
    macros = sorted({(g["macro_id"], g["macro_label"]) for g in groups if g["macro_id"]})
    return {"groups": groups, "macros": macros,
            "n_links": sum(len(g["links"]) for g in groups),
            "n_without": sum(1 for g in groups if not g["links"])}
