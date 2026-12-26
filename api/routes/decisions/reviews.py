from core.timeutil import utcnow
from core.models import CadencedReview
import logging

from fastapi import Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from core.auth import log_action
from core.database import get_db
from core.errors import internal_error_ref
from core.ai_json import safe_json_field

logger = logging.getLogger("strada.decisions")

from api.routes.decisions._shared import (
    router,
    _auth, _require_case, _can_write,
    _serialize_tree, _serialize_brief, _serialize_triage,
)

# ═══════════════════════════════════════════════════════════════════════════════
# WP11 — Cadenced Review & ExCom Decision Pack endpoints
# ═══════════════════════════════════════════════════════════════════════════════

def _can_run_reviews(db, user, project_id: int) -> bool:
    """Admins and analysts, and a designated CDO whatever their role."""
    from core.auth import is_project_cdo
    return _can_write(db, user, project_id) or is_project_cdo(db, user, project_id)


@router.get("/{project_id}/reviews")
def list_reviews_endpoint(
    request: Request, project_id: int,
    db: Session = Depends(get_db),
):
    """List all cadenced reviews for a project."""
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    from packages.decisions.services.cadenced_review_service import list_reviews
    return JSONResponse({"items": list_reviews(db, project_id)})


@router.post("/{project_id}/reviews")
async def create_review_endpoint(
    request: Request, project_id: int,
    db: Session = Depends(get_db),
):
    """
    Create a new CadencedReview.

    Required body: review_label (str)
    Optional: frequency, period_start, period_end, review_date,
              executive_notes, agenda_items
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if not _can_run_reviews(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)

    body = await request.json()
    try:
        from packages.decisions.services.cadenced_review_service import (
            create_review, serialise_review
        )
        review = create_review(db, project_id, user.id, body)
        db.commit()
        return JSONResponse(serialise_review(review), status_code=201)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)


@router.get("/{project_id}/reviews/{review_id}")
def get_review_endpoint(
    request: Request, project_id: int, review_id: int,
    db: Session = Depends(get_db),
):
    """Return a single CadencedReview."""
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    from core.models import CadencedReview
    from packages.decisions.services.cadenced_review_service import serialise_review
    review = db.query(CadencedReview).filter(
        CadencedReview.id == review_id,
        CadencedReview.project_id == project_id,
    ).first()
    if not review:
        return JSONResponse({"error": "Review not found"}, status_code=404)
    return JSONResponse(serialise_review(review))


@router.post("/{project_id}/reviews/{review_id}/snapshot")
def build_snapshot_endpoint(
    request: Request, project_id: int, review_id: int,
    db: Session = Depends(get_db),
):
    """
    Take a portfolio snapshot for a CadencedReview.
    Reads current DC state, ExCom payload, and decision cases.
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if not _can_run_reviews(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)

    try:
        from packages.decisions.services.cadenced_review_service import (
            build_snapshot, serialise_review
        )
        review = build_snapshot(db, review_id, user.id)
        db.commit()
        return JSONResponse(serialise_review(review))
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    except Exception as e:
        logger.error("Snapshot build failed for review #%d: %s", review_id, e)
        db.rollback()
        return JSONResponse({"error": f"Snapshot failed: {internal_error_ref(e)}"}, status_code=500)


@router.get("/{project_id}/reviews/{review_id}/decision-pack")
def get_decision_pack_endpoint(
    request: Request, project_id: int, review_id: int,
    db: Session = Depends(get_db),
):
    """
    Return the ExCom Decision Pack for a CadencedReview.
    Contains: portfolio summary, critical cases, trade-offs, budget,
    reversibility flags, no-option cases, recommendation summary.
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    try:
        from packages.decisions.services.cadenced_review_service import get_decision_pack
        pack = get_decision_pack(db, review_id)
        return JSONResponse(pack)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=404)


@router.post("/{project_id}/reviews/{review_id}/publish")
async def publish_review_endpoint(
    request: Request, project_id: int, review_id: int,
    db: Session = Depends(get_db),
):
    """
    Advance a review status.
    Body: {"status": "published" | "presented" | "closed"}
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if not _can_run_reviews(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)

    body = await request.json()
    new_status = (body.get("status") or "published").strip()
    try:
        from packages.decisions.services.cadenced_review_service import (
            publish_review, serialise_review
        )
        review = publish_review(db, review_id, user.id, new_status)
        db.commit()

        log_action(db, user, "updated",
                   f"CadencedReview #{review_id} → {new_status}",
                   entity_type="cadenced_review", entity_id=str(review_id),
                   project_id=project_id)
        db.commit()

        return JSONResponse(serialise_review(review))
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)


