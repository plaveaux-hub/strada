"""Analysis run routes — create, execute, status, cancel, proposals, review."""
from core.timeutil import utcnow

import os, logging, json, threading
from fastapi import APIRouter, Depends, Request, Form
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse, FileResponse
from sqlalchemy.orm import Session
from core.database import get_db
from core.models import (
    Project, ProjectDocument, DocumentPassage, AnalysisRun, ScoreProposal, ProposalReview, Signal,
    get_project_upload_dir, ProjectEdge, User,
)
from core.auth import get_current_user, get_project_role, log_action
from core.ai_json import safe_json_field
from core.api_helpers import get_api_key
from core.errors import internal_error_ref

# _build_lineage_block and _review_run_inner are defined in this file (below)
logger = logging.getLogger(__name__)

router = APIRouter(prefix="/projects/{project_id}/documents", tags=["documents"])



def _back_url(request, project_id: int, doc_id: int = None, tab: str = None) -> str:
    """Build redirect URL preserving Referer query params + doc anchor."""
    referer = request.headers.get("referer", "")
    base = f"/projects/{project_id}/documents"
    # Use referer path+query if it's on the same project documents page
    if referer and f"/projects/{project_id}/documents" in referer:
        # Strip existing fragment, keep query params
        url = referer.split("#")[0]
    else:
        url = base
        if tab:
            url += f"?tab={tab}"
    if doc_id:
        url += f"#doc-{doc_id}"
    return url


@router.post("/analysis/create")
def create_analysis_run(
    request: Request,
    project_id: int,
    label: str = Form(""),
    description: str = Form(""),
    matrix_type: str = Form(""),
    db: Session = Depends(get_db),
):
    """Create a new analysis run (pending — will be executed when AI engine is connected)."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    # Auto-increment run number
    last_run = (
        db.query(AnalysisRun)
        .filter(AnalysisRun.project_id == project_id)
        .order_by(AnalysisRun.run_number.desc())
        .first()
    )
    run_number = (last_run.run_number + 1) if last_run else 1

    # Snapshot current corpus
    docs = (
        db.query(ProjectDocument)
        .filter(ProjectDocument.project_id == project_id)
        .all()
    )
    doc_ids = [d.id for d in docs]
    total_passages = sum(d.passage_count or 0 for d in docs)

    run = AnalysisRun(
        project_id=project_id,
        launched_by=user.id,
        run_number=run_number,
        label=label or f"Run #{run_number}",
        description=description,
        document_ids=json.dumps(doc_ids),
        document_count=len(doc_ids),
        passage_count=total_passages,
        matrix_type=matrix_type or None,
        status="pending",
    )
    db.add(run)
    db.flush()

    log_action(
        db, user, "created",
        f"Created analysis run #{run_number} '{run.label}' "
        f"({len(doc_ids)} documents, {total_passages} passages)",
        entity_type="analysis_run", entity_id=str(run.id), project_id=project_id,
    )
    db.commit()

    return RedirectResponse(url=_back_url(request, project_id), status_code=303)


@router.post("/analysis/{run_id}/execute")
def execute_run(
    request: Request,
    project_id: int,
    run_id: int,
    db: Session = Depends(get_db),
):
    """Launch an analysis run in a background thread — returns immediately."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    run = db.query(AnalysisRun).filter(AnalysisRun.id == run_id).first()
    if not run or run.project_id != project_id:
        return RedirectResponse(url=_back_url(request, project_id), status_code=303)

    # Already running or completed — don't re-launch
    if run.status in ("running", "completed"):
        return RedirectResponse(url=_back_url(request, project_id), status_code=303)

    api_key = get_api_key(db)
    if not api_key:
        api_key = get_api_key(db)
    from core.pipeline._anthropic import unavailable_reason
    reason = unavailable_reason(db, api_key)          # a local engine needs no key
    if reason:
        run.status = "failed"
        run.error_message = reason
        log_action(db, user, "updated",
                   f"Analysis run #{run.run_number} failed: {reason}",
                   entity_type="analysis_run", entity_id=str(run.id), project_id=project_id)
        db.commit()
        return RedirectResponse(url=_back_url(request, project_id), status_code=303)

    # Mark as running immediately so the UI shows progress
    run.status = "running"
    run.started_at = utcnow()
    db.commit()

    # Capture all primitive values BEFORE closing the session
    # (closing the session detaches ORM instances — accessing .id after would raise DetachedInstanceError)
    run_id_saved  = run_id
    user_id_saved = user.id
    run_number    = run.run_number

    db.close()

    # Register task for monitoring and restart-resume
    def _background():
        import traceback as _tb
        from core.database import SessionLocal
        from core.inference import execute_analysis_run
        from core.models import User
        _bg_log = logging.getLogger("strada.analysis.bg")

        _bg_log.info("BG thread started for run #%d (id=%d)", run_number, run_id_saved)
        db2 = SessionLocal()
        try:
            run2 = db2.query(AnalysisRun).filter(AnalysisRun.id == run_id_saved).first()
            if run2 is None:
                _bg_log.error("BG ERROR: run #%d not found in DB", run_id_saved)
                return

            result = execute_analysis_run(db=db2, run=run2, api_key=api_key)

            user2 = db2.query(User).filter(User.id == user_id_saved).first()
            log_action(db2, user2, "updated",
                       f"Completed analysis run #{run_number}: "
                       f"{result.get('evidence_created', 0)} evidence links, "
                       f"{result.get('proposals_created', 0)} score proposals "
                       f"from {result.get('passages_analyzed', 0)} passages",
                       entity_type="analysis_run", entity_id=str(run_id_saved),
                       project_id=project_id)
            db2.commit()
            from packages.documents.services.anchor_check_service import check_run_safely
            check_run_safely(db2, project_id, run_id_saved)          # V75-4
            _bg_log.info("BG run #%d completed", run_number)
        except Exception as e:
            full_tb = _tb.format_exc()
            _bg_log.error("BG EXCEPTION in run #%d:\n%s", run_number, full_tb)
            try:
                run2 = db2.query(AnalysisRun).filter(AnalysisRun.id == run_id_saved).first()
                if run2:
                    run2.status = "failed"
                    run2.error_message = f"{type(e).__name__}: {internal_error_ref(e)}"[:1000]
                    db2.commit()
            except Exception as e2:
                _bg_log.error("BG could not save error state: %s", e2)
        finally:
            db2.close()

    t = threading.Thread(target=_background, daemon=True, name=f"analysis-run-{run_id_saved}")
    t.start()

    return RedirectResponse(url=_back_url(request, project_id), status_code=303)


