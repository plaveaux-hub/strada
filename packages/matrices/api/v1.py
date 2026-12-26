"""
/api/v1/projects/{project_id}/matrix — REST API endpoints
/api/v1/projects/{project_id}/nodes  — Node CRUD endpoints

Follows STRADA API conventions.
"""

from typing import Optional

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from packages.core.auth.api_deps import require_api_user, require_project_member

from ..models import Project, MATRICES, LEVEL_LABELS
from ..services import edge_service, dom_service, node_service, dc_re_link_service, re_actor_service, re_plan_service, re_effect_service, re_ai_service, re_followup_service
from .schemas import (
    CellScoreRequest, BatchScoreRawRequest, BatchActivationsRequest,
    NodeCreate, NodeUpdate, DCRELinkRequest, REPlanRequest, REMilestoneRequest, RETransitionRequest, StrategicPeriodRequest, REEffectRequest, REAIProposeRequest, REAIDecisionRequest, REActorRequest, REVerifyRequest, RERunningCostActualRequest,
)
from starlette.concurrency import run_in_threadpool  # slow sync work off the event loop


router = APIRouter(prefix="/api/v1/projects", tags=["matrices-api"],
    dependencies=[Depends(require_project_member())],
)


def _get_db():
    """Get database session — StorageProvider with fallback."""
    try:
        from packages.core.database.provider import get_storage
        storage = get_storage()          # the shared provider: one engine for the whole process
        with storage.get_session() as db:
            yield db
    except ImportError:
        from core.database import SessionLocal
        db = SessionLocal()
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()


def _error(code: str, message: str, status: int = 400, details: dict = None):
    return JSONResponse(
        {"error": {"code": code, "message": message, "details": details or {}}},
        status_code=status,
    )


def _get_project(db: Session, project_id: int):
    return db.query(Project).filter(Project.id == project_id).first()


# ══════════════════════════════════════════════════
# MATRIX SCORING
# ══════════════════════════════════════════════════

@router.get("/{project_id}/matrix/{matrix_key}")
async def get_matrix(
    project_id: int, matrix_key: str, db: Session = Depends(_get_db)
):
    """Get matrix data: rows, columns, and scored edges."""
    project = _get_project(db, project_id)
    if not project:
        return _error("PROJECT_NOT_FOUND", f"Project {project_id} not found", 404)

    matrix_def = MATRICES.get(matrix_key)
    if not matrix_def:
        return _error("MATRIX_NOT_FOUND", f"Unknown matrix: {matrix_key}", 404)

    # Rows
    if matrix_def["source_level"] == "dom_node":
        rows = dom_service.get_dom_targets(db, project_id)
    else:
        rows = node_service.get_project_items(db, project_id, matrix_def["source_level"])

    # Columns
    if matrix_def["target_level"] == "dom_node":
        hierarchy, cols = dom_service.get_dom_hierarchy(db, project_id)
    else:
        cols = node_service.get_project_items(db, project_id, matrix_def["target_level"])
        hierarchy = None

    # Edges
    edge_map = edge_service.get_edge_map(db, project_id, matrix_def["matrix_type"])
    edges_data = {}
    for key, e in edge_map.items():
        edges_data[key] = {
            "impact": e.impact,
            "impact_note": e.impact_note,
            "current_level": e.current_level,
            "current_note": e.current_note,
            "target_level": e.target_level,
            "target_note": e.target_note,
            "fulfillment": e.fulfillment,
            "fulfillment_note": e.fulfillment_note,
        }

    return {
        "data": {
            "matrix_key": matrix_key,
            "matrix_def": matrix_def,
            "rows": rows,
            "cols": cols,
            "edges": edges_data,
            "hierarchy": hierarchy,
        }
    }


@router.post("/{project_id}/matrix/{matrix_key}/score")
async def score_single_cell(
    project_id: int, matrix_key: str, body: CellScoreRequest,
    db: Session = Depends(_get_db),
    current_user = Depends(require_api_user),
):
    """Score a single matrix cell."""
    project = _get_project(db, project_id)
    if not project:
        return _error("PROJECT_NOT_FOUND", f"Project {project_id} not found", 404)

    try:
        edge = edge_service.score_cell(
            db, project_id, matrix_key,
            source_type=body.source_type,
            source_id=body.source_id,
            target_type=body.target_type,
            target_id=body.target_id,
            scores={k: getattr(body.scores, k, None) for k in (
                "impact", "impact_note", "current_level", "current_note",
                "target_level", "target_note", "fulfillment", "fulfillment_note",
            )},
        )
    except ValueError as e:
        return _error("MATRIX_NOT_FOUND", "Matrix or node not found", 404)

    return {"data": {"id": edge.id, "scored": True}}


