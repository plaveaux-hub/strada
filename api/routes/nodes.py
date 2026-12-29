"""Routes for managing project nodes (BT, CC, BP, Realization) — with hierarchy, history and rollback."""

import logging
from fastapi import APIRouter, Depends, Request, Form
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from sqlalchemy.orm import Session
from typing import Optional

from core.api_helpers import body_rows
from core.database import get_db
from core.models import Project, ProjectNode, NodeHistory, DocumentPassage, ProjectDocument, DOMActivation, DOMNode, ProjectEdge, User
from core.auth import get_current_user, get_project_role, log_action, get_user_scope, check_node_write
from core.ai_json import safe_json_field
import json

router = APIRouter(prefix="/projects/{project_id}/nodes", tags=["nodes"])
logger = logging.getLogger("strada.nodes")

from core.constants import LEVEL_LABELS, LEVEL_SINGULAR, LEVEL_SHORT
from core.errors import LLMBackendUnavailable
from core.api_helpers import get_api_key


def build_tree_flat(db, project_id, level):
    all_nodes = (
        db.query(ProjectNode)
        .filter(ProjectNode.project_id == project_id, ProjectNode.level == level)
        .order_by(ProjectNode.sort_order, ProjectNode.id)
        .all()
    )
    children_map = {}
    for n in all_nodes:
        children_map.setdefault(n.parent_id, []).append(n)

    result = []
    def walk(pid, depth):
        for node in children_map.get(pid, []):
            node._depth = depth
            result.append(node)
            walk(node.id, depth + 1)
    walk(None, 0)

    found = {n.id for n in result}
    for n in all_nodes:
        if n.id not in found:
            n._depth = 0
            result.append(n)
    return result


def _next_version(db, node_id):
    last = (
        db.query(NodeHistory.version)
        .filter(NodeHistory.node_id == node_id)
        .order_by(NodeHistory.version.desc())
        .first()
    )
    return (last[0] + 1) if last else 1


def _snapshot(db, node, change_type, changed_by, change_reason="", before: dict | None = None):
    """
    Create an immutable NodeHistory record.
    If `before` dict is provided (field→old_value), compute diff_json
    containing only changed fields as {field: [old, new]}.
    """
    import json as _json

    diff_json = None
    if before:
        _tracked = ("name", "description", "status", "parent_id")
        diff = {}
        for field in _tracked:
            old_val = before.get(field)
            new_val = getattr(node, field, None)
            if old_val != new_val:
                diff[field] = [
                    str(old_val)[:500] if old_val is not None else None,
                    str(new_val)[:500] if new_val is not None else None,
                ]
        if diff:
            diff_json = _json.dumps(diff, ensure_ascii=False)

    h = NodeHistory(
        node_id      = node.id,
        project_id   = node.project_id,
        version      = _next_version(db, node.id),
        name         = node.name,
        description  = node.description,
        parent_id    = node.parent_id,
        status       = node.status,
        change_type  = change_type,
        change_reason= change_reason,
        changed_by   = changed_by,
        diff_json    = diff_json,
    )
    db.add(h)
    return h


# ── List ──────────────────────────────────────

def _chain_links(edges) -> tuple:
    """(children of a BT or CC, DCs of a BP, realizations of a DC) from the matrix cells. A cell scored "no value"
    is an answer to the question, not a link."""
    children_of, dc_of_bp, re_of_dc = {}, {}, {}
    for e in edges:
        if e.impact == "no_value":
            continue
        kinds = (e.source_type, e.target_type)
        try:
            if kinds == ("project_node", "project_node"):          # BT→CC, CC→BP
                children_of.setdefault(int(e.source_id), set()).add(int(e.target_id))
            elif kinds == ("project_node", "dom_node"):            # BP→DC: a DOM id is not a number
                dc_of_bp.setdefault(int(e.source_id), set()).add(e.target_id)
            elif kinds == ("dom_node", "project_node"):            # DC→RE
                re_of_dc.setdefault(str(e.source_id), set()).add(int(e.target_id))
        except (ValueError, TypeError):
            continue
    return children_of, dc_of_bp, re_of_dc


