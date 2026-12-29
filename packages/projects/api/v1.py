"""
/api/v1/projects — REST API endpoints

Follows STRADA API conventions:
- Envelope: { data, meta, links }
- Errors: { error: { code, message, details } }
"""


from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from packages.core.auth.api_deps import require_api_user

from ..models import Project
from ..services import project_service, clone_service
from .schemas import ProjectCreate, ProjectUpdate, ProjectClone


router = APIRouter(prefix="/api/v1/projects", tags=["projects-api"])

DEFAULT_TENANT = "default"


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


def _project_to_dict(p: Project) -> dict:
    return {
        "id": p.id,
        "tenant_id": p.tenant_id,
        "name": p.name,
        "client": p.client,
        "description": p.description,
        "owner_id": p.owner_id,
        "version_label": p.version_label,
        "archived": p.archived,
        "created_at": p.created_at.isoformat() if p.created_at else None,
        "updated_at": p.updated_at.isoformat() if p.updated_at else None,
    }


# ── LIST ──

@router.get("")
async def list_projects(
    db: Session = Depends(_get_db),
    include_archived: bool = False,
):
    """List all projects (active + optionally archived)."""
    active, archived = project_service.list_projects(
        db, DEFAULT_TENANT, include_archived=include_archived,
    )
    all_projects = active + archived
    project_ids = [p.id for p in all_projects]
    stats = project_service.get_project_list_stats(db, project_ids)

    data = []
    for p in all_projects:
        d = _project_to_dict(p)
        d["stats"] = stats.get(p.id, {})
        data.append(d)

    return {"data": data, "meta": {"total": len(data)}}


# ── DETAIL ──

@router.get("/{project_id}")
async def get_project(project_id: int, db: Session = Depends(_get_db),
    current_user = Depends(require_api_user)):
    """Get project detail with dashboard stats."""
    project = project_service.get_project(db, project_id, tenant_id=DEFAULT_TENANT)
    if not project:
        return _error("PROJECT_NOT_FOUND", f"Project {project_id} not found", 404)

    result = _project_to_dict(project)
    result["dashboard"] = project_service.get_project_stats(db, project_id)

    return {"data": result}


# ── CREATE ──

@router.post("", status_code=201)
async def create_project(body: ProjectCreate, db: Session = Depends(_get_db),
    current_user = Depends(require_api_user)):
    """Create a new project."""
    project = project_service.create_project(
        db,
        tenant_id=DEFAULT_TENANT,
        name=body.name,
        client=body.client,
        description=body.description,
        owner_id=body.owner_id,
        version_label=body.version_label,
        activate_l2=body.activate_l2,
    )

    return {"data": _project_to_dict(project)}


# ── UPDATE ──

@router.patch("/{project_id}")
async def update_project(project_id: int, body: ProjectUpdate, db: Session = Depends(_get_db),
    current_user = Depends(require_api_user)):
    """Update project metadata."""
    project = project_service.get_project(db, project_id, tenant_id=DEFAULT_TENANT)
    if not project:
        return _error("PROJECT_NOT_FOUND", f"Project {project_id} not found", 404)

    changes = project_service.update_project(db, project, updates=body.model_dump(exclude_none=True))

    return {
        "data": _project_to_dict(project),
        "changes": [{"field": c[0], "old": c[1], "new": c[2]} for c in changes],
    }


# ── DELETE ──

@router.delete("/{project_id}")
async def delete_project(project_id: int, db: Session = Depends(_get_db),
    current_user = Depends(require_api_user)):
    """Delete project and all associated data."""
    project = project_service.get_project(db, project_id, tenant_id=DEFAULT_TENANT)
    if not project:
        return _error("PROJECT_NOT_FOUND", f"Project {project_id} not found", 404)

    name = project.name
    project_service.delete_project(db, project, current_user)

    return {"data": {"id": project_id, "name": name, "deleted": True}}


# ── ARCHIVE ──

@router.post("/{project_id}/archive")
async def archive_project(project_id: int, db: Session = Depends(_get_db),
    current_user = Depends(require_api_user)):
    """Toggle archive status."""
    project = project_service.get_project(db, project_id, tenant_id=DEFAULT_TENANT)
    if not project:
        return _error("PROJECT_NOT_FOUND", f"Project {project_id} not found", 404)

    new_state = project_service.archive_project(db, project)

    return {"data": _project_to_dict(project), "archived": new_state}


# ── CLONE ──

@router.post("/{project_id}/clone", status_code=201)
async def clone_project_endpoint(project_id: int, body: ProjectClone, db: Session = Depends(_get_db),
    current_user = Depends(require_api_user)):
    """Deep-clone a project (versioning)."""
    source = project_service.get_project(db, project_id, tenant_id=DEFAULT_TENANT)
    if not source:
        return _error("PROJECT_NOT_FOUND", f"Project {project_id} not found", 404)

    clone = clone_service.clone_project(
        db,
        source,
        new_name=body.name,
        new_version=body.version_label,
        owner_id=body.owner_id,
    )

    return {"data": _project_to_dict(clone)}


# ── STATS ──

@router.get("/{project_id}/stats")
async def project_stats(project_id: int, db: Session = Depends(_get_db),
    current_user = Depends(require_api_user)):
    """Get dashboard statistics for a project."""
    project = project_service.get_project(db, project_id, tenant_id=DEFAULT_TENANT)
    if not project:
        return _error("PROJECT_NOT_FOUND", f"Project {project_id} not found", 404)

    stats = project_service.get_project_stats(db, project_id)

    return {"data": stats}