@router.post("/{project_id}/matrix/{matrix_key}/batch-score")
async def batch_score(
    project_id: int, matrix_key: str, body: BatchScoreRawRequest,
    db: Session = Depends(_get_db),
    current_user = Depends(require_api_user),
):
    """Batch save multiple matrix cells."""
    project = _get_project(db, project_id)
    if not project:
        return _error("PROJECT_NOT_FOUND", f"Project {project_id} not found", 404)

    try:
        count = edge_service.batch_score(db, project_id, matrix_key, body.cells)
    except ValueError as e:
        return _error("MATRIX_NOT_FOUND", "Matrix or node not found", 404)

    return {"data": {"saved": count}}


@router.post("/{project_id}/matrix/{matrix_key}/batch-activations")
async def batch_activations(
    project_id: int, matrix_key: str, body: BatchActivationsRequest,
    db: Session = Depends(_get_db),
    current_user = Depends(require_api_user),
):
    """Update DOM activation checkbox states from matrix header."""
    project = _get_project(db, project_id)
    if not project:
        return _error("PROJECT_NOT_FOUND", f"Project {project_id} not found", 404)

    activations = body.activations
    count = dom_service.batch_update_activations(db, project_id, activations)

    return {"data": {"updated": count}}


# ══════════════════════════════════════════════════
# PROJECT NODES (BT, CC, BP, RE)
# ══════════════════════════════════════════════════

@router.get("/{project_id}/nodes/catalogue")
def nodes_catalogue(project_id: int, db: Session = Depends(_get_db)):
    """The BT → CC → BP → DC chain of the project for the focus diagram of the DC Dashboard: nodes with the ids they
    are linked to by a scored matrix cell. Declared before /nodes/{level}, which would read "catalogue" as a level."""
    from core.models import DOMActivation, DOMNode, ProjectEdge, ProjectNode
    if not _get_project(db, project_id):
        return _error("PROJECT_NOT_FOUND", f"Project {project_id} not found", 404)
    short = {"business_target": "bt", "critical_capability": "cc", "business_process": "bp"}
    nodes = {str(n.id): {"id": str(n.id), "name": n.name, "level": short[n.level], "links": []}
             for n in db.query(ProjectNode).filter(ProjectNode.project_id == project_id,
                                                   ProjectNode.level.in_(list(short))).all()}
    nodes.update({i: {"id": i, "name": label, "level": "dc", "links": []}
                  for i, label in db.query(DOMNode.id, DOMNode.label_en)
                  .join(DOMActivation, DOMActivation.dom_node_id == DOMNode.id)
                  .filter(DOMActivation.project_id == project_id, DOMActivation.active.is_(True)).all()})
    for a, b in db.query(ProjectEdge.source_id, ProjectEdge.target_id).filter(
            ProjectEdge.project_id == project_id, ProjectEdge.impact.isnot(None)).all():
        if a in nodes and b in nodes:
            nodes[a]["links"].append(b)
            nodes[b]["links"].append(a)
    return {"nodes": list(nodes.values())}


@router.get("/{project_id}/nodes/{level}")
async def list_nodes(
    project_id: int, level: str, db: Session = Depends(_get_db)
):
    """List nodes for a STRADA level as a flat tree."""
    project = _get_project(db, project_id)
    if not project:
        return _error("PROJECT_NOT_FOUND", f"Project {project_id} not found", 404)
    if level not in LEVEL_LABELS:
        return _error("INVALID_LEVEL", f"Unknown level: {level}", 400)

    nodes = node_service.list_nodes_tree(db, project_id, level)
    data = [
        {
            "id": n.id, "name": n.name, "description": n.description,
            "parent_id": n.parent_id, "sort_order": n.sort_order,
            "depth": getattr(n, "_depth", 0),
            "node_subtype": n.node_subtype,
            "dc_node_id": n.dc_node_id,
        }
        for n in nodes
    ]
    return {"data": data, "meta": {"level": level, "total": len(data)}}