@router.get("/roadmap", response_class=HTMLResponse)
def roadmap_view(request: Request, project_id: int, db: Session = Depends(get_db)):
    """Gantt-style roadmap view — hierarchical BT→CC→BP→DC→RE."""
    user = get_current_user(request, db)
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        return HTMLResponse("Project not found", status_code=404)


    # Load all nodes keyed by id
    all_nodes = {
        n.id: n
        for n in db.query(ProjectNode)
        .filter(ProjectNode.project_id == project_id)
        .order_by(ProjectNode.sort_order, ProjectNode.id)
        .all()
    }

    # Load all edges for this project (all source/target type combos)
    edges = db.query(ProjectEdge).filter(
        ProjectEdge.project_id == project_id,
    ).all()

    children_of, dc_of_bp, re_of_dc = _chain_links(edges)

    # Nodes by level
    def nodes_for_level(level):
        return [n for n in all_nodes.values() if n.level == level]

    bt_nodes = nodes_for_level("business_target")
    cc_nodes = {n.id: n for n in nodes_for_level("critical_capability")}
    bp_nodes = {n.id: n for n in nodes_for_level("business_process")}
    re_nodes = {n.id: n for n in nodes_for_level("realization")}

    # Load DOMNodes active in this project (via DOMActivation join)
    activated_dom_ids = {
        a.dom_node_id
        for a in db.query(DOMActivation)
        .filter(DOMActivation.project_id == project_id)
        .all()
    }
    all_dom_nodes = {
        str(n.id): n
        for n in db.query(DOMNode).all()
        if n.id in activated_dom_ids
    }
    # Also include dom_nodes referenced by actual edges (even if not in activations)
    dom_ids_in_edges = set()
    for e in edges:
        if e.source_type == "dom_node":
            dom_ids_in_edges.add(e.source_id)
        if e.target_type == "dom_node":
            dom_ids_in_edges.add(e.target_id)
    extra_dom_nodes = {
        str(n.id): n
        for n in db.query(DOMNode).all()
        if n.id in dom_ids_in_edges and str(n.id) not in all_dom_nodes
    }
    all_dom_nodes.update(extra_dom_nodes)

    # Build hierarchical rows list
    # Each row: {"node": ProjectNode|DOMNode, "level": str, "depth": int, "linked": bool}
    rows = []
    linked_cc = set(); linked_bp = set(); linked_dc = set(); linked_re = set()

    bt_has_children = any(bt.id in children_of for bt in bt_nodes)
    cc_has_children = any(cc_id in children_of for cc_id in cc_nodes)

    # A node is unfolded once, where it first appears; elsewhere it is a line that says so. Written in full under
    # each parent, 44 targets gave 37,000 lines and a page the browser needed a minute to draw.
    def _bp_subtree(bp, depth):
        again = bp.id in linked_bp
        linked_bp.add(bp.id)
        rows.append({"node": bp, "level": "business_process", "depth": depth, "linked": True, "again": again})
        if again:
            return
        for dom_id in sorted(dc_of_bp.get(bp.id, set())):
            dom_node = all_dom_nodes.get(str(dom_id))
            if not dom_node: continue
            again = str(dom_id) in linked_dc
            linked_dc.add(str(dom_id))
            rows.append({"node": dom_node, "level": "data_capability", "depth": depth+1,
                         "linked": True, "is_dom": True, "again": again})
            if again: continue
            for re in sorted(
                [re_nodes[rid] for rid in re_of_dc.get(str(dom_id), set()) if rid in re_nodes],
                key=lambda n: (n.sort_order, n.id)
            ):
                linked_re.add(re.id)
                rows.append({"node": re, "level": "realization", "depth": depth+2, "linked": True})

    def _cc_subtree(cc, depth):
        again = cc.id in linked_cc
        linked_cc.add(cc.id)
        rows.append({"node": cc, "level": "critical_capability", "depth": depth, "linked": True, "again": again})
        if again:
            return
        for bp in sorted(
            [bp_nodes[cid] for cid in children_of.get(cc.id, set()) if cid in bp_nodes],
            key=lambda n: (n.sort_order, n.id)
        ):
            _bp_subtree(bp, depth+1)

    if bt_has_children:
        # Full hierarchy BT → CC → BP → DC → RE
        for bt in bt_nodes:
            rows.append({"node": bt, "level": "business_target", "depth": 0, "linked": True})
            for cc in sorted(
                [cc_nodes[cid] for cid in children_of.get(bt.id, set()) if cid in cc_nodes],
                key=lambda n: (n.sort_order, n.id)
            ):
                _cc_subtree(cc, 1)
    elif cc_has_children:
        # Partial hierarchy: BT flat, then CC → BP → DC → RE
        for bt in bt_nodes:
            rows.append({"node": bt, "level": "business_target", "depth": 0, "linked": False})
        if bt_nodes:
            rows.append({"node": None, "level": "critical_capability", "depth": 0,
                         "linked": False, "separator": True,
                         "label": "— Critical Capabilities (score BT→CC matrix to link) —"})
        for cc in sorted(cc_nodes.values(), key=lambda n: (n.sort_order, n.id)):
            _cc_subtree(cc, 0)
    else:
        # No edges at all — flat display per level
        for bt in bt_nodes:
            rows.append({"node": bt, "level": "business_target", "depth": 0, "linked": False})
        for cc in sorted(cc_nodes.values(), key=lambda n: (n.sort_order, n.id)):
            rows.append({"node": cc, "level": "critical_capability", "depth": 0, "linked": False})
            linked_cc.add(cc.id)
        for bp in sorted(bp_nodes.values(), key=lambda n: (n.sort_order, n.id)):
            rows.append({"node": bp, "level": "business_process", "depth": 0, "linked": False})
            linked_bp.add(bp.id)

    # Unlinked nodes (wildcard groups) — append at end per level
    for level_name, node_map, linked_set, depth in [
        ("critical_capability", cc_nodes, linked_cc, 1),
        ("business_process",    bp_nodes, linked_bp, 2),
        ("data_capability",     all_dom_nodes, linked_dc, 3),
        ("realization",         re_nodes, linked_re, 4),
    ]:
        unlinked = sorted(
            [n for nid, n in node_map.items() if str(nid) not in {str(x) for x in linked_set}],
            key=lambda n: (getattr(n, 'sort_order', 0), n.id)
        )
        if unlinked:
            rows.append({"node": None, "level": level_name, "depth": depth - 1,
                         "linked": False, "separator": True,
                         "label": f"— Unlinked {LEVEL_LABELS.get(level_name, level_name)} —"})
            is_dc = level_name == "data_capability"
            for n in unlinked:
                rows.append({"node": n, "level": level_name, "depth": depth, "linked": False,
                             "is_dom": is_dc})

    # Realizations: their dates live in their plan (REPlan), as in the realization detail
    from core.models import REPlan
    from packages.matrices.services.re_plan_service import bar_months
    plans = {p.re_node_id: p for p in db.query(REPlan).filter(REPlan.project_id == project_id).all()}

    # Timeline span — only ProjectNodes have roadmap fields (DOMNodes don't)
    all_periods = []
    for r in rows:
        if r.get("node") and r.get("level") == "realization":
            all_periods += [m[:4] for m in bar_months(plans.get(r["node"].id)) if m]
            continue
        if r.get("node") and r.get("level") != "data_capability":
            n = r["node"]
            if getattr(n, "roadmap_start", None):
                all_periods.append(n.roadmap_start[:4])
            if getattr(n, "roadmap_end", None):
                all_periods.append(n.roadmap_end[:4])

    year_min = int(min(all_periods)) if all_periods else 2025
    year_max = int(max(all_periods)) if all_periods else 2028
    year_min = min(year_min, 2025)
    year_max = max(year_max, year_min + 3)
    years = list(range(year_min, year_max + 1))

    # Count how many levels are actually linked
    has_hierarchy = bt_has_children or cc_has_children

    # JSON-ready row list for the client (built server-side to avoid Jinja
    # control flow inside the <script> block).
    rm_rows_json = []
    for row in rows:
        if row.get("separator"):
            rm_rows_json.append({
                "separator": True,
                "label": row.get("label"),
                "depth": row.get("depth"),
            })
            continue
        node = row.get("node")
        if not node:
            continue
        is_dom = bool(row.get("is_dom"))
        if is_dom:
            rm_rows_json.append({
                "id": node.id, "level": row.get("level"), "depth": row.get("depth"),
                "name": getattr(node, "label_en", None),
                "linked": row.get("linked", False), "again": row.get("again", False),
                "status": None, "start": None, "end": None, "notes": None,
                "isDom": True,
            })
        elif row.get("level") == "realization":
            plan = plans.get(node.id)
            bs, be = bar_months(plan)
            rm_rows_json.append({
                "id": node.id, "level": row.get("level"), "depth": row.get("depth"),
                "name": getattr(node, "name", None),
                "linked": row.get("linked", False), "again": row.get("again", False),
                "status": getattr(node, "roadmap_status", None),
                "start": (plan.forecast_start_label or plan.baseline_start_label) if plan else None,
                "end": (plan.forecast_end_label or plan.baseline_end_label) if plan else None,
                "barStart": bs, "barEnd": be,
                "grain": plan.grain if plan else None,
                "lifecycle": plan.lifecycle if plan else None,
                "planned": bool(plan and (bs or be)),
                "notes": getattr(node, "roadmap_notes", None),
                "isDom": False, "isRe": True,
            })
        else:
            rm_rows_json.append({
                "id": node.id, "level": row.get("level"), "depth": row.get("depth"),
                "name": getattr(node, "name", None),
                "linked": row.get("linked", False), "again": row.get("again", False),
                "status": getattr(node, "roadmap_status", None),
                "start": getattr(node, "roadmap_start", None),
                "end": getattr(node, "roadmap_end", None),
                "notes": getattr(node, "roadmap_notes", None),
                "isDom": False,
            })

    from core.auth import get_sidebar_context
    ctx = get_sidebar_context(db, project_id)
    ctx.update({
        "request": request,
        "rows": rows,
        "rm_rows_json": rm_rows_json,
        "years": years,
        "roadmap_statuses": ROADMAP_STATUSES,
        "level_labels": LEVEL_LABELS,
        "current_user": user,
        "has_hierarchy": has_hierarchy,
        "data_context": "re",
        "all_users":         db.query(User).filter(User.active == True).order_by(User.display_name).all(),
    })
    _upr = get_project_role(db, user, project_id)
    return request.app.state.templates.TemplateResponse(request, "nodes/roadmap.html", ctx)


