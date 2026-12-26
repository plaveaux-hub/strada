import logging
from datetime import datetime

from fastapi import Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from core.models import DecisionCase

from core.auth import log_action
from core.database import get_db
from core.errors import internal_error_ref

logger = logging.getLogger("strada.decisions")

from api.routes.decisions._shared import (
    router,
    _auth, _require_case, _can_write,
)

# ═══════════════════════════════════════════════════════════════════════════════
# WP9 — HITL Validation Workflow endpoints
# ═══════════════════════════════════════════════════════════════════════════════

def _tell_the_realizations(db: Session, project_id: int, case) -> None:
    """The people of the realizations concerned learn of a decision once it is signed, not when it is proposed."""
    try:
        from packages.notifications.services.re_stakeholder_service import (
            _get_re_nodes_for_case, trigger_t3_decision_validated)
        re_ids = _get_re_nodes_for_case(db, case_id=case.id, project_id=project_id)
        if re_ids:
            trigger_t3_decision_validated(db, project_id=project_id, case_id=case.id, dc_action="",
                                          case_title=case.title or f"Case #{case.id}", re_node_ids=re_ids)
            db.commit()
    except Exception as exc:
        db.rollback()
        logger.warning("re_stakeholder T3 failed for case %s: %s", case.id, exc)


def _drift_of(db: Session, project_id: int, case_id: int, drift_id: int):
    """The drift event, when it belongs to this case of this project."""
    from core.models import DriftEvent
    return db.query(DriftEvent).join(DecisionCase, DecisionCase.id == DriftEvent.case_id).filter(
        DriftEvent.id == drift_id, DriftEvent.case_id == case_id, DecisionCase.project_id == project_id).first()


@router.post("/{project_id}/decisions/{case_id}/validate")
async def validate_case_endpoint(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """
    Perform a validation action on a Decision Case.

    Required body fields:
      action   approve | reject | request_rework | escalate | accept_no_option
      reason   (str) — mandatory justification

    Optional body fields:
      authority_level     analyst | cdo | excom  (derived from ImpactTriage if omitted)
      selected_option_id  (int)  — for approve (auto-detected if omitted)
      sla_deadline        (ISO 8601 datetime str)
      external_evidence_ref (str) — for excom-level records: reference to the
                          externally-exercised validation (meeting date,
                          minutes ref, decision pack version)
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Decision Case not found"}, status_code=404)

    body = await request.json()
    action = (body.get("action") or "").strip()
    reason = (body.get("reason") or "").strip()

    if not action:
        return JSONResponse({"error": "action is required"}, status_code=400)
    if not reason:
        return JSONResponse({"error": "reason is mandatory for all validation actions"}, status_code=400)

    sla_deadline = None
    raw_sla = body.get("sla_deadline")
    if raw_sla:
        try:
            sla_deadline = datetime.fromisoformat(raw_sla.replace("Z", "+00:00"))
        except (ValueError, AttributeError):
            pass

    try:
        from packages.decisions.services.validation_service import validate_case
        result = validate_case(
            db,
            case_id       = case_id,
            user_id       = user.id,
            action        = action,
            reason        = reason,
            authority_level    = body.get("authority_level"),
            selected_option_id = body.get("selected_option_id"),
            sla_deadline       = sla_deadline,
            external_evidence_ref = body.get("external_evidence_ref"),
        )
        db.commit()

        log_action(
            db, user, "updated",
            f"Validation [{action}] on Case #{case_id} at {result.authority_level} level. {reason[:80]}",
            entity_type="decision_case", entity_id=str(case_id), project_id=project_id,
        )
        db.commit()

        if action in ("approve", "accept_no_option"):
            _tell_the_realizations(db, project_id, case)
        return JSONResponse({
            "record_id":       result.record_id,
            "action":          result.action,
            "authority_level": result.authority_level,
            "new_case_status": result.new_case_status,
            "brief_frozen":    result.brief_frozen,
            "escalated_to":    result.escalated_to,
            "notes":           result.notes,
        })

    except PermissionError as e:
        return JSONResponse({"error": str(e)}, status_code=403)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    except Exception as e:
        logger.error("Validation failed for case #%d: %s", case_id, e)
        db.rollback()
        return JSONResponse({"error": f"Validation failed: {internal_error_ref(e)}"}, status_code=500)


@router.get("/{project_id}/decisions/{case_id}/validation-history")
def validation_history_endpoint(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """Return all validation records for a case in chronological order."""
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Decision Case not found"}, status_code=404)

    from packages.decisions.services.validation_service import get_validation_history
    return JSONResponse({"records": get_validation_history(db, case_id)})


@router.get("/{project_id}/decisions/{case_id}/projection")
def get_projection(
    request: Request, project_id: int, case_id: int,
    db: Session = Depends(get_db),
):
    """Return the ConsequenceProjection for a case, or 404 if none exists."""
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Not found"}, status_code=404)

    from core.models import ConsequenceProjection
    from packages.decisions.services.consequence_service import serialise_projection
    proj = db.query(ConsequenceProjection).filter(
        ConsequenceProjection.case_id == case_id
    ).first()
    if not proj:
        return JSONResponse({"error": "No projection yet"}, status_code=404)
    return JSONResponse(serialise_projection(proj))


@router.post("/{project_id}/decisions/{case_id}/projection")
async def create_or_update_projection(
    request: Request, project_id: int, case_id: int,
    db: Session = Depends(get_db),
):
    """Create or replace the ConsequenceProjection with analyst-supplied values."""
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)
    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Not found"}, status_code=404)

    body = await request.json()
    try:
        from packages.decisions.services.consequence_service import (
            create_projection, serialise_projection
        )
        proj = create_projection(db, case_id, user.id, body)
        db.commit()
        return JSONResponse(serialise_projection(proj), status_code=201)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)


@router.post("/{project_id}/decisions/{case_id}/projection/auto")
def auto_projection(
    request: Request, project_id: int, case_id: int,
    db: Session = Depends(get_db),
):
    """Auto-build projection from case context (reads DC state, tensions, option)."""
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)
    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Not found"}, status_code=404)

    try:
        from packages.decisions.services.consequence_service import (
            auto_project_from_case, serialise_projection
        )
        proj = auto_project_from_case(db, case_id, user.id)
        db.commit()
        return JSONResponse(serialise_projection(proj), status_code=201)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)


@router.post("/{project_id}/decisions/{case_id}/drift/check")
async def check_drift_endpoint(
    request: Request, project_id: int, case_id: int,
    db: Session = Depends(get_db),
):
    """
    Run a drift check against the active ConsequenceProjection.
    Body: observations dict (capability_maturity, resource_consumption, timeline).
    Returns list of newly detected DriftEvent summaries.
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)
    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Not found"}, status_code=404)

    from core.models import ConsequenceProjection
    proj = db.query(ConsequenceProjection).filter(
        ConsequenceProjection.case_id == case_id,
        ConsequenceProjection.is_active == True,  # noqa: E712
    ).first()
    if not proj:
        return JSONResponse({"error": "No active projection"}, status_code=404)

    body = await request.json()
    from packages.decisions.services.consequence_service import check_drift
    events = check_drift(db, proj.id, user.id, body.get("observations", {}))
    db.commit()

    return JSONResponse({
        "new_events": len(events),
        "events": [
            {
                "id": e.id, "drift_type": e.drift_type, "severity": e.severity,
                "affected_dimension": e.affected_dimension,
                "description": e.description,
            }
            for e in events
        ],
    })