# ═══════════════════════════════════════════════════════════════════════════════
# WP12 — Platform Hardening & Explainability
# ═══════════════════════════════════════════════════════════════════════════════

# ── WP12a: Traceability graph endpoints ───────────────────────────────────────

@router.get("/{project_id}/decisions/{case_id}/trace/forward")
def trace_forward(
    request: Request, project_id: int, case_id: int,
    db: Session = Depends(get_db),
):
    """Forward traceability: Case → Options → Validations → Projection → Drift."""
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Not found"}, status_code=404)
    try:
        from packages.decisions.services.traceability_service import get_forward_chain
        return JSONResponse(get_forward_chain(db, case_id))
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=404)


@router.get("/{project_id}/decisions/{case_id}/trace/reverse")
def trace_reverse(
    request: Request, project_id: int, case_id: int,
    db: Session = Depends(get_db),
):
    """Reverse traceability: Case ← Signal ← Passages ← Documents."""
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Not found"}, status_code=404)
    try:
        from packages.decisions.services.traceability_service import get_reverse_chain
        return JSONResponse(get_reverse_chain(db, case_id))
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=404)


@router.get("/{project_id}/decisions/{case_id}/trace")
def trace_full(
    request: Request, project_id: int, case_id: int,
    db: Session = Depends(get_db),
):
    """Full bidirectional traceability graph for a Decision Case."""
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Not found"}, status_code=404)
    try:
        from packages.decisions.services.traceability_service import get_full_chain
        return JSONResponse(get_full_chain(db, case_id))
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=404)


