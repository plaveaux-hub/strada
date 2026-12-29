"""Document CRUD routes — library, upload, delete, update, reparse, metadata view."""

import os, logging, hashlib
from fastapi import APIRouter, Depends, Request, Form, UploadFile, File
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from sqlalchemy.orm import Session
from typing import Optional, List
from core.database import get_db
from core.models import (
    OrgUnit,
    Project, ProjectDocument, DocumentPassage, EvidenceLink,
    AnalysisRun, ProjectDocumentType,
    get_project_upload_dir, User,
)
from core.auth import get_current_user, get_project_role, log_action
from core.ai_json import get_api_key as _get_api_key
from packages.documents.services import document_deletion_service
from packages.documents.services import document_type_service
from starlette.concurrency import run_in_threadpool  # slow sync work off the event loop
from core.errors import internal_error_ref
from core.uploads import UploadTooLarge, read_upload


logger = logging.getLogger(__name__)

router = APIRouter(prefix="/projects/{project_id}/documents", tags=["documents"])




def _date_field(value):
    """A document date as typed: kept in its canonical form when it is one (YYYY, YYYY-QN, YYYY-HN,
    YYYY-MM, YYYY-MM-DD), as typed otherwise (it then dates no signal), None when empty."""
    from core.temporal import normalize
    v = (value or "").strip()
    return (normalize(v) or v[:20]) if v else None

def _get_project_doc_types(db: Session, project_id: int):
    """Return active ProjectDocumentType list for a project, ordered by sort_order."""
    rows = (
        db.query(ProjectDocumentType)
        .filter(
            ProjectDocumentType.project_id == project_id,
            ProjectDocumentType.is_active == 1,
        )
        .order_by(ProjectDocumentType.sort_order, ProjectDocumentType.label)
        .all()
    )
    # Fall back to global catalog if project types not bootstrapped yet
    if not rows:
        rows = document_type_service.list_types(db, include_inactive=False)
    return rows


def compute_document_status(doc) -> str:
    """
    Compute the analytical status of a document based on its coverage dates and today.

    Returns: 'in_force' | 'planned' | 'past' | 'unknown'

    Logic:
      - Unknown  : coverage_start or coverage_end absent
      - In-Force : coverage_start <= today <= coverage_end
      - Planned  : today < coverage_start
      - Past     : today > coverage_end
    """
    from datetime import date as _date

    def _parse_period(s: str) -> _date | None:
        """Convert 'YYYY', 'YYYY-QN', 'YYYY-MM' to a date for comparison."""
        if not s:
            return None
        s = s.strip()
        try:
            # YYYY-MM
            if len(s) == 7 and s[4] == "-" and s[5:].isdigit():
                return _date(int(s[:4]), int(s[5:7]), 1)
            # YYYY-QN
            if len(s) == 7 and "-Q" in s:
                year, q = int(s[:4]), int(s[6])
                month = {1: 1, 2: 4, 3: 7, 4: 10}[q]
                return _date(year, month, 1)
            # YYYY
            if len(s) == 4 and s.isdigit():
                return _date(int(s), 1, 1)
        except Exception as _e:
            logger.debug("_parse_period_start: could not parse %r: %s", s, _e)
        return None

    def _parse_period_end(s: str) -> _date | None:
        """Parse coverage_end — use last day of the period."""
        if not s:
            return None
        s = s.strip()
        try:
            from calendar import monthrange
            # YYYY-MM
            if len(s) == 7 and s[4] == "-" and s[5:].isdigit():
                y, m = int(s[:4]), int(s[5:7])
                return _date(y, m, monthrange(y, m)[1])
            # YYYY-QN
            if len(s) == 7 and "-Q" in s:
                year, q = int(s[:4]), int(s[6])
                end_month = {1: 3, 2: 6, 3: 9, 4: 12}[q]
                return _date(year, end_month, monthrange(year, end_month)[1])
            # YYYY
            if len(s) == 4 and s.isdigit():
                return _date(int(s), 12, 31)
        except Exception as _e:
            logger.debug("_parse_period_end: could not parse %r: %s", s, _e)
        return None

    start_raw = getattr(doc, "coverage_start", None)
    end_raw   = getattr(doc, "coverage_end", None)

    if not start_raw or not end_raw:
        return "unknown"

    start = _parse_period(start_raw)
    end   = _parse_period_end(end_raw)
    today = _date.today()

    if not start or not end:
        return "unknown"

    if today < start:
        return "planned"
    if today > end:
        return "past"
    return "in_force"


