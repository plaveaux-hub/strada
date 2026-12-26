"""
Documents API v1 — REST endpoints for document management.

Prefix: /api/v1/projects/{project_id}/documents
Additional: /api/v1/document-types  (catalog management, tenant-wide)
"""

import os

from fastapi import APIRouter, Depends, Query, Path
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from packages.core.auth.api_deps import require_api_user, require_project_member

from core.database import get_db
from .schemas import (
    DocumentTypeCreate, DocumentTypeUpdate, DocumentTypeReorder,
    DocumentUpdate, AnalysisRunCreate, CorpusRunCreate, CorpusRunExecute,
    SignalArbitrate, SignalMerge, ProposalReview,
)
from packages.documents.services import (
    document_service, analysis_service, triage_service,
    signal_service, corpus_service, document_type_service,
)

router = APIRouter(
    prefix="/api/v1/projects/{project_id}/documents",
    tags=["documents-api"],
    dependencies=[Depends(require_project_member())],
)

# Separate router for catalog (not project-scoped)
catalog_router = APIRouter(
    prefix="/api/v1/document-types",
    tags=["document-types-api"],
)



# ── Document Type Catalog ─────────────────────────────────────────────────────

@catalog_router.get("")
def list_document_types(
    include_inactive: bool = Query(False),
    db: Session = Depends(get_db),
):
    """List all document types (active by default)."""
    types = document_type_service.list_types_as_dicts(
        db, include_inactive=include_inactive
    )
    return {"data": types, "meta": {"total": len(types)}}