@router.post("/{project_id}/nodes/{level}", status_code=201)
async def add_node(
    project_id: int, level: str, body: NodeCreate,
    db: Session = Depends(_get_db),
    current_user = Depends(require_api_user),
):
    """Add a new node."""
    project = _get_project(db, project_id)
    if not project:
        return _error("PROJECT_NOT_FOUND", f"Project {project_id} not found", 404)

    try:
        node = node_service.add_node(
            db, project_id, level,
            name=body.name,
            description=body.description or "",
            parent_id=body.parent_id,
        )
        # RE semantic fields
        if body.node_subtype is not None:
            node.node_subtype = body.node_subtype
        if body.dc_node_id is not None:
            node.dc_node_id = body.dc_node_id
        db.commit()
    except ValueError as e:
        return _error("INVALID_LEVEL", "Invalid DOM level specified", 400)

    return {
        "data": {
            "id": node.id, "name": node.name, "level": level,
            "parent_id": node.parent_id, "sort_order": node.sort_order,
            "node_subtype": node.node_subtype, "dc_node_id": node.dc_node_id,
        }
    }


@router.patch("/{project_id}/nodes/{level}/{node_id}")
async def update_node(
    project_id: int, level: str, node_id: int, body: NodeUpdate,
    db: Session = Depends(_get_db),
    current_user = Depends(require_api_user),
):
    """Update a node."""
    from ..models import ProjectNode
    node = db.get(ProjectNode, node_id)
    if not node or node.project_id != project_id:
        return _error("NODE_NOT_FOUND", f"Node {node_id} not found", 404)

    old_name = node_service.update_node(
        db, node,
        name=body.name if body.name is not None else node.name,
        description=body.description if body.description is not None else (node.description or ""),
        parent_id=body.parent_id if body.parent_id is not None else node.parent_id,
    )
    # RE semantic fields — only update if explicitly provided
    if body.node_subtype is not None:
        node.node_subtype = body.node_subtype
    if body.dc_node_id is not None:
        node.dc_node_id = body.dc_node_id
    db.commit()

    return {"data": {"id": node.id, "name": node.name, "old_name": old_name,
                     "node_subtype": node.node_subtype, "dc_node_id": node.dc_node_id}}


@router.delete("/{project_id}/nodes/{level}/{node_id}")
async def delete_node(
    project_id: int, level: str, node_id: int,
    db: Session = Depends(_get_db),
    current_user = Depends(require_api_user),
):
    """Delete a node (reparents children)."""
    from ..models import ProjectNode
    node = db.get(ProjectNode, node_id)
    if not node or node.project_id != project_id:
        return _error("NODE_NOT_FOUND", f"Node {node_id} not found", 404)

    name = node.name
    reparented = node_service.delete_node(db, node)

    return {"data": {"id": node_id, "name": name, "deleted": True, "reparented": reparented}}


@router.post("/{project_id}/nodes/{level}/{node_id}/validate")
async def validate_node(
    project_id: int, level: str, node_id: int,
    db: Session = Depends(_get_db),
    current_user = Depends(require_api_user),
):
    """Set node status to 'validated'."""
    from ..models import ProjectNode
    node = db.get(ProjectNode, node_id)
    if not node or node.project_id != project_id:
        return _error("NODE_NOT_FOUND", f"Node {node_id} not found", 404)

    old_status = node_service.validate_node(db, node)
    return {"data": {"id": node.id, "name": node.name, "status": "validated", "old_status": old_status}}


@router.post("/{project_id}/nodes/{level}/{node_id}/unvalidate")
async def unvalidate_node(
    project_id: int, level: str, node_id: int,
    db: Session = Depends(_get_db),
    current_user = Depends(require_api_user),
):
    """Reset node status to 'draft'."""
    from ..models import ProjectNode
    node = db.get(ProjectNode, node_id)
    if not node or node.project_id != project_id:
        return _error("NODE_NOT_FOUND", f"Node {node_id} not found", 404)

    node_service.unvalidate_node(db, node)
    return {"data": {"id": node.id, "name": node.name, "status": "draft"}}


# ── DC→RE Link endpoints (IDF edge metadata, v0.34 — m040) ───────────────────

