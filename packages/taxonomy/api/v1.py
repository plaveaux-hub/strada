"""
Taxonomy API v1 — REST endpoints for DOM capability hierarchy.

Prefix: /api/v1/taxonomy and /api/v1/projects/{project_id}/taxonomy
"""

from fastapi import APIRouter, Depends, Path
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from packages.core.auth.api_deps import require_api_user

from core.database import get_db
from packages.taxonomy.services import taxonomy_service
from packages.taxonomy.api.schemas import CapabilityToggle, CapabilityDrilldown

router = APIRouter(tags=["taxonomy-api"])


# ── Global Taxonomy ──────────────────────────────

@router.get("/api/v1/taxonomy")
def browse_taxonomy(db: Session = Depends(get_db)):
    """Get the full DOM taxonomy tree."""
    rows = taxonomy_service.get_taxonomy_tree(db)
    stats = taxonomy_service.get_taxonomy_stats(db)
    return {"data": rows, "meta": stats}


@router.get("/api/v1/taxonomy/stats")
def taxonomy_stats(db: Session = Depends(get_db)):
    """Get taxonomy node counts by level."""
    return {"data": taxonomy_service.get_taxonomy_stats(db)}


@router.get("/api/v1/taxonomy/{node_id}/sections")
def node_sections(
    node_id: str = Path(...),
    db: Session = Depends(get_db),
):
    """Get the 15-section detail card for a DOM node."""
    result = taxonomy_service.get_node_sections(db, node_id=node_id)
    if not result:
        return JSONResponse(
            {"error": {"code": "NODE_NOT_FOUND", "message": "DOM node not found"}},
            status_code=404,
        )
    return {"data": result}


# ── Project Capabilities ─────────────────────────

@router.get("/api/v1/projects/{project_id}/taxonomy/capabilities")
def project_capabilities(
    project_id: int = Path(...),
    db: Session = Depends(get_db),
):
    """Get the capabilities table for a project with activation status."""
    rows = taxonomy_service.get_project_capabilities(db, project_id=project_id)
    stats = taxonomy_service.get_activation_stats(db, project_id=project_id)
    return {"data": rows, "meta": stats}


@router.post("/api/v1/projects/{project_id}/taxonomy/capabilities/{dom_node_id}/toggle")
async def toggle_activation(
    body: CapabilityToggle = CapabilityToggle(),
    project_id: int = Path(...),
    dom_node_id: str = Path(...),
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Toggle a capability activation."""
    result = taxonomy_service.toggle_activation(
        db, project_id=project_id, dom_node_id=dom_node_id, active=body.active,
    )
    db.commit()
    return {"data": result}


@router.post("/api/v1/projects/{project_id}/taxonomy/capabilities/{dom_node_id}/drilldown")
async def toggle_drilldown(
    body: CapabilityDrilldown = CapabilityDrilldown(),
    project_id: int = Path(...),
    dom_node_id: str = Path(...),
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Toggle L3 drill-down for a capability."""
    result = taxonomy_service.toggle_drilldown(
        db, project_id=project_id, dom_node_id=dom_node_id,
        driver=body.driver,
        driver_note=body.driver_note,
    )
    if result.get("error"):
        return JSONResponse(
            {"error": {"code": "NOT_FOUND", "message": result["error"]}},
            status_code=404,
        )
    db.commit()
    return {"data": result}


@router.get("/api/v1/projects/{project_id}/taxonomy/stats")
def activation_stats(
    project_id: int = Path(...),
    db: Session = Depends(get_db),
):
    """Get activation statistics for a project."""
    return {"data": taxonomy_service.get_activation_stats(db, project_id=project_id)}