@catalog_router.post("")
async def create_document_type(
    body: DocumentTypeCreate,
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Create a new custom document type."""
    result = document_type_service.create_type(
        db,
        label=body.label,
        slug=body.slug,
        origin=body.origin,
        relevance=body.relevance,
        description=body.description,
        sort_order=body.sort_order,
    )
    if result.get("error"):
        return JSONResponse(
            {"error": {"code": "DOCTYPE_CREATE_FAILED", "message": result["error"]}},
            status_code=400,
        )
    db.commit()
    return {"data": result["created"]}


@catalog_router.patch("/{type_id}")
async def update_document_type(
    body: DocumentTypeUpdate,
    type_id: int = Path(...),
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Update a document type (label, origin, relevance, description, sort_order, is_active)."""
    result = document_type_service.update_type(
        db,
        type_id=type_id,
        label=body.label or "",
        origin=body.origin or "",
        relevance=body.relevance,
        description=body.description or "",
        sort_order=body.sort_order,
        is_active=body.is_active,
    )
    if result.get("error"):
        status = 404 if "not found" in result["error"] else 400
        return JSONResponse(
            {"error": {"code": "DOCTYPE_UPDATE_FAILED", "message": result["error"]}},
            status_code=status,
        )
    db.commit()
    return {"data": result["updated"], "meta": {"changes": result["changes"]}}


@catalog_router.delete("/{type_id}")
def delete_document_type(
    type_id: int = Path(...),
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Delete a custom document type (system types cannot be deleted)."""
    result = document_type_service.delete_type(db, type_id=type_id)
    if result.get("error"):
        status = 404 if "not found" in result["error"] else 400
        return JSONResponse(
            {"error": {"code": "DOCTYPE_DELETE_FAILED", "message": result["error"]}},
            status_code=status,
        )
    db.commit()
    return {"data": {"deleted": result["deleted"], "label": result["label"]}}


@catalog_router.post("/reorder")
async def reorder_document_types(
    body: DocumentTypeReorder,
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Bulk reorder types. Body: {ordered_ids: [int, ...]}"""
    result = document_type_service.reorder_types(
        db, ordered_ids=body.ordered_ids
    )
    db.commit()
    return {"data": result}


# ── Documents ────────────────────────────────────

@router.get("")
def list_documents(
    project_id: int = Path(...),
    db: Session = Depends(get_db),
):
    """List all documents for a project with library stats."""
    docs = document_service.list_documents(db, project_id=project_id)
    stats = document_service.get_library_stats(db, project_id=project_id)

    return {
        "data": [
            {
                "id": d.id,
                "title": d.title,
                "filename": d.filename,
                "file_type": d.file_type,
                "file_size": d.file_size,
                "document_type": d.document_type,
                "status": d.status,
                "passage_count": d.passage_count,
                "version_label": d.version_label,
                "uploaded_at": d.uploaded_at.isoformat() if d.uploaded_at else None,
            }
            for d in docs
        ],
        "meta": stats,
    }


# ── Signal Intelligence Dashboard (SPEC-signal-intelligence-dashboard) ────────

@router.get("/signal-dashboard")
def get_signal_dashboard(
    project_id: int = Path(...),
    months: int = 12,
    imp_threshold: int = 4,
    db: Session = Depends(get_db),
):
    """
    CDO-level Signal Intelligence Dashboard.

    Returns per-BT PPSD curve data (People/Process/System/Data over time),
    aggregated upward through the DOM hierarchy with IMP-weighted averages.

    Query params:
        months        : lookback window (default 12, max 24)
        imp_threshold : minimum IMP weight to include a DC (default 4 = Critical)
    """
    from packages.documents.services.dashboard_service import get_dashboard_data

    months = min(max(1, months), 24)
    imp_threshold = min(max(1, imp_threshold), 5)

    result = get_dashboard_data(
        db,
        project_id=project_id,
        months=months,
        imp_threshold=imp_threshold,
    )
    return result

@router.patch("/{doc_id}")
async def update_document(
    body: DocumentUpdate,
    project_id: int = Path(...),
    doc_id: int = Path(...),
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Update document metadata."""
    changes = document_service.update_document(
        db,
        doc_id=doc_id,
        project_id=project_id,
        title=body.title or "",
        document_type=body.document_type or "other",
        description=body.description or "",
        version_label=body.version_label or "",
    )
    if changes is None:
        return JSONResponse(
            {"error": {"code": "DOC_NOT_FOUND", "message": "Document not found"}},
            status_code=404,
        )
    db.commit()
    return {"data": {"changes": changes}}


@router.delete("/{doc_id}")
def delete_document(
    project_id: int = Path(...),
    doc_id: int = Path(...),
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Delete a document and all associated passages/evidence."""
    title = document_service.delete_document(db, doc_id=doc_id, project_id=project_id)
    if not title:
        return JSONResponse(
            {"error": {"code": "DOC_NOT_FOUND", "message": "Document not found"}},
            status_code=404,
        )
    db.commit()
    return {"data": {"deleted": title}}


# ── Triage ───────────────────────────────────────

@router.post("/{doc_id}/reparse")
def reparse_document(
    project_id: int = Path(...),
    doc_id: int = Path(...),
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Re-parse a document (re-run triage pipeline)."""
    api_key = triage_service.get_api_key(db)
    result = triage_service.reparse_document(
        db,
        doc_id=doc_id,
        project_id=project_id,
        api_key=api_key,
    )
    if result.get("error"):
        db.commit()
        return JSONResponse(
            {"error": {"code": "REPARSE_FAILED", "message": result["error"]}},
            status_code=400,
        )
    db.commit()
    return {"data": result}


# ── Analysis Runs ────────────────────────────────

@router.get("/analysis/runs")
def list_runs(
    project_id: int = Path(...),
    db: Session = Depends(get_db),
):
    """List all analysis runs for a project."""
    runs = analysis_service.list_runs(db, project_id=project_id)
    return {
        "data": [
            {
                "id": r.id,
                "run_number": r.run_number,
                "label": r.label,
                "status": r.status,
                "document_count": r.document_count,
                "passage_count": r.passage_count,
                "evidence_links_created": r.evidence_links_created,
                "score_proposals_created": r.score_proposals_created,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "completed_at": r.completed_at.isoformat() if r.completed_at else None,
            }
            for r in runs
        ],
    }


@router.post("/analysis/runs")
async def create_run(
    body: AnalysisRunCreate,
    project_id: int = Path(...),
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Create a new analysis run."""
    run = analysis_service.create_run(
        db,
        project_id=project_id,
        launched_by=current_user.id,          # the signed-in user, never a value from the request
        label=body.label,
        description=body.description,
        matrix_type=body.matrix_type,
    )
    db.commit()
    return {
        "data": {
            "id": run.id,
            "run_number": run.run_number,
            "label": run.label,
            "status": run.status,
        }
    }


@router.post("/analysis/runs/{run_id}/execute")
def execute_run(
    project_id: int = Path(...),
    run_id: int = Path(...),
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Execute an analysis run (calls AI inference pipeline)."""
    api_key = triage_service.get_api_key(db)
    result = analysis_service.execute_run(
        db, run_id=run_id, project_id=project_id, api_key=api_key,
    )
    db.commit()
    if result.get("error"):
        return JSONResponse(
            {"error": {"code": "RUN_FAILED", "message": result["error"]}},
            status_code=400,
        )
    return {"data": result}


@router.get("/analysis/runs/{run_id}/proposals")
def get_proposals(
    project_id: int = Path(...),
    run_id: int = Path(...),
    db: Session = Depends(get_db),
):
    """Get all score proposals for an analysis run."""
    result = analysis_service.list_proposals(db, run_id=run_id, project_id=project_id)
    if not result:
        return JSONResponse(
            {"error": {"code": "RUN_NOT_FOUND", "message": "Run not found"}},
            status_code=404,
        )
    return {"data": result}


@router.get("/analysis/runs/{run_id}/signals")
def get_signals(
    project_id: int = Path(...),
    run_id: int = Path(...),
    db: Session = Depends(get_db),
):
    """Get all signals for an analysis run (v0.14)."""
    result = analysis_service.list_signals(db, run_id=run_id, project_id=project_id)
    if not result:
        return JSONResponse(
            {"error": {"code": "RUN_NOT_FOUND", "message": "Run not found"}},
            status_code=404,
        )
    return {"data": result}



# ── Corpus Runs (v0.15) ──────────────────────────

@router.post("/analysis/corpus-runs")
async def create_corpus_run(
    body: CorpusRunCreate,
    project_id: int = Path(...),
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """
    Create a corpus analysis run over an ordered set of documents.

    Body:
      document_ids  : [int]  — ordered list (defines corpus_order)
      launched_by   : int
      label         : str
      description   : str
    """
    result = corpus_service.create_corpus_run(
        db,
        project_id=project_id,
        launched_by=current_user.id,          # the signed-in user, never a value from the request
        document_ids=body.document_ids,
        label=body.label,
        description=body.description,
    )
    if result.get("error"):
        return JSONResponse(
            {"error": {"code": "CORPUS_CREATE_FAILED", "message": result["error"]}},
            status_code=400,
        )
    db.commit()
    return {"data": result}


@router.post("/analysis/corpus-runs/{run_id}/execute")
async def execute_corpus_run(
    body: CorpusRunExecute = CorpusRunExecute(),
    project_id: int = Path(...),
    run_id: int = Path(...),
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """
    Execute a corpus run: processes each document sequentially,
    injecting cumulative signal context between documents.

    Body (optional):
      auto_merge            : bool (default true)
      confidence_threshold  : float 0.5-1.0 (default 0.8)
    """
    api_key = triage_service.get_api_key(db)
    result = corpus_service.execute_corpus_run(
        db,
        run_id=run_id,
        project_id=project_id,
        api_key=api_key,
        auto_merge=body.auto_merge,
        confidence_threshold=body.confidence_threshold,
    )
    if result.get("error"):
        return JSONResponse(
            {"error": {"code": "CORPUS_RUN_FAILED", "message": result["error"]}},
            status_code=400,
        )
    return {"data": result}


@router.get("/analysis/corpus-runs/{run_id}/status")
def get_corpus_status(
    project_id: int = Path(...),
    run_id: int = Path(...),
    db: Session = Depends(get_db),
):
    """Get corpus run status with per-document signal breakdown."""
    result = corpus_service.get_corpus_status(db, run_id=run_id, project_id=project_id)
    if not result:
        return JSONResponse(
            {"error": {"code": "RUN_NOT_FOUND", "message": "Run not found"}},
            status_code=404,
        )
    return {"data": result}


# ── Signals (v0.15) ──────────────────────────────

@router.get("/signals")
def list_project_signals(
    project_id: int = Path(...),
    status: str = Query(None),
    signal_class: str = Query(None),
    ppsd_dimension: str = Query(None),
    dc_anchor_id: str = Query(None),
    temporal_status: str = Query(None),
    run_id: int = Query(None),
    include_superseded: bool = Query(False),
    db: Session = Depends(get_db),
):
    """List all signals for a project with optional filters."""
    signals = signal_service.list_signals(
        db,
        project_id=project_id,
        status=status,
        signal_class=signal_class,
        ppsd_dimension=ppsd_dimension,
        dc_anchor_id=dc_anchor_id,
        temporal_status=temporal_status,
        run_id=run_id,
        include_superseded=include_superseded,
    )
    return {
        "data": [signal_service.serialize_signal(s) for s in signals],
        "meta": {"total": len(signals)},
    }


# Fixed segments must be declared before this dynamic route (otherwise they are parsed as its parameter).
@router.get("/{doc_id}")
def get_document(
    project_id: int = Path(...),
    doc_id: int = Path(...),
    db: Session = Depends(get_db),
):
    """Get document detail with passages."""
    detail = document_service.get_document_detail(db, doc_id=doc_id, project_id=project_id)
    if not detail:
        return JSONResponse(
            {"error": {"code": "DOC_NOT_FOUND", "message": "Document not found"}},
            status_code=404,
        )
    return {"data": detail}


@router.get("/signals/evidence-base")
def get_evidence_base(
    project_id: int = Path(...),
    dc_anchor_id: str = Query(None),
    signal_class: str = Query(None),
    ppsd_dimension: str = Query(None),
    db: Session = Depends(get_db),
):
    """Project-level evidence base: validated signals grouped by DC anchor."""
    result = signal_service.get_evidence_base(
        db,
        project_id=project_id,
        dc_anchor_id=dc_anchor_id,
        signal_class=signal_class,
        ppsd_dimension=ppsd_dimension,
    )
    return {"data": result}


@router.get("/signals/{signal_id}")
def get_signal(
    project_id: int = Path(...),
    signal_id: int = Path(...),
    db: Session = Depends(get_db),
):
    """Get a single signal with passage context."""
    sig = signal_service.get_signal(db, signal_id=signal_id, project_id=project_id)
    if not sig:
        return JSONResponse(
            {"error": {"code": "SIGNAL_NOT_FOUND", "message": "Signal not found"}},
            status_code=404,
        )
    return {"data": signal_service.serialize_signal(sig, include_passage=True)}


@router.post("/signals/{signal_id}/arbitrate")
async def arbitrate_signal(
    body: SignalArbitrate,
    project_id: int = Path(...),
    signal_id: int = Path(...),
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Moment 1 analyst arbitration: validate, reformulate, reject or defer a signal."""
    result = signal_service.arbitrate_signal(
        db,
        signal_id=signal_id,
        project_id=project_id,
        reviewer=body.reviewer,
        decision=body.decision,
        intensity=body.intensity,
        analyst_note=body.analyst_note,
        final_name=body.final_name,
        final_desc=body.final_desc,
        dc_anchor_id=body.dc_anchor_id,
        ppsd_dimension=body.ppsd_dimension,
        signal_class=body.signal_class,
    )
    if result.get("error"):
        code = 400 if "Invalid" in result["error"] else 404
        return JSONResponse(
            {"error": {"code": "ARBITRATION_FAILED", "message": result["error"]}},
            status_code=code,
        )
    db.commit()
    return {"data": result}


@router.post("/signals/merge")
async def merge_signals(
    body: SignalMerge,
    project_id: int = Path(...),
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Merge duplicate signals across documents into a canonical signal."""
    result = signal_service.merge_signals(
        db,
        project_id=project_id,
        canonical_id=body.canonical_id,
        duplicate_ids=body.duplicate_ids,
        merged_by=body.merged_by,
    )
    if result.get("error"):
        return JSONResponse(
            {"error": {"code": "MERGE_FAILED", "message": result["error"]}},
            status_code=400,
        )
    db.commit()
    return {"data": result}


@router.post("/signals/detect-tensions")
async def detect_tensions(
    project_id: int = Path(...),
    signal_id: int = None,
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Scan validated signals for tensions (opposing directions on same DC)."""
    tensions = signal_service.detect_tensions(
        db,
        project_id=project_id,
        target_signal_id=signal_id,
    )
    db.commit()
    return {
        "data": tensions,
        "meta": {"tensions_found": len(tensions)},
    }



@router.post("/proposals/{proposal_id}/review")
async def review_proposal(
    body: ProposalReview,
    project_id: int = Path(...),
    proposal_id: int = Path(...),
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Submit an analyst review on a score proposal."""
    result = analysis_service.submit_review(
        db,
        proposal_id=proposal_id,
        project_id=project_id,
        reviewer_id=current_user.id,          # the signed-in user, never a value from the request
        decision=body.decision,
        amended_score=body.amended_score,
        comment=body.comment,
        additional_notes=body.additional_notes,
    )
    if result.get("error"):
        code = 400 if "Invalid" in result["error"] else 404
        return JSONResponse(
            {"error": {"code": "REVIEW_FAILED", "message": result["error"]}},
            status_code=code,
        )
    db.commit()
    return {"data": result}