@router.get("/{project_id}/matrix/dc_re/link")
async def get_dc_re_link(
    project_id: int,
    dc_node_id: str,
    re_node_id: int,
    db: Session = Depends(_get_db),
    current_user = Depends(require_api_user),
):
    """Return the DCRELink for a DC→RE cell, or null if not yet qualified."""
    project = _get_project(db, project_id)
    if not project:
        return _error("PROJECT_NOT_FOUND", f"Project {project_id} not found", 404)

    link = dc_re_link_service.get_link(
        db, project_id=project_id, dc_node_id=dc_node_id, re_node_id=re_node_id
    )
    return {"data": dc_re_link_service.serialize(link) if link else None}


@router.post("/{project_id}/matrix/dc_re/link", status_code=200)
async def upsert_dc_re_link(
    project_id: int,
    body: DCRELinkRequest,
    db: Session = Depends(_get_db),
    current_user = Depends(require_api_user),
):
    """Create or update DCRELink metadata for a DC→RE cell."""
    project = _get_project(db, project_id)
    if not project:
        return _error("PROJECT_NOT_FOUND", f"Project {project_id} not found", 404)

    try:
        link = dc_re_link_service.upsert_link(
            db,
            project_id=project_id,
            dc_node_id=body.dc_node_id,
            re_node_id=body.re_node_id,
            reliance=body.reliance,
            criticality=body.criticality,
            dc_action=body.dc_action,
            ownership=body.ownership,
            contribution_type=body.contribution_type,
            notes=body.notes,
            user_id=getattr(current_user, "id", None),
            **({"budget_share": body.budget_share} if "budget_share" in body.model_fields_set else {}),
            **({"required_level": body.required_level} if "required_level" in body.model_fields_set else {}),
        )
    except ValueError as e:
        return _error("INVALID_VALUE", str(e), 400)

    return {"data": dc_re_link_service.serialize(link)}


@router.delete("/{project_id}/matrix/dc_re/link")
async def delete_dc_re_link(
    project_id: int,
    dc_node_id: str,
    re_node_id: int,
    db: Session = Depends(_get_db),
    current_user = Depends(require_api_user),
):
    """Remove DCRELink qualification from a cell."""
    project = _get_project(db, project_id)
    if not project:
        return _error("PROJECT_NOT_FOUND", f"Project {project_id} not found", 404)

    deleted = dc_re_link_service.delete_link(
        db, project_id=project_id, dc_node_id=dc_node_id, re_node_id=re_node_id
    )
    return {"data": {"deleted": deleted}}


# ══════════════════════════════════════════════════
# REALIZATION PLAN (m086)
# ══════════════════════════════════════════════════

def _can_write(db: Session, user, project_id: int) -> bool:
    from core.auth import get_project_role
    return get_project_role(db, user, project_id) in ("admin", "analyst")


@router.get("/{project_id}/realizations/{re_node_id}/plan")
async def get_re_plan(project_id: int, re_node_id: int, db: Session = Depends(_get_db),
                      current_user = Depends(require_api_user)):
    """Plan of a realization (null when none yet)."""
    if not _get_project(db, project_id):
        return _error("PROJECT_NOT_FOUND", f"Project {project_id} not found", 404)
    plan = re_plan_service.get_plan(db, project_id=project_id, re_node_id=re_node_id)
    return {"data": re_plan_service.serialize(plan) if plan else None}


@router.put("/{project_id}/realizations/{re_node_id}/plan")
async def put_re_plan(project_id: int, re_node_id: int, body: REPlanRequest, db: Session = Depends(_get_db),
                      current_user = Depends(require_api_user)):
    """Create or change the plan. Before approval dates replace the plan; after, they move the forecast."""
    if not _get_project(db, project_id):
        return _error("PROJECT_NOT_FOUND", f"Project {project_id} not found", 404)
    if not _can_write(db, current_user, project_id):
        return _error("FORBIDDEN", "Analyst or admin role required", 403)
    fields = body.model_dump(exclude_unset=True)
    source, reason = fields.pop("source", "analyst"), fields.pop("reason", None)
    start, end = fields.pop("start", None), fields.pop("end", None)
    try:
        plan = re_plan_service.upsert_plan(db, project_id=project_id, re_node_id=re_node_id,
                                           user_id=getattr(current_user, "id", None), source=source,
                                           reason=reason, start=start, end=end, **fields)
    except ValueError as e:
        db.rollback()
        return _error("INVALID_VALUE", str(e), 400)
    re_effect_service.notify_dependency_risks(db, project_id=project_id)
    return {"data": re_plan_service.serialize(plan)}


