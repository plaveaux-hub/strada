"""
/api/v1/projects/{project_id}/skos-mappings — SKOS Inter-Schema Mapping API (v0.32)

7 endpoints following STRADA API conventions:
  POST   /scaffold              — generate Phase 1/2 scaffold (LLM-assisted)
  GET    /                      — list mappings (filterable, paginated)
  GET    /coverage              — per-DC coverage summary
  GET    /{mid}                 — single mapping detail
  POST   /{mid}/arbitrate       — accept | reject | amend | defer
  DELETE /{mid}                 — hard delete (admin only)
  POST   /bulk-arbitrate        — bulk accept/reject by confidence threshold
"""

import logging
from typing import Optional, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from core.ai_json import get_api_key as _get_api_key

from core.database import get_db
from packages.glossary.services import skos_mapping_service
from packages.core.auth.api_deps import require_analyst_or_admin

logger = logging.getLogger("strada.skos_mapping.api")

router = APIRouter(
    prefix="/api/v1/projects/{project_id}/skos-mappings",
    tags=["skos-mappings"],
)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _error(code: str, message: str, status: int = 400) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"code": code, "message": message}},
    )


def _mapping_to_dict(m) -> dict:
    return {
        "id":             m.id,
        "project_id":     m.project_id,
        "source_type":    m.source_type,
        "source_id":      m.source_id,
        "source_label":   m.source_label,
        "target_type":    m.target_type,
        "target_id":      m.target_id,
        "target_label":   m.target_label,
        "relation_type":  m.relation_type,
        "confidence":     m.confidence,
        "ai_rationale":   m.ai_rationale,
        "validated":      m.validated,
        "validated_by":   m.validated_by,
        "validated_at":   m.validated_at.isoformat() if m.validated_at else None,
        "status":         m.status,
        "phase":          m.phase,
        "discount_factor":m.discount_factor,
        "notes":          m.notes,
        "created_at":     m.created_at.isoformat() if m.created_at else None,
        "updated_at":     m.updated_at.isoformat() if m.updated_at else None,
    }


# ── Schemas ───────────────────────────────────────────────────────────────────

class ScaffoldRequest(BaseModel):
    phase:   int            = Field(default=1, ge=1, le=9)
    dc_ids:  list[str]      = Field(default_factory=list, max_length=200)


class ArbitrateRequest(BaseModel):
    action:        Literal["accept", "reject", "amend", "defer"]
    relation_type: Optional[str]  = Field(default=None, max_length=30)
    notes:         Optional[str]  = Field(default=None, max_length=1000)


class BulkArbitrateRequest(BaseModel):
    action:         Literal["accept", "reject"]
    min_confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    max_confidence: float = Field(default=1.0, ge=0.0, le=1.0)


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.post("/scaffold")
def scaffold(
    project_id: int,
    body: ScaffoldRequest,
    db: Session = Depends(get_db),
    current_user = Depends(require_analyst_or_admin),
):
    """
    Trigger LLM-assisted scaffold generation.

    phase=1 (default): full coverage, all active DCs.
    phase=2+: spotlight — supply dc_ids to restrict scope.
    """
    from core.pipeline._anthropic import BACKEND_ANTHROPIC, _get_backend_config
    api_key = _get_api_key(db)
    if not api_key and _get_backend_config(db).get("backend") == BACKEND_ANTHROPIC:   # a local Ollama needs no key
        return _error("NO_API_KEY", "No LLM configured: set an Anthropic key or a local Ollama backend.", 400)

    result = skos_mapping_service.generate_scaffold(
        db,
        project_id = project_id,
        api_key    = api_key,
        phase      = body.phase,
        dc_ids     = body.dc_ids or None,
    )
    if result.get("errors") and result["created"] == 0:
        return _error("SCAFFOLD_FAILED", "; ".join(result["errors"]), 422)

    return JSONResponse(status_code=202, content={"data": result})


@router.get("/coverage")
def coverage(
    project_id: int,
    db: Session = Depends(get_db),
):
    """Per-DC coverage summary — used by SDRI Spotlight tab."""
    data = skos_mapping_service.get_coverage(db, project_id=project_id)
    return {"data": data, "meta": {"total": len(data)}}


@router.get("")
def list_mappings(
    project_id:  int,
    phase:       Optional[int]  = Query(default=None),
    validated:   Optional[bool] = Query(default=None),
    source_id:   Optional[str]  = Query(default=None),
    status:      Optional[str]  = Query(default=None),
    page:        int            = Query(default=1, ge=1),
    per_page:    int            = Query(default=50, ge=1, le=200),
    db:          Session        = Depends(get_db),
):
    """List SKOS mappings with optional filters and pagination."""
    result = skos_mapping_service.get_mappings(
        db,
        project_id = project_id,
        phase      = phase,
        validated  = validated,
        source_id  = source_id,
        status     = status,
        page       = page,
        per_page   = per_page,
    )
    return {
        "data": [_mapping_to_dict(m) for m in result["data"]],
        "meta": result["meta"],
    }