@router.get("/{doc_id}/reparse-confirm", response_class=HTMLResponse)
def reparse_confirm_page(request: Request, project_id: int, doc_id: int, error: str = "", db: Session = Depends(get_db)):
    """Warn about what a re-parse would destroy and ask for confirmation (or cancellation)."""
    user = get_current_user(request, db)
    doc = db.get(ProjectDocument, doc_id)
    if not user or not doc or doc.project_id != project_id:
        return RedirectResponse(url=f"/projects/{project_id}/documents", status_code=303)
    from core.pipeline.classify_service import reparse_impact
    from core.auth import get_sidebar_context
    impact = reparse_impact(db, doc_id)
    if not impact["has_results"]:                      # nothing depends on it any more: no warning needed
        return RedirectResponse(url=f"/projects/{project_id}/documents", status_code=303)
    ctx = get_sidebar_context(db, project_id)
    role = get_project_role(db, user, project_id)
    from packages.documents.services.reparse_details_service import reparse_details
    ctx.update({"request": request, "doc": doc, "impact": impact, "details": reparse_details(db, doc_id),
                "current_user": user, "error": error,
                "can_confirm": role in ("admin", "analyst") or getattr(user, "role", "") == "admin"})
    return request.app.state.templates.TemplateResponse(request, "documents/reparse_confirm.html", ctx)


@router.post("/{doc_id}/reparse")
def reparse_document(
    request: Request,
    project_id: int,
    doc_id: int,
    confirm: str = Form(""),
    db: Session = Depends(get_db),
):
    """Re-parse a document (re-run triage pipeline)."""
    user = get_current_user(request, db)
    doc = db.get(ProjectDocument, doc_id)
    if not doc or doc.project_id != project_id:
        return RedirectResponse(url=_back_url(request, project_id, doc_id), status_code=303)

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        return RedirectResponse(url="/projects", status_code=303)

    # Results depend on the passages: warn first, delete them only after an explicit confirmation.
    from core.pipeline.classify_service import ReparseBlocked, reparse_impact
    cascade = False
    impact = reparse_impact(db, doc_id)
    if impact["has_results"]:
        confirm_url = f"/projects/{project_id}/documents/{doc_id}/reparse-confirm"
        if not confirm:
            return RedirectResponse(url=confirm_url, status_code=303)
        role = get_project_role(db, user, project_id)
        if not (role in ("admin", "analyst") or getattr(user, "role", "") == "admin"):
            return RedirectResponse(url=confirm_url + "?error=role", status_code=303)
        cascade = True

    # Find the stored file
    store_dir = get_project_upload_dir(db, project)
    safe_name = os.path.basename(doc.filename).replace("..", "").strip() or doc.filename
    file_path = os.path.join(store_dir, f"{doc.file_hash[:16]}_{safe_name}")
    # Fallback: try raw filename for documents uploaded before the basename fix
    if not os.path.exists(file_path):
        file_path_raw = os.path.join(store_dir, f"{doc.file_hash[:16]}_{doc.filename}")
        if os.path.exists(file_path_raw):
            file_path = file_path_raw

    if not os.path.exists(file_path):
        doc.status = "error"
        doc.parse_error = "Source file not found on disk"
        db.commit()
        return RedirectResponse(url=_back_url(request, project_id, doc_id), status_code=303)

    # Confirmed: save everything that is about to be deleted FIRST, and keep the annotations.
    # No archive, no deletion.
    archive = None
    if cascade:
        try:
            from packages.core import __version__ as _strada_version
            from packages.documents.services.reparse_archive_service import create_archive
            archive = create_archive(db, doc=doc, project=project, user=user, strada_version=_strada_version)
        except Exception:
            logger.exception("reparse_document: archive failed for doc %d — nothing deleted", doc_id)
            db.rollback()
            return RedirectResponse(url=f"/projects/{project_id}/documents/{doc_id}/reparse-confirm?error=archive",
                                    status_code=303)
        log_action(db, user, "deleted",
                   f"Re-parse of '{doc.title}' confirmed: deleting {impact['passages']} passages and dependent results "
                   + ", ".join(f"{n} {k}" for k, n in impact["deleted"].items())
                   + f"; archive {archive['name']}, {archive['annotations_kept']} annotation(s) kept",
                   entity_type="document", entity_id=str(doc_id), project_id=project_id)
        db.commit()

    api_key = get_api_key(db)
    if not api_key:
        api_key = get_api_key(db)

    import time as _time
    max_attempts = 3
    for attempt in range(1, max_attempts + 1):
        try:
            from core.inference import triage_document
            result = triage_document(db=db, doc=doc, filepath=file_path, api_key=api_key or None,
                                     cascade_results=cascade)
            log_action(db, user, "updated",
                       f"Re-parsed document '{doc.title}': {result.get('passages_created', 0)} passages",
                       entity_type="document", entity_id=str(doc_id), project_id=project_id)
            db.commit()
            break  # success
        except Exception as e:
            # SQLite WAL: database may be briefly locked by a scheduler thread.
            # Rollback the broken session, wait, and retry up to max_attempts.
            if isinstance(e, ReparseBlocked):
                db.rollback()
                return RedirectResponse(url=f"/projects/{project_id}/documents/{doc_id}/reparse-confirm", status_code=303)
            err_str = internal_error_ref(e)
            try:
                db.rollback()
            except Exception as e:
                        logger.debug("analysis_routes: post-reparse cleanup failed: %s", e)
            if "database is locked" in err_str and attempt < max_attempts:
                logger.warning(
                    "reparse_document: database locked (attempt %d/%d) — retrying in 2s",
                    attempt, max_attempts,
                )
                _time.sleep(2)
                # Re-fetch doc after rollback (session state was reset)
                from core.models import ProjectDocument as _PD
                doc = db.query(_PD).filter(_PD.id == doc_id).first()
                if not doc:
                    break
                continue
            # Non-recoverable error or final attempt
            logger.error("reparse_document: triage failed for doc %d: %s", doc_id, err_str[:200])
            try:
                if doc:
                    doc.status = "error"
                    doc.parse_error = err_str.split("\n")[0][:200]
                db.commit()
            except Exception:
                db.rollback()

    url = _back_url(request, project_id, doc_id)
    if archive:
        from urllib.parse import urlencode
        frag = ""
        if "#" in url:
            url, frag = url.split("#", 1); frag = "#" + frag
        url += ("&" if "?" in url else "?") + urlencode({"msg": "reparsed", "archive": archive["name"],
                                                          "kept": archive["annotations_kept"]}) + frag
    return RedirectResponse(url=url, status_code=303)


