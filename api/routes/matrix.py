"""Routes for impact matrices between STRADA levels."""
from core.timeutil import utcnow

from core.models import ScoreProposal as SP
import json
import logging
from fastapi import APIRouter, Depends, Request, Form
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from sqlalchemy.orm import Session

from core.database import get_db
from core.ai_json import get_api_key as _get_api_key_static
from core.models import (
    Project, ProjectNode, ProjectEdge, DOMNode, DOMActivation,
    ScoreProposal, AnalysisRun,
    AuditLog,
    User,
)
from core.auth import get_current_user, get_project_role, log_action, get_user_scope, check_node_write

router = APIRouter(prefix="/projects/{project_id}/matrix", tags=["matrix"])


logger = logging.getLogger("strada.matrix")

# Matrix definitions: source_level → target_level
MATRICES = {
    "bt_cc": {
        "label": "Business Targets → Critical Capabilities",
        "source_level": "business_target",
        "target_level": "critical_capability",
        "matrix_type": "IMP",
        "fields": ["impact", "current_level", "target_level"],
    },
    "cc_bp": {
        "label": "Critical Capabilities → Business Processes",
        "source_level": "critical_capability",
        "target_level": "business_process",
        "matrix_type": "ICT",
        "fields": ["impact", "current_level", "target_level"],
    },
    "bp_dc": {
        "label": "Business Processes → Data Capabilities",
        "source_level": "business_process",
        "target_level": "dom_node",
        "matrix_type": "ICT",
        "fields": ["impact", "current_level", "target_level"],
    },
    "dc_re": {
        "label": "Data Capabilities → Realizations",
        "source_level": "dom_node",
        "target_level": "realization",
        "matrix_type": "IDF",
        "fields": ["impact", "fulfillment"],
    },
}

IMPACT_OPTIONS = [
    ("critical", "Critical", 5),
    ("highly_significant", "Highly Significant", 4),
    ("significant", "Significant", 3),
    ("some_value", "Some Value", 2),
    ("no_value", "No Value", 1),
]

from core.constants import COMMITMENT_OPTIONS, FULFILLMENT_OPTIONS


def _get_dom_targets(db: Session, project_id: int):
    """Get active DOM nodes for matrix columns, respecting drill-down settings.
    v0.41 — 2 queries for N activations (was N+1).
    """
    activations = (
        db.query(DOMActivation)
        .filter(DOMActivation.project_id == project_id, DOMActivation.active == True)
        .all()
    )

    # Batch-load all DOMNodes referenced by these activations + their L3 children
    act_node_ids = [a.dom_node_id for a in activations]
    all_nodes_raw = (
        db.query(DOMNode)
        .filter(
            (DOMNode.id.in_(act_node_ids)) |
            (DOMNode.parent_id.in_(act_node_ids))
        )
        .all()
    )
    node_map = {n.id: n for n in all_nodes_raw}
    # Group L3s by parent L2 id
    l3_by_parent: dict = {}
    for n in all_nodes_raw:
        if n.level == "l3_sub_capability" and n.parent_id:
            l3_by_parent.setdefault(n.parent_id, []).append(n)
    for children in l3_by_parent.values():
        children.sort(key=lambda n: n.sort_order or 0)

    MACRO_ORDER = {"L0.GOVERN": 1, "L0.MANAGE": 2, "L0.BUILD": 3, "L0.RUN": 4}
    targets = []
    for act in activations:
        node = node_map.get(act.dom_node_id)
        if not node or node.level != "l2_capability":
            continue

        macro_order = MACRO_ORDER.get(node.parent_id, 99)

        if act.drill_down:
            for l3 in l3_by_parent.get(node.id, []):
                targets.append({
                    "id": l3.id, "name": l3.label_en, "type": "dom_node",
                    "parent": node.label_en, "parent_id": node.id,
                    "level": "L3", "sort_key": (macro_order, node.sort_order, l3.sort_order),
                    "macro": node.parent_id, "has_l3": True,
                })
        else:
            targets.append({
                "id": node.id, "name": node.label_en, "type": "dom_node",
                "parent": None, "parent_id": node.parent_id,
                "level": "L2", "sort_key": (macro_order, node.sort_order, 0),
                "macro": node.parent_id, "has_l3": bool(l3_by_parent.get(node.id)),
            })

    targets.sort(key=lambda t: t.get("sort_key", (99, 0, 0)))
    return targets