@router.post("/{project_id}/realizations/{re_node_id}/plan/transition")
async def transition_re_plan(project_id: int, re_node_id: int, body: RETransitionRequest,
                             db: Session = Depends(_get_db), current_user = Depends(require_api_user)):
    """Move the realization along its lifecycle. Approval freezes the baseline."""
    if not _get_project(db, project_id):
        return _error("PROJECT_NOT_FOUND", f"Project {project_id} not found", 404)
    if not _can_write(db, current_user, project_id):
        return _error("FORBIDDEN", "Analyst or admin role required", 403)
    try:
        plan = re_plan_service.transition(db, project_id=project_id, re_node_id=re_node_id, to=body.to,
                                          user_id=getattr(current_user, "id", None), reason=body.reason)
    except ValueError as e:
        db.rollback()
        return _error("INVALID_VALUE", str(e), 400)
    re_effect_service.notify_dependency_risks(db, project_id=project_id)
    return {"data": re_plan_service.serialize(plan)}


@router.get("/{project_id}/realizations/{re_node_id}/plan/revisions")
async def get_re_plan_revisions(project_id: int, re_node_id: int, db: Session = Depends(_get_db),
                                current_user = Depends(require_api_user)):
    plan = re_plan_service.get_plan(db, project_id=project_id, re_node_id=re_node_id)
    return {"data": re_plan_service.revisions(db, plan.id) if plan else []}


@router.get("/{project_id}/dc-plan/{dc_node_id}")
async def get_dc_plan(project_id: int, dc_node_id: str, db: Session = Depends(_get_db),
                      current_user = Depends(require_api_user)):
    """Derived roadmap window and budget of a DC, with the realizations behind every figure."""
    if not _get_project(db, project_id):
        return _error("PROJECT_NOT_FOUND", f"Project {project_id} not found", 404)
    return {"data": re_plan_service.dc_rollup(db, project_id=project_id, dc_node_id=dc_node_id)}


@router.get("/{project_id}/strategic-period")
async def get_strategic_period(project_id: int, db: Session = Depends(_get_db),
                               current_user = Depends(require_api_user)):
    return {"data": re_plan_service.get_strategic_period(db)}


@router.put("/{project_id}/strategic-period")
async def put_strategic_period(project_id: int, body: StrategicPeriodRequest, db: Session = Depends(_get_db),
                               current_user = Depends(require_api_user)):
    """Company parameter (STRADA admin only): horizon of the strategic plan, 3, 5 or 10 years."""
    if getattr(current_user, "role", "") != "admin":
        return _error("FORBIDDEN", "STRADA admin role required", 403)
    try:
        value = re_plan_service.set_strategic_period(db, start_year=body.start_year, years=body.years,
                                                     user_id=getattr(current_user, "id", None))
    except ValueError as e:
        db.rollback()
        return _error("INVALID_VALUE", str(e), 400)
    return {"data": value}


# ── milestones (m114) ─────────────────────────────────────────────────────────

@router.get("/{project_id}/realizations/{re_node_id}/milestones")
async def list_re_milestones(project_id: int, re_node_id: int, db: Session = Depends(_get_db),
                             current_user = Depends(require_api_user)):
    from packages.matrices.services import re_milestone_service as ms
    return {"data": ms.list_for(db, project_id=project_id, re_node_id=re_node_id)}


@router.post("/{project_id}/realizations/{re_node_id}/milestones")
async def add_re_milestone(project_id: int, re_node_id: int, body: REMilestoneRequest,
                           db: Session = Depends(_get_db), current_user = Depends(require_api_user)):
    from packages.matrices.services import re_milestone_service as ms
    if not _can_write(db, current_user, project_id):
        return _error("FORBIDDEN", "Analyst or admin role required", 403)
    try:
        row = ms.add(db, project_id=project_id, re_node_id=re_node_id, name=body.name or "",
                     kind=body.kind or "other", date_label=body.date_label, note=body.note,
                     user_id=getattr(current_user, "id", None))
    except LookupError as e:
        return _error("NOT_FOUND", str(e), 404)
    except ValueError as e:
        db.rollback()
        return _error("INVALID_VALUE", str(e), 400)
    return {"data": ms.serialize(row)}