@router.get("/{doc_id}/reparse-archive/{name}")
def download_reparse_archive(request: Request, project_id: int, doc_id: int, name: str, db: Session = Depends(get_db)):
    """Download an archive written by a confirmed re-parse (project admin/analyst only)."""
    user = get_current_user(request, db)
    role = get_project_role(db, user, project_id) if user else None
    if not user or not (role in ("admin", "analyst") or getattr(user, "role", "") == "admin"):
        return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
    project = db.query(Project).filter(Project.id == project_id).first()
    from packages.documents.services.reparse_archive_service import NAME_RE, archive_path
    m = NAME_RE.match(name)
    path = archive_path(db, project, name) if project and m and int(m.group(1)) == doc_id else None
    if not path:
        return JSONResponse({"ok": False, "error": "not found"}, status_code=404)
    return FileResponse(path, media_type="application/zip", filename=name)


def _restore_guard(request: Request, db: Session, project_id: int, doc_id: int, name: str):
    """Common checks for the restore pages: admin/analyst, own document, own archive."""
    user = get_current_user(request, db)
    role = get_project_role(db, user, project_id) if user else None
    if not user or not (role in ("admin", "analyst") or getattr(user, "role", "") == "admin"):
        return None, None, None, JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
    project = db.query(Project).filter(Project.id == project_id).first()
    doc = db.get(ProjectDocument, doc_id)
    from packages.documents.services.reparse_archive_service import NAME_RE, archive_path
    m = NAME_RE.match(name)
    path = archive_path(db, project, name) if project and m and int(m.group(1)) == doc_id else None
    if not path or not doc or doc.project_id != project_id:
        return None, None, None, JSONResponse({"ok": False, "error": "not found"}, status_code=404)
    return user, project, (doc, path), None


@router.get("/{doc_id}/reparse-archive/{name}/restore")
def restore_from_archive_page(request: Request, project_id: int, doc_id: int, name: str, msg: str = "",
                              db: Session = Depends(get_db)):
    """Pick which archived signals to bring back onto the document's current passages."""
    user, project, found, denied = _restore_guard(request, db, project_id, doc_id, name)
    if denied:
        return denied
    doc, path = found
    from packages.documents.services.reparse_restore_service import load_archive, plan_restore
    try:
        payload = load_archive(path)
    except Exception:
        logger.exception("restore page: unreadable archive %s", name)
        return JSONResponse({"ok": False, "error": "unreadable archive"}, status_code=422)
    from core.auth import get_sidebar_context
    ctx = get_sidebar_context(db, project_id)
    ctx.update({"request": request, "current_user": user, "doc": doc, "name": name, "meta": payload,
                "plan": plan_restore(db, payload, doc_id), "msg": msg})
    return request.app.state.templates.TemplateResponse(request, "documents/reparse_restore.html", ctx)


@router.post("/{doc_id}/reparse-archive/{name}/restore")
async def restore_from_archive(request: Request, project_id: int, doc_id: int, name: str,
                               db: Session = Depends(get_db)):
    """Re-create the selected archived signals (and their history, tensions, annotations)."""
    user, project, found, denied = _restore_guard(request, db, project_id, doc_id, name)
    if denied:
        return denied
    doc, path = found
    form = await request.form()
    ids = [int(v) for v in form.getlist("signal_id") if str(v).isdigit()]
    base = f"/projects/{project_id}/documents/{doc_id}/reparse-archive/{name}/restore"
    if not ids:
        return RedirectResponse(url=base + "?msg=none", status_code=303)
    from packages.documents.services.reparse_restore_service import load_archive, restore_signals
    try:
        res = restore_signals(db, payload=load_archive(path), archive_name=name, doc=doc, user=user,
                              signal_ids=ids, allow_unmatched=bool(form.get("allow_unmatched")))
        log_action(db, user, "created",
                   f"Restored {len(res['restored'])} signal(s) from re-parse archive {name} onto '{doc.title}' "
                   f"({res['revisions']} revisions, {res['tensions']} tensions, {res['annotations']} annotations; "
                   f"{len(res['skipped'])} skipped)",
                   entity_type="document", entity_id=str(doc_id), project_id=project_id)
        db.commit()
    except Exception:
        logger.exception("restore from archive %s failed", name)
        db.rollback()
        return RedirectResponse(url=base + "?msg=error", status_code=303)
    from urllib.parse import urlencode
    return RedirectResponse(url=base + "?" + urlencode({"msg": f"done:{len(res['restored'])}:{len(res['skipped'])}"}),
                            status_code=303)