def _get_dom_hierarchy_for_matrix(db: Session, project_id: int):
    """
    Build a full collapsible hierarchy for the BP-DC matrix:
    L1 (macro) → L2 → L3

    ALL L2 capabilities are included, with their activation state (checkbox).
    Only active L2s produce scoring cells in the matrix body.

    Returns:
      - hierarchy: list of {id, name, level:'L1', l2s: [{...}]}
      - flat_cols: ordered flat list for matrix rendering
      - activation_map: {dom_node_id: True/False} for checkbox state

    v0.41 — 2 queries (was N_macros × N_l2s + 1 queries).
    """
    all_activations = (
        db.query(DOMActivation)
        .filter(DOMActivation.project_id == project_id)
        .all()
    )
    activation_map = {a.dom_node_id: a.active for a in all_activations}

    # Batch-load ALL taxonomy nodes in one query
    all_dom = db.query(DOMNode).order_by(DOMNode.sort_order).all()
    macros = [n for n in all_dom if n.level == "macro_process"]
    l2_by_macro: dict = {}
    l3_by_l2: dict = {}
    for n in all_dom:
        if n.level == "l2_capability" and n.parent_id:
            l2_by_macro.setdefault(n.parent_id, []).append(n)
        elif n.level == "l3_sub_capability" and n.parent_id:
            l3_by_l2.setdefault(n.parent_id, []).append(n)

    # ORG-05: load DC Native labels from DCMapping
    try:
        from core.dc_tree import _build_native_label_map
        _native_labels = _build_native_label_map(db, project_id)
    except Exception as _e:
        logger.warning("matrix: _build_native_label_map failed: %s", _e)
        _native_labels = {}

    MACRO_ORDER = {"L0.GOVERN": 1, "L0.MANAGE": 2, "L0.BUILD": 3, "L0.RUN": 4}
    hierarchy = []
    flat_cols = []

    for macro in macros:
        macro_id = macro.id
        l2_nodes = l2_by_macro.get(macro_id, [])
        if not l2_nodes:
            continue

        macro_entry = {
            "id": macro_id,
            "name": macro.label_en,
            "level": "L1",
            "order": MACRO_ORDER.get(macro_id, 99),
            "l2s": [],
        }

        for l2 in l2_nodes:
            l2_active = activation_map.get(l2.id, False)
            l3_nodes = l3_by_l2.get(l2.id, [])

            l2_entry = {
                "id": l2.id, "name": l2.label_en, "level": "L2",
                "order": l2.sort_order, "drill_down": False,
                "macro_id": macro_id, "active": l2_active,
                "native_label": _native_labels.get(l2.id, ""),
                "l3s": [],
            }
            for l3 in l3_nodes:
                l2_entry["l3s"].append({
                    "id": l3.id, "name": l3.label_en, "level": "L3",
                    "type": "dom_node", "active": activation_map.get(l3.id, False),
                    "native_label": _native_labels.get(l3.id, ""),
                })

            macro_entry["l2s"].append(l2_entry)

            flat_cols.append({
                "id": l2.id, "name": l2.label_en, "type": "dom_node",
                "level": "L2", "l2_id": l2.id, "l2_name": l2.label_en,
                "macro_id": macro_id, "macro_name": macro.label_en,
                "l3_count": len(l3_nodes),
                "active": l2_active,
                "native_label": _native_labels.get(l2.id, ""),
            })
            for l3 in l3_nodes:
                flat_cols.append({
                    "id": l3.id, "name": l3.label_en, "type": "dom_node",
                    "level": "L3", "l2_id": l2.id, "l2_name": l2.label_en,
                    "macro_id": macro_id, "macro_name": macro.label_en,
                    "l3_count": 0,
                    "active": activation_map.get(l3.id, False),
                    "native_label": _native_labels.get(l3.id, ""),
                })

        hierarchy.append(macro_entry)

    hierarchy.sort(key=lambda m: m["order"])
    return hierarchy, flat_cols


def _get_project_items(db: Session, project_id: int, level: str):
    """Get project nodes for a given level."""
    nodes = (
        db.query(ProjectNode)
        .filter(ProjectNode.project_id == project_id, ProjectNode.level == level)
        .order_by(ProjectNode.sort_order)
        .all()
    )
    return [{"id": str(n.id), "name": n.name, "type": "project_node", "parent": None, "status": n.status or "draft",
             "dummy": bool(n.is_dummy)} for n in nodes]


@router.post("/row-drilldown")
async def set_row_drilldown(request: Request, project_id: int, db: Session = Depends(get_db)):
    """Expand (L3 rows) or collapse (one L2 row) a capability in the row axis of a matrix.

    Same switch as the Capabilities page: it flips ``DOMActivation.drill_down``, so the scoring
    granularity follows. Existing L2 and L3 scores are kept; only what the matrix shows changes.
    """
    user = get_current_user(request, db)
    if get_project_role(db, user, project_id) not in ("admin", "analyst"):
        return JSONResponse({"error": "Forbidden — analyst or admin role required"}, status_code=403)
    body = await request.json()
    node_id, drill = body.get("node_id"), bool(body.get("drill_down"))
    act = (db.query(DOMActivation)
           .filter(DOMActivation.project_id == project_id, DOMActivation.dom_node_id == node_id,
                   DOMActivation.active == True).first())
    node = db.get(DOMNode, node_id) if node_id else None
    if act is None or node is None or node.level != "l2_capability":
        return JSONResponse({"error": "Not an active L2 capability of this project"}, status_code=404)
    if drill and not db.query(DOMNode.id).filter(DOMNode.parent_id == node_id,
                                                 DOMNode.level == "l3_sub_capability").first():
        return JSONResponse({"error": "This capability has no L3 sub-capabilities"}, status_code=400)
    if bool(act.drill_down) != drill:
        act.drill_down = drill
        log_action(db, user, "updated", f"L3 drill-down {'enabled' if drill else 'disabled'} for "
                   f"'{node.label_en}' ({node_id}) from a matrix", entity_type="activation",
                   entity_id=node_id, project_id=project_id)
        db.commit()
    return JSONResponse({"ok": True, "node_id": node_id, "drill_down": drill})