@router.get("/{project_id}/decisions/{case_id}/impact-triage/auto")
def preview_auto_triage(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """
    Preview the automatically computed ImpactTriage WITHOUT writing to the database.

    Use this to show the analyst what would be computed from STRADA data before
    they confirm and apply it.

    Returns AutoTriageResult with full evidence chain per field.

    Response includes:
      - Computed values for all 5 triage fields
      - confidence: 'high' | 'medium' | 'low'
      - evidence: {field_name: [source strings]}
      - analyst_confirmation_required: fields needing explicit confirmation
      - regulatory_suggestion_score: raw score (0-4) behind has_regulatory_implication

    This endpoint is READ-ONLY. To write the triage, call POST /impact-triage/auto.
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Decision Case not found"}, status_code=404)

    try:
        from packages.decisions.services.auto_triage_service import compute_auto_triage
        result = compute_auto_triage(db, case_id)
        return JSONResponse({
            "mode":       "preview",
            "case_id":    case_id,
            "auto_triage": result.to_dict(),
        })
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=404)
    except Exception as e:
        logger.error("Auto triage preview failed for case #%d: %s", case_id, e)
        return JSONResponse({"error": f"Computation failed: {internal_error_ref(e)}"}, status_code=500)


@router.post("/{project_id}/decisions/{case_id}/impact-triage/auto")
async def apply_auto_triage_endpoint(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """
    Compute and APPLY an ImpactTriage automatically from STRADA data.

    Reads DCStateIndicator, CausalTree, Signal, SignalTension, ProjectEdge
    to derive triage fields without manual input.

    Body fields (all optional):
      confirm_regulatory  bool | null
          null     → use the heuristic suggestion (flagged as unconfirmed)
          true     → analyst explicitly confirms regulatory implication
          false    → analyst explicitly denies regulatory implication

      overrides  dict | null
          Optional field-level overrides applied AFTER auto computation.
          Accepted keys: affected_capabilities_count, cascade_depth,
                         has_budget_consequence, has_roadmap_impact,
                         reversibility_flag
          Example: {"cascade_depth": 4, "has_budget_consequence": true}

    The auto-computed values are written to ImpactTriage with:
      - Full justification referencing STRADA data sources
      - analyst_override=True if any override or confirm_regulatory was supplied
      - A complete evidence dict in the justification text

    Idempotent: if an ImpactTriage already exists, it is overwritten.

    Response: the written ImpactTriage dict + the AutoTriageResult for audit.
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
    try:
        body = await request.json()
    except Exception as _e:
        logger.debug("reviews: JSON body parse failed (optional): %s", _e)

    confirm_regulatory = body.get("confirm_regulatory")  # None, True, or False
    overrides = body.get("overrides")  # dict or None

    # Validate confirm_regulatory type
    if confirm_regulatory is not None and not isinstance(confirm_regulatory, bool):
        return JSONResponse(
            {"error": "'confirm_regulatory' must be true, false, or null"},
            status_code=400,
        )

    # Validate overrides keys
    _valid_override_keys = {
        "affected_capabilities_count",
        "cascade_depth",
        "has_budget_consequence",
        "has_roadmap_impact",
        "reversibility_flag",
    }
    if overrides:
        if not isinstance(overrides, dict):
            return JSONResponse({"error": "'overrides' must be a dict"}, status_code=400)
        unknown = set(overrides.keys()) - _valid_override_keys
        if unknown:
            return JSONResponse(
                {"error": f"Unknown override keys: {sorted(unknown)}. "
                          f"Allowed: {sorted(_valid_override_keys)}"},
                status_code=400,
            )

    try:
        from packages.decisions.services.auto_triage_service import (
            apply_answers,
            compute_auto_triage,
        )

        # Compute preview first (for response)
        preview = compute_auto_triage(db, case_id)

        # Apply + write
        answers = dict(overrides or {})
        if confirm_regulatory is not None:
            answers["has_regulatory_implication"] = confirm_regulatory
        triage = apply_answers(db, case, user, answers)

        # Sync authority level into brief if unfrozen
        if case.brief and case.brief.status != "frozen":
            try:
                import json as _json
                sections = safe_json_field(case.brief.sections, default={}) if case.brief.sections else {}
                sections["authority_level"] = triage.authority_level
                case.brief.sections  = _json.dumps(sections, ensure_ascii=False)
                case.brief.updated_at = utcnow()
            except Exception as _e:
                logger.warning("reviews: brief sections update failed case=%s: %s", case_id, _e)

        log_action(
            db, user, "created",
            f"AutoTriage applied to Case #{case_id}: {triage.authority_level} "
            f"(confidence={preview.confidence})",
            entity_type="impact_triage", entity_id=str(case_id),
            project_id=project_id,
        )
        db.commit()

        return JSONResponse(
            {
                "triage":     _serialize_triage(triage),
                "auto_triage": preview.to_dict(),
                "applied":    True,
            },
            status_code=201,
        )

    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=404)
    except Exception as e:
        logger.error("Auto triage apply failed for case #%d: %s", case_id, e)
        db.rollback()
        return JSONResponse({"error": f"Auto triage failed: {internal_error_ref(e)}"}, status_code=500)


# ═══════════════════════════════════════════════════════════════════════════════
# Improvement 1 — Auto Causal Tree endpoints
# ═══════════════════════════════════════════════════════════════════════════════

