"""
Import Wizard API v1 — REST endpoints for Excel/CSV import.

Prefix: /api/v1/projects/{project_id}/import
"""

import os
import tempfile

from fastapi import APIRouter, Depends, Path, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from packages.core.auth.api_deps import require_api_user, require_analyst_or_admin

from core.database import get_db
from packages.import_wizard.services import import_service
from .schemas import ImportPreview, ImportExecute
from packages.import_wizard.models import LEVEL_LABELS, HIERARCHY_STRATEGIES

router = APIRouter(
    prefix="/api/v1/projects/{project_id}/import",
    tags=["import-api"],
)

UPLOAD_DIR = os.path.join(tempfile.gettempdir(), "strada_uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)


@router.get("/strategies")
def list_strategies():
    """List available hierarchy detection strategies."""
    return {
        "data": {
            "strategies": HIERARCHY_STRATEGIES,
            "levels": LEVEL_LABELS,
        }
    }


@router.get("/{level}/batches")
def list_batches(
    project_id: int = Path(...),
    level: str = Path(...),
    db: Session = Depends(get_db),
):
    """List import batches for a project level."""
    if level not in LEVEL_LABELS:
        return JSONResponse(
            {"error": {"code": "INVALID_LEVEL", "message": f"Unknown level: {level}"}},
            status_code=400,
        )
    batches = import_service.list_batches(db, project_id=project_id, level=level)
    return {
        "data": [
            {
                "id": b.id,
                "filename": b.filename,
                "sheet_name": b.sheet_name,
                "level": b.level,
                "total_rows": b.total_rows,
                "imported_count": b.imported_count,
                "skipped_count": b.skipped_count,
                "status": b.status,
                "created_at": b.created_at.isoformat() if b.created_at else None,
            }
            for b in batches
        ],
    }


@router.post("/{level}/preview")
async def preview(
    body: ImportPreview,
    project_id: int = Path(...),
    level: str = Path(...),
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Preview import results based on mapping configuration."""
    if level not in LEVEL_LABELS:
        return JSONResponse(
            {"error": {"code": "INVALID_LEVEL", "message": f"Unknown level: {level}"}},
            status_code=400,
        )
    tmp_path = body.tmp_path
    sheet_name = body.sheet_name
    mapping = body.mapping

    if not os.path.exists(tmp_path):
        return JSONResponse(
            {"error": {"code": "FILE_EXPIRED", "message": "Upload expired, please re-upload"}},
            status_code=400,
        )

    result = (await run_in_threadpool(lambda: import_service.preview_import(
        db, project_id=project_id, level=level,
        filepath=tmp_path, sheet_name=sheet_name, mapping=mapping,
    )))
    if result.get("error"):
        return JSONResponse(
            {"error": {"code": "PREVIEW_FAILED", "message": result["error"]}},
            status_code=400,
        )
    return {"data": result}


@router.post("/{level}/execute")
async def execute(
    body: ImportExecute,
    project_id: int = Path(...),
    level: str = Path(...),
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Execute the import with given mapping."""
    if level not in LEVEL_LABELS:
        return JSONResponse(
            {"error": {"code": "INVALID_LEVEL", "message": f"Unknown level: {level}"}},
            status_code=400,
        )
    tmp_path = body.tmp_path
    filename = body.filename
    sheet_name = body.sheet_name
    mapping = body.mapping
    duplicate_strategy = body.duplicate_strategy

    if not os.path.exists(tmp_path):
        return JSONResponse(
            {"error": {"code": "FILE_EXPIRED", "message": "Upload expired, please re-upload"}},
            status_code=400,
        )

    try:
        result = (await run_in_threadpool(lambda: import_service.execute(
            db, project_id=project_id, user_id=current_user.id,
            level=level, filepath=tmp_path, filename=filename,
            sheet_name=sheet_name, mapping=mapping,
            duplicate_strategy=duplicate_strategy,
        )))
        db.commit()

        # Clean up temp file
        try:
            os.remove(tmp_path)
        except OSError:
            pass

        return {"data": result}
    except Exception as e:
        db.rollback()
        return JSONResponse(
            {"error": {"code": "IMPORT_FAILED", "message": "Import failed — check file format and column mapping"}},
            status_code=500,
        )


@router.post("/{level}/rollback/{batch_id}")
def rollback(
    project_id: int = Path(...),
    level: str = Path(...),
    batch_id: int = Path(...),
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Rollback an import batch — delete all nodes created by it."""
    result = import_service.rollback(db, batch_id=batch_id, project_id=project_id)
    if result.get("error"):
        return JSONResponse(
            {"error": {"code": "ROLLBACK_FAILED", "message": result["error"]}},
            status_code=404,
        )
    db.commit()
    return {"data": result}


@router.get("/{level}/batches/{batch_id}")
def get_batch(
    project_id: int = Path(...),
    level: str = Path(...),
    batch_id: int = Path(...),
    db: Session = Depends(get_db),
):
    """Get details of a single import batch."""
    batch = import_service.get_batch(db, batch_id=batch_id, project_id=project_id)
    if not batch:
        return JSONResponse(
            {"error": {"code": "BATCH_NOT_FOUND", "message": "Batch not found"}},
            status_code=404,
        )
    return {
        "data": {
            "id": batch.id,
            "filename": batch.filename,
            "sheet_name": batch.sheet_name,
            "level": batch.level,
            "total_rows": batch.total_rows,
            "imported_count": batch.imported_count,
            "skipped_count": batch.skipped_count,
            "status": batch.status,
            "mapping_config": batch.mapping_config,
            "created_at": batch.created_at.isoformat() if batch.created_at else None,
            "rolled_back_at": batch.rolled_back_at.isoformat() if batch.rolled_back_at else None,
        }
    }


# ── RE Staging endpoints (v0.35 — m041) ──────────────────────────────────────

from packages.import_wizard.services import re_staging_service, re_dispatch_service
from starlette.concurrency import run_in_threadpool  # slow sync work off the event loop


@router.post("/re/stage")
async def stage_re_from_file(
    project_id: int = Path(...),
    db: Session = Depends(get_db),
    current_user = Depends(require_analyst_or_admin),
):
    """
    Upload and parse an Excel/CSV file into re_staging.
    Expects multipart form: file + mapping JSON + sheet_name.
    """
    # Inline handler — multipart parsing done in route body
    return JSONResponse({"error": {"code": "USE_MULTIPART", "message": "Send as multipart/form-data"}}, status_code=400)


@router.post("/re/stage/upload")
async def upload_and_stage(
    project_id: int = Path(...),
    file: "UploadFile" = None,
    sheet_name: str = "",
    mapping: str = "{}",
    db: Session = Depends(get_db),
    current_user = Depends(require_analyst_or_admin),
):
    """Upload Excel/CSV → parse → insert re_staging rows."""
    import shutil, uuid
    from core.ai_json import safe_json_field as _sjf

    if file is None:
        return JSONResponse({"error": {"code": "NO_FILE", "message": "No file provided"}}, status_code=400)

    ext = os.path.splitext(file.filename)[-1].lower()
    tmp = os.path.join(UPLOAD_DIR, f"{uuid.uuid4().hex}{ext}")
    try:
        with open(tmp, "wb") as f:
            shutil.copyfileobj(file.file, f)
        mapping_dict = _sjf(mapping, default={}, expect_type=dict) if mapping else {}
        result = (await run_in_threadpool(lambda: re_staging_service.parse_to_staging(
            db,
            project_id    = project_id,
            filepath      = tmp,
            sheet_name    = sheet_name or 0,
            mapping       = mapping_dict,
            source_origin = f"excel:{file.filename}",
        )))
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)

    return {"data": result}


@router.post("/re/stage/pull-jira")
async def pull_from_jira(
    project_id: int = Path(...),
    db: Session = Depends(get_db),
    current_user = Depends(require_analyst_or_admin),
):
    """Pull RE from Jira using project connector settings."""
    from core.models import Project
    proj = db.get(Project, project_id)
    if not proj:
        return JSONResponse({"error": {"code": "NOT_FOUND", "message": "Project not found"}}, status_code=404)
    if not proj.jira_url or not proj.jira_token or not proj.jira_project_key:
        return JSONResponse({"error": {"code": "JIRA_NOT_CONFIGURED", "message": "Jira connector not configured"}}, status_code=400)

    result = re_staging_service.pull_jira(
        db,
        project_id       = project_id,
        jira_url         = proj.jira_url,
        jira_token       = proj.jira_token,
        jira_project_key = proj.jira_project_key,
    )
    return {"data": result}


@router.post("/re/stage/pull-servicenow")
async def pull_from_servicenow(
    project_id: int = Path(...),
    db: Session = Depends(get_db),
    current_user = Depends(require_analyst_or_admin),
):
    """Pull RE from ServiceNow using project connector settings."""
    from core.models import Project
    proj = db.get(Project, project_id)
    if not proj:
        return JSONResponse({"error": {"code": "NOT_FOUND", "message": "Project not found"}}, status_code=404)
    if not proj.servicenow_url or not proj.servicenow_token:
        return JSONResponse({"error": {"code": "SN_NOT_CONFIGURED", "message": "ServiceNow connector not configured"}}, status_code=400)

    result = re_staging_service.pull_servicenow(
        db,
        project_id       = project_id,
        servicenow_url   = proj.servicenow_url,
        servicenow_token = proj.servicenow_token,
    )
    return {"data": result}


@router.post("/re/stage/ai-batch")
async def run_ai_batch(
    project_id: int = Path(...),
    batch_offset: int = 0,
    db: Session = Depends(get_db),
    current_user = Depends(require_analyst_or_admin),
):
    """Process one AI batch (AI_BATCH_SIZE rows). Call repeatedly until done=True."""
    result = (await run_in_threadpool(lambda: re_staging_service.run_ai_batch(db, project_id=project_id, batch_offset=batch_offset)))
    return {"data": result}


@router.get("/re/stage/progress")
async def get_staging_progress(
    project_id: int = Path(...),
    db: Session = Depends(get_db),
    current_user = Depends(require_analyst_or_admin),
):
    """SSE-compatible progress endpoint for AI staging."""
    return {"data": re_staging_service.get_progress(db, project_id=project_id)}


@router.get("/re/stage/list")
async def list_staged_re(
    project_id: int = Path(...),
    min_score: float = 0.0,
    subtype: str = "",
    decision: str = "",
    search: str = "",
    limit: int = 200,
    offset: int = 0,
    db: Session = Depends(get_db),
    current_user = Depends(require_analyst_or_admin),
):
    """List staged RE rows visible to the current user."""
    from core.models import ProjectMember
    member = db.query(ProjectMember).filter(
        ProjectMember.project_id == project_id,
        ProjectMember.user_id == current_user.id,
    ).first()
    is_admin = (getattr(current_user, "role", "") == "admin") or (member and member.role == "admin")

    result = re_staging_service.list_staged(
        db,
        project_id      = project_id,
        user_id         = current_user.id,
        is_admin        = is_admin,
        min_score       = min_score,
        subtype_filter  = subtype or None,
        decision_filter = decision or None,
        search          = search or None,
        limit           = limit,
        offset          = offset,
    )
    return {
        "data": [re_staging_service.serialize(r) for r in result["rows"]],
        "meta": {"total": result["total"], "limit": limit, "offset": offset},
    }


@router.patch("/re/stage/{staging_id}/decide")
async def decide_re(
    project_id: int = Path(...),
    staging_id: int = Path(...),
    decision: str = "",
    analyst_subtype: str = "",
    db: Session = Depends(get_db),
    current_user = Depends(require_analyst_or_admin),
):
    """Apply analyst decision to a single staging row."""
    if decision not in ("selected", "rejected", "deferred"):
        return JSONResponse({"error": {"code": "INVALID_DECISION",
                                       "message": "decision must be selected, rejected or deferred"}}, status_code=400)
    row = re_staging_service.apply_decision(
        db,
        staging_id      = staging_id,
        project_id      = project_id,
        decision        = decision,
        analyst_subtype = analyst_subtype or None,
        user_id         = current_user.id,
    )
    if not row:
        return JSONResponse({"error": {"code": "NOT_FOUND", "message": "Staging row not found"}}, status_code=404)
    return {"data": re_staging_service.serialize(row)}


@router.post("/re/stage/bulk-decide")
async def bulk_decide_re(
    project_id: int = Path(...),
    db: Session = Depends(get_db),
    current_user = Depends(require_analyst_or_admin),
):
    """Bulk apply decision to multiple rows. Body: {ids: [...], decision: '...'}"""
    # Body parsed inline
    return JSONResponse({"error": {"code": "USE_JSON_BODY"}}, status_code=400)


@router.post("/re/stage/commit")
async def commit_staged_re(
    project_id: int = Path(...),
    db: Session = Depends(get_db),
    current_user = Depends(require_analyst_or_admin),
):
    """Commit all selected staging rows to project_nodes."""
    result = re_staging_service.commit_selected(db, project_id=project_id, user_id=current_user.id)
    return {"data": result}


@router.get("/re/stage/dashboard")
async def staging_dashboard(
    project_id: int = Path(...),
    db: Session = Depends(get_db),
    current_user = Depends(require_analyst_or_admin),
):
    """Admin: staging progress by analyst."""
    return {"data": re_staging_service.dashboard_summary(db, project_id=project_id)}


# ── Dispatch rules endpoints ──────────────────────────────────────────────────

@router.get("/re/dispatch-rules")
async def list_dispatch_rules(
    project_id: int = Path(...),
    db: Session = Depends(get_db),
    current_user = Depends(require_analyst_or_admin),
):
    rules = re_dispatch_service.list_rules(db, project_id=project_id)
    return {"data": [re_dispatch_service.serialize_rule(r) for r in rules]}


@router.post("/re/dispatch-rules", status_code=201)
async def create_dispatch_rule(
    project_id: int = Path(...),
    db: Session = Depends(get_db),
    current_user = Depends(require_analyst_or_admin),
):
    """Create a dispatch rule. Body: {rule_name, priority, criterion_type, criterion_value, assignment_mode, assigned_to}"""
    return JSONResponse({"error": {"code": "USE_JSON_BODY"}}, status_code=400)


@router.patch("/re/dispatch-rules/{rule_id}")
async def update_dispatch_rule(
    project_id: int = Path(...),
    rule_id: int = Path(...),
    db: Session = Depends(get_db),
    current_user = Depends(require_analyst_or_admin),
):
    """Update a dispatch rule."""
    return JSONResponse({"error": {"code": "USE_JSON_BODY"}}, status_code=400)


@router.delete("/re/dispatch-rules/{rule_id}")
async def delete_dispatch_rule(
    project_id: int = Path(...),
    rule_id: int = Path(...),
    db: Session = Depends(get_db),
    current_user = Depends(require_analyst_or_admin),
):
    deleted = re_dispatch_service.delete_rule(db, rule_id=rule_id, project_id=project_id)
    return {"data": {"deleted": deleted}}


@router.post("/re/dispatch-rules/apply")
async def apply_dispatch_rules(
    project_id: int = Path(...),
    db: Session = Depends(get_db),
    current_user = Depends(require_analyst_or_admin),
):
    """Re-run dispatch engine on all staged rows."""
    result = re_dispatch_service.dispatch_batch(db, project_id=project_id)
    return {"data": result}