def _triage_single(db: Session, doc: ProjectDocument, file_path: str,
                   api_key: str, user_specified_type: str, defer_metadata: bool = False) -> str:
    """
    Run triage on a single document.
    If AI proposes a different type/description than what the user specified,
    store the suggestion and set metadata_status = 'needs_review'.
    Returns a human-readable status string.
    """
    try:
        from core.inference import triage_document
        triage_result = triage_document(
            db=db,
            doc=doc,
            filepath=file_path,
            api_key=api_key if api_key else None,
            defer_metadata=defer_metadata,
        )
        passages_n = triage_result.get("passages_created", 0)
        classification = triage_result.get("classification")
        parts = [f"{passages_n} passages"]

        if classification and not classification.get("error"):
            ai_type    = classification.get("document_type", "")
            ai_summary = classification.get("summary", "")
            ai_title   = classification.get("title", "")

            # Store period fields from AI inference
            for field in ("document_date", "coverage_start", "coverage_end"):
                val = classification.get(field)
                if val:
                    setattr(doc, field, val)

            # Store AI suggestion if it differs from what the user specified
            user_type_was_default = user_specified_type in ("", "other", None)
            type_differs = ai_type and ai_type != user_specified_type and not user_type_was_default
            needs_review = False

            if ai_type and ai_title:
                doc.ai_suggested_type = ai_type
                doc.ai_suggested_description = ai_summary
                if user_type_was_default or type_differs:
                    doc.metadata_status = "needs_review"
                    needs_review = True
                else:
                    doc.metadata_status = "confirmed"

            if classification.get("language"):
                parts.append(f"lang={classification['language']}")
            # Period summary for log
            period_info = []
            if doc.document_date:   period_info.append(f"produced={doc.document_date}")
            if doc.coverage_start:  period_info.append(f"covers={doc.coverage_start}→{doc.coverage_end or '?'}")
            if period_info:
                parts.append(" ".join(period_info))
            parts.append("⚠ review metadata" if needs_review else f"type={doc.document_type}")
        else:
            error_msg = classification.get("error", "no API key") if classification else "no API key"
            parts.append(f"classified skipped ({error_msg[:160]})")

        return " · ".join(parts)

    except Exception as e:
        if "database is locked" in str(e).lower():
            raise                                   # transient: the ingestion queue waits and tries again
        doc.status = "uploaded"
        return f"triage error: {internal_error_ref(e)}"





def _back_url(request, project_id: int, doc_id: int = None) -> str:
    """Build redirect URL preserving Referer query params + doc anchor."""
    referer = request.headers.get("referer", "")
    base = f"/projects/{project_id}/documents"
    if referer and f"/projects/{project_id}/documents" in referer:
        url = referer.split("#")[0]
    else:
        url = base
    if doc_id:
        url += f"#doc-{doc_id}"
    return url