@router.put("/{project_id}/milestones/{milestone_id}")
async def update_re_milestone(project_id: int, milestone_id: int, body: REMilestoneRequest,
                              db: Session = Depends(_get_db), current_user = Depends(require_api_user)):
    from packages.matrices.services import re_milestone_service as ms
    if not _can_write(db, current_user, project_id):
        return _error("FORBIDDEN", "Analyst or admin role required", 403)
    try:
        row = ms.update(db, project_id=project_id, milestone_id=milestone_id,
                        user_id=getattr(current_user, "id", None), **body.model_dump(exclude_unset=True))
    except LookupError as e:
        return _error("NOT_FOUND", str(e), 404)
    except ValueError as e:
        db.rollback()
        return _error("INVALID_VALUE", str(e), 400)
    return {"data": ms.serialize(row)}


@router.delete("/{project_id}/milestones/{milestone_id}")
async def delete_re_milestone(project_id: int, milestone_id: int, db: Session = Depends(_get_db),
                              current_user = Depends(require_api_user)):
    from packages.matrices.services import re_milestone_service as ms
    if not _can_write(db, current_user, project_id):
        return _error("FORBIDDEN", "Analyst or admin role required", 403)
    try:
        ms.delete(db, project_id=project_id, milestone_id=milestone_id)
    except LookupError as e:
        return _error("NOT_FOUND", str(e), 404)
    return {"data": {"deleted": True}}


# ── effects, dependencies, capability roadmap ─────────────────────────────────

@router.get("/{project_id}/realizations/{re_node_id}/effects")
async def list_re_effects(project_id: int, re_node_id: int, history: bool = False, db: Session = Depends(_get_db),
                          current_user = Depends(require_api_user)):
    return {"data": re_effect_service.list_effects(db, project_id=project_id, re_node_id=re_node_id, history=history)}


@router.put("/{project_id}/realizations/{re_node_id}/effects")
async def put_re_effect(project_id: int, re_node_id: int, body: REEffectRequest, db: Session = Depends(_get_db),
                        current_user = Depends(require_api_user)):
    """Declare an effect, or refine it (new revision; the previous one is kept)."""
    if not _get_project(db, project_id):
        return _error("PROJECT_NOT_FOUND", f"Project {project_id} not found", 404)
    if not _can_write(db, current_user, project_id):
        return _error("FORBIDDEN", "Analyst or admin role required", 403)
    try:
        row = re_effect_service.set_effect(db, project_id=project_id, re_node_id=re_node_id,
                                           user_id=getattr(current_user, "id", None), **body.model_dump())
    except ValueError as e:
        db.rollback()
        return _error("INVALID_VALUE", str(e), 400)
    re_effect_service.notify_dependency_risks(db, project_id=project_id)
    return {"data": re_effect_service.serialize(row, db=db)}


@router.delete("/{project_id}/realizations/{re_node_id}/effects/{effect_id}")
async def delete_re_effect(project_id: int, re_node_id: int, effect_id: int, reason: Optional[str] = None,
                           db: Session = Depends(_get_db), current_user = Depends(require_api_user)):
    if not _can_write(db, current_user, project_id):
        return _error("FORBIDDEN", "Analyst or admin role required", 403)
    ok = re_effect_service.retire_effect(db, effect_id=effect_id, project_id=project_id, reason=reason,
                                         user_id=getattr(current_user, "id", None))
    return {"data": {"retired": ok}}


@router.get("/{project_id}/re-dependencies")
async def get_re_dependencies(project_id: int, db: Session = Depends(_get_db),
                              current_user = Depends(require_api_user)):
    """Effective slippage tolerance and dependents at risk, per realization that others rely on."""
    return {"data": re_effect_service.dependency_report(db, project_id=project_id)}


@router.get("/{project_id}/capability-roadmap")
async def get_capability_roadmap(project_id: int, db: Session = Depends(_get_db),
                                 current_user = Depends(require_api_user)):
    return {"data": re_effect_service.capability_roadmap(db, project_id=project_id)}


# ── AI proposals (the AI proposes, an analyst decides) ────────────────────────

# ── Realization actors (PM, architect, business owner, sponsor) ───────────────