@router.get("/{project_id}/decisions/{case_id}/causal-tree/auto-preview")
def causal_tree_auto_preview(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """
    Preview what auto-build would create WITHOUT writing to the database.

    Returns a BuildPreview showing:
      - source_signal        signal that will be the root node
      - primary_dc           primary DC anchor identified
      - active_tensions      tensions on that DC that will become nodes
      - cascade_dcs          DCs reachable via ICT matrix (significant impact)
      - budget_constraints   DCs with degraded budget state → constraint nodes
      - roadmap_constraints  DCs with delayed/on_hold roadmap → resource_change nodes
      - estimated_nodes      total nodes that would be created
      - estimated_edges      total edges that would be created
      - warnings             data gaps or missing artefacts

    This endpoint is READ-ONLY. Call POST /causal-tree/auto-build to write.
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Decision Case not found"}, status_code=404)

    try:
        from packages.decisions.services.causal_tree_builder_service import preview_build
        preview = preview_build(db, case_id)
        return JSONResponse({"mode": "preview", "case_id": case_id, **preview.to_dict()})
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=404)
    except Exception as e:
        logger.error("Causal tree preview failed for case #%d: %s", case_id, e)
        return JSONResponse({"error": f"Preview failed: {internal_error_ref(e)}"}, status_code=500)


@router.post("/{project_id}/decisions/{case_id}/causal-tree/auto-build")
async def causal_tree_auto_build(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """
    Auto-build a CausalTree from STRADA artefacts and write it to the database.

    Reads: Signal (root node), SignalTension (tension nodes), DCStateIndicator
    (constraint/resource_change nodes), ProjectEdge ICT matrix (cascade DC nodes).

    The 5 build steps:
      1. Root node   — signal (with is_root_cause=True) or event from case title
      2. Primary DC  — capability_impact node from signal.dc_anchor_id
      3. Tensions    — active SignalTensions on the primary DC → amplifies edges
      4. Cascade DCs — DCs with significant ICT impact from primary DC → causes edges
      5. Constraints — budget/roadmap indicators → constraint/resource_change nodes

    Body fields (all optional):
      force  bool (default false)
          false → returns 409 if a non-empty tree already exists
          true  → archives the current tree and creates a new auto-built version

    Response:
      tree_id, tree_version, nodes_created, edges_created, steps, warnings
      + the CausalTree JSON (nodes + edges)

    The resulting tree is auto_generated=True and fully editable.
    The analyst can add/edit/delete nodes and edges as usual.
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
    try:
        body = await request.json()
    except Exception as _e:
        logger.debug("reviews: JSON body parse failed: %s", _e)

    force = bool(body.get("force", False))

    try:
        from packages.decisions.services.causal_tree_builder_service import (
            build_causal_tree,
        )
        result = build_causal_tree(db, case_id, user.id, force=force)

        log_action(
            db, user, "created",
            f"CausalTree v{result.tree.version} auto-built for Case #{case_id}: "
            f"{result.nodes_created} nodes, {result.edges_created} edges",
            entity_type="causal_tree", entity_id=str(result.tree.id),
            project_id=project_id,
        )
        db.commit()

        return JSONResponse(
            {
                **result.to_dict(),
                "tree": _serialize_tree(result.tree),
            },
            status_code=201,
        )

    except ValueError as e:
        # Includes the "non-empty tree exists, use force=True" message
        return JSONResponse({"error": str(e)}, status_code=409)
    except Exception as e:
        logger.error("Causal tree auto-build failed for case #%d: %s", case_id, e)
        db.rollback()
        return JSONResponse({"error": f"Auto-build failed: {internal_error_ref(e)}"}, status_code=500)


# ═══════════════════════════════════════════════════════════════════════════════
# Improvement 5 — Signal readiness scoring endpoints
# ═══════════════════════════════════════════════════════════════════════════════

@router.get("/{project_id}/signals/{signal_id}/case-readiness")
def get_signal_case_readiness(
    request: Request,
    project_id: int,
    signal_id: int,
    db: Session = Depends(get_db),
):
    """
    Compute the case-readiness score for a single signal.

    Returns score, level, contributions (point breakdown), and whether
    an active decision case already exists.
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    try:
        from packages.decisions.services.signal_scoring_service import score_signal
        result = score_signal(db, signal_id, project_id)
        return JSONResponse(result.to_dict())
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=404)
    except Exception as e:
        return JSONResponse({"error": internal_error_ref(e)}, status_code=500)


# ═══════════════════════════════════════════════════════════════════════════════
# Improvement 4 — Eligibility Rule Engine endpoints
# ═══════════════════════════════════════════════════════════════════════════════

@router.get("/{project_id}/decisions/{case_id}/options/{option_id}/eligibility/preview")
def preview_option_eligibility(
    request: Request,
    project_id: int,
    case_id: int,
    option_id: int,
    db: Session = Depends(get_db),
):
    """
    Evaluate project eligibility rules against an option WITHOUT writing.

    Returns EligibilityEvalResult with:
      flags            — {criterion: bool} computed from rules
      evidence         — {criterion: [rule_ids that triggered]}
      rules_applied    — total rules evaluated
      rules_triggered  — rules that changed a flag
      suggested_result — 'passed' | 'eliminated'
      notes            — human-readable rule explanations

    Call POST /eligibility/apply to write the result.
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    try:
        from packages.decisions.services.eligibility_rule_engine import evaluate_option
        result = evaluate_option(db, option_id, project_id)
        return JSONResponse({"mode": "preview", **result.to_dict()})
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=404)
    except Exception as e:
        return JSONResponse({"error": internal_error_ref(e)}, status_code=500)