@router.post("/{doc_id}/classify-metadata")
def classify_document_metadata(
    request: Request,
    project_id: int,
    doc_id: int,
    db: Session = Depends(get_db),
):
    """
    Re-trigger DOM metadata classification (Step 1.4) for a parsed document.

    Independent of AnalysisRun — can be called any time after parsing.
    Overwrites existing chunk_metadata fields on all passages.
    Sets doc.metadata_ready = True on success.
    """
    user = get_current_user(request, db)
    doc  = db.get(ProjectDocument, doc_id)
    if not doc or doc.project_id != project_id:
        return RedirectResponse(url=_back_url(request, project_id, doc_id), status_code=303)

    if doc.status != "parsed":
        # Can't classify metadata on an unparsed document
        return RedirectResponse(url=_back_url(request, project_id, doc_id), status_code=303)

    api_key = get_api_key(db)
    if not api_key:
        api_key = get_api_key(db)

    from core.pipeline._anthropic import unavailable_reason
    if unavailable_reason(db, api_key):               # a local engine needs no key
        return RedirectResponse(url=f"/projects/{project_id}/documents?msg=ai_unavailable#doc-{doc_id}", status_code=303)

    try:
        import json as _json
        from core.pipeline.signal_service import classify_chunk_metadata
        from core.models import DocumentPassage

        db_passages = (
            db.query(DocumentPassage)
            .filter(DocumentPassage.document_id == doc_id)
            .order_by(DocumentPassage.paragraph_index)
            .all()
        )

        metadata_results = classify_chunk_metadata(
            db_passages,
            doc_type=doc.document_type or "",
            api_key=api_key,
        )

        classified = 0
        for meta in metadata_results:
            pid = meta.get("passage_id")
            if not pid:
                continue
            passage_obj = next((p for p in db_passages if p.id == pid), None)
            if not passage_obj:
                continue

            existing = {}
            if passage_obj.chunk_metadata:
                existing = safe_json_field(passage_obj.chunk_metadata, default={}, expect_type=dict)
            existing.update({k: v for k, v in meta.items() if k != "passage_id"})
            passage_obj.chunk_metadata     = _json.dumps(existing, ensure_ascii=False)
            passage_obj.metadata_skipped   = (meta.get("maturity_relevance", 0) == 0)
            passage_obj.metadata_confidence = meta.get("metadata_confidence")
            classified += 1

        doc.metadata_ready = True
        log_action(
            db, user, "updated",
            f"Classified DOM metadata for '{doc.title}': {classified} passages",
            entity_type="document", entity_id=str(doc_id), project_id=project_id,
        )
        db.commit()

    except Exception as e:
        logger.warning("classify-metadata failed for doc %s: %s", doc_id, e)
        db.rollback()
        try:
            doc = db.get(ProjectDocument, doc_id)
            if doc:
                doc.metadata_ready = False
                db.commit()
        except Exception as _e:
            logger.warning("analysis: metadata reset failed doc=%s: %s", doc_id, _e)

    return RedirectResponse(url=_back_url(request, project_id, doc_id), status_code=303)


@router.get("/{doc_id}/view")
def view_document(
    request: Request,
    project_id: int,
    doc_id: int,
    db: Session = Depends(get_db),
):
    """
    Serve the raw document file for in-browser viewing.
    PDF  → served with Content-Disposition: inline  (browser renders it)
    Other → served as download (browser opens natively or saves)
    """
    user = get_current_user(request, db)
    if not user:
        return HTMLResponse("Unauthorized", status_code=401)

    doc = db.query(ProjectDocument).filter(
        ProjectDocument.id == doc_id,
        ProjectDocument.project_id == project_id,
    ).first()
    if not doc:
        return HTMLResponse("Not found", status_code=404)

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        return HTMLResponse("Project not found", status_code=404)

    store_dir = get_project_upload_dir(db, project)
    safe_name = os.path.basename(doc.filename).replace("..", "").strip() or doc.filename
    file_path = os.path.join(store_dir, f"{doc.file_hash[:16]}_{safe_name}")
    # Fallback: try raw filename for documents uploaded before the basename fix
    if not os.path.exists(file_path):
        file_path_raw = os.path.join(store_dir, f"{doc.file_hash[:16]}_{doc.filename}")
        if os.path.exists(file_path_raw):
            file_path = file_path_raw

    if not os.path.exists(file_path):
        return HTMLResponse("File not found on disk — re-upload the document.", status_code=404)

    MIME_TYPES = {
        "pdf":  "application/pdf",
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "txt":  "text/plain; charset=utf-8",
        "csv":  "text/csv; charset=utf-8",
        "md":   "text/markdown; charset=utf-8",
    }
    ext = (doc.file_type or "").lower().lstrip(".")
    media_type = MIME_TYPES.get(ext, "application/octet-stream")
    disposition = "inline" if ext == "pdf" else "attachment"

    # Starlette encodes the name (RFC 6266 / 5987): a quote or a line break in a stored file name
    # can no longer break the header.
    return FileResponse(
        path=file_path,
        media_type=media_type,
        filename=os.path.basename(doc.filename or "document") or "document",
        content_disposition_type=disposition,
    )


@router.get("/{doc_id}/detail", response_class=JSONResponse)
def document_detail(request: Request, project_id: int, doc_id: int, db: Session = Depends(get_db)):
    """Return document detail with passages and evidence counts."""
    doc = db.get(ProjectDocument, doc_id)
    if not doc or doc.project_id != project_id:
        return JSONResponse({"error": "Not found"}, status_code=404)

    passages = (
        db.query(DocumentPassage)
        .filter(DocumentPassage.document_id == doc_id)
        .order_by(DocumentPassage.page_number, DocumentPassage.paragraph_index)
        .all()
    )

    return JSONResponse({
        "document": {
            "id": doc.id,
            "title": doc.title,
            "filename": doc.filename,
            "file_type": doc.file_type,
            "document_type": doc.document_type,
            "status": doc.status,
            "passage_count": doc.passage_count,
            "version_label": doc.version_label,
            "uploaded_at": doc.uploaded_at.isoformat() if doc.uploaded_at else None,
        },
        "passages": [
            {
                "id": p.id,
                "page_number": p.page_number,
                "section_title": p.section_title,
                "content": p.content[:300],
                "evidence_count": len(p.evidence_links),
            }
            for p in passages
        ]
    })


# ──────────────────────────────────────────────
# API: Score proposals for a run (JSON)
# ──────────────────────────────────────────────