@router.get("/{project_id}/realizations/{re_node_id}/actors")
async def list_re_actors(project_id: int, re_node_id: int, db: Session = Depends(_get_db),
                         current_user = Depends(require_api_user)):
    """Actors of a realization and the people that can be picked (stakeholders and project members)."""
    return {"data": {"actors": re_actor_service.list_actors(db, project_id, re_node_id),
                     "candidates": re_actor_service.candidates(db, project_id)}}


@router.post("/{project_id}/realizations/{re_node_id}/actors")
async def add_re_actor(project_id: int, re_node_id: int, body: REActorRequest, db: Session = Depends(_get_db),
                       current_user = Depends(require_api_user)):
    if not _can_write(db, current_user, project_id):
        return _error("FORBIDDEN", "Analyst or admin role required", 403)
    try:
        a = re_actor_service.add_actor(
            db, project_id, re_node_id, body.role, stakeholder_id=body.stakeholder_id, user_id=body.user_id,
            new_person=body.new_person.model_dump() if body.new_person else None, is_primary=body.is_primary,
            created_by=getattr(current_user, "id", None))
        db.commit()
    except ValueError as e:
        db.rollback()
        return _error("INVALID_VALUE", str(e), 400)
    return {"data": {"id": a.id}}


@router.post("/{project_id}/realizations/{re_node_id}/actors/{actor_id}/primary")
async def set_re_actor_primary(project_id: int, re_node_id: int, actor_id: int, db: Session = Depends(_get_db),
                               current_user = Depends(require_api_user)):
    if not _can_write(db, current_user, project_id):
        return _error("FORBIDDEN", "Analyst or admin role required", 403)
    try:
        re_actor_service.set_primary(db, project_id, re_node_id, actor_id)
        db.commit()
    except ValueError as e:
        db.rollback()
        return _error("INVALID_VALUE", str(e), 404)
    return {"data": {"id": actor_id, "is_primary": True}}


@router.delete("/{project_id}/realizations/{re_node_id}/actors/{actor_id}")
async def remove_re_actor(project_id: int, re_node_id: int, actor_id: int, db: Session = Depends(_get_db),
                          current_user = Depends(require_api_user)):
    if not _can_write(db, current_user, project_id):
        return _error("FORBIDDEN", "Analyst or admin role required", 403)
    try:
        re_actor_service.remove_actor(db, project_id, re_node_id, actor_id)
        db.commit()
    except ValueError as e:
        db.rollback()
        return _error("INVALID_VALUE", str(e), 404)
    return {"data": {"id": actor_id, "removed": True}}


@router.post("/{project_id}/realizations/{re_node_id}/ai/propose")
async def ai_propose(project_id: int, re_node_id: int, body: REAIProposeRequest, db: Session = Depends(_get_db),
                     current_user = Depends(require_api_user)):
    """Generate pending proposals (links, effects, dates, slippage) from the realization's text and evidence."""
    if not _get_project(db, project_id):
        return _error("PROJECT_NOT_FOUND", f"Project {project_id} not found", 404)
    if not _can_write(db, current_user, project_id):
        return _error("FORBIDDEN", "Analyst or admin role required", 403)
    kinds = body.kinds or ["links", "effects", "dates"]
    try:
        out = (await run_in_threadpool(lambda: re_ai_service.propose(db, project_id=project_id, re_node_id=re_node_id, kinds=kinds,
                                    passage_ids=body.passage_ids, evidence_text=body.evidence_text,
                                    user_id=getattr(current_user, "id", None))))
    except ValueError as e:
        db.rollback()
        return _error("INVALID_VALUE", str(e), 400)
    except Exception as e:                                   # LLM unreachable, malformed answer…
        db.rollback()
        # the model server's own message (connection refused, model missing...) helps the analyst
        return _error("LLM_ERROR", f"The proposal could not be generated: {str(e)[:200]}", 502)
    return {"data": out}


@router.get("/{project_id}/realizations/{re_node_id}/ai/proposals")
async def ai_list(project_id: int, re_node_id: int, status: Optional[str] = None, db: Session = Depends(_get_db),
                  current_user = Depends(require_api_user)):
    return {"data": re_ai_service.list_proposals(db, project_id=project_id, re_node_id=re_node_id, status=status)}


@router.get("/{project_id}/ai-proposals/stats")
async def ai_stats(project_id: int, db: Session = Depends(_get_db), current_user = Depends(require_api_user)):
    """Acceptance rate per kind and confidence."""
    return {"data": re_ai_service.stats(db, project_id=project_id)}