@router.post("/{project_id}/decisions/{case_id}/options/{option_id}/eligibility/apply")
async def apply_option_eligibility(
    request: Request,
    project_id: int,
    case_id: int,
    option_id: int,
    db: Session = Depends(get_db),
):
    """
    Apply project eligibility rules to an option and write EligibilityCheck.

    Body fields (all optional):
      overrides  dict {criterion: bool}
          Analyst overrides applied AFTER rule evaluation.
          Example: {"compliance_ok": true}

    Returns the written EligibilityCheck + the EligibilityEvalResult for audit.
    Idempotent: overwrites an existing check.
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)

    body = {}
    try:
        body = await request.json()
    except Exception as _e:
        logger.debug("reviews: JSON body parse failed: %s", _e)

    overrides = body.get("overrides") if isinstance(body, dict) else None
    if overrides is not None and not isinstance(overrides, dict):
        return JSONResponse({"error": "'overrides' must be an object"}, status_code=400)

    try:
        from packages.decisions.services.eligibility_rule_engine import (
            evaluate_option,
            apply_rules_to_option,
        )
        preview = evaluate_option(db, option_id, project_id)
        check   = apply_rules_to_option(db, option_id, project_id, user.id,
                                        analyst_overrides=overrides)

        log_action(db, user, "created",
                   f"Eligibility rules applied to option #{option_id}: {check.result}",
                   entity_type="eligibility_check", entity_id=str(option_id),
                   project_id=project_id)
        db.commit()

        return JSONResponse({
            "eligibility": {
                "option_id":           check.option_id,
                "result":              check.result,
                "compliance_ok":       check.compliance_ok,
                "risk_tolerance_ok":   check.risk_tolerance_ok,
                "policy_compatibility_ok": check.policy_compatibility_ok,
                "strategic_criticality_ok": check.strategic_criticality_ok,
                "elimination_reason":  check.elimination_reason,
            },
            "eval": preview.to_dict(),
            "applied": True,
        }, status_code=201)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=404)
    except Exception as e:
        db.rollback()
        return JSONResponse({"error": internal_error_ref(e)}, status_code=500)


# ═══════════════════════════════════════════════════════════════════════════════
# Improvements 3 & 6 — LLM Narrative endpoints
# ═══════════════════════════════════════════════════════════════════════════════

@router.post("/{project_id}/decisions/{case_id}/brief/generate-with-ai")
def generate_brief_ai(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """
    Generate a Decision Brief using the configured LLM backend.

    Assembles full case context (signal, DC state indicators, causal tree,
    impact triage, active tension) and prompts the LLM to produce structured
    brief sections: context, causal_tree_summary, constraints,
    authority_level, recommendation_status.

    Requirements:
      - LLM backend must be configured (anthropic API key or Ollama)
      - Case must exist and not have a frozen brief

    The brief is written with:
      - status='draft' — analyst must review before validation
      - analyst_notes prefixed with [AI-GENERATED ...] timestamp
      - Frozen briefs are protected — 409 if already validated

    Returns the written DecisionBrief.
    Falls back gracefully if LLM returns non-JSON.
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)

    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Decision Case not found"}, status_code=404)

    try:
        from packages.decisions.services.llm_narrative_service import generate_brief_with_llm

        brief = generate_brief_with_llm(db, case_id=case_id, user_id=user.id)

        log_action(db, user, "created",
                   f"AI brief generated for Case #{case_id}",
                   entity_type="decision_brief", entity_id=str(case_id),
                   project_id=project_id)
        db.commit()
        db.refresh(brief)

        return JSONResponse(_serialize_brief(brief), status_code=201)

    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=409)
    except RuntimeError as e:
        # LLM failure — return 503 with clear message
        return JSONResponse({
            "error": str(e),
            "hint": "Check Admin → Settings to verify the LLM backend is configured."
        }, status_code=503)
    except Exception as e:
        logger.error("AI brief generation failed for case #%d: %s", case_id, e)
        db.rollback()
        return JSONResponse({"error": f"Generation failed: {internal_error_ref(e)}"}, status_code=500)