@router.get("/analysis/{run_id}/status", response_class=JSONResponse)
def run_status(request: Request, project_id: int, run_id: int, db: Session = Depends(get_db)):
    """Lightweight polling endpoint — returns run status + live counters."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "not authenticated"}, status_code=401)
    run = db.query(AnalysisRun).filter(
        AnalysisRun.id == run_id,
        AnalysisRun.project_id == project_id,
    ).first()
    if not run:
        return JSONResponse({"error": "not found"}, status_code=404)
    passages_total = getattr(run, "passages_total", 0) or 0
    passages_done  = getattr(run, "passages_done",  0) or 0
    pct = int(passages_done / passages_total * 100) if passages_total > 0 else (
        100 if run.status in ("completed", "cancelled") else 0
    )
    return JSONResponse({
        "id": run.id,
        "status": run.status,
        "cancel_requested": bool(getattr(run, "cancel_requested", False)),
        "passages_total": passages_total,
        "passages_done":  passages_done,
        "progress_pct":   pct,
        "evidence_links_created":  run.evidence_links_created or 0,
        "score_proposals_created": run.score_proposals_created or 0,
        "signals_created":         getattr(run, "signals_created", 0) or 0,
        "node_proposals_created":  getattr(run, "node_proposals_created", 0) or 0,
        "error_message":  run.error_message or "",
        "completed_at":   run.completed_at.isoformat() if run.completed_at else None,
    })

@router.post("/analysis/{run_id}/cancel")
def cancel_run(request: Request, project_id: int, run_id: int, db: Session = Depends(get_db)):
    """Request cancellation of a running analysis run."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    run = db.query(AnalysisRun).filter(
        AnalysisRun.id == run_id,
        AnalysisRun.project_id == project_id,
    ).first()
    if not run:
        return RedirectResponse(url=_back_url(request, project_id), status_code=303)
    if run.status == "running":
        run.cancel_requested = True
        db.commit()
        log_action(db, user, "updated",
                   f"Requested cancellation of analysis run #{run.run_number}",
                   entity_type="analysis_run", entity_id=str(run_id), project_id=project_id)
        db.commit()
    return RedirectResponse(url=_back_url(request, project_id), status_code=303)


@router.get("/analysis/{run_id}/proposals", response_class=JSONResponse)
def get_proposals(request: Request, project_id: int, run_id: int, db: Session = Depends(get_db)):
    """Return all score proposals for an analysis run."""
    run = db.get(AnalysisRun, run_id)
    if not run or run.project_id != project_id:
        return JSONResponse({"error": "Not found"}, status_code=404)

    proposals = (
        db.query(ScoreProposal)
        .filter(ScoreProposal.analysis_run_id == run_id)
        .all()
    )

    return JSONResponse({
        "run": {
            "id": run.id,
            "run_number": run.run_number,
            "label": run.label,
            "status": run.status,
            "document_count": run.document_count,
            "score_proposals_created": run.score_proposals_created,
        },
        "proposals": [
            {
                "id": p.id,
                "matrix_type": p.matrix_type,
                "source_entity_id": p.source_entity_id,
                "target_entity_id": p.target_entity_id,
                "proposed_score": p.proposed_score,
                "confidence_level": p.confidence_level,
                "reasoning": p.reasoning,
                "evidence_count": p.evidence_count,
                "status": p.status,
                "final_score": p.final_score,
                "reviews": [
                    {
                        "reviewer_id": r.reviewer_id,
                        "decision": r.decision,
                        "amended_score": r.amended_score,
                        "comment": r.comment,
                    }
                    for r in p.reviews
                ]
            }
            for p in proposals
        ]
    })


# ──────────────────────────────────────────────
# API: Submit a review on a proposal
# ──────────────────────────────────────────────

