import logging

from fastapi import Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from core.auth import log_action
from core.database import get_db
from core.errors import internal_error_ref

logger = logging.getLogger("strada.decisions")

from api.routes.decisions._shared import (
    router,
    _auth, _require_case, _can_write,
)

# ═══════════════════════════════════════════════════════════════════════════════
# WP8 — Option Intelligence API endpoints
# ═══════════════════════════════════════════════════════════════════════════════

@router.post("/{project_id}/decisions/{case_id}/options/generate")
async def generate_options_endpoint(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """
    Trigger option generation for a qualified DecisionCase.
    Runs generate_options() → EUF pipeline → Pareto front in sequence.
    Returns GenerationResult summary.
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)

    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Decision Case not found"}, status_code=404)

    body = {}
    if request.headers.get("content-type", "").startswith("application/json"):
        try:
            body = await request.json()
        except Exception as _e:
            logger.debug("triage: JSON body parse failed: %s", _e)
            body = {}

    try:
        from packages.decisions.services.option_generator_service import generate_options
        result = generate_options(db, case_id, user.id, body.get("config"))
        db.commit()

        log_action(db, user, "created",
                   f"Generated {result.options_created} option(s) for Case #{case_id} "
                   f"(run #{result.generator_run})",
                   entity_type="decision_case", entity_id=str(case_id), project_id=project_id)
        db.commit()

        return JSONResponse({
            "options_created":    result.options_created,
            "variants":           result.variants,
            "no_option":          result.no_option,
            "no_option_reason":   result.no_option_reason,
            "conflict_warnings":  result.conflict_warnings,
            "generator_run":      result.generator_run,
            "option_ids":         result.option_ids,
        }, status_code=201)

    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    except Exception as e:
        logger.error("Option generation failed for case #%d: %s", case_id, e)
        db.rollback()
        return JSONResponse({"error": f"Generation failed: {internal_error_ref(e)}"}, status_code=500)


@router.post("/{project_id}/decisions/{case_id}/options/euf")
async def run_euf_endpoint(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """Run EUF pipeline on all generated/eligible options for a case."""
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)

    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Decision Case not found"}, status_code=404)

    body = {}
    if request.headers.get("content-type", "").startswith("application/json"):
        try:
            body = await request.json()
        except Exception as _e:
            logger.debug("triage: JSON body parse failed: %s", _e)
            body = {}

    try:
        from packages.decisions.services.euf_service import run_euf_pipeline_for_case, summarise_euf
        from packages.decisions.services.evaluation_service import rerun_case
        from packages.decisions.services.selection_service import refresh_no_option
        results = run_euf_pipeline_for_case(db, case_id, user.id, body.get("config"))
        if not body.get("config"):
            rerun_case(db, case_id, user.id)
        refresh_no_option(db, case)
        db.commit()

        viable_count = sum(1 for r in results if r.option_is_viable)
        return JSONResponse({
            "evaluated":    len(results),
            "viable_count": viable_count,
            "results":      [summarise_euf(r) for r in results],
        })

    except Exception as e:
        logger.error("EUF pipeline failed for case #%d: %s", case_id, e)
        db.rollback()
        return JSONResponse({"error": f"EUF failed: {internal_error_ref(e)}"}, status_code=500)


@router.post("/{project_id}/decisions/{case_id}/options/pareto")
def run_pareto_endpoint(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """Compute Pareto front for all viable options of a case."""
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)

    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Decision Case not found"}, status_code=404)

    try:
        from packages.decisions.services.pareto_service import compute_pareto_front, summarise_pareto
        result = compute_pareto_front(db, case_id, user.id)
        db.commit()
        return JSONResponse(summarise_pareto(result))

    except Exception as e:
        logger.error("Pareto computation failed for case #%d: %s", case_id, e)
        db.rollback()
        return JSONResponse({"error": f"Pareto failed: {internal_error_ref(e)}"}, status_code=500)


@router.get("/{project_id}/decisions/{case_id}/options/pareto")
def get_pareto_summary_endpoint(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """Return stored Pareto summary without recomputing."""
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Decision Case not found"}, status_code=404)

    from packages.decisions.services.pareto_service import get_pareto_summary
    return JSONResponse(get_pareto_summary(db, case_id))


@router.get("/{project_id}/decisions/{case_id}/options")
def list_options(
    request: Request,
    project_id: int,
    case_id: int,
    include_rejected: bool = False,
    db: Session = Depends(get_db),
):
    """List all options for a case."""
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Decision Case not found"}, status_code=404)

    from packages.decisions.services.option_generator_service import (
        get_options_for_case, summarise_option
    )
    options = get_options_for_case(db, case_id, include_rejected=include_rejected)
    return JSONResponse({"items": [summarise_option(o) for o in options]})


@router.post("/{project_id}/decisions/{case_id}/options/{option_id}/select")
def select_option(
    request: Request,
    project_id: int,
    case_id: int,
    option_id: int,
    db: Session = Depends(get_db),
):
    """
    Propose an option. The case stays at options_ready and the other options stay open: only POST /validate, at the
    authority level of the triage, makes the decision.
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)

    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Decision Case not found"}, status_code=404)

    from core.models import DecisionOption
    option = db.query(DecisionOption).filter(
        DecisionOption.id == option_id,
        DecisionOption.case_id == case_id,
    ).first()
    if not option:
        return JSONResponse({"error": "Option not found"}, status_code=404)
    from packages.decisions.services.selection_service import (
        blocker_messages,
        signature_blockers,
    )
    from packages.decisions.services.selection_service import select_option as choose
    try:
        choose(db, case, option, user.id)
    except ValueError as e:
        db.rollback()
        return JSONResponse({"error": str(e)}, status_code=409)
    log_action(db, user, "updated", f"Option #{option_id} proposed for Case #{case_id}",
               entity_type="decision_case", entity_id=str(case_id), project_id=project_id)
    db.commit()
    return JSONResponse({
        "option_id": option_id, "selected": True, "case_status": case.status,
        "authority_level": case.impact_triage.authority_level if case.impact_triage else None,
        "to_do_before_signature": blocker_messages(signature_blockers(db, case, option)),
    })