@router.post("/{project_id}/reviews/{review_id}/generate-narrative")
async def generate_review_narrative(
    request: Request,
    project_id: int,
    review_id: int,
    db: Session = Depends(get_db),
):
    """
    Generate an ExCom executive narrative for a CadencedReview using LLM.

    Assembles the full Decision Pack and prompts the LLM to produce a
    3-5 sentence strategic summary suitable for board presentation.

    Body fields (all optional):
      save  bool (default true)
          true  → writes narrative to review.executive_notes and returns it
          false → returns narrative without writing (preview mode)

    Returns:
      {"narrative": "...", "saved": bool, "review_id": int}
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if not _can_run_reviews(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)

    body = {}
    try:
        body = await request.json()
    except Exception as _e:
        logger.debug("reviews: JSON body parse failed: %s", _e)
    save = bool(body.get("save", True))

    try:
        from packages.decisions.services.llm_narrative_service import generate_excom_narrative

        narrative = generate_excom_narrative(db, review_id=review_id, user_id=user.id)

        saved = False
        if save:
            review = db.query(CadencedReview).filter(
                CadencedReview.id == review_id,
                CadencedReview.project_id == project_id,
            ).first()
            if review:
                review.executive_notes = narrative
                review.updated_at      = utcnow()
                log_action(db, user, "updated",
                           f"AI narrative saved for review #{review_id}",
                           entity_type="cadenced_review", entity_id=str(review_id),
                           project_id=project_id)
                db.commit()
                saved = True

        return JSONResponse({
            "narrative":  narrative,
            "saved":      saved,
            "review_id":  review_id,
            "word_count": len(narrative.split()),
        })

    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=404)
    except RuntimeError as e:
        return JSONResponse({
            "error": str(e),
            "hint": "Check Admin → Settings to verify the LLM backend is configured."
        }, status_code=503)
    except Exception as e:
        logger.error("ExCom narrative generation failed for review #%d: %s", review_id, e)
        return JSONResponse({"error": internal_error_ref(e)}, status_code=500)


# ══════════════════════════════════════════════════════════════════════════════
# WP11 — Decision Pack PDF / PPTX Export
# ══════════════════════════════════════════════════════════════════════════════

@router.get("/{project_id}/reviews/{review_id}/export/pdf")
def export_decision_pack_pdf(
    request: Request,
    project_id: int,
    review_id: int,
    db: Session = Depends(get_db),
):
    """Download the Decision Pack for a CadencedReview as PDF."""
    from fastapi.responses import Response as _Resp
    from core.models import CadencedReview, Project

    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Analyst role required"}, status_code=403)

    review = db.query(CadencedReview).filter(
        CadencedReview.id == review_id,
        CadencedReview.project_id == project_id,
    ).first()
    if not review:
        return JSONResponse({"error": "Review not found"}, status_code=404)
    if not review.portfolio_snapshot:
        return JSONResponse({"error": "No snapshot — take a portfolio snapshot first"}, status_code=400)

    project = db.query(Project).filter(Project.id == project_id).first()
    project_name = project.name if project else ""

    from packages.decisions.services.cadenced_review_service import get_decision_pack
    from packages.decisions.services.decision_pdf_service import generate_decision_pack_pdf

    pack = get_decision_pack(db, review_id)
    pdf_bytes = generate_decision_pack_pdf(pack, project_name)

    safe = "".join(c if c.isalnum() or c in "-_ " else "_"
                   for c in (review.review_label or "pack")).strip()[:40]
    return _Resp(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="STRADA_DecisionPack_{safe}.pdf"'},
    )


@router.get("/{project_id}/reviews/{review_id}/export/pptx")
def export_decision_pack_pptx(
    request: Request,
    project_id: int,
    review_id: int,
    db: Session = Depends(get_db),
):
    """Download the Decision Pack for a CadencedReview as PPTX."""
    from fastapi.responses import Response as _Resp
    from core.models import CadencedReview, Project

    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Analyst role required"}, status_code=403)

    review = db.query(CadencedReview).filter(
        CadencedReview.id == review_id,
        CadencedReview.project_id == project_id,
    ).first()
    if not review:
        return JSONResponse({"error": "Review not found"}, status_code=404)
    if not review.portfolio_snapshot:
        return JSONResponse({"error": "No snapshot — take a portfolio snapshot first"}, status_code=400)

    project = db.query(Project).filter(Project.id == project_id).first()
    project_name = project.name if project else ""

    from packages.decisions.services.cadenced_review_service import get_decision_pack
    from packages.decisions.services.decision_pptx_service import generate_decision_pack_pptx

    pack = get_decision_pack(db, review_id)
    pptx_bytes = generate_decision_pack_pptx(pack, project_name)

    safe = "".join(c if c.isalnum() or c in "-_ " else "_"
                   for c in (review.review_label or "pack")).strip()[:40]
    return _Resp(
        content=pptx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
        headers={"Content-Disposition": f'attachment; filename="STRADA_DecisionPack_{safe}.pptx"'},
    )


