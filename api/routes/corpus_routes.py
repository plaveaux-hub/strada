"""Corpus run routes — launch, status, poll, scan-dc, active-run, list."""
from core.timeutil import utcnow

import json, logging, threading
from core.object_scope import FORM_MAX_FIELDS
from fastapi import APIRouter, Depends, Request, Form
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse, StreamingResponse
from sqlalchemy.orm import Session
from typing import Optional
from core.database import get_db
from core.models import (
    Project, ProjectDocument, AnalysisRun, DOMNode, DOCUMENT_TYPE_ORIGINS,
)
from core.auth import get_current_user, log_action
from core.ai_json import safe_json_field
from core.temporal import period_bounds
from packages.documents.services import document_type_service

from api.routes.documents_crud import _get_api_key, _get_project_doc_types
from core.api_helpers import get_api_key
from core.errors import internal_error_ref
logger = logging.getLogger(__name__)

router = APIRouter(prefix="/projects/{project_id}/documents", tags=["documents"])


def _ai_ready(db: Session, run_id: int, api_key: str) -> bool:
    """True when the run can call the AI; otherwise the run says why, instead of staying pending for ever."""
    from core.pipeline._anthropic import unavailable_reason
    reason = unavailable_reason(db, api_key)          # a local engine needs no key
    if reason:
        run = db.get(AnalysisRun, run_id)
        run.status, run.error_message = "failed", reason
        db.commit()
    return not reason