# Fixed segments are declared before '/{mid}': otherwise 'spotlight-candidates' is parsed as an id (422).
@router.get("/spotlight-candidates")
def spotlight_candidates(
    project_id:    int,
    min_signals:   int   = Query(default=2, ge=0),
    max_discount:  float = Query(default=0.70, ge=0.0, le=1.0),
    db:            Session = Depends(get_db),
):
    """
    DCs eligible for Phase 2 Spotlight refinement.

    Criteria: best_discount < max_discount AND validated signal count >= min_signals.
    Used by SDRI Spotlight tab to surface where Phase 2 would add most value.
    """
    candidates = skos_mapping_service.get_spotlight_candidates(
        db,
        project_id   = project_id,
        min_signals  = min_signals,
        max_discount = max_discount,
    )
    return {"data": candidates, "meta": {"total": len(candidates)}}


@router.post("/bulk-arbitrate")
def bulk_arbitrate(
    project_id: int,
    body:       BulkArbitrateRequest,
    db:         Session = Depends(get_db),
    current_user = Depends(require_analyst_or_admin),
):
    """Bulk accept or reject by confidence band."""
    try:
        result = skos_mapping_service.bulk_arbitrate(
            db,
            project_id     = project_id,
            action         = body.action,
            min_confidence = body.min_confidence,
            max_confidence = body.max_confidence,
            user_id        = current_user.id,
        )
    except ValueError:
        return _error("INVALID_ACTION", "action must be 'accept' or 'reject'", 400)

    return {"data": result}


@router.get("/{mid}")
def get_mapping(
    project_id: int,
    mid:        int,
    db:         Session = Depends(get_db),
):
    """Single mapping detail."""
    from core.models import SKOSInterMapping
    m = db.query(SKOSInterMapping).filter(
        SKOSInterMapping.id == mid,
        SKOSInterMapping.project_id == project_id,
    ).first()
    if not m:
        raise HTTPException(status_code=404, detail="Mapping not found")
    return {"data": _mapping_to_dict(m)}


@router.post("/{mid}/arbitrate")
def arbitrate(
    request:    Request,
    project_id: int,
    mid:        int,
    body:       ArbitrateRequest,
    db:         Session = Depends(get_db),
    current_user = Depends(require_analyst_or_admin),
):
    """Accept, reject, amend, or defer a single mapping."""
    from core.models import SKOSInterMapping
    exists = db.query(SKOSInterMapping).filter(
        SKOSInterMapping.id == mid,
        SKOSInterMapping.project_id == project_id,
    ).first()
    if not exists:
        raise HTTPException(status_code=404, detail="Mapping not found")
    from packages.documents.services import semantic_service
    dc_id = exists.source_id
    before = semantic_service.discount_of(db, project_id, dc_id)

    try:
        updated = skos_mapping_service.arbitrate_mapping(
            db,
            mapping_id    = mid,
            action        = body.action,
            user_id       = current_user.id,
            relation_type = body.relation_type,
            notes         = body.notes,
        )
    except ValueError:
        return _error("INVALID_ACTION", "Invalid action or relation type", 400)

    return {"data": _mapping_to_dict(updated),
            "panel": _effect_panel(request, semantic_service.mapping_effect(db, project_id, dc_id, before))}


def _effect_panel(request: Request, e: dict) -> dict:
    """What a mapping arbitration changed (S6 of the semantic-engineer review), in the shape of the arbitration
    panel of web/static/js/analyst.js."""
    from core.i18n import get_lang_from_request, get_translator
    _ = get_translator(get_lang_from_request(request))
    lines = []
    if e["after"] != e["before"]:
        lines.append({"kind": "level_up" if e["after"] > e["before"] else "level_down",
                      "text": _("%(dc)s: discount %(b)s → %(a)s, SDRI amplification ×%(ab)s → ×%(aa)s") % {
                          "dc": e["label"], "b": e["before"], "a": e["after"], "ab": e["amp_before"],
                          "aa": e["amp_after"]}})
        lines.append({"kind": "evidence", "text": _("%(n)s validated signals on this capability now count at this "
                                                    "weight") % {"n": e["signals"]}})
    return {"ok": True, "lines": lines, "case": None, "run": None,
            "labels": {"title": _("What this mapping changed"), "nothing": _("Recorded; the weight of the capability "
                                                                             "did not change."),
                       "case": "", "closed": "", "close": _("Close")}}


@router.delete("/{mid}")
def delete_mapping(
    project_id: int,
    mid:        int,
    db:         Session = Depends(get_db),
    current_user = Depends(require_analyst_or_admin),
):
    """Hard delete — analyst+ only."""
    from core.models import SKOSInterMapping
    m = db.query(SKOSInterMapping).filter(
        SKOSInterMapping.id == mid,
        SKOSInterMapping.project_id == project_id,
    ).first()
    if not m:
        raise HTTPException(status_code=404, detail="Mapping not found")
    db.delete(m)
    db.commit()
    return JSONResponse(status_code=204, content=None)