@router.post("/{project_id}/decisions/{case_id}/drift/report")
async def report_drift_endpoint(
    request: Request, project_id: int, case_id: int,
    db: Session = Depends(get_db),
):
    """Manually report a drift event."""
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)
    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Not found"}, status_code=404)

    from core.models import ConsequenceProjection
    proj = db.query(ConsequenceProjection).filter(
        ConsequenceProjection.case_id == case_id,
        ConsequenceProjection.is_active == True,  # noqa: E712
    ).first()
    if not proj:
        return JSONResponse({"error": "No active projection"}, status_code=404)

    body = await request.json()
    try:
        from packages.decisions.services.consequence_service import report_drift
        ev = report_drift(db, proj.id, user.id, body)
        db.commit()
        return JSONResponse({"drift_event_id": ev.id, "drift_type": ev.drift_type}, status_code=201)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)


@router.patch("/{project_id}/decisions/{case_id}/drift/{drift_id}/assess")
async def assess_drift_endpoint(
    request: Request, project_id: int, case_id: int, drift_id: int,
    db: Session = Depends(get_db),
):
    """Record root cause and corrective action for a DriftEvent."""
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)
    if not _drift_of(db, project_id, case_id, drift_id):
        return JSONResponse({"error": "Not found"}, status_code=404)

    body = await request.json()
    try:
        from packages.decisions.services.consequence_service import assess_drift
        ev = assess_drift(db, drift_id, user.id, body)
        db.commit()
        return JSONResponse({"drift_id": ev.id, "status": ev.status})
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)


@router.post("/{project_id}/decisions/{case_id}/drift/{drift_id}/re-evaluate")
def re_evaluate_drift_endpoint(
    request: Request, project_id: int, case_id: int, drift_id: int,
    db: Session = Depends(get_db),
):
    """Trigger EUF re-evaluation after a high/critical drift event."""
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)
    if not _drift_of(db, project_id, case_id, drift_id):
        return JSONResponse({"error": "Not found"}, status_code=404)

    try:
        from packages.decisions.services.consequence_service import trigger_re_evaluation
        result = trigger_re_evaluation(db, drift_id, user.id)
        db.commit()
        return JSONResponse(result)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)


@router.get("/{project_id}/decisions/{case_id}/drift")
def get_drift_summary_endpoint(
    request: Request, project_id: int, case_id: int,
    db: Session = Depends(get_db),
):
    """Return drift summary and all drift events for a case."""
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Not found"}, status_code=404)

    from packages.decisions.services.consequence_service import get_drift_summary
    return JSONResponse(get_drift_summary(db, case_id))