@router.get("/corpus", response_class=HTMLResponse)
def corpus_run_page(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """Corpus Run setup page — select and order documents, launch multi-doc analysis."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    project = db.get(Project, project_id)
    if not project:
        return HTMLResponse("Not found", status_code=404)

    parsed_docs = (
        db.query(ProjectDocument)
        .filter(
            ProjectDocument.project_id == project_id,
            ProjectDocument.status == "parsed",
        )
        .order_by(ProjectDocument.corpus_order.asc().nullslast(), ProjectDocument.uploaded_at.desc())
        .all()
    )

    all_docs = (
        db.query(ProjectDocument)
        .filter(ProjectDocument.project_id == project_id)
        .order_by(ProjectDocument.uploaded_at.desc())
        .all()
    )

    # Last corpus run (AnalysisRun with mode=corpus or document_count>1)
    # Last completed run — used to mark "NEW" documents not yet in any run
    last_run = (
        db.query(AnalysisRun)
        .filter(
            AnalysisRun.project_id == project_id,
            AnalysisRun.status == "completed",
            AnalysisRun.is_shadow.isnot(True),
        )
        .order_by(AnalysisRun.completed_at.desc())
        .first()
    )

    prev_doc_ids = []
    if last_run and last_run.document_ids:
        raw_ids = safe_json_field(last_run.document_ids, default=[], expect_type=list)
        # Ensure all IDs are int (JSON may store them as strings)
        prev_doc_ids = [int(x) for x in raw_ids if str(x).isdigit()]

    # Fallback: use all parsed docs from the project as the "already seen" set,
    # minus docs uploaded after the most recent CollectionRun was created.
    # This covers the case where last_run.document_ids only covers a subset
    # of the corpus (e.g. only the 13 docs from run #7, not the 43 from run #6).
    from core.models import CollectionRun as _CR
    from core.models import ProjectDocument as _PD

    last_cr = (
        db.query(_CR)
        .filter(
            _CR.project_id == project_id,
            _CR.status.in_(["closed", "active"]),
        )
        .order_by(_CR.created_at.desc())
        .first()
    )

    if last_cr:
        # All parsed docs in the project
        all_parsed_ids = [
            d.id for d in db.query(_PD.id).filter(
                _PD.project_id == project_id,
                _PD.status     == "parsed",
            ).all()
        ]
        # Docs uploaded strictly after the last CollectionRun = genuinely new
        new_upload_ids = set(
            d.id for d in db.query(_PD.id).filter(
                _PD.project_id == project_id,
                _PD.uploaded_at > last_cr.created_at,
            ).all()
        )
        cr_prev_ids = [x for x in all_parsed_ids if x not in new_upload_ids]

        # Use CollectionRun-based list if it's more complete than AnalysisRun list
        if len(cr_prev_ids) > len(prev_doc_ids):
            prev_doc_ids = cr_prev_ids

    # Doc type filter data — count parsed docs per type for the checkboxes
    type_counts: dict = {}
    for d in parsed_docs:
        slug = d.document_type or "other"
        type_counts[slug] = type_counts.get(slug, 0) + 1

    proj_types = _get_project_doc_types(db, project_id)
    # Add any slugs present in docs but not in configured types
    known_slugs = {pt.slug for pt in proj_types}
    extra_slugs = [slug for slug in type_counts if slug not in known_slugs]

    from core.auth import get_sidebar_context
    from packages.collection_runs.services.collection_run_service import (
        list_runs as list_collection_runs,
        get_active_run, get_baseline_run,
    )
    collection_runs = list_collection_runs(db, project_id=project_id)
    active_run      = get_active_run(db, project_id=project_id)
    baseline_run    = get_baseline_run(db, project_id=project_id)

    ctx = get_sidebar_context(db, project_id)
    # Documents in order of writing (undated last): the default reading order of a corpus run.
    from packages.collection_runs.services.collection_planner_service import project_documents
    rows = {r["id"]: r for r in project_documents(db, project_id)}
    order = {doc_id: i for i, doc_id in enumerate(rows)}
    all_docs = sorted(all_docs, key=lambda d: order.get(d.id, len(order)))
    # Pre-serialize doc data for JS — avoids Jinja2 {% for %} inside <script>
    prev_doc_ids_set = set(prev_doc_ids)
    from packages.collection_runs.services.corpus_selection_service import facets as _facets
    sel = _facets(db, project_id, all_docs)
    all_docs_json = [
        {
            **rows.get(d.id, {}),
            **sel["docs"].get(d.id, {}),
            "id":       d.id,
            "title":    d.title or d.filename,
            "parsed":   d.status == "parsed",
            "passages": d.passage_count or 0,
            "isNew":    d.id not in prev_doc_ids_set,
            "docType":  d.document_type or "other",
        }
        for d in all_docs
    ]
    collections_json = [
        {"id": cr.id, "label": cr.period_label, "status": cr.status, "is_baseline": bool(cr.is_baseline),
         "period_start": cr.period_start, "period_end": cr.period_end,
         "period_end_day": (lambda b: b[1].isoformat() if b else None)(period_bounds(cr.period_end))}
        for cr in collection_runs
    ]
    wanted = request.query_params.get("collection")
    preselect = int(wanted) if wanted and wanted.isdigit() else (active_run.id if active_run else None)
    ctx.update({
        "request":          request,
        "parsed_docs":      parsed_docs,
        "all_docs":         all_docs,
        "all_docs_json":    all_docs_json,
        "last_run":         last_run,
        "prev_doc_ids":     prev_doc_ids,
        "current_user":     user,
        "proj_types":       proj_types,
        "type_counts":      type_counts,
        "extra_slugs":      extra_slugs,
        "collection_runs":  collection_runs,
        "active_run":       active_run,
        "baseline_run":     baseline_run,
        "doc_rows":         rows,
        "collections_json": collections_json,
        "org_units_json":   sel["units"],
        "preselect_collection": preselect,
        "launch_error":     request.query_params.get("error"),
    })
    ctx.update({"data_context": "ev"})
    return request.app.state.templates.TemplateResponse(request, "documents/corpus_run.html", ctx)


# ── Collection planner (17 Nov 2026): group documents by when they were written ──

def _timeline(rows: list, proposal: dict) -> dict:
    """Geometry of the planner timeline, in percent of the width: one bar per document for the
    period it covers, one dot for when it was written, coloured by its proposed collection."""
    from datetime import date as _date
    days = []
    for r in rows:
        for k in ("written_from", "written_to", "covers_from", "covers_to"):
            if r.get(k):
                days.append(_date.fromisoformat(r[k]))
    if not days:
        return {"years": [], "rows": []}
    y0, y1 = min(days).year, max(days).year
    start, end = _date(y0, 1, 1), _date(y1, 12, 31)
    span = (end - start).days or 1

    def pct(iso):
        return round(((_date.fromisoformat(iso) - start).days / span) * 100, 2) if iso else None

    colour_of = {}
    for i, c in enumerate(proposal.get("collections", [])):
        for r in c["docs"]:
            colour_of[r["id"]] = i % 8
    out = []
    for r in rows:
        if not (r.get("written_to") or r.get("covers_from") or r.get("covers_to")):
            continue
        cf = pct(r.get("covers_from") or r.get("written_from"))
        ct = pct(r.get("covers_to") or r.get("written_to"))
        out.append({**r, "x_written": pct(r.get("written_to")), "x_from": cf,
                    "x_width": max(0.6, (ct or cf or 0) - (cf or 0)) if (r.get("covers_from") or r.get("covers_to")) else None,
                    "colour": colour_of.get(r["id"])})
    years = [{"year": y, "x": pct(_date(y, 1, 1).isoformat())} for y in range(y0, y1 + 1)]
    return {"years": years, "rows": out}


@router.get("/collections/plan", response_class=HTMLResponse)
def collections_plan_page(request: Request, project_id: int, db: Session = Depends(get_db)):
    """Collection planner: documents on a timeline, collections proposed by period of writing."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    project = db.get(Project, project_id)
    if not project:
        return HTMLResponse("Not found", status_code=404)
    from core.auth import get_sidebar_context
    from packages.collection_runs.services.collection_planner_service import (
        GRANULARITIES, project_documents, propose,
    )
    from packages.collection_runs.services.collection_run_service import get_baseline_run, list_runs
    rows = project_documents(db, project_id)
    has_baseline = get_baseline_run(db, project_id=project_id) is not None
    granularity = request.query_params.get("granularity", "year")
    baseline_until = (request.query_params.get("baseline_until") or "").strip() or None
    proposal = propose(rows, granularity, baseline_until, has_baseline=has_baseline)
    years = sorted({r["written_to"][:4] for r in rows if r["written_to"]})
    ctx = get_sidebar_context(db, project_id)
    ctx.update({
        "request": request, "current_user": user, "data_context": "ev",
        "rows": rows, "proposal": proposal, "timeline": _timeline(rows, proposal),
        "granularities": GRANULARITIES, "granularity": proposal["granularity"],
        "baseline_until": proposal["baseline_until"], "years": years,
        "has_baseline": has_baseline, "collections": list_runs(db, project_id=project_id),
        "plan_error": request.query_params.get("error"),
    })
    return request.app.state.templates.TemplateResponse(request, "documents/collections_plan.html", ctx)


@router.post("/collections/plan")
async def collections_plan_create(request: Request, project_id: int, db: Session = Depends(get_db)):
    """Create the collections the analyst confirmed (fields c<i>_label / _start / _end / _doc)."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    form = await request.form(max_fields=FORM_MAX_FIELDS)
    plan = []
    i = 0
    while f"c{i}_label" in form:
        plan.append({
            "label": (form.get(f"c{i}_label") or "").strip(),
            "period_start": (form.get(f"c{i}_start") or "").strip() or None,
            "period_end": (form.get(f"c{i}_end") or "").strip() or None,
            "doc_ids": [int(x) for x in form.getlist(f"c{i}_doc") if str(x).isdigit()],
        })
        i += 1
    from packages.collection_runs.services.collection_planner_service import create_collections
    try:
        created = create_collections(db, project_id, plan, user_id=user.id)
    except ValueError as e:
        db.rollback()
        from urllib.parse import quote
        return RedirectResponse(url=f"/projects/{project_id}/documents/collections/plan?error={quote(str(e))}",
                                status_code=303)
    if not created:
        return RedirectResponse(url=f"/projects/{project_id}/documents/collections/plan", status_code=303)
    log_action(db, user, "created",
               "Planned collections: " + ", ".join(f"{c.period_label}" for c in created),
               entity_type="collection_run", entity_id=str(created[0].id), project_id=project_id)
    db.commit()
    return RedirectResponse(url=f"/projects/{project_id}/documents/corpus?collection={created[0].id}",
                            status_code=303)


@router.post("/corpus/launch", response_class=HTMLResponse)
async def corpus_launch(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """Create and immediately execute a CorpusRun from the form POST."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    from packages.documents.services import corpus_service

    form = await request.form(max_fields=FORM_MAX_FIELDS)

    # document_ids sent as doc_order_1, doc_order_2 … (ordered)
    ordered_ids = []
    i = 1
    while f"doc_order_{i}" in form:
        try:
            ordered_ids.append(int(form[f"doc_order_{i}"]))
        except ValueError:
            pass
        i += 1

    if not ordered_ids:
        return RedirectResponse(
            url=f"/projects/{project_id}/documents/corpus",
            status_code=303,
        )

    label = form.get("label") or f"Corpus Run {utcnow().strftime('%Y-%m-%d %H:%M')}"
    auto_merge = form.get("auto_merge", "off") == "on"
    confidence_threshold = float(form.get("confidence_threshold", "0.8"))

    # Collection run — resolve active or auto-create
    from packages.collection_runs.services.collection_run_service import (
        get_active_run as _get_active_run, create_run as _create_run
    )
    from packages.collection_runs.services.collection_planner_service import (
        assign_to_collection, check_selection,
    )
    from packages.collection_runs.services.collection_run_service import get_run as _get_run
    collection = None
    cr_form_id = form.get("collection_run_id", "").strip()
    if cr_form_id.isdigit():
        collection = _get_run(db, project_id=project_id, run_id=int(cr_form_id))
    elif cr_form_id != "__new__":
        collection = _get_active_run(db, project_id=project_id)

    # A document is read in one collection only, and an undated document cannot be placed
    checks = check_selection(db, project_id, collection, ordered_ids)
    if checks["errors"]:
        from urllib.parse import quote
        return RedirectResponse(
            url=f"/projects/{project_id}/documents/corpus?error={quote(' · '.join(checks['errors'])[:1500])}",
            status_code=303,
        )
    if collection is None:
        # "+ New period…" or no collection yet: create it (the first one is the baseline)
        from core.temporal import normalize as _norm
        collection = _create_run(
            db,
            project_id   = project_id,
            period_label = form.get("period_label") or label,
            run_type     = form.get("run_type", "baseline"),
            period_start = _norm(form.get("period_start")) or (form.get("period_start") or None),
            period_end   = _norm(form.get("period_end")) or (form.get("period_end") or None),
            created_by   = user.id,
        )
        db.flush()
    if collection.status == "draft":
        collection.status = "active"        # a planned collection becomes active when it is read
    assign_to_collection(db, project_id, collection, ordered_ids)
    collection_run_id = collection.id

    # Doc type filter — multi-value checkbox: doc_type_filter=annual_report&doc_type_filter=...
    raw_filter = form.getlist("doc_type_filter") if hasattr(form, "getlist") else form.get("doc_type_filter")
    if isinstance(raw_filter, str):
        raw_filter = [raw_filter] if raw_filter else []
    doc_type_filter = [s for s in (raw_filter or []) if s] or None  # None = no filter

    api_key = get_api_key(db)
    if not api_key:
        api_key = get_api_key(db)

    # Create the corpus run record via service
    # UX-CORPUS-01: analyst can override the auto-selected mode in the form
    form_mode = form.get("analysis_mode", "").strip()
    analysis_mode = form_mode if form_mode in ("baselining", "signal_detection") else None

    result = corpus_service.create_corpus_run(
        db,
        project_id=project_id,
        document_ids=ordered_ids,
        label=label,
        launched_by=user.id,
        doc_type_filter=doc_type_filter,
        collection_run_id=collection_run_id,
        analysis_mode=analysis_mode,
    )
    if "error" in result:
        return RedirectResponse(
            url=f"/projects/{project_id}/documents/corpus",
            status_code=303,
        )

    run_id = result["run_id"]

    log_action(
        db, user, "created",
        f"Launched corpus run '{label}' over {len(ordered_ids)} doc(s)",
        entity_type="analysis_run", entity_id=str(run_id), project_id=project_id,
    )
    db.commit()

    # Execute in background thread
    if _ai_ready(db, run_id, api_key):
        def _bg(rid=run_id, pid=project_id, key=api_key,
                merge=auto_merge, thresh=confidence_threshold):
            from core.database import SessionLocal
            db2 = SessionLocal()
            try:
                corpus_service.execute_corpus_run(
                    db2,
                    run_id=rid,
                    project_id=pid,
                    api_key=key,
                    auto_merge=merge,
                    confidence_threshold=thresh,
                    task_id=None,
                )
            except Exception as e:
                try:
                    run2 = db2.query(AnalysisRun).filter(AnalysisRun.id == rid).first()
                    if run2:
                        run2.status = "failed"
                        run2.error_message = internal_error_ref(e)
                        db2.commit()
                except Exception as _db2_e:
                    logger.warning("background thread: could not persist error status to DB: %s", _db2_e)
            finally:
                db2.close()

        threading.Thread(target=_bg, daemon=True, name=f"corpus-run-{run_id}").start()

    return RedirectResponse(
        url=f"/projects/{project_id}/documents/corpus/{run_id}",
        status_code=303,
    )


# ── DC-targeted PPSD Signal Scan ─────────────────────────────────────────────
# GET  /projects/{project_id}/documents/scan-dc/{dc_anchor_id}/corpus-options
#      → list available corpus runs with their parsed document counts
# POST /projects/{project_id}/documents/scan-dc/{dc_anchor_id}
#      body: { collection_run_id: int | null }
#      → launch scan over documents of that corpus run (or all if null)

@router.get("/scan-dc/{dc_anchor_id:path}/corpus-options")
def scan_dc_corpus_options(
    request: Request,
    project_id: int,
    dc_anchor_id: str,
    db: Session = Depends(get_db),
):
    """
    Return all CollectionRuns for this project with parsed document counts.
    Used to populate the corpus selection modal before launching a PPSD scan.
    """
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    from core.models import CollectionRun

    runs = (
        db.query(CollectionRun)
        .filter(CollectionRun.project_id == project_id)
        .order_by(CollectionRun.created_at)
        .all()
    )

    options = []
    for cr in runs:
        doc_count = (
            db.query(ProjectDocument)
            .filter(
                ProjectDocument.project_id       == project_id,
                ProjectDocument.collection_run_id == cr.id,
                ProjectDocument.status           == "parsed",
            )
            .count()
        )
        options.append({
            "id":           cr.id,
            "period_label": cr.period_label,
            "run_type":     cr.run_type,
            "is_baseline":  cr.is_baseline,
            "status":       cr.status,
            "doc_count":    doc_count,
        })

    # Also offer "all documents" pseudo-option
    all_parsed = (
        db.query(ProjectDocument)
        .filter(
            ProjectDocument.project_id == project_id,
            ProjectDocument.status     == "parsed",
        )
        .count()
    )

    return JSONResponse({
        "corpus_runs":  options,
        "all_doc_count": all_parsed,
    })


@router.post("/scan-dc/{dc_anchor_id:path}")
async def scan_dc_ppsd(
    request: Request,
    project_id: int,
    dc_anchor_id: str,
    db: Session = Depends(get_db),
):
    """
    Launch a DC-focused PPSD signal scan.
    Body JSON: { collection_run_id: int | null }
      null → all parsed documents in the project
      int  → only documents belonging to that CollectionRun
    """
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    try:
        body = await request.json()
    except Exception as _e:
        logger.debug("launch_ppsd_scan_corpus: invalid JSON body, using defaults: %s", _e)
        body = {}

    selected_cr_id = body.get("collection_run_id")  # int or None

    from packages.documents.services import corpus_service

    # Get DC label for the run name
    dc_node = db.query(DOMNode).filter(DOMNode.id == dc_anchor_id).first()
    dc_label = dc_node.label_en if dc_node else dc_anchor_id

    # Build document filter
    doc_q = (
        db.query(ProjectDocument)
        .filter(
            ProjectDocument.project_id == project_id,
            ProjectDocument.status     == "parsed",
        )
    )
    if selected_cr_id:
        doc_q = doc_q.filter(ProjectDocument.collection_run_id == selected_cr_id)

    parsed_docs = doc_q.order_by(ProjectDocument.uploaded_at).all()

    if not parsed_docs:
        return JSONResponse({
            "error": "No parsed documents found for the selected corpus. "
                     "Upload and parse documents first."
        }, status_code=422)

    doc_ids = [d.id for d in parsed_docs]

    # Resolve collection run for the new AnalysisRun record
    collection_run_id = selected_cr_id
    if not collection_run_id:
        from packages.collection_runs.services.collection_run_service import get_active_run as _get_active_run
        active_cr = _get_active_run(db, project_id=project_id)
        collection_run_id = active_cr.id if active_cr else None

    api_key = get_api_key(db)
    if not api_key:
        api_key = _get_api_key(db)

    # Build label — include corpus name when scoped
    if selected_cr_id:
        from core.models import CollectionRun as _CR
        cr_obj = db.get(_CR, selected_cr_id)
        cr_label = cr_obj.period_label if cr_obj else f"Run {selected_cr_id}"
        label = f"PPSD Scan — {dc_label} [{cr_label}] — {utcnow().strftime('%Y-%m-%d %H:%M')}"
    else:
        label = f"PPSD Scan — {dc_label} [all docs] — {utcnow().strftime('%Y-%m-%d %H:%M')}"

    result = corpus_service.create_corpus_run(
        db,
        project_id        = project_id,
        document_ids      = doc_ids,
        label             = label,
        launched_by       = user.id,
        collection_run_id = collection_run_id,
    )

    if "error" in result:
        return JSONResponse({"error": result["error"]}, status_code=422)

    run_id = result["run_id"]
    db.get(AnalysisRun, run_id).target_entities = json.dumps([dc_anchor_id])   # kept for a re-run or a replay
    log_action(db, user, "created",
               f"Launched PPSD scan for DC '{dc_anchor_id}' over {len(doc_ids)} doc(s)"
               + (f" [corpus {selected_cr_id}]" if selected_cr_id else " [all]"),
               entity_type="analysis_run", entity_id=str(run_id), project_id=project_id)
    db.commit()

    if _ai_ready(db, run_id, api_key):
        def _bg(rid=run_id, pid=project_id, key=api_key, dc=dc_anchor_id):
            from core.database import SessionLocal
            db2 = SessionLocal()
            try:
                corpus_service.execute_corpus_run(
                    db2,
                    run_id               = rid,
                    project_id           = pid,
                    api_key              = key,
                    auto_merge           = True,
                    confidence_threshold = 0.75,
                    target_dc_anchor     = dc,
                )
                db2.commit()
            except Exception as e:
                try:
                    run2 = db2.query(AnalysisRun).filter(AnalysisRun.id == rid).first()
                    if run2:
                        run2.status        = "failed"
                        run2.error_message = internal_error_ref(e)
                        db2.commit()
                except Exception as _db2_e:
                    logger.warning("background thread: could not persist error status to DB: %s", _db2_e)
            finally:
                db2.close()

        threading.Thread(target=_bg, daemon=True).start()

    return JSONResponse({
        "ok":           True,
        "run_id":       run_id,
        "doc_count":    len(doc_ids),
        "dc_anchor_id": dc_anchor_id,
        "redirect_url": f"/projects/{project_id}/documents/corpus/{run_id}",
    })


@router.get("/corpus/{run_id}", response_class=HTMLResponse)
def corpus_run_status_page(
    request: Request,
    project_id: int,
    run_id: int,
    db: Session = Depends(get_db),
):
    """Corpus Run monitoring page — live status with per-document breakdown."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    project = db.get(Project, project_id)
    if not project:
        return HTMLResponse("Not found", status_code=404)

    run = db.query(AnalysisRun).filter(
        AnalysisRun.id == run_id,
        AnalysisRun.project_id == project_id,
    ).first()
    if not run:
        return RedirectResponse(url=f"/projects/{project_id}/documents/corpus", status_code=303)

    from packages.documents.services import corpus_service
    status_data = corpus_service.get_corpus_status(db, run_id=run_id, project_id=project_id) or {}

    from core.auth import get_sidebar_context
    ctx = get_sidebar_context(db, project_id)
    ctx.update({
        "request": request,
        "run": run,
        "status_data": status_data,
        "current_user": user,
    })
    ctx.update({"data_context": "ev"})
    return request.app.state.templates.TemplateResponse(request, "documents/corpus_status.html", ctx)


@router.get("/corpus/{run_id}/poll")
def corpus_run_poll(
    request: Request,
    project_id: int,
    run_id: int,
    db: Session = Depends(get_db),
):
    """JSON polling endpoint for corpus run live status — includes passage-level progress."""
    from packages.documents.services import corpus_service
    data = corpus_service.get_corpus_status(db, run_id=run_id, project_id=project_id)
    if not data:
        return JSONResponse(content={"error": "not found"})
    # Enrich with passage-level progress from AnalysisRun
    run = db.query(AnalysisRun).filter(
        AnalysisRun.id == run_id,
        AnalysisRun.project_id == project_id,
    ).first()
    if run:
        passages_total = run.passages_total or 0
        passages_done  = run.passages_done  or 0
        pct = int(passages_done / passages_total * 100) if passages_total > 0 else (
            100 if run.status in ("completed", "cancelled") else 0
        )
        data["passages_total"]   = passages_total
        data["passages_done"]    = passages_done
        data["progress_pct"]     = pct
        data["cancel_requested"] = bool(getattr(run, "cancel_requested", False))
    return JSONResponse(content=data)


@router.get("/corpus/{run_id}/stream")
def corpus_run_stream(
    request: Request,
    project_id: int,
    run_id: int,
    db: Session = Depends(get_db),
):
    """
    R-CAL-5 — Server-Sent Events stream for corpus run live status.

    Emits one SSE 'message' event per poll cycle (every 2 s) with the same
    JSON payload as /poll.  Stops automatically when the run reaches a
    terminal state (completed / failed / cancelled) or the client disconnects.

    Usage (client-side):
        const es = new EventSource('/projects/{pid}/documents/corpus/{rid}/stream');
        es.onmessage = e => { const d = JSON.parse(e.data); ... };
    """
    import asyncio
    import json as _json

    async def _event_generator():
        terminal = {"completed", "failed", "cancelled"}
        from core.database import SessionLocal
        from packages.documents.services import corpus_service as _cs

        while True:
            # Check client disconnect
            if await request.is_disconnected():
                break

            # Open a fresh DB session per cycle to avoid stale state
            _db = SessionLocal()
            try:
                data = _cs.get_corpus_status(_db, run_id=run_id, project_id=project_id)
                if not data:
                    yield "data: {\"error\": \"not found\"}\n\n"
                    break

                run = _db.query(AnalysisRun).filter(
                    AnalysisRun.id == run_id,
                    AnalysisRun.project_id == project_id,
                ).first()
                if run:
                    passages_total = run.passages_total or 0
                    passages_done  = run.passages_done  or 0
                    pct = int(passages_done / passages_total * 100) if passages_total > 0 else (
                        100 if run.status in terminal else 0
                    )
                    data["passages_total"]   = passages_total
                    data["passages_done"]    = passages_done
                    data["progress_pct"]     = pct
                    data["cancel_requested"] = bool(getattr(run, "cancel_requested", False))

                yield f"data: {_json.dumps(data)}\n\n"

                if data.get("status") in terminal:
                    break

            except Exception as _exc:
                logger.debug("corpus SSE: run %d: %s", run_id, _exc)
                yield f"data: {{\"error\": \"{internal_error_ref(_exc)}\"}}\n\n"
                break
            finally:
                _db.close()

            await asyncio.sleep(2.0)

    return StreamingResponse(
        _event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control":     "no-cache",
            "X-Accel-Buffering": "no",   # nginx: disable proxy buffering
        },
    )


# ──────────────────────────────────────────────
# Global run watcher — for toast notification
# ──────────────────────────────────────────────

@router.get("/active-run")
def get_active_run(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """
    Return the currently running AnalysisRun for this project (if any).
    Used by base.html to show a global progress toast.
    Returns { run_id, run_number, label, status, progress_pct, signals_created } or { run_id: null }.
    """
    from datetime import timedelta
    from core.models import get_setting as _get_setting
    # Use project-level timeout (default 60 min); pending runs older than this are considered stuck
    timeout_min = int(_get_setting(db, f"project:{project_id}:corpus_run_timeout", "60"))
    stale_cutoff = utcnow() - timedelta(minutes=timeout_min)
    # "running" runs are always valid — they actively update passages_done
    run = (
        db.query(AnalysisRun)
        .filter(
            AnalysisRun.project_id == project_id,
            AnalysisRun.status == "running",
        )
        .order_by(AnalysisRun.created_at.desc())
        .first()
    )
    if not run:
        # Accept "pending" only if created within the timeout window
        run = (
            db.query(AnalysisRun)
            .filter(
                AnalysisRun.project_id == project_id,
                AnalysisRun.status == "pending",
                AnalysisRun.created_at >= stale_cutoff,
            )
            .order_by(AnalysisRun.created_at.desc())
            .first()
        )
    if not run:
        # Check for recently completed run (last 15 seconds) — triggers the success toast once
        recent_cutoff = utcnow() - timedelta(seconds=15)
        run = (
            db.query(AnalysisRun)
            .filter(
                AnalysisRun.project_id == project_id,
                AnalysisRun.status == "completed",
                AnalysisRun.completed_at >= recent_cutoff,
            )
            .order_by(AnalysisRun.completed_at.desc())
            .first()
        )
        if not run:
            return JSONResponse({"run_id": None})

    passages_total = run.passages_total or 0
    passages_done  = run.passages_done  or 0
    pct = int(passages_done / passages_total * 100) if passages_total > 0 else (
        100 if run.status == "completed" else 0
    )
    return JSONResponse({
        "run_id":          run.id,
        "run_number":      run.run_number,
        "label":           run.label or f"Run #{run.run_number}",
        "status":          run.status,
        "progress_pct":    pct,
        "passages_done":   passages_done,
        "passages_total":  passages_total,
        "signals_created": run.signals_created or 0,
    })


@router.get("/corpus-runs")
def list_corpus_runs(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """
    List all AnalysisRuns for this project with corpus info.
    Used by the Document Store historique section.
    """
    runs = (
        db.query(AnalysisRun)
        .filter(AnalysisRun.project_id == project_id, AnalysisRun.is_shadow.isnot(True))   # replays: on their run
        .order_by(AnalysisRun.created_at.desc())
        .all()
    )
    result = []
    for r in runs:
        doc_ids = safe_json_field(r.document_ids, default=[], expect_type=list)
        result.append({
            "id":              r.id,
            "run_number":      r.run_number,
            "label":           r.label or f"Run #{r.run_number}",
            "status":          r.status,
            "document_count":  r.document_count or len(doc_ids),
            "document_ids":    doc_ids,
            "signals_created": r.signals_created or 0,
            "created_at":      r.created_at.strftime("%Y-%m-%d %H:%M") if r.created_at else "",
            "completed_at":    r.completed_at.strftime("%Y-%m-%d %H:%M") if r.completed_at else None,
        })
    return JSONResponse({"runs": result})

# ──────────────────────────────────────────────────────────────────────────────
# Per-project document type configuration routes
# ──────────────────────────────────────────────────────────────────────────────

@router.get("/types", response_class=HTMLResponse)
def project_doc_types_page(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """Per-project document type configuration page."""
    user = get_current_user(request, db)
    project = db.get(Project, project_id)
    if not project:
        return HTMLResponse("Not found", status_code=404)

    from packages.documents.services.project_doc_type_service import (
        bootstrap_project_types, list_project_types,
    )
    # Auto-bootstrap if not yet seeded
    existing = list_project_types(db, project_id=project_id, include_inactive=True)
    if not existing:
        bootstrap_project_types(db, project_id=project_id)
        db.commit()
        existing = list_project_types(db, project_id=project_id, include_inactive=True)

    from core.auth import get_sidebar_context
    ctx = get_sidebar_context(db, project_id)
    ctx.update({
        "request": request,
        "current_user": user,
        "project_types": existing,
        "origins": DOCUMENT_TYPE_ORIGINS,
        "msg": request.query_params.get("msg", ""),
    })
    return request.app.state.templates.TemplateResponse(request, "documents/project_doc_types.html", ctx)


@router.post("/types/create", response_class=HTMLResponse)
def project_doc_type_create(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
    label: str = Form(""),
    slug: str = Form(""),
    origin: str = Form("Internal"),
    relevance: int = Form(2),
    description: str = Form(""),
):
    user = get_current_user(request, db)
    from packages.documents.services.project_doc_type_service import add_project_type
    result = add_project_type(
        db, project_id=project_id, label=label, slug=slug,
        origin=origin, relevance=relevance, description=description,
    )
    if not result.get("error"):
        log_action(db, user, "create", f"Added project doc type '{label}'",
                   entity_type="project_doc_type", project_id=project_id)
        db.commit()
    return RedirectResponse(
        f"/projects/{project_id}/documents/types?msg={'created' if not result.get('error') else result['error']}",
        status_code=303,
    )


@router.post("/types/{type_id}/update", response_class=HTMLResponse)
def project_doc_type_update(
    request: Request,
    project_id: int,
    type_id: int,
    db: Session = Depends(get_db),
    label: str = Form(""),
    origin: str = Form("Internal"),
    relevance: int = Form(2),
    description: str = Form(""),
    sort_order: Optional[int] = Form(None),
):
    user = get_current_user(request, db)
    from packages.documents.services.project_doc_type_service import update_project_type
    result = update_project_type(
        db, project_id=project_id, type_id=type_id,
        label=label, origin=origin, relevance=relevance,
        description=description, sort_order=sort_order,
    )
    if not result.get("error"):
        log_action(db, user, "update", f"Updated project doc type id={type_id}",
                   entity_type="project_doc_type", project_id=project_id)
        db.commit()
    return RedirectResponse(f"/projects/{project_id}/documents/types?msg=updated", status_code=303)


@router.post("/types/{type_id}/toggle", response_class=HTMLResponse)
def project_doc_type_toggle(
    request: Request,
    project_id: int,
    type_id: int,
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    from packages.documents.services.project_doc_type_service import toggle_project_type
    result = toggle_project_type(db, project_id=project_id, type_id=type_id)
    if not result.get("error"):
        log_action(db, user, "update", f"Toggled project doc type id={type_id}",
                   entity_type="project_doc_type", project_id=project_id)
        db.commit()
    return RedirectResponse(f"/projects/{project_id}/documents/types?msg=toggled", status_code=303)


@router.post("/types/{type_id}/delete", response_class=HTMLResponse)
def project_doc_type_delete(
    request: Request,
    project_id: int,
    type_id: int,
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    from packages.documents.services.project_doc_type_service import delete_project_type
    result = delete_project_type(db, project_id=project_id, type_id=type_id)
    if not result.get("error"):
        log_action(db, user, "delete", f"Deleted project doc type id={type_id}",
                   entity_type="project_doc_type", project_id=project_id)
        db.commit()
    return RedirectResponse(
        f"/projects/{project_id}/documents/types?msg={'deleted' if not result.get('error') else result['error']}",
        status_code=303,
    )


# ──────────────────────────────────────────────────────────────────────────────
# Document Type Catalog — Admin routes (no project_id scope)
# ──────────────────────────────────────────────────────────────────────────────

doc_types_router = APIRouter(prefix="/document-types", tags=["document-types"])


@doc_types_router.get("", response_class=HTMLResponse)
def manage_document_types(request: Request, db: Session = Depends(get_db)):
    """Admin page: list and manage document type catalog."""
    user = get_current_user(request, db)
    # Use a minimal sidebar context (no project)
    ctx = {
        "request": request,
        "current_user": user,
        "project": None,
        "document_types": document_type_service.list_types(db, include_inactive=True),
        "origins": DOCUMENT_TYPE_ORIGINS,
    }
    return request.app.state.templates.TemplateResponse(request, "documents/doc_types.html", ctx)


@doc_types_router.post("/create", response_class=HTMLResponse)
async def create_document_type_form(
    request: Request,
    db: Session = Depends(get_db),
    label: str = Form(""),
    slug: str = Form(""),
    origin: str = Form("Internal"),
    relevance: int = Form(2),
    description: str = Form(""),
):
    """Handle creation form submission."""
    user = get_current_user(request, db)
    result = document_type_service.create_type(
        db,
        label=label,
        slug=slug,
        origin=origin,
        relevance=relevance,
        description=description,
    )
    if result.get("error"):
        ctx = {
            "request": request,
            "current_user": user,
            "project": None,
            "document_types": document_type_service.list_types(db, include_inactive=True),
            "origins": DOCUMENT_TYPE_ORIGINS,
            "error": result["error"],
        }
        return request.app.state.templates.TemplateResponse(request, "documents/doc_types.html", ctx)

    log_action(db, user, "created",
               entity_type="document_type", entity_id=result["created"]["id"],
               description=f"Created document type '{label}'")
    db.commit()
    return RedirectResponse("/document-types?msg=created", status_code=303)


@doc_types_router.post("/{type_id}/update", response_class=HTMLResponse)
async def update_document_type_form(
    request: Request,
    type_id: int,
    db: Session = Depends(get_db),
    label: str = Form(""),
    origin: str = Form("Internal"),
    relevance: int = Form(2),
    description: str = Form(""),
    sort_order: Optional[int] = Form(None),
):
    """Handle update form submission."""
    user = get_current_user(request, db)
    result = document_type_service.update_type(
        db,
        type_id=type_id,
        label=label,
        origin=origin,
        relevance=relevance,
        description=description,
        sort_order=sort_order,
    )
    if not result.get("error") and result.get("changes"):
        log_action(db, user, "updated",
                   entity_type="document_type", entity_id=type_id,
                   description=f"Updated document type: {list(result['changes'].keys())}")
    db.commit()
    return RedirectResponse("/document-types?msg=updated", status_code=303)


@doc_types_router.post("/{type_id}/toggle", response_class=HTMLResponse)
def toggle_document_type(
    request: Request,
    type_id: int,
    db: Session = Depends(get_db),
):
    """Toggle active/inactive state of a document type."""
    user = get_current_user(request, db)
    dt = document_type_service.get_type(db, type_id=type_id)
    if dt:
        new_state = not bool(dt.is_active)
        document_type_service.update_type(db, type_id=type_id, is_active=new_state)
        action = "activated" if new_state else "deactivated"
        log_action(db, user, "updated",
                   entity_type="document_type", entity_id=type_id,
                   description=f"Document type '{dt.label}' {action}")
        db.commit()
    return RedirectResponse("/document-types?msg=toggled", status_code=303)


@doc_types_router.post("/{type_id}/delete", response_class=HTMLResponse)
def delete_document_type_form(
    request: Request,
    type_id: int,
    db: Session = Depends(get_db),
):
    """Handle delete form submission."""
    user = get_current_user(request, db)
    result = document_type_service.delete_type(db, type_id=type_id)
    if not result.get("error"):
        log_action(db, user, "deleted",
                   entity_type="document_type", entity_id=type_id,
                   description=f"Deleted document type '{result.get('label', '')}'")
        db.commit()
    return RedirectResponse(
        f"/document-types?msg={'deleted' if not result.get('error') else 'error'}&detail={result.get('error', '')}",
        status_code=303,
    )


# ── Signal Tensions View (GAP-05) ─────────────────────────────────────────────

