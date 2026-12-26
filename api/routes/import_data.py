"""Routes for Excel import wizard."""

import os
import hashlib
import tempfile

from fastapi import APIRouter, Depends, Request, UploadFile, File
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from sqlalchemy.orm import Session

from core.database import get_db
from core.models import Project, ProjectNode, ImportBatch, ProjectDocument
from core.auth import get_current_user, log_action
from core.importer import inspect_excel, execute_import, rollback_import, HIERARCHY_STRATEGIES
from core.errors import internal_error_ref
from core.uploads import read_upload

router = APIRouter(prefix="/projects/{project_id}/import", tags=["import"])

UPLOAD_DIR = os.path.join(tempfile.gettempdir(), "strada_uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)


from core.constants import LEVEL_LABELS
from core.api_helpers import get_api_key
from starlette.concurrency import run_in_threadpool  # slow sync work off the event loop


@router.get("/{level}", response_class=HTMLResponse)
def import_wizard(request: Request, project_id: int, level: str, db: Session = Depends(get_db)):
    """Show the import wizard page."""
    user = get_current_user(request, db)
    project = db.get(Project, project_id)
    if not project or level not in LEVEL_LABELS:
        return HTMLResponse("Not found", status_code=404)

    # Get import history for this level
    batches = (
        db.query(ImportBatch)
        .filter(ImportBatch.project_id == project_id, ImportBatch.level == level)
        .order_by(ImportBatch.created_at.desc())
        .all()
    )

    from core.auth import get_sidebar_context
    ctx = get_sidebar_context(db, project_id)
    ctx.update({
        "request": request,
        "level": level,
        "level_label": LEVEL_LABELS[level],
        "current_user": user,
        "hierarchy_strategies": HIERARCHY_STRATEGIES,
        "batches": batches,
    })
    return request.app.state.templates.TemplateResponse(request, "import/wizard.html", ctx)


@router.post("/{level}/upload")
async def upload_file(
    request: Request,
    project_id: int,
    level: str,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    """Upload Excel file: save to Document Store, then return inspection data."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    if not file.filename.endswith(('.xlsx', '.xls', '.csv')):
        return JSONResponse({"error": "Only .xlsx, .xls, and .csv files are supported"}, status_code=400)

    content = await read_upload(file)

    # ── Save to Document Store ──
    file_hash = hashlib.sha256(content).hexdigest()
    ext = os.path.splitext(file.filename)[1].lower().lstrip(".")

    # Check if already in doc store (by hash)
    existing_doc = (
        db.query(ProjectDocument)
        .filter(ProjectDocument.project_id == project_id, ProjectDocument.file_hash == file_hash)
        .first()
    )

    if not existing_doc:
        from core.models import Project, get_project_upload_dir
        store_dir = get_project_upload_dir(db, db.get(Project, project_id))
        store_path = os.path.join(store_dir, f"{file_hash[:16]}_{os.path.basename(file.filename)}")
        with open(store_path, "wb") as f:
            f.write(content)

        doc = ProjectDocument(
            project_id=project_id,
            uploaded_by=user.id,
            filename=file.filename,
            file_type=ext,
            file_size=len(content),
            file_hash=file_hash,
            document_type="other",
            title=f"Import source: {file.filename}",
            description=f"Uploaded via {LEVEL_LABELS.get(level, level)} import wizard",
            status="uploaded",
        )
        db.add(doc)
        db.flush()
        from core import journal
        journal.record(db, project_id, "received", document_id=doc.id, channel="excel_import",
                       source_ref=file.filename, content_hash=file_hash, actor_id=user.id)
        db.commit()                   # release SQLite's write lock before the long triage

        # Run triage (text extraction + segmentation) — off the event loop
        triage_info = ""
        api_key = get_api_key(db)
        if not api_key:
            api_key = get_api_key(db)
        try:
            from core.inference import triage_document
            triage_result = await run_in_threadpool(lambda: triage_document(
                db=db, doc=doc, filepath=store_path,
                api_key=api_key if api_key else None,
            ))
            passages_n = triage_result.get("passages_created", 0)
            triage_info = f" — {passages_n} passages extracted"
        except Exception as e:
            triage_info = f" — triage: {internal_error_ref(e)}"

        log_action(db, user, "created",
                   f"Saved import file '{file.filename}' to Document Store ({len(content)//1024}KB){triage_info}",
                   entity_type="document", entity_id=str(doc.id), project_id=project_id)
        db.commit()

    # ── Save temp file for import processing ──
    tmp_ext = os.path.splitext(file.filename)[1]
    tmp_path = os.path.join(UPLOAD_DIR, f"import_{project_id}_{level}_{user.id}{tmp_ext}")
    with open(tmp_path, "wb") as f:
        f.write(content)

    try:
        result = inspect_excel(tmp_path)
        result["filename"] = file.filename
        result["tmp_path"] = tmp_path
        result["file_size"] = len(content)
        return JSONResponse(result)
    except Exception as e:
        return JSONResponse({"error": "Failed to read file — check format and encoding"}, status_code=400)


@router.post("/{level}/preview")
async def preview_import(
    request: Request,
    project_id: int,
    level: str,
    db: Session = Depends(get_db),
):
    """
    Preview import results based on mapping configuration.
    Expects JSON body with: tmp_path, sheet_name, mapping.
    Returns a preview of what would be imported.
    """
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    body = await request.json()
    tmp_path = body.get("tmp_path", "")
    sheet_name = body.get("sheet_name", "")
    mapping = body.get("mapping", {})

    if not os.path.exists(tmp_path):
        return JSONResponse({"error": "Upload expired, please re-upload"}, status_code=400)

    import pandas as pd
    try:
        df = pd.read_excel(tmp_path, sheet_name=sheet_name, dtype=str)
        df = df.fillna("")
    except Exception as e:
        return JSONResponse({"error": "Failed to read sheet — check column names and data types"}, status_code=400)

    strategy = mapping.get("hierarchy_strategy", "flat")
    name_col = mapping.get("name_column", "")
    desc_col = mapping.get("description_column", "")
    preview_nodes = []

    if strategy == "multi_column":
        level_cols = mapping.get("level_columns", [])
        for idx, row in df.head(30).iterrows():
            for d, col in enumerate(level_cols):
                name = str(row.get(col, "")).strip()
                if name:
                    preview_nodes.append({
                        "row": idx + 2,
                        "depth": d,
                        "name": name,
                        "description": "",
                    })
    else:
        for idx, row in df.head(30).iterrows():
            name = str(row.get(name_col, "")).strip()
            if not name:
                continue

            depth = 0
            if strategy == "indent_column":
                lvl_col = mapping.get("level_column", "")
                try:
                    depth = int(str(row.get(lvl_col, "1")).strip()) - 1
                except (ValueError, TypeError):
                    depth = 0
            elif strategy == "parent_ref_name":
                parent = str(row.get(mapping.get("parent_name_column", ""), "")).strip()
                depth = 1 if parent else 0
            elif strategy == "parent_ref_id":
                parent = str(row.get(mapping.get("parent_id_column", ""), "")).strip()
                depth = 1 if parent else 0

            desc = str(row.get(desc_col, "")).strip() if desc_col else ""
            preview_nodes.append({
                "row": idx + 2,
                "depth": depth,
                "name": name,
                "description": desc[:80] + ("..." if len(desc) > 80 else ""),
            })

    # Count existing for duplicate info
    existing_count = (
        db.query(ProjectNode)
        .filter(ProjectNode.project_id == project_id, ProjectNode.level == level)
        .count()
    )

    return JSONResponse({
        "total_rows": len(df),
        "preview_nodes": preview_nodes,
        "existing_count": existing_count,
    })


@router.post("/{level}/execute")
async def execute(
    request: Request,
    project_id: int,
    level: str,
    db: Session = Depends(get_db),
):
    """Execute the import with given mapping."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    body = await request.json()
    tmp_path = body.get("tmp_path", "")
    filename = body.get("filename", "unknown.xlsx")
    sheet_name = body.get("sheet_name", "")
    mapping = body.get("mapping", {})
    duplicate_strategy = body.get("duplicate_strategy", "skip")

    if not os.path.exists(tmp_path):
        return JSONResponse({"error": "Upload expired, please re-upload"}, status_code=400)

    try:
        result = execute_import(
            db=db,
            project_id=project_id,
            user_id=user.id,
            level=level,
            filepath=tmp_path,
            filename=filename,
            sheet_name=sheet_name,
            mapping=mapping,
            duplicate_strategy=duplicate_strategy,
        )

        log_action(
            db, user, "created",
            f"Imported {result['imported']} {LEVEL_LABELS.get(level, level)} from '{filename}' "
            f"(sheet: {sheet_name}, skipped: {result['skipped']}, batch #{result['batch_id']})",
            entity_type="import_batch",
            entity_id=str(result["batch_id"]),
            project_id=project_id,
        )
        db.commit()

        # Clean up temp file
        try:
            os.remove(tmp_path)
        except OSError:
            pass

        return JSONResponse(result)
    except Exception as e:
        db.rollback()
        return JSONResponse({"error": "Import processing failed — check server logs"}, status_code=500)


@router.post("/{level}/rollback/{batch_id}")
def rollback(
    request: Request,
    project_id: int,
    level: str,
    batch_id: int,
    db: Session = Depends(get_db),
):
    """Rollback an import batch — delete all nodes created by it."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    batch = db.get(ImportBatch, batch_id)
    if not batch or batch.project_id != project_id:
        return RedirectResponse(url=f"/projects/{project_id}/import/{level}", status_code=303)

    result = rollback_import(db, batch_id)

    log_action(
        db, user, "deleted",
        f"Rolled back import batch #{batch_id} ({batch.filename}): "
        f"deleted {result['deleted']} {LEVEL_LABELS.get(level, level)}",
        entity_type="import_batch",
        entity_id=str(batch_id),
        project_id=project_id,
    )
    db.commit()

    return RedirectResponse(url=f"/projects/{project_id}/import/{level}", status_code=303)
