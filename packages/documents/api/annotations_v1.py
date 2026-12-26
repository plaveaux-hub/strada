"""
packages/documents/api/annotations_v1.py

REST API for WorkAnnotations with threading support.
Registered under: /api/v1/projects/{project_id}/annotations
"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from core.database import get_db
from core.models import WorkAnnotation, ProjectMember, User
from packages.core.auth.api_deps import require_api_user
from core.ai_json import safe_json_field
from packages.documents.services.annotation_service import (
    create_annotation,
    list_threads,
    resolve_annotation,
    delete_annotation,
    get_annotation_count,
    validate_llm_role,
    recompute_llm_weight,
    reindex_project_annotations,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/projects/{project_id}/annotations", tags=["annotations"])


# ── Pydantic schemas ──────────────────────────────────────────────────────────

class AnnotationCreate(BaseModel):
    object_type:     str           = Field(..., max_length=50)
    object_id:       str           = Field(..., max_length=100)
    object_label:    Optional[str] = Field(None, max_length=300)
    annotation_type: str           = Field("note", pattern="^(note|question|message)$")
    body:            str           = Field(..., min_length=1, max_length=4000)
    parent_id:       Optional[int] = Field(None)
    # LLM Enrichment fields
    llm_eligible:    bool          = Field(False)
    llm_role:        Optional[str] = Field(None, pattern="^(context|rationale|constraint|validation)$")


class AnnotationLLMPatch(BaseModel):
    """Partial update for LLM eligibility and role only."""
    llm_eligible: Optional[bool] = None
    llm_role:     Optional[str]  = Field(None, pattern="^(context|rationale|constraint|validation)$")


class MarkerColorSettings(BaseModel):
    ann_marker_critical_bg: Optional[str] = Field(None, pattern="^#[0-9A-Fa-f]{6}$")
    ann_marker_critical_fg: Optional[str] = Field(None, pattern="^#[0-9A-Fa-f]{6}$")
    ann_marker_exclude_bg:  Optional[str] = Field(None, pattern="^#[0-9A-Fa-f]{6}$")
    ann_marker_exclude_fg:  Optional[str] = Field(None, pattern="^#[0-9A-Fa-f]{6}$")


# ── Serialiser ────────────────────────────────────────────────────────────────

# db reference captured at request time for Post-Mortem check
_serialize_db: Session = None

def _check_post_mortem(ann: WorkAnnotation, db: Session) -> bool:
    """Thin wrapper — catches all exceptions, never blocks serialization."""
    try:
        from packages.documents.services.annotation_service import is_post_mortem
        return is_post_mortem(ann, db)
    except Exception:
        return False


def _serialize_reply(ann: WorkAnnotation) -> dict:
    return {
        "id":              ann.id,
        "parent_id":       ann.parent_id,
        "annotation_type": ann.annotation_type,
        "body":            ann.body,
        "author_id":       ann.author_id,
        "author_name":     ann.author.display_name if ann.author else "?",
        "author_username": ann.author.username     if ann.author else "?",
        "created_at":      ann.created_at.isoformat() if ann.created_at else "",
    }


def _serialize(ann: WorkAnnotation, db: Session = None) -> dict:
    """Serialize a root annotation with its full reply thread."""
    replies = []
    try:
        replies = [_serialize_reply(r) for r in (ann.replies or [])]
    except Exception as _e:
        logger.warning("_serialize: could not serialize replies for ann %s: %s", ann.id, _e)

    return {
        "id":               ann.id,
        "project_id":       ann.project_id,
        "object_type":      ann.object_type,
        "object_id":        ann.object_id,
        "object_label":     ann.object_label,
        "annotation_type":  ann.annotation_type,
        "body":             ann.body,
        "author_id":        ann.author_id,
        "author_name":      ann.author.display_name if ann.author else "?",
        "author_username":  ann.author.username     if ann.author else "?",
        "resolved":         ann.resolved,
        "resolved_by_name": ann.resolver.display_name if ann.resolver else None,
        "resolved_at":      ann.resolved_at.isoformat() if ann.resolved_at else None,
        "created_at":       ann.created_at.isoformat() if ann.created_at else "",
        "updated_at":       ann.updated_at.isoformat() if ann.updated_at else "",
        "replies":          replies,
        "reply_count":      len(replies),
        # LLM Enrichment fields — getattr fallback for DB rows pre-migration
        "llm_eligible":     getattr(ann, "llm_eligible", False) or False,
        "llm_role":         getattr(ann, "llm_role", None),
        "llm_weight":       getattr(ann, "llm_weight", None),
        # Post-Mortem flag — annotation created after the period was closed
        "is_post_mortem":   _check_post_mortem(ann, db) if db else False,
    }


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.post("/")
async def api_create_annotation(
    project_id: int,
    payload: AnnotationCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user=Depends(require_api_user),
):
    try:
        ann = create_annotation(
            db              = db,
            project_id      = project_id,
            object_type     = payload.object_type,
            object_id       = payload.object_id,
            object_label    = payload.object_label,
            annotation_type = payload.annotation_type,
            body            = payload.body,
            author_id       = current_user.id,
            parent_id       = payload.parent_id,
            llm_eligible    = payload.llm_eligible,
            llm_role        = payload.llm_role,
        )
        # Reload with relationships
        ann = db.get(WorkAnnotation, ann.id)
        return {"ok": True, "annotation": _serialize(ann, db)}
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception:
        logger.exception("annotation create failed")
        raise HTTPException(status_code=500, detail="Internal error")


@router.get("/")
def api_list_annotations(
    project_id: int,
    object_type: str,
    object_id: str,
    include_resolved: bool = True,
    db: Session = Depends(get_db),
    current_user=Depends(require_api_user),
):
    roots = list_threads(db, project_id, object_type, object_id, include_resolved)
    return {"annotations": [_serialize(a, db) for a in roots]}


@router.get("/count")
def api_annotation_count(
    project_id: int,
    object_type: str,
    object_id: str,
    db: Session = Depends(get_db),
    current_user=Depends(require_api_user),
):
    return get_annotation_count(db, project_id, object_type, object_id)


@router.post("/{annotation_id}/resolve")
def api_resolve_annotation(
    project_id: int,
    annotation_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(require_api_user),
):
    ann = resolve_annotation(db, annotation_id, current_user.id)
    if not ann:
        raise HTTPException(status_code=404, detail="Annotation not found")
    ann = db.get(WorkAnnotation, ann.id)
    return {"ok": True, "annotation": _serialize(ann, db)}


@router.get("/users")
def api_annotation_users(
    project_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(require_api_user),
):
    """Return project members for @mention autocomplete."""
    members = (
        db.query(User)
        .join(ProjectMember, ProjectMember.user_id == User.id)
        .filter(ProjectMember.project_id == project_id, User.active == True)
        .order_by(User.display_name)
        .all()
    )
    return {
        "users": [
            {"id": u.id, "username": u.username, "display_name": u.display_name}
            for u in members
        ]
    }


@router.patch("/{annotation_id}/llm")
def api_patch_annotation_llm(
    project_id:    int,
    annotation_id: int,
    payload:       AnnotationLLMPatch,
    db:            Session = Depends(get_db),
    current_user=Depends(require_api_user),
):
    """Update llm_eligible and/or llm_role on an annotation.
    Author or project admin only.
    """
    ann = db.query(WorkAnnotation).filter(
        WorkAnnotation.id         == annotation_id,
        WorkAnnotation.project_id == project_id,
    ).first()
    if not ann:
        raise HTTPException(status_code=404, detail="Annotation not found")

    is_admin  = current_user.role == "admin"
    is_author = ann.author_id == current_user.id
    if not (is_admin or is_author):
        raise HTTPException(status_code=403, detail="Not authorised to modify this annotation")

    if payload.llm_eligible is not None:
        ann.llm_eligible = payload.llm_eligible
        if not payload.llm_eligible:
            ann.llm_role   = None
            ann.llm_weight = None

    if payload.llm_role is not None:
        try:
            ann.llm_role = validate_llm_role(ann.annotation_type, payload.llm_role)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    # Recompute weight immediately
    recompute_llm_weight(ann, db)
    db.commit()
    return _serialize(ann, db)


@router.get("/settings/annotation-markers")
def api_get_marker_colors(
    project_id: int,
    db:         Session = Depends(get_db),
    current_user=Depends(require_api_user),
):
    """Return the project's annotation marker colour settings.
    Accessible to project members and global admins only.
    """
    from core.models import Project

    # F-07 fix: verify the requesting user has access to this project
    is_global_admin = current_user.role == "admin"
    if not is_global_admin:
        member = db.query(ProjectMember).filter(
            ProjectMember.project_id == project_id,
            ProjectMember.user_id   == current_user.id,
        ).first()
        if not member:
            raise HTTPException(status_code=403, detail="Project access required")

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    return {
        "ann_marker_critical_bg": project.ann_marker_critical_bg or "#FEF9C3",
        "ann_marker_critical_fg": project.ann_marker_critical_fg or "#92400E",
        "ann_marker_exclude_bg":  project.ann_marker_exclude_bg  or "#F3F4F6",
        "ann_marker_exclude_fg":  project.ann_marker_exclude_fg  or "#6B7280",
    }


@router.put("/settings/annotation-markers")
def api_put_marker_colors(
    project_id: int,
    payload:    MarkerColorSettings,
    db:         Session = Depends(get_db),
    current_user=Depends(require_api_user),
):
    """Update marker colour settings. Admin only."""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="Admin only")
    from core.models import Project
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    for field_name, value in payload.model_dump(exclude_none=True).items():
        setattr(project, field_name, value)
    db.commit()
    return {"ok": True}


@router.post("/reindex")
def api_reindex_annotations(
    project_id: int,
    db:         Session = Depends(get_db),
    current_user=Depends(require_api_user),
):
    """Recompute llm_weight for all opt-in annotations in this project. Project admin only."""
    from core.auth import is_project_admin
    if not is_project_admin(current_user, project_id, db):
        raise HTTPException(status_code=403, detail="Project admin only")
    stats = reindex_project_annotations(project_id, db)
    db.commit()
    return {"ok": True, **stats}


@router.delete("/{annotation_id}")
def api_delete_annotation(
    project_id: int,
    annotation_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(require_api_user),
):
    try:
        ok = delete_annotation(
            db, annotation_id, current_user.id,
            is_admin=(current_user.role == "admin"),
        )
        if not ok:
            raise HTTPException(status_code=404, detail="Annotation not found")
        return {"ok": True}
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))


# ── LLM-B-05: Decay λ config per project ────────────────────────────────────

@router.get("/settings/decay-lambda")
def api_get_decay_lambda(
    project_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(require_api_user),
):
    """Return per-project decay λ overrides (LLM-B-05)."""
    from core.models import get_setting
    raw = get_setting(db, f"project:{project_id}:ann_decay_lambda", "")
    defaults = {
        "node": 0.04, "edge": 0.06, "signal": 0.08, "tension": 0.08,
        "dc_anchor": 0.05, "document": 0.06, "re_staging": 0.10,
        "tif": 0.04, "excom": 0.03, "sdri": 0.03,
        "org_unit": 0.03, "decision": 0.02,
    }
    try:
        overrides = safe_json_field(raw, default={}) if raw else {}
    except Exception:
        overrides = {}
    merged = {**defaults, **overrides}
    return {"ok": True, "lambda": merged, "defaults": defaults}


@router.put("/settings/decay-lambda")
async def api_set_decay_lambda(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(require_api_user),
):
    """Save per-project decay λ overrides (LLM-B-05)."""
    from core.models import set_setting
    import json
    body = await request.json()
    from core.api_helpers import body_map
    lambdas = body_map(body.get("lambda"))
    # Validate: each λ must be 0.01–0.50
    cleaned = {}
    for k, v in lambdas.items():
        try:
            fv = float(v)
        except (TypeError, ValueError):
            continue
        cleaned[k] = round(max(0.01, min(0.50, fv)), 4)
    set_setting(db, f"project:{project_id}:ann_decay_lambda", json.dumps(cleaned))
    db.commit()
    return {"ok": True, "lambda": cleaned}


# ── LLM-B-05: Coverage gaps endpoint ────────────────────────────────────────

@router.get("/settings/coverage-gaps")
def api_coverage_gaps(
    project_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(require_api_user),
):
    """
    Return DCs with no eligible annotation (coverage gaps — LLM-B-05).
    Used in Project Settings > AI tab.
    """
    from core.models import DOMActivation, DOMNode, WorkAnnotation
    activations = (
        db.query(DOMActivation)
        .filter(DOMActivation.project_id == project_id, DOMActivation.active == True)
        .all()
    )
    dc_ids = [a.dom_node_id for a in activations]
    if not dc_ids:
        return {"ok": True, "gaps": [], "coverage_pct": 100}

    # DCs that have at least one eligible annotation
    covered_ids = set(
        row[0]
        for row in db.query(WorkAnnotation.object_id)
        .filter(
            WorkAnnotation.project_id == project_id,
            WorkAnnotation.object_type == "dc_anchor",
            WorkAnnotation.llm_eligible == True,
        )
        .distinct()
        .all()
    )
    nodes_by_id = {
        n.id: n for n in
        db.query(DOMNode).filter(DOMNode.id.in_(dc_ids)).all()
    }
    gaps = [
        {"dc_id": dc_id, "dc_name": nodes_by_id.get(dc_id, type("x", (), {"label_en": dc_id})()).label_en}
        for dc_id in dc_ids if dc_id not in covered_ids
    ]
    coverage_pct = round((len(dc_ids) - len(gaps)) / len(dc_ids) * 100) if dc_ids else 100
    return {"ok": True, "gaps": gaps, "coverage_pct": coverage_pct, "total_dcs": len(dc_ids)}


# ── F-03: Decay λ defaults endpoint ─────────────────────────────────────────

@router.get("/settings/decay-lambda/defaults")
def api_decay_lambda_defaults(
    project_id: int,
    current_user=Depends(require_api_user),
):
    """
    Return the canonical default λ values (read-only, no DB access).

    Eliminates the double-maintenance between Jinja2 template and JS.
    The UI loads this once on page open and uses it for Reset to defaults.
    """
    return {
        "ok": True,
        "defaults": {
            "dc_anchor": 0.05,
            "node":      0.04,
            "signal":    0.08,
            "tension":   0.08,
            "document":  0.06,
            "decision":  0.02,
            "excom":     0.03,
            "tif":       0.04,
            "sdri":      0.03,
        },
        "description": "Exponential decay rate λ per object type. Half-life = ln(2)/λ months.",
    }