@router.post("/{project_id}/ai-proposals/{proposal_id}/accept")
async def ai_accept(project_id: int, proposal_id: int, body: REAIDecisionRequest, db: Session = Depends(_get_db),
                    current_user = Depends(require_api_user)):
    if not _can_write(db, current_user, project_id):
        return _error("FORBIDDEN", "Analyst or admin role required", 403)
    try:
        p = re_ai_service.accept(db, project_id=project_id, proposal_id=proposal_id,
                                 user_id=getattr(current_user, "id", None), edits=body.edits, note=body.note)
    except ValueError as e:
        db.rollback()
        return _error("INVALID_VALUE", str(e), 400)
    re_effect_service.notify_dependency_risks(db, project_id=project_id)
    return {"data": re_ai_service.serialize(p)}


@router.post("/{project_id}/ai-proposals/{proposal_id}/reject")
async def ai_reject(project_id: int, proposal_id: int, body: REAIDecisionRequest, db: Session = Depends(_get_db),
                    current_user = Depends(require_api_user)):
    if not _can_write(db, current_user, project_id):
        return _error("FORBIDDEN", "Analyst or admin role required", 403)
    try:
        p = re_ai_service.reject(db, project_id=project_id, proposal_id=proposal_id,
                                 user_id=getattr(current_user, "id", None), note=body.note)
    except ValueError as e:
        db.rollback()
        return _error("INVALID_VALUE", str(e), 400)
    return {"data": re_ai_service.serialize(p)}


# ── closing the loop: verification, running cost follow-up, portfolio ─────────

@router.get("/{project_id}/realizations/{re_node_id}/verification")
async def get_re_verification(project_id: int, re_node_id: int, db: Session = Depends(_get_db),
                              current_user = Depends(require_api_user)):
    """Each current effect with what the capability state shows and what the analyst verified."""
    return {"data": re_followup_service.verification_summary(db, project_id=project_id, re_node_id=re_node_id)}


@router.post("/{project_id}/effects/{effect_id}/verify")
async def verify_re_effect(project_id: int, effect_id: int, body: REVerifyRequest, db: Session = Depends(_get_db),
                           current_user = Depends(require_api_user)):
    """Record the analyst's verification of an effect after delivery (the human value has the final word)."""
    if not _can_write(db, current_user, project_id):
        return _error("FORBIDDEN", "Analyst or admin role required", 403)
    try:
        e = re_followup_service.verify_effect(db, project_id=project_id, effect_id=effect_id,
                                              user_id=getattr(current_user, "id", None),
                                              verified_level=body.verified_level, note=body.note)
    except ValueError as ex:
        db.rollback()
        return _error("INVALID_VALUE", str(ex), 400)
    return {"data": re_effect_service.serialize(e, db=db)}


@router.put("/{project_id}/realizations/{re_node_id}/running-cost-actual")
async def put_running_cost_actual(project_id: int, re_node_id: int, body: RERunningCostActualRequest,
                                  db: Session = Depends(_get_db), current_user = Depends(require_api_user)):
    if not _can_write(db, current_user, project_id):
        return _error("FORBIDDEN", "Analyst or admin role required", 403)
    try:
        re_followup_service.record_running_cost_actual(db, project_id=project_id, re_node_id=re_node_id,
                                                       year=body.year, amount=body.amount, note=body.note,
                                                       user_id=getattr(current_user, "id", None))
    except ValueError as ex:
        db.rollback()
        return _error("INVALID_VALUE", str(ex), 400)
    items = [i for i in re_followup_service.running_cost_follow_up(db, project_id=project_id)
             if i["re_node_id"] == re_node_id]
    return {"data": items[0] if items else None}


@router.get("/{project_id}/running-cost-follow-up")
async def get_running_cost_follow_up(project_id: int, db: Session = Depends(_get_db),
                                     current_user = Depends(require_api_user)):
    return {"data": re_followup_service.running_cost_follow_up(db, project_id=project_id)}


@router.get("/{project_id}/re-portfolio")
async def get_re_portfolio(project_id: int, db: Session = Depends(_get_db), current_user = Depends(require_api_user)):
    return {"data": re_followup_service.portfolio(db, project_id=project_id)}

