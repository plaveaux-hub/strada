from core.timeutil import utcnow
import json
import logging

from fastapi import Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from core.auth import log_action
from core.database import get_db
from core.ai_json import safe_json_field

logger = logging.getLogger("strada.decisions")

from api.routes.decisions._shared import (
    router,
    _auth, _require_case, _can_write,
    _serialize_brief, _serialize_triage,
)

# ═══════════════════════════════════════════════════════════════════════════════
# Decision Brief
# ═══════════════════════════════════════════════════════════════════════════════

@router.get("/{project_id}/decisions/{case_id}/brief")
def get_brief(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """Return the Decision Brief for a case. 404 if not yet generated."""
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Decision Case not found"}, status_code=404)

    if not case.brief:
        return JSONResponse({"error": "Brief not yet generated. POST /brief/generate first."}, status_code=404)

    return JSONResponse(_serialize_brief(case.brief))


@router.post("/{project_id}/decisions/{case_id}/brief/generate")
def generate_brief(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """
    Auto-generate (or regenerate) the Decision Brief draft.

    Reads the case fields, current causal tree (nodes + summaries),
    and linked signals / tensions to build the initial sections dict.

    If a brief already exists and is not frozen, it is overwritten.
    Frozen briefs cannot be regenerated.
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)

    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Decision Case not found"}, status_code=404)

    if case.brief and case.brief.status == "frozen":
        return JSONResponse(
            {"error": "Brief is frozen (validated). Cannot regenerate after validation."},
            status_code=409,
        )

    from packages.decisions.services.case_preparation_service import write_brief
    brief = write_brief(db, case, user.id)

    log_action(
        db, user, "created",
        f"Decision Brief generated for Case #{case_id}",
        entity_type="decision_brief", entity_id=str(case_id), project_id=project_id,
    )
    db.commit()
    db.refresh(brief)
    return JSONResponse(_serialize_brief(brief), status_code=201)


@router.patch("/{project_id}/decisions/{case_id}/brief")
async def update_brief(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """
    Update the Decision Brief (analyst-controlled edit).

    Editable fields:
      title           (str)
      sections        (dict) — merged into existing sections (partial update)
      source_artefacts (list) — replaces the existing list
      analyst_notes   (str)

    Frozen briefs are read-only (409).
    Updating a draft brief advances its status to 'reviewed'.
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)

    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Decision Case not found"}, status_code=404)

    if not case.brief:
        return JSONResponse({"error": "Brief not yet generated"}, status_code=404)

    if case.brief.status == "frozen":
        return JSONResponse({"error": "Frozen briefs are read-only"}, status_code=409)

    body  = await request.json()
    brief = case.brief

    if "title" in body:
        brief.title = (body["title"] or "").strip() or brief.title

    if "sections" in body:
        # Partial merge: existing sections + incoming sections
        try:
            existing = safe_json_field(brief.sections, default={}) if brief.sections else {}
        except (json.JSONDecodeError, TypeError):
            existing = {}
        if isinstance(body["sections"], dict):
            existing.update(body["sections"])
        brief.sections = json.dumps(existing, ensure_ascii=False)

    if "source_artefacts" in body:
        if isinstance(body["source_artefacts"], list):
            brief.source_artefacts = json.dumps(body["source_artefacts"], ensure_ascii=False)

    if "analyst_notes" in body:
        brief.analyst_notes = (body["analyst_notes"] or "").strip() or None

    if brief.status == "draft":
        brief.status = "reviewed"

    brief.updated_by = user.id
    brief.updated_at = utcnow()

    log_action(
        db, user, "updated",
        f"Decision Brief updated for Case #{case_id}",
        entity_type="decision_brief", entity_id=str(case_id), project_id=project_id,
    )
    db.commit()
    db.refresh(brief)
    return JSONResponse(_serialize_brief(brief))


@router.post("/{project_id}/decisions/{case_id}/brief/snapshot")
def freeze_brief(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """
    Freeze the Decision Brief at validation time.

    Sets status='frozen' and snapshot_at=now.  Called by the validation
    service (WP9) when a case transitions to 'validated'.  May also be
    called manually by an admin.

    A frozen brief cannot be edited or regenerated.
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)

    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Decision Case not found"}, status_code=404)

    if not case.brief:
        return JSONResponse({"error": "Brief not yet generated"}, status_code=404)

    if case.brief.status == "frozen":
        return JSONResponse(
            {"id": case.brief.id, "status": "frozen", "already_frozen": True}
        )

    case.brief.freeze()
    case.brief.updated_by = user.id
    case.brief.updated_at = utcnow()

    log_action(
        db, user, "updated",
        f"Decision Brief frozen for Case #{case_id}",
        entity_type="decision_brief", entity_id=str(case_id), project_id=project_id,
    )
    db.commit()
    db.refresh(case.brief)
    return JSONResponse({"id": case.brief.id, "status": "frozen",
                         "snapshot_at": case.brief.snapshot_at.isoformat()})


# ═══════════════════════════════════════════════════════════════════════════════
# Impact Triage
# ═══════════════════════════════════════════════════════════════════════════════

@router.get("/{project_id}/decisions/{case_id}/impact-triage")
def get_impact_triage(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """Return the Impact Triage record for a case. 404 if not yet computed."""
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Decision Case not found"}, status_code=404)

    if not case.impact_triage:
        return JSONResponse({"error": "Impact triage not yet computed. POST /impact-triage first."}, status_code=404)

    return JSONResponse(_serialize_triage(case.impact_triage))


@router.post("/{project_id}/decisions/{case_id}/impact-triage")
async def compute_impact_triage(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """
    Compute (or recompute) the Impact Triage for a case.

    Body fields (all optional — defaults to 0/False if omitted):
      affected_capabilities_count  (int)
      cascade_depth                (int)   — longest chain depth in causal tree
      has_regulatory_implication   (bool)
      has_budget_consequence       (bool)
      has_roadmap_impact           (bool)
      reversibility_flag           (bool)  — True = reversible (default True)

    The authority_level is computed automatically from these inputs
    with the facts of the project (auto_triage_service.apply_answers).

    If a triage already exists it is overwritten (idempotent recompute).
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)

    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Decision Case not found"}, status_code=404)

    body = await request.json()

    # Build a temporary triage object for computation (not yet committed)
    from packages.decisions.services.auto_triage_service import apply_answers
    triage = apply_answers(db, case, user, body)

    if case.brief and case.brief.status != "frozen":
        try:
            sections = safe_json_field(case.brief.sections, default={}) if case.brief.sections else {}
        except (json.JSONDecodeError, TypeError):
            sections = {}
        sections["authority_level"] = triage.authority_level
        case.brief.sections  = json.dumps(sections, ensure_ascii=False)
        case.brief.updated_at = utcnow()

    case.updated_at = utcnow()

    log_action(
        db, user, "created",
        f"Impact Triage computed for Case #{case_id}: {triage.authority_level}",
        entity_type="impact_triage", entity_id=str(case_id), project_id=project_id,
    )
    db.commit()
    db.refresh(triage)
    return JSONResponse(_serialize_triage(triage), status_code=201)


@router.patch("/{project_id}/decisions/{case_id}/impact-triage")
async def override_impact_triage(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """
    Analyst override of the computed authority level.

    Required body fields:
      authority_level  level_1 | level_2 | level_3
      override_reason  (str) — mandatory when overriding

    Sets analyst_override=True and records the reason.
    Overrides are preserved in the audit log.
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)

    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Decision Case not found"}, status_code=404)

    if not case.impact_triage:
        return JSONResponse({"error": "Compute triage first (POST /impact-triage)"}, status_code=404)

    body  = await request.json()
    level  = (body.get("authority_level") or "").strip()
    reason = (body.get("override_reason") or "").strip()

    from packages.decisions.services.auto_triage_service import set_level
    try:
        triage = set_level(db, case, level, reason, user)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    except PermissionError as e:
        return JSONResponse({"error": str(e)}, status_code=403)

    log_action(
        db, user, "updated",
        f"Impact Triage overridden for Case #{case_id}: → {level} — {reason}",
        entity_type="impact_triage", entity_id=str(case_id), project_id=project_id,
    )
    db.commit()
    db.refresh(triage)
    return JSONResponse(_serialize_triage(triage))