@router.get("", response_class=HTMLResponse)
def document_library(request: Request, project_id: int, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    project = db.get(Project, project_id)
    if not project:
        return HTMLResponse("Not found", status_code=404)

    documents = (
        db.query(ProjectDocument)
        .filter(ProjectDocument.project_id == project_id)
        .order_by(ProjectDocument.uploaded_at.desc())
        .all()
    )

    total_passages = sum(d.passage_count or 0 for d in documents)
    evidence_count = (
        db.query(EvidenceLink)
        .join(DocumentPassage)
        .join(ProjectDocument)
        .filter(ProjectDocument.project_id == project_id)
        .count()
    )

    all_runs = (
        db.query(AnalysisRun)
        .filter(AnalysisRun.project_id == project_id, AnalysisRun.is_shadow.isnot(True))   # replays: on their run
        .order_by(AnalysisRun.created_at.desc())
        .all()
    )
    corpus_runs = [r for r in all_runs if r.document_ids]
    runs = [r for r in all_runs if not r.document_ids]

    proj_types = _get_project_doc_types(db, project_id)
    needs_review_count = sum(
        1 for d in documents if getattr(d, "metadata_status", "confirmed") == "needs_review"
    )

    from core.auth import get_sidebar_context
    from packages.collection_runs.services.collection_run_service import (
        list_runs as _list_cr, get_active_run as _get_active_cr,
        get_baseline_run as _get_baseline_cr,
    )
    collection_runs_all = _list_cr(db, project_id=project_id)
    active_run          = _get_active_cr(db, project_id=project_id)
    baseline_run        = _get_baseline_cr(db, project_id=project_id)

    ctx = get_sidebar_context(db, project_id)
    last_corpus_run = next(
        (r for r in corpus_runs if r.status == "completed"),
        corpus_runs[0] if corpus_runs else None,
    )

    active_tab = request.query_params.get("tab", "documents")

    STATUS_ORDER = {"in_force": 0, "planned": 1, "past": 2, "unknown": 3}

    def _sort_key(doc):
        start = getattr(doc, "coverage_start", None) or ""
        import re as _re
        start = _re.sub(r"-Q(\d)", lambda m: f"-{int(m.group(1))*3-2:02d}", start)
        return start

    all_sorted = sorted(documents, key=_sort_key, reverse=True)
    # Thousands of documents: one page at a time (1 Dec 2026) — counts still cover the whole library
    sorted_documents, doc_pager = _page_of(request, all_sorted)
    doc_statuses = {doc.id: compute_document_status(doc) for doc in sorted_documents}

    ctx.update({
        "request":              request,
        "documents":            sorted_documents,
        "all_documents":        all_sorted,
        "documents_total":      len(documents),
        "parsed_total":         sum(1 for d in documents if d.status == "parsed"),
        "doc_pager":            doc_pager,
        "document_types":       proj_types,
        "needs_review_count":   needs_review_count,
        "total_passages":       total_passages,
        "evidence_count":       evidence_count,
        "runs":                 runs,
        "corpus_runs":          corpus_runs,
        "last_corpus_run":      last_corpus_run,
        "current_user":         user,
        "doc_statuses":         doc_statuses,
        "STATUS_ORDER":         STATUS_ORDER,
        "collection_runs_all":  collection_runs_all,
        "org_unit_names":       [u.name for u in db.query(OrgUnit).filter(OrgUnit.project_id == project_id)
                                 .order_by(OrgUnit.name).all() if u.name],
        "active_run":           active_run,
        "baseline_run":         baseline_run,
        "active_tab":           active_tab,
        "versions":             _version_info(db, sorted_documents, documents),
    })
    ctx.update({"data_context": "ev"})
    _upr = get_project_role(db, user, project_id)
    ctx.update({
        "user_project_role": _upr,
        "all_users":         db.query(User).filter(User.active == True).order_by(User.display_name).all(),
        "is_writer":         _upr in ("admin", "analyst") or getattr(user, "role", "") == "admin",
    })
    try:
        from packages.documents.services.reparse_archive_service import list_archives
        _proj = db.query(Project).filter(Project.id == project_id).first()
        ctx["reparse_archives"] = list_archives(db, _proj) if (_proj and ctx.get("is_writer")) else []
    except Exception:
        ctx["reparse_archives"] = []
    return request.app.state.templates.TemplateResponse(request, "documents/library.html", ctx)

# FIX: allowed extensions whitelist for document uploads
_ALLOWED_EXTENSIONS = {
    "pdf", "docx", "doc", "xlsx", "xls", "pptx", "ppt",
    "txt", "csv", "md", "html", "htm", "xml", "json",
    "odt", "ods", "odp", "rtf", "eml", "msg",
}
# FIX: max upload size per file (50 MB)
_MAX_FILE_SIZE = 50 * 1024 * 1024


def _store_file(db: Session, project, user, store_dir: str, filename: str, content: bytes, *, document_type: str = "",
                description: str = "", version_label: str = "", collection_run_id: Optional[int] = None,
                channel: str = "upload", source_ref: Optional[str] = None, batch_key: Optional[str] = None):
    """Check, store and register one uploaded file. Returns (doc, None) or (None, result entry for the refusal).
    The arrival is journalled (``core.journal``) in the same commit as the document row."""
    project_id = project.id
    if not content:
        return None, {"filename": filename, "status": "error", "message": "Empty file"}
    if len(content) > _MAX_FILE_SIZE:
        return None, {"filename": filename, "status": "error",
                      "message": f"File too large ({len(content) // (1024*1024)} MB — max 50 MB)"}
    file_hash = hashlib.sha256(content).hexdigest()
    ext = os.path.splitext(filename)[1].lower().lstrip(".")
    if ext not in _ALLOWED_EXTENSIONS:
        return None, {"filename": filename, "status": "error", "message": f"File type '.{ext}' not allowed"}
    existing = (db.query(ProjectDocument)
                .filter(ProjectDocument.project_id == project_id, ProjectDocument.file_hash == file_hash).first())
    if existing:
        return None, {"filename": filename, "status": "duplicate", "message": f"Already in store as '{existing.title}'",
                      "doc_id": existing.id}

    # Persist file — sanitise filename to prevent path traversal
    safe_filename = os.path.basename(filename.replace("\\", "/")).replace("..", "").strip() or "upload"
    file_path = os.path.join(store_dir, f"{file_hash[:16]}_{safe_filename}")
    with open(file_path, "wb") as fp:
        fp.write(content)

    # Resolve period label from collection run, else the active run
    _period_label = None
    _cr_id = collection_run_id
    if _cr_id:
        from packages.collection_runs.services.collection_run_service import get_run as _get_run
        _cr = _get_run(db, project_id=project_id, run_id=_cr_id)
        _period_label = _cr.period_label if _cr else None
    else:
        from packages.collection_runs.services.collection_run_service import get_active_run as _get_active
        _active = _get_active(db, project_id=project_id)
        if _active:
            _cr_id = _active.id
            _period_label = _active.period_label

    doc = ProjectDocument(
        project_id=project_id, uploaded_by=user.id, filename=safe_filename, file_type=ext, file_size=len(content),
        file_hash=file_hash, document_type=document_type or "other", title=safe_filename, description=description,
        version_label=version_label, status="uploaded",
        metadata_status="needs_review" if _get_api_key(db) else "confirmed",
        collection_run_id=_cr_id, period_label=_period_label,
    )
    db.add(doc)
    db.flush()
    from core import journal
    journal.record(db, project_id, "received", document_id=doc.id, channel=channel, source_ref=source_ref,
                   content_hash=file_hash, batch_key=batch_key, actor_id=getattr(user, "id", None))
    db.commit()                   # release SQLite's write lock before the long triage
    return doc, None


@router.post("/upload")
async def upload_documents(
    request: Request,
    project_id: int,
    files: List[UploadFile] = File(...),
    document_type: str = Form(""),
    description: str = Form(""),
    version_label: str = Form(""),
    collection_run_id: Optional[int] = Form(None),
    background: str = Form(""),
    db: Session = Depends(get_db),
):
    """
    Multi-file upload endpoint.
    Accepts 1-N files. Each file is individually triaged by AI.
    Returns JSON summary (consumed by JS fetch) or redirects for single-file forms.
    """
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        return RedirectResponse(url="/projects", status_code=303)

    api_key = _get_api_key(db)
    store_dir = get_project_upload_dir(db, project)
    os.makedirs(store_dir, exist_ok=True)

    results = []
    queued = []
    background = background in ("1", "on", "true")     # store now, triage in the background pool
    from core.journal import new_batch_key
    batch = new_batch_key()

    for file in files:
        if not file.filename:
            continue
        try:
            content = await read_upload(file, _MAX_FILE_SIZE)
        except UploadTooLarge:
            results.append({"filename": file.filename, "status": "error",
                            "message": f"File too large (max {_MAX_FILE_SIZE // (1024 * 1024)} MB)"})
            continue
        doc, res = _store_file(db, project, user, store_dir, file.filename, content, document_type=document_type,
                               description=description, version_label=version_label, collection_run_id=collection_run_id,
                               batch_key=batch)
        if doc is None:
            results.append(res)
            continue
        file_path = os.path.join(store_dir, f"{doc.file_hash[:16]}_{doc.filename}")
        if background:
            from packages.documents.services import ingestion_queue
            ingestion_queue.enqueue(db, doc, file_path)
            db.commit()
            queued.append((doc.id, doc.ingest_key))
            results.append({"filename": file.filename, "status": "queued", "doc_id": doc.id, "title": doc.title})
            continue

        # Triage: text extraction + LLM classification take minutes on a local model. Off the event
        # loop, or the whole server (login page included) stops answering until it ends.
        triage_info = await run_in_threadpool(_triage_single, db, doc, file_path, api_key, document_type)
        db.commit()

        log_action(
            db, user, "created",
            f"Uploaded '{doc.title}' ({doc.file_type}, {(doc.file_size or 0)//1024}KB) — {triage_info}",
            entity_type="document", entity_id=str(doc.id), project_id=project_id,
        )
        results.append({
            "filename": file.filename,
            "status": "ok",
            "doc_id": doc.id,
            "title": doc.title,
            "metadata_status": doc.metadata_status,
            "triage": triage_info,
        })

    db.commit()
    if queued:
        from packages.documents.services import ingestion_queue
        ingestion_queue.start(db, queued)

    # JSON response for fetch-based multi-upload; redirect for legacy single-file POST
    accept = request.headers.get("accept", "")
    if "application/json" in accept or len(files) > 1:
        return JSONResponse({"results": results, "total": len(results)})

    return RedirectResponse(url=_back_url(request, project_id), status_code=303)


_ZIP_MAX = 4 * 1024 * 1024 * 1024          # 4 GB archive
_ZIP_MAX_FILES = 50000


def _writer_or_none(request: Request, db: Session, project_id: int):
    user = get_current_user(request, db)
    if not user or get_project_role(db, user, project_id) not in ("admin", "analyst"):
        return None
    return user


def _import_zip_sync(db: Session, project, user, store_dir: str, upload_file, document_type: str,
                     collection_run_id: Optional[int]) -> dict:
    """Store every allowed file of the archive (folders flattened) and queue it for background triage."""
    import zipfile
    from packages.documents.services import ingestion_queue
    from core.journal import new_batch_key
    summary = {"stored": 0, "duplicates": 0, "refused": 0, "skipped": 0, "errors": []}
    queued = []
    batch = new_batch_key()
    upload_file.seek(0)
    with zipfile.ZipFile(upload_file) as zf:
        members = [i for i in zf.infolist() if not i.is_dir()]
        if len(members) > _ZIP_MAX_FILES:
            raise ValueError(f"Too many files in the archive ({len(members)} — max {_ZIP_MAX_FILES})")
        for info in members:
            name = os.path.basename(info.filename.replace("\\", "/"))
            if not name or name.startswith((".", "~$")) or "__MACOSX" in info.filename:
                summary["skipped"] += 1
                continue
            if info.file_size > _MAX_FILE_SIZE:
                summary["refused"] += 1
                summary["errors"].append(f"{name}: larger than 50 MB")
                continue
            doc, res = _store_file(db, project, user, store_dir, name, zf.read(info), document_type=document_type,
                                   collection_run_id=collection_run_id, channel="zip", source_ref=info.filename,
                                   batch_key=batch)
            if doc is None:
                summary["duplicates" if res["status"] == "duplicate" else "refused"] += 1
                if res["status"] != "duplicate" and len(summary["errors"]) < 50:
                    summary["errors"].append(f"{name}: {res['message']}")
                continue
            ingestion_queue.enqueue(db, doc, os.path.join(store_dir, f"{doc.file_hash[:16]}_{doc.filename}"))
            db.commit()
            queued.append((doc.id, doc.ingest_key))
            summary["stored"] += 1
    summary["queued"] = queued
    return summary


@router.post("/import-zip")
async def import_zip(request: Request, project_id: int, archive: UploadFile = File(...), document_type: str = Form(""),
                     collection_run_id: Optional[int] = Form(None), db: Session = Depends(get_db)):
    """Import a .zip archive (sub-folders included): files are stored at once and triaged in the background."""
    user = _writer_or_none(request, db, project_id)
    if not user:
        return JSONResponse({"error": "Not allowed"}, status_code=403)
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        return JSONResponse({"error": "Project not found"}, status_code=404)
    archive.file.seek(0, 2)
    size = archive.file.tell()
    if size > _ZIP_MAX:
        return JSONResponse({"error": "Archive larger than 4 GB"}, status_code=413)
    if not (archive.filename or "").lower().endswith(".zip"):
        return JSONResponse({"error": "A .zip archive is expected"}, status_code=400)
    store_dir = get_project_upload_dir(db, project)
    os.makedirs(store_dir, exist_ok=True)
    try:
        summary = await run_in_threadpool(_import_zip_sync, db, project, user, store_dir, archive.file,
                                          document_type, collection_run_id)
    except Exception as exc:
        db.rollback()
        return JSONResponse({"error": f"Unreadable archive: {exc}"}, status_code=400)
    queued = summary.pop("queued")
    log_action(db, user, "created", f"Imported archive '{archive.filename}': {summary['stored']} file(s) queued for "
               f"background triage, {summary['duplicates']} duplicate(s), {summary['refused']} refused",
               entity_type="project", entity_id=str(project_id), project_id=project_id)
    db.commit()
    from packages.documents.services import ingestion_queue
    ingestion_queue.start(db, queued)
    return JSONResponse(summary)


@router.get("/ingestion-status")
def ingestion_status(request: Request, project_id: int, db: Session = Depends(get_db)):
    """Background triage progress of the project's queued documents."""
    if not get_current_user(request, db):
        return JSONResponse({"error": "Not signed in"}, status_code=401)
    from packages.documents.services import ingestion_queue
    return JSONResponse(ingestion_queue.progress(db, project_id))


def _set_producer(db: Session, doc, produced_by: str) -> None:
    """Who produced the document, as written; linked to the project's unit of that name, if any."""
    from packages.documents.services.metadata_hints_service import match_org_unit
    value = " ".join((produced_by or "").split())[:200] or None
    if value != doc.produced_by:
        doc.produced_by = value
        ou = match_org_unit(db, doc.project_id, value) if value else None
        doc.produced_by_ou_id = ou.id if ou else None
        if value and ou is None:
            from packages.documents.services.metadata_hints_service import register_people
            register_people(db, doc, [value])


def _version_info(db, documents, pool=None) -> dict:
    """Per document shown: the earlier version it replaces, the newer one replacing it, and (when it is
    linked to nothing) earlier documents of the project that look like previous versions."""
    from packages.documents.services.document_version_service import candidates_for
    pool = pool if pool is not None else documents
    by_id = {d.id: d for d in pool}
    newer_of = {d.supersedes_document_id: d for d in pool if d.supersedes_document_id}
    unlinked = [d for d in documents if not d.supersedes_document_id and d.id not in newer_of]
    cands = candidates_for(db, unlinked, pool)
    out = {}
    for d in documents:
        older = by_id.get(d.supersedes_document_id) if d.supersedes_document_id else None
        newer = newer_of.get(d.id)
        out[d.id] = {
            "older": {"id": older.id, "title": older.title} if older else None,
            "newer": {"id": newer.id, "title": newer.title} if newer else None,
            "candidates": cands.get(d.id, []),
        }
    return out


PER_PAGE_CHOICES = (50, 100, 250, 500)


def _page_of(request, documents: list) -> tuple:
    """(documents of the requested page, pager) — search on title, file name and description."""
    q = (request.query_params.get("q") or "").strip()
    try:
        per_page = int(request.query_params.get("per_page") or 100)
    except ValueError:
        per_page = 100
    per_page = per_page if per_page in PER_PAGE_CHOICES else 100
    rows = documents
    if q:
        ql = q.lower()
        rows = [d for d in documents if ql in (d.title or "").lower() or ql in (d.filename or "").lower()
                or ql in (d.description or "").lower()]
    pages = max(1, -(-len(rows) // per_page))
    try:
        page = min(pages, max(1, int(request.query_params.get("page") or 1)))
    except ValueError:
        page = 1
    shown = rows[(page - 1) * per_page: page * per_page]
    return shown, {"page": page, "pages": pages, "per_page": per_page, "q": q, "matching": len(rows),
                   "first": (page - 1) * per_page + 1 if shown else 0, "last": (page - 1) * per_page + len(shown),
                   "choices": PER_PAGE_CHOICES}


@router.get("/{doc_id}/version-preview")
def document_version_preview(request: Request, project_id: int, doc_id: int, older_id: int,
                             db: Session = Depends(get_db)):
    """What linking this document to an earlier version would do (shown before confirming)."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    from packages.documents.services.document_version_service import preview
    newer = db.query(ProjectDocument).filter_by(id=doc_id, project_id=project_id).first()
    older = db.query(ProjectDocument).filter_by(id=older_id, project_id=project_id).first()
    if not newer:
        return JSONResponse({"error": "Document not found"}, status_code=404)
    return JSONResponse(preview(db, newer, older))


@router.post("/{doc_id}/version-link")
async def document_version_link(request: Request, project_id: int, doc_id: int, db: Session = Depends(get_db)):
    """Link this document to the earlier version it replaces (older_id), or remove the link
    (older_id = 0). Linking supersedes the earlier version's current signals as of this
    document's date; removing restores them."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    newer = db.query(ProjectDocument).filter_by(id=doc_id, project_id=project_id).first()
    if not newer:
        return JSONResponse({"ok": False, "error": "Document not found"}, status_code=404)
    form = await request.form()
    raw = str(form.get("older_id") or "0")
    from packages.documents.services import document_version_service as dv
    if raw in ("", "0"):
        restored = dv.unlink(db, newer, user=user)
        log_action(db, user, "update", f"'{newer.title}' no longer replaces an earlier version "
                   f"({restored} signal(s) current again)", entity_type="document", entity_id=str(doc_id),
                   project_id=project_id)
        db.commit()
        return RedirectResponse(url=f"/projects/{project_id}/documents#doc-{doc_id}", status_code=303)
    older = db.query(ProjectDocument).filter_by(id=int(raw) if raw.isdigit() else -1, project_id=project_id).first()
    try:
        res = dv.link(db, newer, older, user=user)
    except ValueError as e:
        db.rollback()
        if "application/json" in (request.headers.get("accept") or ""):
            return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
        return RedirectResponse(url=f"/projects/{project_id}/documents#doc-{doc_id}", status_code=303)
    log_action(db, user, "update", f"'{newer.title}' replaces '{older.title}' "
               f"({res['signals_superseded']} signal(s) superseded as of {res['as_of']})",
               entity_type="document", entity_id=str(doc_id), project_id=project_id)
    db.commit()
    if "application/json" in (request.headers.get("accept") or ""):
        return JSONResponse({"ok": True, **res})
    return RedirectResponse(url=f"/projects/{project_id}/documents#doc-{doc_id}", status_code=303)


@router.post("/{doc_id}/suggest-metadata")
def suggest_metadata(request: Request, project_id: int, doc_id: int, db: Session = Depends(get_db)):
    """Proposals for the empty metadata fields, read from the file's properties and from the title,
    description and file name. Nothing is saved: the form shows them and the analyst saves."""
    from fastapi.responses import JSONResponse
    from packages.documents.services.metadata_hints_service import compute_hints, document_file_path
    doc = (db.query(ProjectDocument)
           .filter(ProjectDocument.id == doc_id, ProjectDocument.project_id == project_id).first())
    if doc is None:
        return JSONResponse({"error": "Document not found"}, status_code=404)
    hints = compute_hints(db, doc, document_file_path(db, doc))
    if "produced_by_ou_id" in hints:
        from core.models import OrgUnit
        ou = db.get(OrgUnit, hints["produced_by_ou_id"]["value"])
        hints["produced_by_ou_id"]["label"] = ou.name if ou else None
    return JSONResponse({"hints": hints})


@router.post("/confirm-all-metadata")
def confirm_all_metadata(request: Request, project_id: int, db: Session = Depends(get_db)):
    """Administrator only: accept every pending AI metadata suggestion of the project at once — each document
    takes exactly what its confirmation form proposes (suggested type and description, current dates)."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    if not (get_project_role(db, user, project_id) == "admin" or getattr(user, "role", "") == "admin"):
        return RedirectResponse(url=f"/projects/{project_id}/documents", status_code=303)
    from packages.documents.services.temporal_service import date_document_signals
    types = {t.slug for t in _get_project_doc_types(db, project_id)}
    docs = (db.query(ProjectDocument)
            .filter(ProjectDocument.project_id == project_id, ProjectDocument.metadata_status == "needs_review").all())
    for doc in docs:
        if doc.ai_suggested_type and doc.ai_suggested_type in types:
            doc.document_type = doc.ai_suggested_type
        if doc.ai_suggested_description and not doc.description:
            doc.description = doc.ai_suggested_description
        doc.metadata_status = "confirmed"
        doc.ai_suggested_type = None
        doc.ai_suggested_description = None
        date_document_signals(db, doc)
    log_action(db, user, "update", f"Confirmed the AI metadata of {len(docs)} document(s) at once",
               entity_type="project", entity_id=str(project_id), project_id=project_id)
    db.commit()
    return RedirectResponse(url=f"/projects/{project_id}/documents?confirmed={len(docs)}", status_code=303)


@router.post("/{doc_id}/confirm-metadata")
def confirm_metadata(
    request: Request,
    project_id: int,
    doc_id: int,
    document_type: str = Form(""),
    description: str = Form(""),
    title: str = Form(""),
    document_date: str = Form(""),
    coverage_start: str = Form(""),
    coverage_end: str = Form(""),
    version_label: str = Form(""),
    produced_by: str = Form(""),
    dismiss: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    """Analyst confirms (or corrects) AI-suggested metadata for a document.
    If dismiss is set, simply clears the review flag without updating metadata.
    """
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    doc = (
        db.query(ProjectDocument)
        .filter(ProjectDocument.id == doc_id, ProjectDocument.project_id == project_id)
        .first()
    )
    if not doc:
        return RedirectResponse(url=_back_url(request, project_id), status_code=303)

    if dismiss:
        # Just clear the review flag — keep existing metadata unchanged
        doc.metadata_status = "confirmed"
        doc.ai_suggested_type = None
        doc.ai_suggested_description = None
        log_action(db, user, "update", f"Dismissed AI metadata suggestion for '{doc.title}'",
                   entity_type="document", entity_id=str(doc_id), project_id=project_id)
    else:
        if document_type:
            doc.document_type = document_type
        if description is not None:
            doc.description = description
        if title:
            doc.title = title
        # Period fields — store if provided, keep existing if blank
        if document_date:
            doc.document_date = _date_field(document_date)
        if coverage_start:
            doc.coverage_start = _date_field(coverage_start)
        if coverage_end:
            doc.coverage_end = _date_field(coverage_end)
        if version_label:
            doc.version_label = version_label
        if produced_by:
            _set_producer(db, doc, produced_by)
        doc.metadata_status = "confirmed"
        doc.ai_suggested_type = None
        doc.ai_suggested_description = None
        from packages.documents.services.temporal_service import date_document_signals
        date_document_signals(db, doc)          # its undated signals take the confirmed dates
        log_action(db, user, "update", f"Confirmed metadata for '{doc.title}'",
                   entity_type="document", entity_id=str(doc_id), project_id=project_id)

    db.commit()
    return RedirectResponse(url=_back_url(request, project_id, doc_id), status_code=303)


def _writer_denied(db: Session, user, project_id: int):
    """403 unless the user may write in the project (project admin / analyst, or STRADA admin)."""
    if getattr(user, "role", "") == "admin" or get_project_role(db, user, project_id) in ("admin", "analyst"):
        return None
    return HTMLResponse("Forbidden — analyst or admin role required", status_code=403)


@router.post("/{doc_id}/delete")
def delete_document(
    request: Request,
    project_id: int,
    doc_id: int,
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    denied = _writer_denied(db, user, project_id)
    if denied:
        return denied
    doc = db.get(ProjectDocument, doc_id)
    if doc and doc.project_id == project_id:
        title = doc.title
        document_deletion_service.delete_document(db, doc_id, project_id)
        log_action(
            db, user, "deleted",
            f"Deleted document '{title}' and what came from it",
            entity_type="document", entity_id=str(doc_id), project_id=project_id,
        )
        db.commit()
    return RedirectResponse(url=_back_url(request, project_id), status_code=303)


@router.post("/delete-all")
def delete_all_documents(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """Delete ALL documents in this project with full cascade."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    denied = _writer_denied(db, user, project_id)
    if denied:
        return denied

    count = document_deletion_service.delete_all_documents(db, project_id)

    log_action(
        db, user, "deleted",
        f"Deleted all {count} documents and associated data from project",
        entity_type="project", entity_id=str(project_id), project_id=project_id,
    )
    db.commit()
    return RedirectResponse(
        url=f"/projects/{project_id}/documents?msg=deleted_all&count={count}",
        status_code=303,
    )


@router.post("/{doc_id}/update")
def update_document(
    request: Request,
    project_id: int,
    doc_id: int,
    title: str = Form(""),
    document_type: str = Form("other"),
    description: str = Form(""),
    version_label: str = Form(""),
    document_date: str = Form(""),
    coverage_start: str = Form(""),
    coverage_end: str = Form(""),
    produced_by: Optional[str] = Form(None),
    collection_run_id: Optional[int] = Form(None),
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    doc = db.get(ProjectDocument, doc_id)
    if doc and doc.project_id == project_id:
        old_title = doc.title
        doc.title = title or doc.filename
        doc.document_type = document_type
        doc.description = description
        doc.version_label = version_label
        # Period fields — empty string clears the field, None keeps existing
        doc.document_date  = _date_field(document_date)
        doc.coverage_start = _date_field(coverage_start)
        doc.coverage_end   = _date_field(coverage_end)
        from packages.documents.services.temporal_service import date_document_signals
        date_document_signals(db, doc)          # its undated signals take the new dates
        if produced_by is not None:
            _set_producer(db, doc, produced_by)
        # Corpus run assignment — 0 means "unassign"
        if collection_run_id == 0:
            doc.collection_run_id = None
            doc.period_label = None
        elif collection_run_id is not None:
            from packages.collection_runs.services.collection_run_service import get_run
            _cr = get_run(db, project_id=project_id, run_id=collection_run_id)
            if _cr:
                doc.collection_run_id = collection_run_id
                doc.period_label = _cr.period_label
        log_action(
            db, user, "updated",
            f"Updated document metadata '{old_title}' → '{doc.title}'"
            + (f" | assigned to run #{collection_run_id}" if collection_run_id else ""),
            entity_type="document", entity_id=str(doc_id), project_id=project_id,
        )
        db.commit()
    return RedirectResponse(url=_back_url(request, project_id, doc_id), status_code=303)


# ──────────────────────────────────────────────
# Analysis Runs
# ──────────────────────────────────────────────



# ──────────────────────────────────────────────
# Passage Viewer (annotation buttons)
# ──────────────────────────────────────────────

@router.get("/{doc_id}/passages-view", response_class=HTMLResponse)
def view_document_passages(
    request: Request,
    project_id: int,
    doc_id: int,
    db: Session = Depends(get_db),
):
    """Return an HTML fragment of the document's extracted passages with annotation buttons."""
    user = get_current_user(request, db)
    if not user:
        return HTMLResponse("<p>Unauthorized</p>", status_code=401)

    doc = db.query(ProjectDocument).filter(
        ProjectDocument.id == doc_id,
        ProjectDocument.project_id == project_id,
    ).first()
    if not doc:
        return HTMLResponse("<p>Document not found.</p>", status_code=404)

    passages = (
        db.query(DocumentPassage)
        .filter(DocumentPassage.document_id == doc_id)
        .order_by(DocumentPassage.page_number, DocumentPassage.paragraph_index)
        .all()
    )

    if not passages:
        return HTMLResponse(
            "<p style='color:var(--text-muted);text-align:center;padding:2rem;'>"
            "No passages extracted yet. Re-parse the document to extract text.</p>"
        )

    import html as _html

    parts = ['<div style="font-family:var(--font-sans);font-size:0.875rem;line-height:1.7;color:var(--text);">']
    current_page = None
    for p in passages:
        if p.page_number != current_page:
            current_page = p.page_number
            if current_page:
                parts.append(
                    f'<div style="margin:1.5rem 0 0.5rem;padding:0.25rem 0.5rem;'
                    f'background:var(--surface-1);border-radius:4px;font-size:0.72rem;'
                    f'color:var(--text-muted);font-weight:600;letter-spacing:.05em;">'
                    f'PAGE {current_page}</div>'
                )
        if p.section_title:
            parts.append(
                f'<div style="font-weight:600;margin-top:1rem;margin-bottom:0.25rem;'
                f'color:var(--primary-light);">{_html.escape(p.section_title)}</div>'
            )
        raw_label = (p.section_title or f"Passage {p.id}")[:60]
        parts.append(
            f'<div style="display:flex;align-items:flex-start;gap:.75rem;margin-bottom:1rem;'
            f'padding:.5rem;border-radius:6px;border:1px solid var(--border,#e5e7eb);">'
            f'<p style="margin:0;flex:1;font-size:.875rem;line-height:1.6;">{_html.escape(p.content)}</p>'
            f'<button data-pid="{p.id}" data-plabel="{_html.escape(raw_label)}"'
            f""" data-on-click='[["call","openAnnotationDrawer",["passage",{{"$":"attr","n":"data-pid"}},"""
            f"""{{"$":"attr","n":"data-plabel"}}],0]]'"""
            f' style="flex-shrink:0;padding:.35rem .6rem;border-radius:6px;'
            f'border:2px solid #5B4FD3;background:#5B4FD3;color:#fff;'
            f'cursor:pointer;font-size:.75rem;white-space:nowrap;font-weight:600;"'
            f' title="Annotate this passage">&#9998; Note</button>'
            f'</div>'
        )
    parts.append('</div>')

    return HTMLResponse("".join(parts))