@router.get("/{level}", response_class=HTMLResponse)
def list_nodes(request: Request, project_id: int, level: str, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project or level not in LEVEL_LABELS:
        return HTMLResponse("Not found", status_code=404)

    nodes = build_tree_flat(db, project_id, level)

    from core.auth import get_sidebar_context
    from packages.collection_runs.services.collection_run_service import (
        list_runs as _list_runs, get_active_run as _get_active_run
    )
    collection_runs = _list_runs(db, project_id=project_id)
    active_run = _get_active_run(db, project_id=project_id)

    # Period filter from query param
    period_filter = request.query_params.get("period")
    if period_filter:
        nodes = [n for n in nodes if getattr(n, "period_label", None) == period_filter]

    ctx = get_sidebar_context(db, project_id)
    ctx.update({
        "request":         request,
        "level":           level,
        "level_label":     LEVEL_LABELS[level],
        "level_singular":  LEVEL_SINGULAR[level],
        "level_short":     LEVEL_SHORT.get(level, ""),
        "nodes":           nodes,
        "all_nodes":       nodes,
        "current_user":    user,
        "collection_runs": collection_runs,
        "active_run":      active_run,
        "period_filter":   period_filter,
        "data_context":    {"business_target":"bt","critical_capability":"cc","business_process":"bp","realization":"re","business_unit":"org"}.get(level, "dash"),
    
        "user_project_role": get_project_role(db, user, project_id),
        "is_writer":         get_project_role(db, user, project_id) in ("admin", "analyst") or getattr(user, "role", "") == "admin",
        "all_users":         db.query(User).filter(User.active == True).order_by(User.display_name).all(),
    })
    return request.app.state.templates.TemplateResponse(request, "nodes/list.html", ctx)


# ── Detail page ───────────────────────────────

@router.get("/{level}/{node_id}", response_class=HTMLResponse)
def node_detail(
    request: Request, project_id: int, level: str, node_id: int,
    tab: str = "detail", db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    project = db.query(Project).filter(Project.id == project_id).first()
    node = db.query(ProjectNode).filter(
        ProjectNode.id == node_id, ProjectNode.project_id == project_id
    ).first()
    if not project or not node:
        return HTMLResponse("Not found", status_code=404)

    siblings = (
        db.query(ProjectNode)
        .filter(
            ProjectNode.project_id == project_id,
            ProjectNode.level == level,
            ProjectNode.id != node_id,
        )
        .order_by(ProjectNode.sort_order, ProjectNode.name)
        .all()
    )

    history = (
        db.query(NodeHistory)
        .filter(NodeHistory.node_id == node_id)
        .order_by(NodeHistory.version.desc())
        .all()
    )

    parent_name = None
    if node.parent_id:
        p = db.query(ProjectNode).filter(ProjectNode.id == node.parent_id).first()
        parent_name = p.name if p else None

    from core.auth import get_sidebar_context
    ctx = get_sidebar_context(db, project_id)
    ctx.update({
        "request": request,
        "node": node,
        "level": level,
        "level_label": LEVEL_LABELS.get(level, level),
        "level_singular": LEVEL_SINGULAR.get(level, level),
        "level_short": LEVEL_SHORT.get(level, ""),
        "siblings": siblings,
        "history": history,
        "parent_name": parent_name,
        "active_tab": tab,
        "current_user": user,
        "data_context": {"business_target":"bt","critical_capability":"cc","business_process":"bp","realization":"re","business_unit":"org"}.get(node.level if node else "bt", "dash"),
        "user_project_role": get_project_role(db, user, project_id),
        "role":              get_project_role(db, user, project_id),
        "is_writer":         get_project_role(db, user, project_id) in ("admin", "analyst") or getattr(user, "role", "") == "admin",
    })
    if node.level in ("business_target", "critical_capability", "business_process"):
        # F-07: the node's matrix links, movable on the fly
        from packages.matrices.services import structure_service as structure
        ps = structure.links(db, project_id, node)
        up_level = {"critical_capability": "business_target", "business_process": "critical_capability"}.get(node.level)
        ctx["ps_links"] = ps
        ctx["ps_up_candidates"] = structure.move_candidates(db, project_id, up_level) if up_level else []
        ctx["ps_down_candidates"] = structure.move_candidates(db, project_id, node.level, exclude=node.id)
        ctx["ps_moves"] = structure.move_history(db, project_id, node_id=node.id, limit=10)
    if node.level in ASSESSED_LEVELS:
        from packages.matrices.services.re_actor_service import candidates
        ctx["carried_by_candidates"] = candidates(db, project_id)
        ctx["carried_by_value"] = (
            f"stakeholder:{node.carried_by_stakeholder_id}" if node.carried_by_stakeholder_id
            else f"user:{node.carried_by_user_id}" if node.carried_by_user_id else ""
        )
    if node.level == "realization":
        from packages.documents.services.rupture_service import ruptures_for
        ctx["re_ruptures"] = ruptures_for(db, project_id, re_node_id=node.id)
        from packages.matrices.services import re_plan_service
        ctx["re_plan_transitions"] = {k: list(v) for k, v in re_plan_service.TRANSITIONS.items()}
        ctx["re_dom_options"] = [
            {"id": n.id, "label": n.label_en, "level": n.level}
            for n in db.query(DOMNode).filter(DOMNode.level.in_(("macro_process", "l2_capability", "l3_sub_capability")))
            .order_by(DOMNode.sort_order, DOMNode.id).all()
        ]
    return request.app.state.templates.TemplateResponse(request, "nodes/detail.html", ctx)


# ── Update (from detail page) ─────────────────

ASSESSED_LEVELS = ("business_target", "critical_capability", "business_process")
NODE_LEVEL_VALUES = ("leading", "on_par", "basic")


def _carried_by(db: Session, project_id: int, value: str) -> tuple:
    """Parse "stakeholder:<id>" / "user:<id>" / "" into (stakeholder_id, user_id), checking that the
    person belongs to the project."""
    value = (value or "").strip()
    if not value:
        return None, None
    kind, _, raw = value.partition(":")
    if not raw.isdigit():
        raise ValueError(f"Invalid carried_by: {value}")
    pid = int(raw)
    if kind == "stakeholder":
        from core.models import Stakeholder
        if not db.query(Stakeholder).filter(Stakeholder.id == pid, Stakeholder.project_id == project_id).first():
            raise ValueError("Unknown stakeholder for this project")
        return pid, None
    if kind == "user":
        from core.models import ProjectMember
        if not db.query(ProjectMember).filter(ProjectMember.user_id == pid,
                                              ProjectMember.project_id == project_id).first():
            raise ValueError("This user is not a member of the project")
        return None, pid
    raise ValueError(f"Invalid carried_by: {value}")

@router.post("/{level}/{node_id}/update")
def update_node(
    request: Request, project_id: int, level: str, node_id: int,
    name: str = Form(...),
    description: str = Form(""),
    parent_id: Optional[str] = Form(None),
    status: Optional[str] = Form(None),
    change_reason: str = Form(""),
    version_tag: str = Form(""),
    assessment_form: str = Form(""),          # "1" when the form carries the fields below
    current_level: str = Form(""),
    current_note: str = Form(""),
    target_level: str = Form(""),
    target_note: str = Form(""),
    carried_by: str = Form(""),
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    scope = get_user_scope(db, user, project_id)
    if check_node_write(scope, str(node_id)) == "view":
        return HTMLResponse("Forbidden — insufficient scope", status_code=403)

    node = db.query(ProjectNode).filter(
        ProjectNode.id == node_id, ProjectNode.project_id == project_id
    ).first()
    if not node:
        return RedirectResponse(url=f"/projects/{project_id}/nodes/{level}", status_code=303)

    pid = int(parent_id) if parent_id and parent_id.strip() else None
    if pid == node_id:
        pid = node.parent_id

    # Capture before-values for drift detection
    _before = {
        "name":        node.name,
        "description": node.description,
        "status":      node.status,
    }

    old_name = node.name
    node.name = name.strip()
    node.description = description
    node.parent_id = pid
    if status and status in ("draft", "validated", "archived"):
        node.status = status
    # version_tag (m076)
    vtag = (version_tag or "").strip()
    if vtag:
        node.version_tag = vtag[:30]

    # Assessment of a BT / CC / BP: who carries it, where the organisation stands today, the level
    # wanted for the future, and why. Only applied when the form carries the fields (the detail
    # page does, with assessment_form=1); an empty value clears the field.
    assessed = level in ASSESSED_LEVELS and assessment_form == "1"
    if assessed:
        for attr, value in (("current_level", current_level), ("target_level", target_level)):
            value = (value or "").strip() or None
            if value is not None and value not in NODE_LEVEL_VALUES:
                return HTMLResponse(f"Invalid {attr}: {value}", status_code=400)
            setattr(node, attr, value)
        node.current_note = (current_note or "").strip() or None
        node.target_note = (target_note or "").strip() or None

    # "Carried by": "stakeholder:<id>", "user:<id>" or ""
    if assessed:
        try:
            node.carried_by_stakeholder_id, node.carried_by_user_id = _carried_by(db, project_id, carried_by)
        except ValueError as exc:
            return HTMLResponse(str(exc), status_code=400)

    analyst = user.display_name or user.username
    _snapshot(db, node, "updated", analyst, change_reason or f"Updated by {analyst}",
              before=_before)
    log_action(db, user, "updated",
               f"Updated {LEVEL_SINGULAR.get(level, level)} '{old_name}' → '{node.name}'",
               entity_type="node", entity_id=str(node_id), project_id=project_id)
    db.commit()

    # Catalogue drift detection — after commit
    try:
        from packages.decisions.services.catalogue_drift_service import detect_and_apply
        _after = {"name": node.name, "description": node.description, "status": node.status}
        _changed = {f: (_before[f], _after[f]) for f in _before if _before[f] != _after[f]}
        if _changed:
            detect_and_apply(
                db,
                node_id           = node_id,
                project_id        = project_id,
                changed_fields    = _changed,
                changed_by_user_id= user.id,
            )
            db.commit()
    except Exception as _drift_exc:
        logger.warning("catalogue_drift hook failed for node %d: %s", node_id, _drift_exc)

    return RedirectResponse(
        url=f"/projects/{project_id}/nodes/{level}/{node_id}?tab=detail", status_code=303
    )


# ── Rollback ──────────────────────────────────

@router.post("/{level}/{node_id}/rollback/{version}")
def rollback_node(
    request: Request, project_id: int, level: str, node_id: int, version: int,
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    scope = get_user_scope(db, user, project_id)
    if check_node_write(scope, str(node_id)) == "view":
        return HTMLResponse("Forbidden — insufficient scope", status_code=403)

    node = db.query(ProjectNode).filter(
        ProjectNode.id == node_id, ProjectNode.project_id == project_id
    ).first()
    target = db.query(NodeHistory).filter(
        NodeHistory.node_id == node_id, NodeHistory.version == version
    ).first()

    if not node or not target:
        return HTMLResponse("Not found", status_code=404)

    current_name = node.name
    node.name = target.name
    node.description = target.description
    node.parent_id = target.parent_id
    node.status = target.status

    analyst = user.display_name or user.username
    _snapshot(db, node, "rollback", analyst,
              f"Rolled back to v{version} ('{target.name}') by {analyst}")
    log_action(db, user, "updated",
               f"Rolled back {LEVEL_SINGULAR.get(level, level)} '{current_name}' to v{version}",
               entity_type="node", entity_id=str(node_id), project_id=project_id)
    db.commit()
    return RedirectResponse(
        url=f"/projects/{project_id}/nodes/{level}/{node_id}?tab=history", status_code=303
    )


# ── Add (list quick-add) ──────────────────────

@router.post("/{level}/add")
def add_node(
    request: Request, project_id: int, level: str,
    name: str = Form(...), description: str = Form(""),
    parent_id: Optional[str] = Form(None), db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    # node add is project-level write — require analyst or admin role
    from core.auth import get_project_role as _gpr
    if _gpr(db, user, project_id) not in ("admin", "analyst"):
        return JSONResponse({"error": "Insufficient permissions"}, status_code=403)

    pid = int(parent_id) if parent_id and parent_id.strip() else None

    max_order = (
        db.query(ProjectNode.sort_order)
        .filter(ProjectNode.project_id == project_id, ProjectNode.level == level)
        .order_by(ProjectNode.sort_order.desc())
        .first()
    )
    next_order = (max_order[0] + 1) if max_order else 1

    node = ProjectNode(
        project_id=project_id, level=level, parent_id=pid,
        name=name, description=description, sort_order=next_order,
    )
    db.add(node)
    db.flush()

    analyst = (user.display_name or user.username) if user else "system"
    _snapshot(db, node, "created", analyst, "Created via quick-add")

    if user:
        parent_info = ""
        if pid:
            p = db.query(ProjectNode).filter(ProjectNode.id == pid).first()
            if p:
                parent_info = f" under '{p.name}'"
        log_action(db, user, "created",
                   f"Added {LEVEL_SINGULAR.get(level, level)} '{name}'{parent_info}",
                   entity_type="node", entity_id=str(node.id), project_id=project_id)
    db.commit()
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JSONResponse({"id": node.id, "name": node.name, "status": "draft"})
    return RedirectResponse(url=f"/projects/{project_id}/nodes/{level}", status_code=303)

@router.post("/{level}/{node_id}/delete")
def delete_node(
    request: Request, project_id: int, level: str, node_id: int, db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    node = db.query(ProjectNode).filter(
        ProjectNode.id == node_id, ProjectNode.project_id == project_id
    ).first()
    if node:
        node_name = node.name
        from packages.matrices.services import node_service
        reparented = node_service.delete_node(db, node)
        if user:
            msg = f" ({reparented} children reparented)" if reparented else ""
            log_action(db, user, "deleted",
                       f"Deleted {LEVEL_SINGULAR.get(level, level)} '{node_name}'{msg}",
                       entity_type="node", entity_id=str(node_id), project_id=project_id)
        db.commit()
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JSONResponse({"deleted": True})
    return RedirectResponse(url=f"/projects/{project_id}/nodes/{level}", status_code=303)


# ── Inline edit (AJAX) ────────────────────────

@router.post("/{level}/{node_id}/inline-edit")
async def inline_edit_node(
    request: Request, project_id: int, level: str, node_id: int, db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    scope = get_user_scope(db, user, project_id)
    if check_node_write(scope, str(node_id)) == "view":
        return JSONResponse({"error": "Forbidden — insufficient scope"}, status_code=403)
    body = await request.json()
    field = body.get("field")
    value = body.get("value", "").strip()

    node = db.query(ProjectNode).filter(
        ProjectNode.id == node_id, ProjectNode.project_id == project_id
    ).first()
    if not node:
        return JSONResponse({"error": "Not found"}, status_code=404)

    analyst = (user.display_name or user.username) if user else "system"

    if field == "name" and value:
        old = node.name
        node.name = value
        _snapshot(db, node, "updated", analyst, f"Quick rename '{old}' → '{value}'")
        if user:
            log_action(db, user, "updated", f"Renamed '{old}' → '{value}'",
                       entity_type="node", entity_id=str(node_id), project_id=project_id)
    elif field == "description":
        node.description = value
        _snapshot(db, node, "updated", analyst, "Quick description edit")
    else:
        return JSONResponse({"error": "Invalid field"}, status_code=400)

    db.commit()
    return JSONResponse({"ok": True})


# ── Legacy edit (list-page form) ─────────────

@router.post("/{level}/{node_id}/edit")
def edit_node(
    request: Request, project_id: int, level: str, node_id: int,
    name: str = Form(...), description: str = Form(""),
    parent_id: Optional[str] = Form(None), db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    scope = get_user_scope(db, user, project_id)
    if check_node_write(scope, str(node_id)) == "view":
        return RedirectResponse(url=f"/projects/{project_id}/nodes/{level}", status_code=303)
    node = db.query(ProjectNode).filter(
        ProjectNode.id == node_id, ProjectNode.project_id == project_id
    ).first()
    if node:
        old_name = node.name
        pid = int(parent_id) if parent_id and parent_id.strip() else None
        if pid == node_id:
            pid = node.parent_id
        node.name = name
        node.description = description
        node.parent_id = pid
        analyst = (user.display_name or user.username) if user else "system"
        _snapshot(db, node, "updated", analyst, "Edited via list page")
        if user:
            log_action(db, user, "updated",
                       f"Updated {LEVEL_SINGULAR.get(level, level)} '{old_name}' → '{name}'",
                       entity_type="node", entity_id=str(node_id), project_id=project_id)
        db.commit()
    return RedirectResponse(url=f"/projects/{project_id}/nodes/{level}", status_code=303)


# ── Validate / Unvalidate ─────────────────────

@router.post("/{level}/{node_id}/validate")
def validate_node(
    request: Request, project_id: int, level: str, node_id: int, db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    scope = get_user_scope(db, user, project_id)
    if check_node_write(scope, str(node_id)) == "view":
        return RedirectResponse(url=f"/projects/{project_id}/nodes/{level}", status_code=303)
    node = db.query(ProjectNode).filter(
        ProjectNode.id == node_id, ProjectNode.project_id == project_id
    ).first()
    if node:
        old_status = node.status or "draft"
        node.status = "validated"
        analyst = (user.display_name or user.username) if user else "system"
        _snapshot(db, node, "updated", analyst, f"Status: {old_status} → validated")
        if user:
            log_action(db, user, "updated",
                       f"Validated {level} '{node.name}' (was: {old_status})",
                       entity_type="node", entity_id=str(node_id), project_id=project_id)
        db.commit()
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JSONResponse({"status": "validated"})
    return RedirectResponse(url=f"/projects/{project_id}/nodes/{level}", status_code=303)


@router.post("/{level}/{node_id}/unvalidate")
def unvalidate_node(
    request: Request, project_id: int, level: str, node_id: int, db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    scope = get_user_scope(db, user, project_id)
    if check_node_write(scope, str(node_id)) == "view":
        return RedirectResponse(url=f"/projects/{project_id}/nodes/{level}", status_code=303)
    node = db.query(ProjectNode).filter(
        ProjectNode.id == node_id, ProjectNode.project_id == project_id
    ).first()
    if node:
        node.status = "draft"
        analyst = (user.display_name or user.username) if user else "system"
        _snapshot(db, node, "updated", analyst, "Status: validated → draft")
        if user:
            log_action(db, user, "updated",
                       f"Reverted {level} '{node.name}' to draft",
                       entity_type="node", entity_id=str(node_id), project_id=project_id)
        db.commit()
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JSONResponse({"status": "draft"})
    return RedirectResponse(url=f"/projects/{project_id}/nodes/{level}", status_code=303)

# ── Node Discovery (AI) ───────────────────────────────────────────────

DISCOVER_LEVELS = {"business_target", "critical_capability", "business_process", "realization"}

LEVEL_CONTEXT = {
    "realization": (
        "Realizations are the concrete systems, tools, platforms, and IT projects that "
        "implement the Data Capabilities. They include both existing systems (SAP, Salesforce, "
        "Power BI, Trillium, Informatica, Azure Data Factory...) and planned or ongoing IT "
        "projects (Project Phoenix, MDM Initiative, Data Lake Programme...). "
        "For each, identify its name, whether it is an existing system or a project, "
        "and which PPSD dimension it primarily addresses: "
        "People (training, org change), Process (workflow, methodology), "
        "System (technology, platform), or Data (data asset, dataset)."
    ),
    "business_target": (
        "Business Targets are the strategic objectives of the organisation — "
        "what the business wants to achieve in the next 3-5 years. "
        "They are high-level, outcome-oriented, and directly linked to the corporate strategy. "
        "Look for: strategic plans, annual reports, executive speeches, board presentations, "
        "transformation programmes, and any document that expresses WHAT the organisation "
        "wants to achieve (not HOW). "
        "Examples: 'Increase customer retention by 20%', 'Expand into 3 new markets', "
        "'Reduce operational cost by 15%', 'Become the data-driven leader in our sector', "
        "'Achieve regulatory compliance across all jurisdictions'. "
        "A Business Target is NOT a Data Capability — it is the business outcome that "
        "DATA capabilities must support. Focus on objectives at the enterprise or BU level "
        "that would appear in a CDO's mandate or a strategic committee presentation."
    ),
    "critical_capability": (
        "Critical Capabilities are the organisational abilities required to achieve the "
        "Business Targets. They describe WHAT the organisation must be able to DO, "
        "not HOW it does it. Examples: 'Real-time customer analytics', "
        "'Integrated supply chain visibility', '360-degree customer view'. "
        "They bridge strategy (BT) and execution (BP)."
    ),
    "business_process": (
        "Business Processes are the operational processes that implement the Critical "
        "Capabilities. They describe HOW the organisation operates. Examples: "
        "'Customer segmentation process', 'Order-to-cash process', "
        "'Data quality monitoring process'. They are concrete, repeatable activities."
    ),
}

def _writer_denied(db: Session, user, project_id: int):
    """403 response unless the user may write in the project (project admin / analyst, or STRADA admin)."""
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if getattr(user, "role", "") == "admin" or get_project_role(db, user, project_id) in ("admin", "analyst"):
        return None
    return JSONResponse({"error": "Forbidden — analyst or admin role required"}, status_code=403)


# Words that signal each level in a passage (en / fr / es / nl / de); used to pick what the model reads.
_LEVEL_CUES = {
    "business_target": (
        "strateg", "objective", "objectif", "objetivo", "doelstelling", "ziel", "goal", "target", "cible",
        "ambition", "vision", "mission", "priorit", "commit", "by 20", "d'ici 20", "para 20", "growth",
        "croissance", "crecimiento", "increase", "augment", "reduce", "rédui", "reducir", "margin", "marge",
        "ebitda", "revenue", "chiffre d'affaires", "ingresos", "cost", "coût", "market", "marché", "mercado",
        "kpi", "board", "conseil", "comité", "excom", "net zero", "emission", "plan 20", "%"),
    "critical_capability": (
        "capabilit", "capacité", "capacidad", "able to", "ability", "must be able", "competenc",
        "view of", "visibility", "visibilité", "integrated", "intégr", "real-time", "temps réel", "analytics"),
    "business_process": (
        "process", "processus", "proceso", "procedure", "procédure", "workflow", "step", "étape",
        "order to cash", "procure", "achat", "maintenance", "planning", "closing", "clôture", "onboarding"),
    "realization": (
        "project", "projet", "proyecto", "programme", "program", "system", "système", "platform",
        "plateforme", "sap", "salesforce", "power bi", "snowflake", "databricks", "azure", "aws", "mdm",
        "data lake", "go-live", "deploy", "déploi", "implementation", "mise en œuvre", "release", "pilot"),
}
_SKIP_TYPES = {"section_marker"}
_SKIP_QUALITY = {"empty", "placeholder"}


def _select_passages(db: Session, project_id: int, level: str, budget: int = 12000) -> tuple:
    """Pick the passages the model should read to find nodes of ``level``.

    Every passage of the project is scored on the cues of the level (one point per cue found,
    section title counted twice); the best ones are taken round-robin across documents so that
    one long document cannot fill the budget; the corpus stops at ``budget`` characters.
    Deterministic, no AI. Returns (selected passages, number of passages considered).
    """
    rows = (
        db.query(DocumentPassage)
        .join(ProjectDocument, DocumentPassage.document_id == ProjectDocument.id)
        .filter(ProjectDocument.project_id == project_id)
        .order_by(DocumentPassage.document_id, DocumentPassage.id)
        .all()
    )
    rows = [p for p in rows if (p.content or "").strip()
            and (p.content_type or "") not in _SKIP_TYPES and (p.content_quality or "") not in _SKIP_QUALITY]
    if not rows:
        return [], 0
    cues = _LEVEL_CUES.get(level, ())

    def score(p) -> int:
        text = (p.content or "").lower()
        title = (p.section_title or "").lower()
        return sum(1 for c in cues if c in text) + 2 * sum(1 for c in cues if c in title)

    by_doc: dict = {}
    for p in sorted(rows, key=lambda p: (-score(p), p.id)):
        by_doc.setdefault(p.document_id, []).append(p)
    queues = sorted(by_doc.values(), key=lambda q: -score(q[0]))

    picked, size = [], 0
    while queues and size < budget:
        nxt = []
        for q in queues:
            p = q.pop(0)
            if score(p) == 0 and picked:
                continue                        # never pad with passages that say nothing about the level
            block = len(p.content) + len(p.section_title or "") + 4
            if size + block > budget and picked:
                continue
            picked.append(p)
            size += block
            if q:
                nxt.append(q)
        queues = nxt
    picked.sort(key=lambda p: (p.document_id, p.id))
    return picked, len(rows)


_PLACEHOLDERS = {"string", "name", "str", "text", "...", "…", "example", "n/a", "tbd"}


def _clean_suggestions(items: list, required: str = "name") -> list:
    """Keep only usable AI suggestions: objects whose ``required`` key is filled.

    Keys are normalised to lower case (some local models answer "Name" / "Description"), and
    text fields are stripped. An item without its key (a name for node discovery, a node_id for
    roadmap discovery) cannot be applied and is dropped.
    """
    out = []
    for item in items:
        if not isinstance(item, dict):
            continue
        norm = {str(k).strip().lower(): (v.strip() if isinstance(v, str) else v) for k, v in item.items()}
        if norm.get(required) in (None, "", [], {}):
            continue
        if isinstance(norm.get(required), str) and norm[required].strip().lower() in _PLACEHOLDERS:
            continue                       # the model copied the template instead of answering
        out.append(norm)
    return out


@router.post("/roadmap/discover", response_class=JSONResponse)
def discover_roadmap(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """AI extraction of roadmap timing from project documents."""
    user = get_current_user(request, db)
    denied = _writer_denied(db, user, project_id)
    if denied:
        return denied
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        return JSONResponse({"error": "Project not found"}, status_code=404)

    api_key = get_api_key(db)
    from core.pipeline._anthropic import unavailable_reason
    reason = unavailable_reason(db, api_key)          # a local engine needs no key
    if reason:
        return JSONResponse({"error": reason}, status_code=400)

    # All existing nodes (all levels)
    all_nodes = (
        db.query(ProjectNode)
        .filter(ProjectNode.project_id == project_id)
        .order_by(ProjectNode.level, ProjectNode.sort_order)
        .all()
    )
    if not all_nodes:
        return JSONResponse({"error": "No nodes defined yet — add BT/CC/BP/DC/RE first"}, status_code=400)

    # Build node catalog for the prompt (max 40 — keep prompt manageable)
    node_catalog = []
    for n in all_nodes[:40]:
        node_catalog.append({
            "id": n.id,
            "level": LEVEL_SHORT.get(n.level, n.level),
            "name": n.name,
        })

    # Sample passages
    passages = (
        db.query(DocumentPassage)
        .join(ProjectDocument, DocumentPassage.document_id == ProjectDocument.id)
        .filter(ProjectDocument.project_id == project_id)
        .order_by(DocumentPassage.id)
        .limit(60)
        .all()
    )
    if not passages:
        return JSONResponse({"error": "No passages found — parse documents first"}, status_code=400)

    corpus = ""
    for p in passages:
        if len(corpus) > 12000:
            break
        section = p.section_title or "Section"
        corpus += f"[{section}]\n{p.content}\n\n"

    prompt = f"""You are analysing corporate documents to extract roadmap timing for strategic items.

## Project nodes to date (assign timing to these):
{json.dumps(node_catalog, indent=2)}

## Document passages:
---
{corpus[:12000]}
---

## Task
For each project node above, extract any timing information mentioned in the documents:
- When is it planned to start?
- When is it planned to complete?
- What is its current status?

Format dates as: "YYYY" (year only) or "YYYY-QN" (e.g. "2026-Q2").
Status: Planned / In Progress / Done / On Hold

Rules:
- Only assign timing if the document explicitly or strongly implies it for that specific item
- Do NOT invent dates not grounded in the text
- Skip nodes for which no timing information is found
- Maximum 20 entries

Return ONLY a valid JSON array. Each object:
{{
  "node_id": <integer>,
  "node_name": "string",
  "roadmap_status": "Planned|In Progress|Done|On Hold",
  "roadmap_start": "YYYY or YYYY-QN or null",
  "roadmap_end": "YYYY or YYYY-QN or null",
  "roadmap_notes": "short explanation of the timing source",
  "source_hint": "short quote under 15 words from the text",
  "confidence": "high|medium|low"
}}

Return [] if no timing found. Return ONLY the JSON array, no markdown."""

    from core.pipeline._anthropic import llm_call
    payload = {
                "max_tokens": 2048,
        "messages":   [{"role": "user", "content": prompt}],
    }
    try:
        data        = llm_call(payload, api_key=api_key, timeout=240.0)   # 12k chars on a local model
        raw         = (data.get("content") or [{}])[0].get("text", "[]")
        suggestions = safe_json_field(raw, default=[], expect_type=list)
        if not isinstance(suggestions, list):
            suggestions = []
    except LLMBackendUnavailable as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except Exception as exc:
        logger.error("AI roadmap discovery failed: %s", exc)
        return JSONResponse({"ok": False, "error": "AI call failed — check API key and model settings."}, status_code=500)

    # Defensive filter — see discover_nodes() for rationale.
    before = len(suggestions)
    suggestions = _clean_suggestions(suggestions, required="node_id")
    if len(suggestions) != before:
        logger.warning(
            "AI roadmap discovery: dropped %d unusable suggestion item(s) (not an object, or no node_id)",
            before - len(suggestions),
        )

    # Tag already-filled nodes
    node_map = {n.id: n for n in all_nodes}
    for s in suggestions:
        nid = s.get("node_id")
        node = node_map.get(nid)
        s["_already_filled"] = bool(
            node and (node.roadmap_status or node.roadmap_start or node.roadmap_end)
        )

    log_action(db, user, "read",
               f"AI roadmap discovery: {len(suggestions)} suggestions from {len(passages)} passages",
               entity_type="node", project_id=project_id)

    return JSONResponse({
        "suggestions": suggestions,
        "passages_scanned": len(passages),
        "node_count": len(all_nodes),
    })


@router.post("/roadmap/discover/apply", response_class=JSONResponse)
async def discover_roadmap_apply(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """Apply selected roadmap suggestions."""
    user = get_current_user(request, db)
    denied = _writer_denied(db, user, project_id)
    if denied:
        return denied
    body = await request.json()
    rows = body_rows(body.get("rows"))
    updated = 0
    for r in rows:
        nid = r.get("node_id")
        if not nid:
            continue
        node = db.query(ProjectNode).filter(
            ProjectNode.id == nid,
            ProjectNode.project_id == project_id,
        ).first()
        if not node:
            continue
        node.roadmap_status = r.get("roadmap_status") or node.roadmap_status
        node.roadmap_notes  = r.get("roadmap_notes")  or node.roadmap_notes
        if node.level == "realization":
            # a realization's dates live in its plan; an unreadable label is skipped, not stored
            if r.get("roadmap_start") or r.get("roadmap_end"):
                from packages.matrices.services import re_plan_service as rps
                try:
                    rps.set_dates_from_labels(db, project_id=project_id, re_node_id=node.id,
                                              start=r.get("roadmap_start") or None, end=r.get("roadmap_end") or None,
                                              user_id=getattr(user, "id", None), source="ai_proposal",
                                              reason="Roadmap discovery from documents")
                except ValueError as exc:
                    logger.info("roadmap discovery: dates of realization %s not applied: %s", node.id, exc)
        else:
            node.roadmap_start  = r.get("roadmap_start")  or node.roadmap_start
            node.roadmap_end    = r.get("roadmap_end")    or node.roadmap_end
        updated += 1
    db.commit()
    log_action(db, user, "update",
               f"Applied roadmap timing to {updated} nodes",
               entity_type="node", project_id=project_id)
    return JSONResponse({"updated": updated})

def discovery_payload(level: str, known_names: list, corpus: str) -> dict:
    """LLM payload for one discovery batch: the level's definition, the names already known (never
    to be repeated), the passages, and the exact JSON schema of the answer (for local models)."""
    existing_names = known_names
    level_label = LEVEL_SINGULAR.get(level, level)
    level_ctx   = LEVEL_CONTEXT.get(level, "")
    if level == "realization":
        extra_fields_instruction = (
            "- For each Realization, also identify:\n"
            "  - realization_type: 'system' (existing) or 'project' (planned/ongoing)\n"
            "  - ppsd_dimension: People / Process / System / Data"
        )
        extra_fields_json = ',\n  "realization_type": "system|project",\n  "ppsd_dimension": "People|Process|System|Data"'
    else:
        extra_fields_instruction = ""
        extra_fields_json = ""

    prompt = f"""You are analysing corporate documents to identify {level_label}s relevant to a strategic data assessment.

## What is a {level_label}?
{level_ctx}

## Existing {level_label}s already in the project (DO NOT suggest these again):
{json.dumps(list(existing_names)) if existing_names else "None yet"}

## Document passages from the project corpus:
---
{corpus[:12000]}
---

## Task
Extract all {level_label}s that are explicitly mentioned or strongly implied in the documents above.

For each {level_label}, provide:
- name: a concise label (5-10 words max)
- description: a 1-2 sentence explanation of what this {level_label} means in context
- source_hint: a short quote (under 15 words) from the text that justifies this entry
- confidence: high / medium / low

Rules:
- Only include items clearly supported by the text
- Do NOT invent items not grounded in the documents
- Do NOT repeat existing items listed above
- Maximum 15 suggestions
- Focus on items most relevant to data strategy and capabilities
{extra_fields_instruction}

Return a JSON array (at most 15 objects) with the fields above, written from the documents —
never placeholder text. Return [] if nothing relevant is found. No markdown, no preamble."""
    item_props = {
        "name": {"type": "string"}, "description": {"type": "string"},
        "source_hint": {"type": "string"}, "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
    }
    if level == "realization":
        item_props["realization_type"] = {"type": "string", "enum": ["system", "project"]}
        item_props["ppsd_dimension"] = {"type": "string", "enum": ["People", "Process", "System", "Data"]}
    return {
        "max_tokens": 2048,
        "messages":   [{"role": "user", "content": prompt}],
        # exact structure for local models (ignored by the Anthropic API)
        "json_schema": {"type": "array", "maxItems": 15, "items": {
            "type": "object", "properties": item_props,
            "required": ["name", "description", "source_hint", "confidence"]}},
    }


@router.post("/{level}/discover", response_class=JSONResponse)
def discover_nodes(
    request: Request,
    project_id: int,
    level: str,
    db: Session = Depends(get_db),
):
    """Start an AI discovery of nodes over the whole corpus, in batches (background job)."""
    user = get_current_user(request, db)
    denied = _writer_denied(db, user, project_id)
    if denied:
        return denied
    if level not in DISCOVER_LEVELS:
        return JSONResponse({"error": f"Discovery not available for level '{level}'"}, status_code=400)
    if not db.query(Project).filter(Project.id == project_id).first():
        return JSONResponse({"error": "Project not found"}, status_code=404)
    api_key = get_api_key(db)
    from core.pipeline._anthropic import unavailable_reason
    reason = unavailable_reason(db, api_key)          # a local engine needs no key
    if reason:
        return JSONResponse({"error": reason}, status_code=400)
    from packages.matrices.services import node_discovery_service as nds
    try:
        job = nds.start(project_id, level, api_key, user.id)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    job["level_label"] = LEVEL_SINGULAR.get(level, level)
    return JSONResponse(job)


@router.get("/{level}/discover/{job_id}", response_class=JSONResponse)
def discover_nodes_progress(request: Request, project_id: int, level: str, job_id: str,
                            db: Session = Depends(get_db)):
    """Progress and suggestions so far of a discovery job."""
    user = get_current_user(request, db)
    denied = _writer_denied(db, user, project_id)
    if denied:
        return denied
    from packages.matrices.services import node_discovery_service as nds
    job = nds.get_job(job_id)
    if not job or job["project_id"] != project_id or job["level"] != level:
        return JSONResponse({"error": "Discovery not found (the server may have restarted)"}, status_code=404)
    job["level_label"] = LEVEL_SINGULAR.get(level, level)
    return JSONResponse(job)


@router.post("/{level}/discover/{job_id}/stop", response_class=JSONResponse)
def discover_nodes_stop(request: Request, project_id: int, level: str, job_id: str,
                        db: Session = Depends(get_db)):
    """Stop after the batch in progress; what was found so far is kept."""
    user = get_current_user(request, db)
    denied = _writer_denied(db, user, project_id)
    if denied:
        return denied
    from packages.matrices.services import node_discovery_service as nds
    job = nds.get_job(job_id)
    if not job or job["project_id"] != project_id:
        return JSONResponse({"error": "Discovery not found"}, status_code=404)
    nds.cancel(job_id)
    return JSONResponse({"stopping": True})


@router.post("/{level}/discover/{job_id}/continue", response_class=JSONResponse)
def discover_nodes_continue(request: Request, project_id: int, level: str, job_id: str,
                            db: Session = Depends(get_db)):
    """Read the next round of batches of a paused discovery; suggestions found so far are kept."""
    user = get_current_user(request, db)
    denied = _writer_denied(db, user, project_id)
    if denied:
        return denied
    from packages.matrices.services import node_discovery_service as nds
    job = nds.get_job(job_id)
    if not job or job["project_id"] != project_id:
        return JSONResponse({"error": "Discovery not found (the server may have restarted)"}, status_code=404)
    job = nds.resume(job_id)
    job["level_label"] = LEVEL_SINGULAR.get(level, level)
    return JSONResponse(job)


@router.post("/{level}/discover/apply", response_class=JSONResponse)
async def discover_nodes_apply(
    request: Request,
    project_id: int,
    level: str,
    db: Session = Depends(get_db),
):
    """Apply selected node suggestions from AI discovery."""
    user = get_current_user(request, db)
    denied = _writer_denied(db, user, project_id)
    if denied:
        return denied
    if level not in DISCOVER_LEVELS:
        return JSONResponse({"error": "Not supported"}, status_code=400)

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        return JSONResponse({"error": "Project not found"}, status_code=404)

    body = await request.json()
    rows = body_rows(body.get("rows"))
    if not rows:
        return JSONResponse({"error": "No rows"}, status_code=400)

    max_order = (
        db.query(ProjectNode.sort_order)
        .filter(ProjectNode.project_id == project_id, ProjectNode.level == level)
        .order_by(ProjectNode.sort_order.desc())
        .first()
    )
    next_order = (max_order[0] + 1) if max_order else 1

    analyst = (user.display_name or user.username) if user else "system"
    created = 0
    for r in rows:
        name = (r.get("name") or "").strip()
        if not name:
            continue
        node = ProjectNode(
            project_id=project_id,
            level=level,
            name=name[:300],
            description=(r.get("description") or "")[:1000],
            sort_order=next_order + created,
        )
        db.add(node)
        db.flush()
        _snapshot(db, node, "created", analyst, "AI-discovered from corpus")
        created += 1

    db.commit()
    log_action(db, user, "create",
               f"Applied {created} AI-discovered {LEVEL_LABELS.get(level, level)}",
               entity_type="node", project_id=project_id)

    return JSONResponse({"created": created})

# ── Roadmap ───────────────────────────────────────────────────────────

ROADMAP_STATUSES = ["Planned", "In Progress", "Done", "On Hold"]
ROADMAP_LEVELS   = ["business_target", "critical_capability",
                    "business_process", "data_capability", "realization"]


@router.post("/{level}/{node_id}/roadmap", response_class=JSONResponse)
async def update_roadmap(
    request: Request,
    project_id: int,
    level: str,
    node_id: int,
    db: Session = Depends(get_db),
):
    """Update roadmap fields for a single node (AJAX)."""
    node = db.query(ProjectNode).filter(
        ProjectNode.id == node_id,
        ProjectNode.project_id == project_id,
    ).first()
    if not node:
        return JSONResponse({"error": "Not found"}, status_code=404)

    body = await request.json()
    old_status = node.roadmap_status  # capture before change
    plan_out = {}
    if node.level == "realization" and ("roadmap_start" in body or "roadmap_end" in body):
        # The dates of a realization live in its plan (the realization detail reads them there)
        from packages.matrices.services import re_plan_service as rps
        user = get_current_user(request, db)
        try:
            plan = rps.set_dates_from_labels(
                db, project_id=project_id, re_node_id=node_id,
                start=body.get("roadmap_start") if "roadmap_start" in body else None,
                end=body.get("roadmap_end") if "roadmap_end" in body else None,
                user_id=getattr(user, "id", None))
        except ValueError as exc:
            db.rollback()
            return JSONResponse({"error": str(exc)}, status_code=400)
        if plan is not None:
            bs, be = rps.bar_months(plan)
            plan_out = {"start": plan.forecast_start_label or plan.baseline_start_label,
                        "end": plan.forecast_end_label or plan.baseline_end_label,
                        "barStart": bs, "barEnd": be, "grain": plan.grain}
        body = {k: v for k, v in body.items() if k not in ("roadmap_start", "roadmap_end")}
    if "roadmap_status" in body:
        node.roadmap_status = body["roadmap_status"] or None
    if "roadmap_start" in body:
        node.roadmap_start  = body["roadmap_start"] or None
    if "roadmap_end" in body:
        node.roadmap_end    = body["roadmap_end"] or None
    if "roadmap_notes" in body:
        node.roadmap_notes  = body["roadmap_notes"] or None
    db.commit()

    # T4 — notify RE stakeholders when roadmap_status changes on a RE node
    if node.level == "realization" and "roadmap_status" in body and old_status != node.roadmap_status:
        try:
            from packages.notifications.services.re_stakeholder_service import (
                trigger_t4_roadmap_change,
            )
            trigger_t4_roadmap_change(
                db,
                project_id = project_id,
                re_node_id = node_id,
                old_status = old_status,
                new_status = node.roadmap_status,
            )
            db.commit()
        except Exception as _t4_exc:
            logger.warning("re_stakeholder T4 failed for node %d: %s", node_id, _t4_exc)

    return JSONResponse({"ok": True, **plan_out})