@router.get("/{matrix_key}", response_class=HTMLResponse)
def view_matrix(request: Request, project_id: int, matrix_key: str, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    project = db.get(Project, project_id)
    matrix_def = MATRICES.get(matrix_key)
    if not project or not matrix_def:
        return HTMLResponse("Not found", status_code=404)

    # Get rows (sources)
    if matrix_def["source_level"] == "dom_node":
        rows = _get_dom_targets(db, project_id)
    else:
        rows = _get_project_items(db, project_id, matrix_def["source_level"])

    # Get columns (targets) — hierarchical for BP-DC
    dc_hierarchy = None
    if matrix_def["target_level"] == "dom_node":
        dc_hierarchy, cols = _get_dom_hierarchy_for_matrix(db, project_id)
    else:
        cols = _get_project_items(db, project_id, matrix_def["target_level"])

    # Get existing edges
    edges = (
        db.query(ProjectEdge)
        .filter(ProjectEdge.project_id == project_id, ProjectEdge.matrix_type == matrix_def["matrix_type"])
        .all()
    )
    edge_map = {}
    for e in edges:
        key = f"{e.source_type}:{e.source_id}|{e.target_type}:{e.target_id}"
        edge_map[key] = e

    # JSON-ready edge map for the client (built server-side to avoid Jinja control flow inside the script)
    edge_map_json = {
        ek: {
            "impact":           edge.impact or "",
            "impact_note":      edge.impact_note or "",
            "current_level":    edge.current_level or "",
            "current_note":     edge.current_note or "",
            "target_level":     edge.target_level or "",
            "target_note":      edge.target_note or "",
            "fulfillment":      edge.fulfillment or "",
            "fulfillment_note": edge.fulfillment_note or "",
        }
        for ek, edge in edge_map.items()
    }

    # Build pending proposals map: edge_key → proposal data
    pending_map = {}
    for e in edges:
        if e.pending_proposal_id:
            proposal = db.query(SP).filter(SP.id == e.pending_proposal_id).first()
            if proposal:
                key = f"{e.source_type}:{e.source_id}|{e.target_type}:{e.target_id}"
                # Map final_score (0-4 int) to impact string
                _score_to_impact = {
                    4: "critical", 3: "highly_significant",
                    2: "significant", 1: "some_value", 0: "no_value"
                }
                pending_map[key] = {
                    "proposal_id": proposal.id,
                    "proposed_score": proposal.final_score,
                    "proposed_impact": _score_to_impact.get(proposal.final_score or 0, ""),
                    "confidence_level": proposal.confidence_level,
                    "reasoning": proposal.reasoning or "",
                    "evidence_summary": proposal.evidence_summary or "",
                    "status": proposal.status,
                    "run_label": proposal.analysis_run.label if proposal.analysis_run else "",
                }

    from core.auth import get_sidebar_context
    ctx = get_sidebar_context(db, project_id)
    # Score delta overlay (v0.30)
    from packages.collection_runs.services.collection_run_service import (
        get_active_run as _get_active_run,
        get_baseline_run as _get_baseline_run,
        get_score_delta as _get_score_delta,
    )
    active_run   = _get_active_run(db, project_id=project_id)
    baseline_run = _get_baseline_run(db, project_id=project_id)
    delta_map: dict = {}
    show_delta = False
    if active_run and baseline_run and active_run.id != baseline_run.id:
        try:
            deltas = _get_score_delta(
                db, project_id=project_id,
                run_a_id=baseline_run.id, run_b_id=active_run.id,
                matrix_type=matrix_def.get("matrix_type"),
            )
            for d in deltas:
                key = f"{d['source_id']}|{d['target_id']}"
                delta_map[key] = d
            show_delta = bool(delta_map)
        except Exception as _e:
            logger.warning("matrix score delta failed for project %d matrix %s: %s",
                           project_id, matrix_key, _e)

    ctx.update({
        "request":           request,
        "matrix_key":        matrix_key,
        "matrix_def":        matrix_def,
        "rows":              rows,
        "cols":              cols,
        "edge_map":          edge_map,
        "edge_map_json":     edge_map_json,
        "pending_map":       pending_map,
        "pending_map_json":  json.dumps(pending_map),
        "impact_options":    IMPACT_OPTIONS,
        "commitment_options": COMMITMENT_OPTIONS,
        "fulfillment_options": FULFILLMENT_OPTIONS,
        "current_user":      user,
        "dc_hierarchy":      dc_hierarchy,
        "dc_hierarchy_json": json.dumps(dc_hierarchy) if dc_hierarchy else "null",
        "active_run":        active_run,
        "baseline_run":      baseline_run,
        "delta_map":         delta_map,
        "delta_map_json":    json.dumps(delta_map),
        "show_delta":        show_delta,
        "data_context":      {"bt_cc":"bt","cc_bp":"cc","bp_dc":"bp","dc_re":"dc"}.get(matrix_key, "dash"),
    })

    # DC→RE Link qualification badges (m040) — only for IDF matrix
    if matrix_key == "dc_re":
        from core.models import DCRELink
        dc_re_links = (
            db.query(DCRELink)
            .filter(DCRELink.project_id == project_id, DCRELink.dc_node_id.isnot(None))
            .all()
        )
        from packages.matrices.services.dc_re_link_service import effective_fields
        dc_re_links_map = {
            f"{lnk.dc_node_id}|project_node:{lnk.re_node_id}": effective_fields(lnk)
            for lnk in dc_re_links
        }
        ctx["dc_re_links_map"] = dc_re_links_map
        ctx["dc_re_links_json"] = json.dumps(dc_re_links_map)
    else:
        ctx["dc_re_links_map"] = {}
        ctx["dc_re_links_json"] = "{}"
    _upr = get_project_role(db, user, project_id)
    ctx.update({
        "user_project_role": _upr,
        "is_writer":         _upr in ("admin", "analyst") or getattr(user, "role", "") == "admin",
        "all_users":         db.query(User).filter(User.active == True).order_by(User.display_name).all(),
    })
    from core.dc_tree import get_dc_anchor_tree
    ctx["dc_tree"] = get_dc_anchor_tree(db, project_id=project_id)
    return request.app.state.templates.TemplateResponse(request, "matrix/view.html", ctx)


@router.post("/{matrix_key}/score")
def score_cell(
    request: Request,
    project_id: int,
    matrix_key: str,
    source_type: str = Form(...),
    source_id: str = Form(...),
    target_type: str = Form(...),
    target_id: str = Form(...),
    impact: str = Form(""),
    impact_note: str = Form(""),
    current_level: str = Form(""),
    current_note: str = Form(""),
    target_level: str = Form(""),
    target_note: str = Form(""),
    fulfillment: str = Form(""),
    fulfillment_note: str = Form(""),
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    scope = get_user_scope(db, user, project_id)
    # Check write access on the target node (most restrictive dimension)
    if check_node_write(scope, target_id) == "view":
        return JSONResponse({"error": "Forbidden — insufficient scope"}, status_code=403)
    matrix_def = MATRICES.get(matrix_key)
    if not matrix_def:
        return HTMLResponse("Not found", status_code=404)

    edge = (
        db.query(ProjectEdge)
        .filter(
            ProjectEdge.project_id == project_id,
            ProjectEdge.source_type == source_type,
            ProjectEdge.source_id == source_id,
            ProjectEdge.target_type == target_type,
            ProjectEdge.target_id == target_id,
        )
        .first()
    )

    if not edge:
        edge = ProjectEdge(
            project_id=project_id,
            source_type=source_type,
            source_id=source_id,
            target_type=target_type,
            target_id=target_id,
            matrix_type=matrix_def["matrix_type"],
        )
        db.add(edge)

    edge.impact = impact or None
    edge.impact_note = impact_note or None
    edge.current_level = current_level or None
    edge.current_note = current_note or None
    edge.target_level = target_level or None
    edge.target_note = target_note or None
    edge.fulfillment = fulfillment or None
    edge.fulfillment_note = fulfillment_note or None

    if user:
        impact_label = impact or "cleared"
        log_action(db, user, "scored",
                   f"Scored {matrix_key} cell: {source_id} → {target_id} (impact: {impact_label})",
                   entity_type="edge", entity_id=f"{source_id}→{target_id}", project_id=project_id)

    db.commit()
    return RedirectResponse(url=f"/projects/{project_id}/matrix/{matrix_key}", status_code=303)


@router.post("/{matrix_key}/batch-score")
async def batch_score(
    request: Request,
    project_id: int,
    matrix_key: str,
    db: Session = Depends(get_db),
):
    """Save all matrix cells in one batch."""
    user = get_current_user(request, db)
    scope = get_user_scope(db, user, project_id)
    # Batch score touches multiple cells — require analyst or admin role
    from core.auth import get_project_role as _gpr
    if _gpr(db, user, project_id) not in ("admin", "analyst"):
        return JSONResponse({"error": "Forbidden — batch scoring requires analyst or admin role"}, status_code=403)
    matrix_def = MATRICES.get(matrix_key)
    if not matrix_def:
        return JSONResponse({"error": "Unknown matrix"}, status_code=404)

    edges_data = await request.json()
    count = 0

    for cell_key, vals in edges_data.items():
        parts = cell_key.split("|")
        if len(parts) != 2:
            continue
        src_part, tgt_part = parts
        src_type, src_id = src_part.split(":", 1)
        tgt_type, tgt_id = tgt_part.split(":", 1)

        edge = (
            db.query(ProjectEdge)
            .filter(
                ProjectEdge.project_id == project_id,
                ProjectEdge.source_type == src_type,
                ProjectEdge.source_id == src_id,
                ProjectEdge.target_type == tgt_type,
                ProjectEdge.target_id == tgt_id,
            )
            .first()
        )

        if not edge:
            if not vals.get("impact"):
                continue  # skip empty cells
            edge = ProjectEdge(
                project_id=project_id,
                source_type=src_type, source_id=src_id,
                target_type=tgt_type, target_id=tgt_id,
                matrix_type=matrix_def["matrix_type"],
            )
            db.add(edge)

        edge.impact = vals.get("impact") or None
        edge.impact_note = vals.get("impact_note") or None
        edge.current_level = vals.get("current_level") or None
        edge.current_note = vals.get("current_note") or None
        edge.target_level = vals.get("target_level") or None
        edge.target_note = vals.get("target_note") or None
        edge.fulfillment = vals.get("fulfillment") or None
        edge.fulfillment_note = vals.get("fulfillment_note") or None
        count += 1

    if user and count > 0:
        log_action(db, user, "scored",
                   f"Batch saved {count} cells in {matrix_key} matrix",
                   entity_type="edge", entity_id=f"batch-{matrix_key}",
                   project_id=project_id)

    db.commit()
    return JSONResponse({"status": "ok", "saved": count})


@router.post("/{matrix_key}/batch-activations")
async def batch_activations(
    request: Request,
    project_id: int,
    matrix_key: str,
    db: Session = Depends(get_db),
):
    """Save activation checkbox states from matrix header."""
    user = get_current_user(request, db)

    body = await request.json()
    from core.api_helpers import body_map
    activations = body_map(body.get("activations"))
    count = 0

    for dom_node_id, is_active in activations.items():
        act = (
            db.query(DOMActivation)
            .filter(DOMActivation.project_id == project_id,
                    DOMActivation.dom_node_id == dom_node_id)
            .first()
        )
        if act:
            if act.active != is_active:
                act.active = is_active
                count += 1
        elif is_active:
            act = DOMActivation(
                project_id=project_id,
                dom_node_id=dom_node_id,
                active=True,
                drill_down=False,
                driver="matrix",
            )
            db.add(act)
            count += 1

    if user and count > 0:
        log_action(db, user, "updated",
                   f"Updated {count} capability activations from {matrix_key} matrix",
                   entity_type="activation", entity_id=f"batch-{matrix_key}",
                   project_id=project_id)

    db.commit()
    return JSONResponse({"status": "ok", "updated": count})


# ══════════════════════════════════════════════════════════════════════
# Score Bridge — Proposal Arbitration (Section 11, Design Doc v1.1)
# ══════════════════════════════════════════════════════════════════════

@router.post("/{matrix_key}/arbitrate")
async def arbitrate_proposal(
    request: Request,
    project_id: int,
    matrix_key: str,
    db: Session = Depends(get_db),
):
    """
    Apply analyst arbitration decision on a pending score proposal.
    Actions: apply / keep / merge / rollback
    """

    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    body = await request.json()
    action = body.get("action")  # apply / keep / merge / rollback
    source_type = body.get("source_type")
    source_id = str(body.get("source_id", ""))
    target_type = body.get("target_type")
    target_id = str(body.get("target_id", ""))
    comment = body.get("comment", "")
    merge_score = body.get("merge_score")  # int 0-4, only for merge

    # Scope guard — arbitration is a write on the target node
    scope = get_user_scope(db, user, project_id)
    if check_node_write(scope, target_id) == "view":
        return JSONResponse({"error": "Forbidden — insufficient scope"}, status_code=403)

    if action not in ("apply", "keep", "merge", "rollback"):
        return JSONResponse({"error": "Invalid action"}, status_code=400)

    # Find the edge
    edge = db.query(ProjectEdge).filter(
        ProjectEdge.project_id == project_id,
        ProjectEdge.source_type == source_type,
        ProjectEdge.source_id == source_id,
        ProjectEdge.target_type == target_type,
        ProjectEdge.target_id == target_id,
    ).first()

    if not edge:
        return JSONResponse({"error": "Edge not found"}, status_code=404)

    if action == "rollback":
        # Find last rollback-eligible audit entry for this edge
        last_entry = db.query(AuditLog).filter(
            AuditLog.entity_type == "matrix_cell",
            AuditLog.entity_id == f"{source_type}:{source_id}|{target_type}:{target_id}",
            AuditLog.project_id == project_id,
            AuditLog.rollback_available == True,
        ).order_by(AuditLog.timestamp.desc()).first()

        if not last_entry:
            return JSONResponse({"error": "No rollback available"}, status_code=400)

        # Reinstate previous score
        _score_to_impact = {
            4: "critical", 3: "highly_significant",
            2: "significant", 1: "some_value", 0: "no_value"
        }
        prev_impact = _score_to_impact.get(last_entry.score_before) if last_entry.score_before is not None else None
        edge.impact = prev_impact
        edge.score_source = last_entry.source_before
        # Re-mark as pending if there was a proposal before
        if last_entry.proposal_id:
            edge.pending_proposal_id = last_entry.proposal_id
        else:
            edge.pending_proposal_id = None

        # Mark previous entry as no longer rollback-available
        last_entry.rollback_available = False

        rollback_entry = AuditLog(
            user_id=user.id,
            action="score_rolled_back",
            entity_type="matrix_cell",
            entity_id=f"{source_type}:{source_id}|{target_type}:{target_id}",
            project_id=project_id,
            description=f"Rolled back score on {source_id}→{target_id}",
            score_before=last_entry.score_after,
            score_after=last_entry.score_before,
            source_before=last_entry.source_after,
            source_after=last_entry.source_before,
            proposal_id=last_entry.proposal_id,
            rollback_available=False,
            rolled_back_by=last_entry.id,
        )
        db.add(rollback_entry)
        db.commit()
        return JSONResponse({"ok": True, "action": "rollback", "impact": prev_impact})

    # For apply / keep / merge — need a pending proposal
    if not edge.pending_proposal_id:
        return JSONResponse({"error": "No pending proposal on this cell"}, status_code=400)

    proposal = db.query(ScoreProposal).filter(
        ScoreProposal.id == edge.pending_proposal_id
    ).first()
    if not proposal:
        return JSONResponse({"error": "Proposal not found"}, status_code=404)

    # Map current impact → numeric score (for audit before)
    _impact_to_score = {
        "critical": 4, "highly_significant": 3,
        "significant": 2, "some_value": 1, "no_value": 0
    }
    _score_to_impact = {v: k for k, v in _impact_to_score.items()}

    score_before = _impact_to_score.get(edge.impact) if edge.impact else None
    source_before = edge.score_source or "manual" if edge.impact else "none"

    if action == "apply":
        new_score = proposal.final_score
        new_source = "ai_applied"
        action_label = "score_applied"
    elif action == "keep":
        new_score = score_before  # unchanged
        new_source = source_before
        action_label = "score_kept"
    else:  # merge
        if merge_score is None or not (0 <= int(merge_score) <= 4):
            return JSONResponse({"error": "merge_score required (0-4)"}, status_code=400)
        new_score = int(merge_score)
        new_source = "merged"
        action_label = "score_merged"

    # Apply to edge
    new_impact = _score_to_impact.get(new_score) if new_score is not None else edge.impact
    if action != "keep":
        edge.impact = new_impact
        edge.score_source = new_source

    # Update proposal bridge fields
    proposal.applied_at = utcnow()
    proposal.applied_by = user.display_name or user.username
    proposal.application_action = action

    # Clear pending state
    edge.pending_proposal_id = None

    # Audit log entry
    audit_entry = AuditLog(
        user_id=user.id,
        action=action_label,
        entity_type="matrix_cell",
        entity_id=f"{source_type}:{source_id}|{target_type}:{target_id}",
        project_id=project_id,
        description=(
            f"{action_label.replace('_', ' ').title()} on {source_id}→{target_id}: "
            f"{score_before}→{new_score}"
            + (f" ({comment})" if comment else "")
        ),
        score_before=score_before,
        score_after=new_score,
        source_before=source_before,
        source_after=new_source,
        proposal_id=proposal.id,
        rollback_available=(action != "keep"),  # keep doesn't change anything, no rollback needed
    )
    db.add(audit_entry)
    db.commit()

    return JSONResponse({
        "ok": True,
        "action": action,
        "impact": new_impact,
        "score": new_score,
        "source": new_source,
    })


# ══════════════════════════════════════════════
# AI Suggest: on-demand mapping proposals
# ══════════════════════════════════════════════

# ── AI Mapping Suggestion Prompts ────────────────────────────────────────────
# Two direction-aware prompts (v0.44-revised):
#   ROW  (descendant): BP/CC → DC  "how much does this BP/CC require this DC?"
#   COLUMN (ascendant): DC → BP/CC "how much is this DC solicited by this BP/CC?"

_SUGGEST_PROMPT_ROW = """You are a STRADA matrix scoring assistant helping map STRADA entities.

Matrix: {matrix_label}
Analysis direction: ROW — assessing how much the source entity depends on or requires the target entity.

Source entity (the row — e.g. a Business Process or Critical Capability):
  Name: {source_name}
  Description: {source_desc}

Target entity (the column — e.g. an active Data Capability):
  Name: {target_name}
  Description: {target_desc}

Current score: {current_score}

Question: Based on their descriptions, how much does the SOURCE entity require or depend on the TARGET entity to function effectively?

Impact scale (0-4):
- 4 Critical: fundamental dependency, without this DC the BP/CC cannot function
- 3 Highly Significant: strong dependency, major impact on effectiveness
- 2 Significant: clear dependency, moderate impact
- 1 Some Value: minor or indirect connection
- 0 No Value: no meaningful relationship

Return a JSON object only:
{{
  "proposed_score": <integer 0-4>,
  "confidence": "high" | "medium" | "low",
  "reasoning": "<2-3 sentences explaining why this BP/CC requires or does not require this DC>"
}}

Return ONLY valid JSON, no markdown, no preamble."""


_SUGGEST_PROMPT_COLUMN = """You are a STRADA matrix scoring assistant helping map STRADA entities.

Matrix: {matrix_label}
Analysis direction: COLUMN — assessing how much the target entity (a BP/CC) solicits or is impacted by the source entity (a DC).

Source entity (the column — an active Data Capability):
  Name: {source_name}
  Description: {source_desc}

Target entity (the row — a validated Business Process or Critical Capability):
  Name: {target_name}
  Description: {target_desc}

Current score: {current_score}

Context: In STRADA, Business Targets depend on Critical Capabilities, which depend on Business Processes, which depend on Data Capabilities. A signal or tension on a DC may propagate upward and affect the BPs that rely on it.

Question: Based on their descriptions, how much does the TARGET entity (BP/CC) rely on or is impacted by the SOURCE entity (DC)?
If signals or tensions are detected on this DC, how significantly would this BP/CC be affected?

Impact scale (0-4):
- 4 Critical: this BP/CC fundamentally relies on this DC — any DC degradation directly breaks the BP/CC
- 3 Highly Significant: strong reliance — DC degradation would significantly impair this BP/CC
- 2 Significant: clear reliance — DC degradation would have moderate impact on this BP/CC
- 1 Some Value: minor or indirect reliance
- 0 No Value: this BP/CC does not meaningfully rely on this DC

Return a JSON object only:
{{
  "proposed_score": <integer 0-4>,
  "confidence": "high" | "medium" | "low",
  "reasoning": "<2-3 sentences explaining how this BP/CC relies on this DC and the potential propagation impact>"
}}

Return ONLY valid JSON, no markdown, no preamble."""


_SUGGEST_PROMPT_COLUMN_CC_BP = """You are a STRADA matrix scoring assistant helping map STRADA entities.

Matrix: {matrix_label}
Analysis direction: COLUMN — assessing how much the source entity (a BP) supports or enables the target entity (a CC).

Source entity (the column — a validated Business Process):
  Name: {source_name}
  Description: {source_desc}

Target entity (the row — a validated Critical Capability):
  Name: {target_name}
  Description: {target_desc}

Current score: {current_score}

Context: In STRADA, Critical Capabilities depend on Business Processes to be exercised.
A BP that is disrupted, degraded or improved will directly affect the CCs that rely on it.

Question: Based on their descriptions, how much does the TARGET entity (CC) rely on or is supported by the SOURCE entity (BP)?
If signals or tensions are detected on this BP, how significantly would this CC be affected?

Impact scale (0-4):
- 4 Critical: this CC fundamentally relies on this BP — any BP disruption breaks the CC
- 3 Highly Significant: strong reliance — BP disruption would significantly impair this CC
- 2 Significant: clear reliance — BP disruption would have moderate impact on this CC
- 1 Some Value: minor or indirect reliance
- 0 No Value: this CC does not meaningfully rely on this BP

Return a JSON object only:
{{
  "proposed_score": <integer 0-4>,
  "confidence": "high" | "medium" | "low",
  "reasoning": "<2-3 sentences explaining how this CC relies on this BP and the potential propagation impact>"
}}

Return ONLY valid JSON, no markdown, no preamble."""


# Backward-compat alias (used by older callers if any)
_SUGGEST_PROMPT = _SUGGEST_PROMPT_ROW

# Dedicated prompt for BT→CC matrix
# A Business Target is a strategic outcome; a Critical Capability is a cross-functional
# organisational capability required to deliver it. The relationship is NOT binary:
# most BTs require several CCs to varying degrees.
_SUGGEST_PROMPT_BT_CC = """You are a STRADA matrix scoring assistant.

Matrix: Business Targets → Critical Capabilities (BT→CC)
Task: assess how much the source Business Target REQUIRES the target Critical Capability to be achieved.

Business Target (source — what the organisation wants to achieve):
  Name: {source_name}
  Description: {source_desc}

Critical Capability (target — an organisational capability that may be needed):
  Name: {target_name}
  Description: {target_desc}

Current score: {current_score}

Scoring guidance:
- Most Business Targets require 3-6 Critical Capabilities significantly — not all of them.
- Score 4 (Critical) ONLY when the CC is strictly necessary: without it, the BT fundamentally cannot be achieved.
- Score 3 (Highly Significant) when the CC strongly enables the BT but alternatives exist.
- Score 2 (Significant) when the CC meaningfully contributes but the BT can partially succeed without it.
- Score 1 (Some Value) for a minor or indirect contribution.
- Score 0 (No Value) when there is no meaningful relationship.
- AVOID scoring everything 4. A Business Target typically has at most 2-3 Critical dependencies.

Impact scale:
- 4 Critical: CC is strictly necessary for BT achievement
- 3 Highly Significant: CC strongly enables BT, major impact if absent
- 2 Significant: CC contributes meaningfully, moderate impact if absent
- 1 Some Value: minor or indirect contribution
- 0 No Value: no meaningful relationship

Return a JSON object only:
{{
  "proposed_score": <integer 0-4>,
  "confidence": "high" | "medium" | "low",
  "reasoning": "<2-3 sentences explaining the specific dependency or lack thereof>"
}}

Return ONLY valid JSON, no markdown, no preamble."""


_IMPACT_LABELS = {
    "critical": "Critical", "highly_significant": "High",
    "significant": "Signif.", "some_value": "Some", "no_value": "None", None: "—"
}

# Module-level mappings — used by ai_suggest_mapping and apply endpoints
_IMPACT_TO_SCORE: dict = {
    "critical":           4,
    "highly_significant": 3,
    "significant":        2,
    "some_value":         1,
    "no_value":           0,
    None:                 None,
}
_SCORE_TO_IMPACT: dict = {v: k for k, v in _IMPACT_TO_SCORE.items() if v is not None}


@router.post("/{matrix_key}/ai-suggest", response_class=JSONResponse)
async def ai_suggest_mapping(
    request:    Request,
    project_id: int,
    matrix_key: str,
    db: Session = Depends(get_db),
):
    """
    Start a single-row/column AI suggest as a background job (in-memory).
    Returns {job_id} immediately (HTTP 202).
    Frontend polls /batch/{job_id} for status + results.
    """
    if matrix_key not in ("bt_cc", "cc_bp", "bp_dc"):
        return JSONResponse({"error": "AI suggest only available for bt_cc / cc_bp / bp_dc"}, status_code=400)

    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    body        = await request.json()
    source_id   = str(body.get("source_id", "")).strip()
    source_type = body.get("source_type", "project_node")
    direction   = body.get("direction", "row")

    if direction not in ("row", "column"):
        return JSONResponse({"error": "direction must be 'row' or 'column'"}, status_code=400)

    if not source_id or not source_id.lstrip("-").isdigit():
        return JSONResponse(
            {"error": "No source selected. Please choose a row or column before running AI Suggest."},
            status_code=400,
        )

    api_key = _get_api_key_static(db)
    from core.pipeline._anthropic import unavailable_reason
    reason = unavailable_reason(db, api_key)          # a local engine needs no key
    if reason:
        return JSONResponse({"error": reason}, status_code=400)

    # Same launcher as the batch route: recorded as a task, stoppable, resumable.
    from api.routes.matrix_batch import launch_batch
    job = launch_batch(
        project_id=project_id, matrix_key=matrix_key, direction=direction,
        targets=[{"source_id": source_id, "source_type": source_type, "label": source_id}],
        api_key=api_key, user_id=user.id,
    )
    job_id = job.job_id
    logger.info("ai_suggest_mapping: job %s launched for source %s", job_id, source_id)
    return JSONResponse({"ok": True, "task_id": job_id, "job_id": job_id}, status_code=202)


@router.post("/{matrix_key}/ai-suggest/skip", response_class=JSONResponse)
async def skip_ai_suggestion(
    request: Request, project_id: int, matrix_key: str,
    db: Session = Depends(get_db),
):
    """Record an analyst skip for LLM calibration (fire-and-forget)."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"ok": False}, status_code=401)
    try:
        body = await request.json()
        from packages.matrices.services.ai_calibration_service import record_analyst_action
        record_analyst_action(
            db,
            project_id    = project_id,
            matrix_key    = matrix_key,
            source_id     = str(body.get("source_id", "")),
            target_id     = str(body.get("target_id", "")),
            ai_confidence = body.get("confidence", "medium"),
            proposed_score= body.get("proposed_score"),
            analyst_action= "skip",
            analyst_id    = user.id,
        )
        db.commit()
    except Exception as e:
        logger.debug("ai_calibration skip record failed: %s", e)
    return JSONResponse({"ok": True})


@router.post("/{matrix_key}/ai-suggest/accept", response_class=JSONResponse)
async def accept_ai_suggestion(
    request: Request,
    project_id: int,
    matrix_key: str,
    db: Session = Depends(get_db),
):
    """
    Accept a single AI suggestion: create a ScoreProposal and link it to the
    edge as a pending proposal (feeding directly into the Score Bridge).
    """

    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    body = await request.json()
    source_type = body.get("source_type", "project_node")
    source_id = str(body.get("source_id", ""))
    target_type = body.get("target_type", "dom_node")
    target_id = str(body.get("target_id", ""))
    proposed_score = body.get("proposed_score")
    reasoning = body.get("reasoning", "")
    confidence = body.get("confidence", "medium")

    if proposed_score is None:
        return JSONResponse({"error": "proposed_score required"}, status_code=400)

    matrix_def = MATRICES.get(matrix_key)
    proposed_impact = _SCORE_TO_IMPACT.get(int(proposed_score))

    # Get or create a sentinel AnalysisRun for on-demand AI suggestions.
    # ScoreProposal.analysis_run_id is NOT NULL in the existing DB schema,
    # so we use a reusable sentinel run rather than migrate the column.
    sentinel = db.query(AnalysisRun).filter(
        AnalysisRun.project_id == project_id,
        AnalysisRun.label == "__ai_suggest__",
    ).first()
    if not sentinel:
        sentinel = AnalysisRun(
            project_id=project_id,
            launched_by=user.id,
            run_number=0,
            label="__ai_suggest__",
            description="Sentinel run for on-demand AI mapping suggestions.",
            status="completed",
            document_count=0,
            passage_count=0,
        )
        db.add(sentinel)
        db.flush()

    # Find or create edge
    edge = db.query(ProjectEdge).filter(
        ProjectEdge.project_id == project_id,
        ProjectEdge.matrix_type == matrix_def["matrix_type"],
        ProjectEdge.source_type == source_type,
        ProjectEdge.source_id == source_id,
        ProjectEdge.target_type == target_type,
        ProjectEdge.target_id == target_id,
    ).first()

    if not edge:
        edge = ProjectEdge(
            project_id=project_id,
            matrix_type=matrix_def["matrix_type"],
            source_type=source_type,
            source_id=source_id,
            target_type=target_type,
            target_id=target_id,
        )
        db.add(edge)
        db.flush()

    # Create a ScoreProposal linked to the sentinel run
    proposal = ScoreProposal(
        analysis_run_id=sentinel.id,  # sentinel run for on-demand suggestions
        project_id=project_id,
        matrix_type=matrix_key,
        source_entity_id=source_id,
        target_entity_id=target_id,
        proposed_score=int(proposed_score),
        final_score=int(proposed_score),
        confidence_level=confidence,
        reasoning=reasoning,
        evidence_summary="Generated by AI Suggest on demand.",
        status="validated",
    )
    db.add(proposal)
    db.flush()

    # Record current score for rollback
    current_impact = edge.impact
    current_score = _IMPACT_TO_SCORE.get(current_impact)
    current_source = getattr(edge, "score_source", None) or "manual"

    # Apply directly to edge (skip the pending state — analyst already reviewed)
    edge.impact = proposed_impact
    edge.score_source = "ai_applied"
    edge.pending_proposal_id = None
    # Pre-fill impact_note with AI reasoning so it appears in the Score dialog
    if reasoning and not edge.impact_note:
        edge.impact_note = reasoning

    proposal.applied_at = utcnow()
    proposal.applied_by = user.display_name or user.username
    proposal.application_action = "applied"

    # Audit
    audit = AuditLog(
        user_id=user.id,
        action="ai_suggestion_accepted",
        entity_type="matrix_cell",
        entity_id=f"{source_type}:{source_id}|{target_type}:{target_id}",
        project_id=project_id,
        description=f"AI suggestion accepted: {source_id}→{target_id} = {proposed_impact}",
        score_before=current_score,
        score_after=int(proposed_score),
        source_before=current_source,
        source_after="ai_applied",
        proposal_id=proposal.id,
        rollback_available=True,
    )
    db.add(audit)
    db.commit()

    # Record for LLM calibration (P1)
    try:
        from packages.matrices.services.ai_calibration_service import record_analyst_action
        record_analyst_action(
            db,
            project_id    = project_id,
            matrix_key    = matrix_key,
            source_id     = source_id,
            target_id     = target_id,
            ai_confidence = confidence,
            proposed_score= int(proposed_score),
            analyst_action= "accept",
            analyst_id    = user.id,
        )
        db.commit()
    except Exception as _cal_e:
        logger.debug("ai_calibration record failed: %s", _cal_e)

    return JSONResponse({
        "ok": True,
        "impact": proposed_impact,
        "impact_label": _IMPACT_LABELS.get(proposed_impact, "—"),
        "impact_note": edge.impact_note or "",
        "source": "ai_applied",
        "source_type": source_type,
        "source_id": source_id,
        "target_type": target_type,
        "target_id": target_id,
    })

# ── Multi-period comparison (Sprint 2) ───────────────────────────────────────

@router.get("/{matrix_key}/compare", response_class=JSONResponse)
def matrix_compare(
    request: Request,
    project_id: int,
    matrix_key: str,
    run_a: int,
    run_b: int,
    db: Session = Depends(get_db),
):
    """
    Return score deltas between two CollectionRuns for this matrix.

    Query params:
      run_a  : baseline CollectionRun.id
      run_b  : comparison CollectionRun.id

    Returns delta rows: {source_id, target_id, delta_status, impact, previous_impact, ...}
    Plus summary stats: {changed, new, removed, total_scored}
    """
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    matrix_def = MATRICES.get(matrix_key)
    if not matrix_def:
        return JSONResponse({"error": "Unknown matrix"}, status_code=400)

    from packages.collection_runs.services.collection_run_service import get_score_deltas
    from core.models import CollectionRun

    # Validate both runs belong to this project
    for run_id in (run_a, run_b):
        run = db.query(CollectionRun).filter(
            CollectionRun.id == run_id,
            CollectionRun.project_id == project_id,
        ).first()
        if not run:
            return JSONResponse(
                {"error": f"CollectionRun {run_id} not found in project"},
                status_code=404,
            )

    deltas = get_score_deltas(
        db,
        project_id  = project_id,
        run_a_id    = run_a,
        run_b_id    = run_b,
        matrix_type = matrix_def["matrix_type"],
    )

    # Summary stats
    changed = sum(1 for d in deltas if d["delta_status"] == "changed")
    new_    = sum(1 for d in deltas if d["delta_status"] == "new")
    removed = sum(1 for d in deltas if d["delta_status"] == "removed")

    return JSONResponse({
        "ok":         True,
        "run_a":      run_a,
        "run_b":      run_b,
        "matrix_key": matrix_key,
        "deltas":     deltas,
        "summary": {
            "changed": changed,
            "new":     new_,
            "removed": removed,
            "total_changes": len(deltas),
        },
    })


@router.get("/{matrix_key}/compare/periods", response_class=JSONResponse)
def matrix_compare_periods(
    request: Request,
    project_id: int,
    matrix_key: str,
    db: Session = Depends(get_db),
):
    """List available CollectionRuns for this project (for the Compare period selector)."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    from core.models import CollectionRun
    runs = db.query(CollectionRun).filter(
        CollectionRun.project_id == project_id,
        CollectionRun.status     == "closed",
    ).order_by(CollectionRun.closed_at.desc()).all()

    return JSONResponse({"ok": True, "periods": [
        {
            "id":           r.id,
            "period_label": r.period_label,
            "is_baseline":  r.is_baseline,
            "closed_at":    r.closed_at.isoformat() if r.closed_at else None,
        }
        for r in runs
    ]})