@router.post("/proposals/{proposal_id}/review")
async def submit_review(
    request: Request,
    project_id: int,
    proposal_id: int,
    db: Session = Depends(get_db),
):
    """Submit an analyst review on a score proposal."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    body = await request.json()
    decision = body.get("decision", "")
    if decision not in ("validated", "amended", "rejected"):
        return JSONResponse({"error": "Invalid decision"}, status_code=400)

    proposal = db.query(ScoreProposal).filter(
        ScoreProposal.id == proposal_id,
        ScoreProposal.project_id == project_id
    ).first()
    if not proposal:
        return JSONResponse({"error": "Not found"}, status_code=404)

    review = ProposalReview(
        proposal_id=proposal_id,
        reviewer_id=user.id,
        decision=decision,
        amended_score=body.get("amended_score"),
        comment=body.get("comment", ""),
        additional_notes=body.get("additional_notes", ""),
    )
    db.add(review)

    # Update proposal status based on latest review
    proposal.status = decision
    if decision == "validated":
        proposal.final_score = proposal.proposed_score
    elif decision == "amended":
        proposal.final_score = body.get("amended_score", proposal.proposed_score)

    # ── Score Bridge: mark matrix cell as pending ──────────────────────────
    # When validated or amended, find or create the ProjectEdge and mark it
    # pending so the analyst can arbitrate from the matrix view.
    if decision in ("validated", "amended"):
        # Map matrix_type (bt_cc) to matrix_type constant (IMP/ICT/IDF)
        _mt_map = {"bt_cc": "IMP", "cc_bp": "ICT", "bp_dc": "ICT", "dc_re": "IDF"}
        matrix_type_const = _mt_map.get(proposal.matrix_type, "IMP")

        edge = db.query(ProjectEdge).filter(
            ProjectEdge.project_id == project_id,
            ProjectEdge.source_id == str(proposal.source_entity_id),
            ProjectEdge.target_id == str(proposal.target_entity_id),
        ).first()

        if not edge:
            # Determine source/target types from matrix_type
            _src_type_map = {"bt_cc": "project_node", "cc_bp": "project_node",
                             "bp_dc": "project_node", "dc_re": "dom_node"}
            _tgt_type_map = {"bt_cc": "project_node", "cc_bp": "project_node",
                             "bp_dc": "dom_node", "dc_re": "project_node"}
            edge = ProjectEdge(
                project_id=project_id,
                source_type=_src_type_map.get(proposal.matrix_type, "project_node"),
                source_id=str(proposal.source_entity_id),
                target_type=_tgt_type_map.get(proposal.matrix_type, "project_node"),
                target_id=str(proposal.target_entity_id),
                matrix_type=matrix_type_const,
            )
            db.add(edge)
            db.flush()

        edge.pending_proposal_id = proposal.id

    log_action(
        db, user, "updated",
        f"Reviewed score proposal #{proposal_id}: {decision}"
        + (f" (amended to {proposal.final_score})" if decision == "amended" else ""),
        entity_type="score_proposal", entity_id=str(proposal_id), project_id=project_id,
    )
    db.commit()

    return JSONResponse({"ok": True, "proposal_status": proposal.status, "final_score": proposal.final_score})


# ──────────────────────────────────────────────
# Review page (Jinja2)
# ──────────────────────────────────────────────


def _native_review_context(db, project_id: int, run_id: int) -> tuple:
    """Natives and org units for the "native DC" dialog, and the natives each signal of the run is attached to."""
    from core.models import DCNative, OrgUnit, Signal, SignalDCTarget
    natives = db.query(DCNative).filter(DCNative.project_id == project_id).order_by(DCNative.name).all()
    names = {str(n.id): n.name for n in natives}
    sig_natives: dict = {}
    rows = (db.query(SignalDCTarget.signal_id, SignalDCTarget.target_id)
            .join(Signal, Signal.id == SignalDCTarget.signal_id)
            .filter(Signal.analysis_run_id == run_id, SignalDCTarget.target_type == "native").all())
    for sid, tid in rows:
        sig_natives.setdefault(sid, []).append(names.get(tid, f"#{tid}"))
    ous = db.query(OrgUnit).filter(OrgUnit.project_id == project_id).order_by(OrgUnit.name).all()
    return ([{"id": n.id, "name": n.name} for n in natives], [{"id": o.id, "name": o.name} for o in ous],
            sig_natives)

@router.get("/analysis/{run_id}/review", response_class=HTMLResponse)
def review_run(
    request: Request,
    project_id: int,
    run_id: int,
    db: Session = Depends(get_db),
):
    """Jinja2 review page for a single analysis run."""
    import traceback as _tb
    try:
        return _review_run_inner(request, project_id, run_id, db)
    except Exception as exc:
        logging.getLogger("strada.review").error(
            "Review route error for run %d: %s\n%s",
            run_id, exc, _tb.format_exc()
        )
        raise

def _review_run_inner(request, project_id, run_id, db):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        return RedirectResponse(url="/projects/", status_code=303)

    run = db.query(AnalysisRun).filter(AnalysisRun.id == run_id, AnalysisRun.project_id == project_id).first()
    if not run:
        return RedirectResponse(url=_back_url(request, project_id), status_code=303)

    proposals = (
        db.query(ScoreProposal)
        .filter(ScoreProposal.analysis_run_id == run_id)
        .order_by(ScoreProposal.confidence_level.desc(), ScoreProposal.id)
        .all()
    )

    # Load signals for this run (v0.14)
    signals = (
        db.query(Signal)
        .filter(Signal.analysis_run_id == run_id)
        .order_by(Signal.ppsd_dimension, Signal.id)
        .all()
    )

    # ANA-05: compute composite confidence score for each signal
    # score = conf_w(1-3) + freq_w(0-3) + glossary_w(0-1) + assertion_w(0-1)  → max 8
    _CONF_W = {"high": 3, "medium": 2, "low": 1}
    for sig in signals:
        conf_w      = _CONF_W.get(sig.ai_confidence or "low", 1)
        freq_w      = min(getattr(sig, "frequency", 1) or 1, 3)
        glossary_w  = 1 if sig.glossary_terms_matched else 0
        assertion_w = 1 if (sig.assertion_type or "") == "declarative" else 0
        sig._composite_score = conf_w + freq_w + glossary_w + assertion_w

    # Sort by composite score desc within each PPSD group (highest signal quality first)
    signals.sort(key=lambda s: (s.ppsd_dimension or "z", -s._composite_score, s.id))

    # Keep node_proposals as legacy alias for templates that still use it
    node_proposals = signals

    # Build entity name lookup: node_id → name
    from core.models import ProjectNode, DOMNode
    entity_names = {}

    # Project nodes (BT, CC, BP, RE)
    nodes = db.query(ProjectNode).filter(ProjectNode.project_id == project_id).all()
    for n in nodes:
        entity_names[str(n.id)] = n.name
        entity_names[f"{n.level}:{n.id}"] = n.name

    # DOM nodes (DC columns)
    dom_nodes = db.query(DOMNode).all()
    for dn in dom_nodes:
        label = dn.label_en or dn.id
        entity_names[dn.id] = label
        entity_names[f"dom:{dn.id}"] = label
    # DC anchors an analyst can retarget a "new DC" proposal to (convert-to-dc-signal dialog)
    from core.pipeline.score_service import DC_LEVELS
    dc_choices = sorted(({"id": dn.id, "label": dn.label_en or dn.id} for dn in dom_nodes if dn.level in DC_LEVELS),
                        key=lambda c: c["id"])
    native_choices, ou_choices, sig_natives = _native_review_context(db, project_id, run_id)

    # Evidence links summary for diagnostics
    from core.models import EvidenceLink
    ev_links = (
        db.query(EvidenceLink)
        .filter(EvidenceLink.analysis_run_id == run_id)
        .all()
    )
    # Group by entity_type
    ev_by_type = {}
    for ev in ev_links:
        key = ev.entity_type
        if key not in ev_by_type:
            ev_by_type[key] = []
        ev_by_type[key].append({
            "entity_id": ev.entity_id,
            "entity_name": entity_names.get(ev.entity_id, ev.entity_id),
            "passage_id": ev.passage_id,
            "confidence": ev.confidence,
        })

    _upr = get_project_role(db, user, project_id)
    from packages.decisions.services.signal_scoring_service import case_badges
    from packages.documents.services.analyst_service import run_state
    _rs = run_state(db, project_id, run_id) or {}
    return request.app.state.templates.TemplateResponse(request, "documents/review.html", {"data_context": "ev", 
        "run_closed": bool(_rs.get("closed")),
        "current_user": user,
        "project": project,
        "run": run,
        "proposals": proposals,
        "node_proposals": node_proposals,
        "entity_names": entity_names,
        "ev_by_type": ev_by_type,
        "user": user, "current_user": user,

        "user_project_role": _upr,
        "is_writer":         _upr in ("admin", "analyst") or getattr(user, "role", "") == "admin",
        "can_align":         _upr in ("admin", "analyst", "semantic_engineer") or getattr(user, "role", "") == "admin",
        "dc_choices":        dc_choices,
        "native_choices":    native_choices,
        "ou_choices":        ou_choices,
        "sig_natives":       sig_natives,
        "anchor_checks":     _anchor_checks(db, signals),
        "case_badges":       case_badges(db, project_id, signals),
        "anchor_check_running": run_id in _ANCHOR_CHECKS_RUNNING,
        "all_users":         db.query(User).filter(User.active == True).order_by(User.display_name).all(),
    })


# ──────────────────────────────────────────────
# Delete a run
# ──────────────────────────────────────────────

# ──────────────────────────────────────────────
# Node Proposal Arbitration
# ──────────────────────────────────────────────

def _build_lineage_block(sig, analyst_name: str, doc_title: str, final_text: str) -> str:
    """Build a markdown lineage block to append to node description."""
    ts = utcnow().strftime("%Y-%m-%d")
    ppsd = (sig.ppsd_dimension or "").upper()
    motivation = sig.motivation or ""
    lines = [
        "",
        "---",
        f"📄 Source: {doc_title}",
        f"🗓 {ts} | Reviewed by: {analyst_name}",
        f"🔬 PPSD: {ppsd} | Motivation: {motivation}",
        f"💡 Contribution: {final_text.strip()}",
    ]
    return "\n".join(lines)




# ──────────────────────────────────────────────
# V75-4 — anchor check of a run's proposed signals
# ──────────────────────────────────────────────

_ANCHOR_CHECKS_RUNNING: set = set()


def _anchor_checks(db: Session, signals: list) -> dict:
    """{signal id: open flag} for the review page."""
    from packages.documents.services.anchor_check_service import open_checks
    return open_checks(db, [s.id for s in signals])


@router.post("/analysis/{run_id}/anchor-check")
def start_anchor_check(request: Request, project_id: int, run_id: int, db: Session = Depends(get_db)):
    """Run the anchor check of a run again, in the background (alignment work: analysts and semantic engineers).
    Runs finished before v0.75 have none; a run whose signals were re-anchored can be checked again."""
    from core.auth import can_align
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    run = db.query(AnalysisRun).filter(AnalysisRun.id == run_id, AnalysisRun.project_id == project_id).first()
    if run is None:
        return JSONResponse({"ok": False, "error": "Run not found"}, status_code=404)
    if not can_align(db, user, project_id):
        return JSONResponse({"ok": False, "error": "Insufficient role for this action"}, status_code=403)
    back = f"/projects/{project_id}/documents/analysis/{run_id}/review?anchor_check=started"
    if run_id in _ANCHOR_CHECKS_RUNNING:
        return RedirectResponse(url=back, status_code=303)
    _ANCHOR_CHECKS_RUNNING.add(run_id)
    log_action(db, user, "updated", f"Anchor check started for run #{run.run_number}",
               entity_type="analysis_run", entity_id=str(run_id), project_id=project_id)
    db.commit()

    def _background():
        from core.database import SessionLocal
        from packages.documents.services.anchor_check_service import check_run_safely
        db2 = SessionLocal()
        try:
            check_run_safely(db2, project_id, run_id)
        finally:
            db2.close()
            _ANCHOR_CHECKS_RUNNING.discard(run_id)

    threading.Thread(target=_background, daemon=True, name=f"anchor-check-{run_id}").start()
    return RedirectResponse(url=back, status_code=303)


# ──────────────────────────────────────────────
# V75-9 — continuous intake (flux run)
# ──────────────────────────────────────────────

@router.post("/flux/settings")
async def flux_settings(request: Request, project_id: int, db: Session = Depends(get_db)):
    """Enable or disable the nightly flux run of the project (analyst or admin, by the route guard)."""
    from packages.documents.services import flux_service
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    form = await request.form()
    on = form.get("enabled") in ("1", "on", "true")
    flux_service.set_enabled(db, project_id, on, user.id)
    log_action(db, user, "updated", f"Continuous intake {'enabled' if on else 'disabled'}",
               entity_type="project", entity_id=str(project_id), project_id=project_id)
    db.commit()
    return RedirectResponse(url=f"/projects/{project_id}/settings?tab=email", status_code=303)


@router.post("/flux/run")
def flux_run_now(request: Request, project_id: int, db: Session = Depends(get_db)):
    """Run the flux now, in the background, over the documents no run has read yet."""
    from packages.documents.services import flux_service
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    run_id = flux_service.create_flux_run(db, project_id)
    if run_id is None:
        return RedirectResponse(url=f"/projects/{project_id}/settings?tab=email&flux=none", status_code=303)
    log_action(db, user, "created", f"Flux run #{run_id} started", entity_type="analysis_run",
               entity_id=str(run_id), project_id=project_id)
    db.commit()

    def _background():
        from core.database import SessionLocal
        from packages.documents.services import corpus_service
        db2 = SessionLocal()
        try:
            corpus_service.execute_corpus_run(db2, run_id=run_id, project_id=project_id,
                                              api_key=flux_service._api_key(db2))
            db2.commit()
        except Exception as exc:
            logging.getLogger("strada.flux").warning("flux run #%d failed: %s", run_id, exc)
        finally:
            db2.close()

    threading.Thread(target=_background, daemon=True, name=f"flux-run-{run_id}").start()
    return RedirectResponse(url=f"/projects/{project_id}/documents", status_code=303)


# ──────────────────────────────────────────────
# V75-1 steps 3 and 5 — replays, resume, comparison, promotion
# ──────────────────────────────────────────────

def _analyst_or_admin(db, user, project_id: int) -> bool:
    return get_project_role(db, user, project_id) in ("admin", "analyst")


def _in_background(name: str, fn) -> None:
    """Run fn(db2) in a thread with its own session; a failure marks nothing silently (logged)."""
    def _bg():
        from core.database import SessionLocal
        db2 = SessionLocal()
        try:
            fn(db2)
        except Exception as exc:  # noqa: BLE001 — the run row carries the failure for the user
            logger.warning("%s failed: %s", name, exc)
            try:
                db2.rollback()
            except Exception as _rb:  # noqa: BLE001
                logger.debug("rollback after %s failed: %s", name, _rb)
        finally:
            db2.close()
    threading.Thread(target=_bg, daemon=True, name=name).start()


@router.get("/analysis/{run_id}/replay-plan", response_class=JSONResponse)
def replay_plan(request: Request, project_id: int, run_id: int, db: Session = Depends(get_db)):
    """What a replay of the run would read (passages, changed ones, snapshot, prompt and LLM then and now)."""
    from packages.documents.services import replay_service
    user = get_current_user(request, db)
    if not user or get_project_role(db, user, project_id) is None:
        return JSONResponse({"ok": False, "error": "Not authorised"}, status_code=403)
    try:
        return JSONResponse({"ok": True, **replay_service.plan(db, project_id=project_id, run_id=run_id)})
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)


@router.post("/analysis/{run_id}/replay")
async def start_replay(request: Request, project_id: int, run_id: int, db: Session = Depends(get_db)):
    """Create a shadow replay of the run and start it in the background (analyst or admin)."""
    from packages.documents.services import replay_service
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    if not _analyst_or_admin(db, user, project_id):
        return JSONResponse({"ok": False, "error": "Only an analyst or a project admin can replay a run"},
                            status_code=403)
    form = await request.form()
    try:
        replay = replay_service.create_replay(db, project_id=project_id, run_id=run_id,
                                              mode=str(form.get("mode") or "model"), user_id=user.id,
                                              on_changed=str(form.get("on_changed") or "skip"))
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    log_action(db, user, "created", f"Replay {replay.label}", entity_type="analysis_run",
               entity_id=str(replay.id), project_id=project_id)
    db.commit()
    key, rid = get_api_key(db) or "local", replay.id
    _in_background(f"replay-{rid}", lambda d: replay_service.execute_replay(d, project_id=project_id,
                                                                             replay_id=rid, api_key=key))
    return RedirectResponse(url=f"/projects/{project_id}/documents/corpus/{rid}", status_code=303)


@router.post("/analysis/{run_id}/resume")
def resume_run(request: Request, project_id: int, run_id: int, db: Session = Depends(get_db)):
    """Continue an interrupted (failed or cancelled) run from its manifest, in the background."""
    from packages.documents.services import replay_service
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    if not _analyst_or_admin(db, user, project_id):
        return JSONResponse({"ok": False, "error": "Only an analyst or a project admin can resume a run"},
                            status_code=403)
    p = replay_service.plan(db, project_id=project_id, run_id=run_id) if db.get(AnalysisRun, run_id) else {}
    if not p.get("resumable"):
        return JSONResponse({"ok": False, "error": "Only a failed or cancelled run with passages left can be resumed"},
                            status_code=400)
    log_action(db, user, "updated", f"Run #{run_id} resumed", entity_type="analysis_run", entity_id=str(run_id),
               project_id=project_id)
    db.commit()
    key = get_api_key(db) or "local"
    _in_background(f"resume-{run_id}", lambda d: replay_service.resume(d, project_id=project_id, run_id=run_id,
                                                                       api_key=key))
    return RedirectResponse(url=f"/projects/{project_id}/documents/corpus/{run_id}", status_code=303)


@router.get("/analysis/{run_id}/compare", response_class=HTMLResponse)
def compare_runs(request: Request, project_id: int, run_id: int, db: Session = Depends(get_db)):
    """Comparison report of a run and one of its replays (``?with=<run id>``, default: the latest replay)."""
    from packages.documents.services import replay_service
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    if get_project_role(db, user, project_id) is None:
        return HTMLResponse("Not authorised", status_code=403)
    replays = replay_service.replays_of(db, project_id=project_id, run_id=run_id)
    raw = request.query_params.get("with", "")
    other = int(raw) if raw.isdigit() else (replays[0]["id"] if replays else None)
    report, error = None, None
    if other is not None:
        try:
            report = replay_service.compare(db, project_id=project_id, run_a=run_id, run_b=other)
        except ValueError as exc:
            error = str(exc)
    from core.auth import get_sidebar_context
    ctx = get_sidebar_context(db, project_id)
    ctx.update({"request": request, "current_user": user, "data_context": "ev", "run_id": run_id,
                "replays": replays, "other": other, "report": report, "error": error,
                "plan": replay_service.plan(db, project_id=project_id, run_id=run_id),
                "can_replay": _analyst_or_admin(db, user, project_id)})
    return request.app.state.templates.TemplateResponse(request, "documents/run_compare.html", ctx)


@router.post("/signals/{signal_id}/promote")
def promote_shadow_signal(request: Request, project_id: int, signal_id: int, db: Session = Depends(get_db)):
    """Promote one signal of a replay into the original run, as a proposed signal for the analyst."""
    from packages.documents.services import replay_service
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    if not _analyst_or_admin(db, user, project_id):
        return JSONResponse({"ok": False, "error": "Only an analyst or a project admin can promote a signal"},
                            status_code=403)
    try:
        sig = replay_service.promote(db, project_id=project_id, signal_id=signal_id, user_id=user.id)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    log_action(db, user, "created", f"Signal {sig.id} promoted from replay signal {signal_id}",
               entity_type="signal", entity_id=str(sig.id), project_id=project_id)
    db.commit()
    return JSONResponse({"ok": True, "signal_id": sig.id})
