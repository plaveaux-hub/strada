from core.timeutil import utcnow
from core.models import DecisionOption
import logging
from datetime import datetime
from typing import List, Optional

from fastapi import Body, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from core.api_helpers import body_int
from core.auth import log_action
from core.database import get_db
from core.models import (
    DecisionCase,
    CausalTree,
    DECISION_CASE_STATES,
    DECISION_TRIGGER_TYPES,
    DECISION_SEVERITY_LEVELS,
)
from core.errors import internal_error_ref

logger = logging.getLogger("strada.decisions")

from api.routes.decisions._shared import (
    router,
    _auth, _require_project, _require_case, _can_write,
    _serialize_case, VALID_TRANSITIONS,
)

# ═══════════════════════════════════════════════════════════════════════════════
# Decision Cases
# ═══════════════════════════════════════════════════════════════════════════════

@router.get("/{project_id}/decisions")
def list_cases(
    request: Request,
    project_id: int,
    severity: Optional[str] = None,
    owner_id: Optional[int] = None,
    signal_id: Optional[int]  = None,
    tension_id: Optional[int] = None,
    trigger_type: Optional[str] = None,
    limit: int  = 50,
    offset: int = 0,
    db: Session = Depends(get_db),
):
    """
    List Decision Cases for a project.

    Filters (all optional, combinable):
      status        — one or multiple of DECISION_CASE_STATES (repeat param for multi)
      severity      — low | medium | high | critical
      owner_id      — filter by assigned owner
      signal_id     — cases spawned from this signal
      tension_id    — cases spawned from this tension
      trigger_type  — continuous | cadenced | manual
      limit/offset  — pagination (default limit=50)
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    if not _require_project(db, project_id):
        return JSONResponse({"error": "Project not found"}, status_code=404)

    # Support multi-value status filter: ?status=options_ready&status=validated
    statuses: List[str] = request.query_params.getlist("status")

    q = db.query(DecisionCase).filter(DecisionCase.project_id == project_id)

    if statuses:
        invalid = [s for s in statuses if s not in DECISION_CASE_STATES]
        if invalid:
            return JSONResponse({"error": f"Invalid status value(s): {invalid}"}, status_code=400)
        if len(statuses) == 1:
            q = q.filter(DecisionCase.status == statuses[0])
        else:
            q = q.filter(DecisionCase.status.in_(statuses))
    if severity:
        q = q.filter(DecisionCase.severity == severity)
    if owner_id:
        q = q.filter(DecisionCase.owner_id == owner_id)
    if signal_id:
        q = q.filter(DecisionCase.signal_id == signal_id)
    if tension_id:
        q = q.filter(DecisionCase.tension_id == tension_id)
    if trigger_type:
        if trigger_type not in DECISION_TRIGGER_TYPES:
            return JSONResponse({"error": f"Invalid trigger_type '{trigger_type}'"}, status_code=400)
        q = q.filter(DecisionCase.trigger_type == trigger_type)

    total = q.count()
    cases = q.order_by(DecisionCase.created_at.desc()).offset(offset).limit(limit).all()

    return JSONResponse({
        "total":  total,
        "offset": offset,
        "limit":  limit,
        "items":  [_serialize_case(c) for c in cases],
    })


@router.post("/{project_id}/decisions")
async def create_case(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """
    Create a new Decision Case.

    Required body fields:
      title         (str)

    Optional body fields:
      trigger_type  continuous | cadenced | manual  (default: continuous)
      severity      low | medium | high | critical
      impact_scope  (str)
      description   (str)
      owner_id      (int)
      signal_id     (int) — link to a validated Signal
      tension_id    (int) — link to an active SignalTension
      collection_run_id (int)

    A signal cannot have more than one active (non-abandoned, non-closed)
    Decision Case.  The endpoint returns 409 if this invariant would be violated.
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)

    if not _require_project(db, project_id):
        return JSONResponse({"error": "Project not found"}, status_code=404)

    body = await request.json()
    title = (body.get("title") or "").strip()
    if not title:
        return JSONResponse({"error": "title is required"}, status_code=400)

    trigger_type = body.get("trigger_type", "continuous")
    if trigger_type not in DECISION_TRIGGER_TYPES:
        return JSONResponse({"error": f"Invalid trigger_type '{trigger_type}'"}, status_code=400)

    severity = body.get("severity")
    if severity and severity not in DECISION_SEVERITY_LEVELS:
        return JSONResponse({"error": f"Invalid severity '{severity}'"}, status_code=400)

    signal_id  = body.get("signal_id")
    tension_id = body.get("tension_id")

    # Guard: one active case per signal
    if signal_id:
        existing = (
            db.query(DecisionCase)
            .filter(
                DecisionCase.signal_id  == signal_id,
                DecisionCase.project_id == project_id,
                DecisionCase.status.notin_(["closed", "abandoned"]),
            )
            .first()
        )
        if existing:
            return JSONResponse(
                {"error": f"Signal #{signal_id} already has an active Decision Case (#{existing.id})"},
                status_code=409,
            )

    case = DecisionCase(
        project_id        = project_id,
        collection_run_id = body.get("collection_run_id"),
        signal_id         = signal_id,
        tension_id        = tension_id,
        trigger_type      = trigger_type,
        severity          = severity,
        impact_scope      = (body.get("impact_scope") or "").strip() or None,
        title             = title,
        description       = (body.get("description") or "").strip() or None,
        owner_id          = body.get("owner_id") or user.id,
        status            = "draft",
        tenant_id         = getattr(user, "tenant_id", "default") or "default",
        created_by        = user.id,
        created_at        = utcnow(),
        updated_at        = utcnow(),
    )
    db.add(case)
    db.flush()

    # Auto-create an empty CausalTree v1 (auto_generated=True)
    tree = CausalTree(
        case_id        = case.id,
        version        = 1,
        is_current     = True,
        auto_generated = True,
        created_by     = user.id,
        created_at     = utcnow(),
    )
    db.add(tree)

    log_action(
        db, user, "created",
        f"Decision Case '{title}' created (trigger: {trigger_type})",
        entity_type="decision_case", entity_id=str(case.id), project_id=project_id,
    )
    db.commit()
    db.refresh(case)

    # T2 — notify RE stakeholders for this decision case
    try:
        from packages.notifications.services.re_stakeholder_service import (
            trigger_t2_decision_case, _get_re_nodes_for_case,
        )
        re_ids = _get_re_nodes_for_case(db, case_id=case.id, project_id=project_id)
        if re_ids:
            trigger_t2_decision_case(
                db, project_id=project_id, case_id=case.id,
                case_title=title, re_node_ids=re_ids,
            )
            db.commit()
    except Exception as _t2_exc:
        logger.warning("re_stakeholder T2 failed for case %d: %s", case.id, _t2_exc)

    # Conflict detection (P1)
    try:
        from packages.decisions.services.conflict_service import detect_conflicts
        with db.begin_nested():                 # a failed detection must not abort the case on PostgreSQL
            conflict_ids = detect_conflicts(db, project_id=project_id, case_id=case.id)
        if conflict_ids:
            db.commit()
            logger.info(
                "conflict_service: %d conflict(s) detected for case %d",
                len(conflict_ids), case.id,
            )
    except Exception as _conf_exc:
        logger.warning("conflict detection failed for case %d: %s", case.id, _conf_exc)

    logger.info("Decision Case #%d created in project %d by user %d", case.id, project_id, user.id)
    return JSONResponse(_serialize_case(case), status_code=201)


@router.get("/{project_id}/decisions/pending-validations")
def pending_validations_endpoint(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """Return cases awaiting validation by the current user."""
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    from packages.decisions.services.validation_service import get_pending_validations
    return JSONResponse({
        "items": get_pending_validations(db, project_id, user)
    })


# ═══════════════════════════════════════════════════════════════════════════════
# WP10 — Consequence Projection & Drift Monitoring endpoints
# ═══════════════════════════════════════════════════════════════════════════════

@router.get("/{project_id}/decisions/artefact-consumption")
def artefact_consumption_report(
    request: Request, project_id: int,
    db: Session = Depends(get_db),
):
    """
    Artefact consumption report — signals vs tensions vs cases consumption rates.
    Also returns per-case trace status for the quality dashboard.
    Answers: 'which artefacts were produced but never consumed by a decision?'
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    from packages.decisions.services.traceability_service import get_artefact_consumption_report
    from core.models import (
        DecisionCase, DecisionOption, ConsequenceProjection, DriftEvent,
    )

    report = get_artefact_consumption_report(db, project_id)

    # Enrich with per-case trace status for the quality dashboard chain view
    all_cases = (
        db.query(DecisionCase)
        .filter(
            DecisionCase.project_id == project_id,
        )
        .order_by(DecisionCase.created_at.desc())
        .limit(100)
        .all()
    )
    case_ids = [c.id for c in all_cases]

    # Options count per case
    from sqlalchemy import func
    opt_counts = dict(
        db.query(DecisionOption.case_id, func.count(DecisionOption.id))
        .filter(
            DecisionOption.case_id.in_(case_ids),
            DecisionOption.status.notin_(["rejected", "no_option"]),
        )
        .group_by(DecisionOption.case_id)
        .all()
    )
    # Cases with projection
    proj_case_ids = {
        r[0] for r in
        db.query(ConsequenceProjection.case_id)
        .filter(ConsequenceProjection.case_id.in_(case_ids))
        .all()
    }
    # Drift count per case
    drift_counts = dict(
        db.query(DriftEvent.case_id, func.count(DriftEvent.id))
        .filter(DriftEvent.case_id.in_(case_ids))
        .group_by(DriftEvent.case_id)
        .all()
    )

    report["cases"] = {
        **report.get("cases", {}),
    }
    report["cases_list"] = [
        {
            "case_id":        c.id,
            "title":          c.title,
            "status":         c.status,
            "has_signal":     c.signal_id is not None,
            "options_count":  opt_counts.get(c.id, 0),
            "is_validated":   c.status in ("validated", "executing", "monitoring", "closed"),
            "has_projection": c.id in proj_case_ids,
            "drift_count":    drift_counts.get(c.id, 0),
        }
        for c in all_cases
    ]

    return JSONResponse(report)


# ── WP12b: Admin EUF threshold console ────────────────────────────────────────

# All configurable DOM-DL keys with their defaults and descriptions
_DOM_DL_SETTINGS: dict[str, dict] = {
    "dom_dl.euf.usability.threshold": {
        "default": "0.45", "type": "float", "range": [0.0, 1.0],
        "label": "Usability threshold",
        "description": "Minimum usability score for an option to pass the EUF filter.",
    },
    "dom_dl.euf.feasibility.threshold": {
        "default": "0.45", "type": "float", "range": [0.0, 1.0],
        "label": "Feasibility threshold",
        "description": "Minimum feasibility score for an option to be considered viable.",
    },
    "dom_dl.euf.reversibility.sensitivity": {
        "default": "0.50", "type": "float", "range": [0.0, 1.0],
        "label": "Reversibility sensitivity",
        "description": "Weight of ImpactTriage.reversibility_flag in the reversibility score (vs template flags).",
    },
    "dom_dl.pareto.usability_weight": {
        "default": "0.40", "type": "float", "range": [0.0, 1.0],
        "label": "Pareto usability weight",
        "description": "Weight of Usability axis in the Delta of Perfection distance.",
    },
    "dom_dl.pareto.feasibility_weight": {
        "default": "0.40", "type": "float", "range": [0.0, 1.0],
        "label": "Pareto feasibility weight",
        "description": "Weight of Feasibility axis in the Delta of Perfection distance.",
    },
    "dom_dl.pareto.reversibility_weight": {
        "default": "0.20", "type": "float", "range": [0.0, 1.0],
        "label": "Pareto reversibility weight",
        "description": "Weight of Reversibility axis in the Delta of Perfection distance.",
    },
    "dom_dl.pareto.reversibility_min": {
        "default": "0.30", "type": "float", "range": [0.0, 1.0],
        "label": "Pareto reversibility minimum",
        "description": "Minimum reversibility score for satisficing threshold check.",
    },
    **{f"dom_dl.euf.sufficiency.{c}": {
        "default": "0.00", "type": "float", "range": [0.0, 1.0],
        "label": f"Sufficiency — {c.replace('_', ' ')}",
        "description": "Threshold of its own for this criterion; 0 = only the threshold of the dimension counts.",
    } for c in ("reusability", "governability", "cost_value_ratio", "feature_unlock_potential", "dependencies_bound",
                "data_prerequisites_met", "skill_prerequisites_met", "budget_available", "effort_absorbable")},
}


@router.get("/{project_id}/decisions/admin/euf-settings")
def get_euf_settings(
    request: Request, project_id: int,
    db: Session = Depends(get_db),
):
    """
    Read all DOM-DL EUF + Pareto + AI Policy settings for a project.
    Returns current values alongside defaults, ranges, and descriptions.
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Admin role required"}, status_code=403)

    from core.models import get_setting
    settings_out: list[dict] = []
    for key, meta in _DOM_DL_SETTINGS.items():
        current_raw = get_setting(db, key, meta["default"])
        settings_out.append({
            "key":         key,
            "label":       meta["label"],
            "description": meta["description"],
            "type":        meta["type"],
            "range":       meta.get("range"),
            "default":     meta["default"],
            "current":     current_raw,
            "is_default":  current_raw == meta["default"],
        })

    return JSONResponse({"settings": settings_out})


@router.post("/{project_id}/decisions/admin/euf-settings")
async def update_euf_settings(
    request: Request, project_id: int,
    db: Session = Depends(get_db),
):
    """
    Update one or more DOM-DL threshold settings.

    Body: {"settings": [{"key": "dom_dl.euf.usability.threshold", "value": "0.50"}, ...]}

    All values are stored as strings (AppSettings is a string KV store).
    Float validation is applied before write.
    Returns the updated settings list.
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Admin role required"}, status_code=403)

    body = await request.json()
    updates = body.get("settings", [])
    if not isinstance(updates, list):
        return JSONResponse({"error": "'settings' must be a list"}, status_code=400)

    from core.models import set_setting
    errors: list[str] = []
    applied: list[str] = []

    for item in updates:
        key   = (item.get("key") or "").strip()
        value = (str(item.get("value") or "")).strip()

        if key not in _DOM_DL_SETTINGS:
            errors.append(f"Unknown key '{key}'")
            continue

        meta = _DOM_DL_SETTINGS[key]
        # Float range validation
        if meta["type"] == "float":
            try:
                fval = float(value)
                lo, hi = meta.get("range", [0.0, 1.0])
                if not (lo <= fval <= hi):
                    errors.append(f"'{key}' value {fval} out of range [{lo}, {hi}]")
                    continue
            except ValueError:
                errors.append(f"'{key}' value '{value}' is not a valid float")
                continue

        set_setting(db, key, value, user_id=user.id)
        applied.append(key)

    if errors:
        db.rollback()
        return JSONResponse({"errors": errors}, status_code=400)

    log_action(db, user, "updated",
               f"DOM-DL settings updated: {', '.join(applied)}",
               entity_type="app_settings", entity_id="dom_dl",
               project_id=project_id)
    db.commit()
    return JSONResponse({"applied": applied, "count": len(applied)})




@router.get("/{project_id}/decisions/admin/euf-settings/history")
def get_euf_settings_history(
    request: Request, project_id: int,
    limit: int = 20,
    db: Session = Depends(get_db),
):
    """
    Return the last N audit log entries for DOM-DL EUF settings changes.
    Used by the euf_settings.html change history panel.
    """
    from core.models import AuditLog, User

    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    entries = (
        db.query(AuditLog)
        .filter(
            AuditLog.entity_type == "app_settings",
            AuditLog.project_id == project_id,
        )
        .order_by(AuditLog.timestamp.desc())
        .limit(min(limit, 50))
        .all()
    )

    # Resolve user names
    uid_set = {e.user_id for e in entries if e.user_id}
    user_map = {}
    if uid_set:
        users = db.query(User).filter(User.id.in_(uid_set)).all()
        user_map = {u.id: (u.display_name or u.username) for u in users}

    history = [
        {
            "timestamp":   e.timestamp.isoformat() if e.timestamp else None,
            "user":        user_map.get(e.user_id, "—"),
            "action":      e.action,
            "description": e.description,
        }
        for e in entries
    ]
    return JSONResponse({"history": history, "total": len(history)})

@router.post("/{project_id}/decisions/admin/euf-settings/reset")
def reset_euf_settings(
    request: Request, project_id: int,
    db: Session = Depends(get_db),
):
    """Reset all DOM-DL threshold settings to their default values."""
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Admin role required"}, status_code=403)

    from core.models import set_setting
    for key, meta in _DOM_DL_SETTINGS.items():
        set_setting(db, key, meta["default"], user_id=user.id)

    log_action(db, user, "updated",
               "DOM-DL settings reset to defaults",
               entity_type="app_settings", entity_id="dom_dl",
               project_id=project_id)
    db.commit()
    return JSONResponse({"reset": list(_DOM_DL_SETTINGS.keys())})


# ── WP12c: Quality KPI dashboard ──────────────────────────────────────────────

@router.get("/{project_id}/decisions/quality-metrics")
def quality_metrics(
    request: Request, project_id: int,
    db: Session = Depends(get_db),
):
    """
    DOM-DL Quality KPI dashboard.

    Returns metrics across five dimensions:
      closure_rate        — % cases reaching 'validated' or 'closed'
      validation_velocity — avg days from options_ready to validated
      no_option_rate      — % cases where no option was found
      re_evaluation_rate  — % cases that triggered a drift re-evaluation
      projection_accuracy — % drift events resolved vs total (proxy for accuracy)

    These operationalise the DOM-DL Governance Quality Index (§9).
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    from core.models import ValidationRecord, DriftEvent

    all_cases = (
        db.query(DecisionCase)
        .filter(DecisionCase.project_id == project_id)
        .all()
    )
    total = len(all_cases)
    if total == 0:
        return JSONResponse({
            "project_id": project_id,
            "total_cases": 0,
            "metrics": {},
            "note": "No decision cases found.",
        })

    case_ids = [c.id for c in all_cases]

    # ── 1. Closure rate ────────────────────────────────────────────────────
    closed = sum(1 for c in all_cases if c.status in ("validated", "closed"))
    closure_rate = round(closed / total, 3)

    # ── 2. Validation velocity (days from options_ready → validated) ───────
    velocities: list[float] = []
    val_records = (
        db.query(ValidationRecord)
        .filter(
            ValidationRecord.case_id.in_(case_ids),
            ValidationRecord.action.in_(["approve", "accept_no_option"]),
        )
        .all()
    )
    val_by_case: dict[int, datetime] = {
        r.case_id: r.snapshot_at for r in val_records if r.snapshot_at
    }
    for case in all_cases:
        if case.id in val_by_case and case.status_changed_at:
            delta = (val_by_case[case.id] - case.status_changed_at).total_seconds()
            if delta > 0:
                velocities.append(delta / 86400)  # convert to days

    avg_velocity = round(sum(velocities) / len(velocities), 1) if velocities else None

    # ── 3. No-option rate ──────────────────────────────────────────────────
    no_option_count = sum(1 for c in all_cases if c.no_option_detected)
    no_option_rate  = round(no_option_count / total, 3)

    # ── 4. Re-evaluation rate (drift triggered feasibility re-run) ─────────
    re_eval_events = (
        db.query(DriftEvent)
        .filter(
            DriftEvent.case_id.in_(case_ids),
            DriftEvent.re_evaluation_triggered == True,  # noqa: E712
        )
        .count()
    )
    cases_with_re_eval = len({
        e.case_id for e in
        db.query(DriftEvent)
        .filter(
            DriftEvent.case_id.in_(case_ids),
            DriftEvent.re_evaluation_triggered == True,  # noqa: E712
        )
        .all()
    })
    re_evaluation_rate = round(cases_with_re_eval / total, 3)

    # ── 5. Projection accuracy (drift resolution proxy) ───────────────────
    all_drift = (
        db.query(DriftEvent)
        .filter(DriftEvent.case_id.in_(case_ids))
        .all()
    )
    total_drift    = len(all_drift)
    resolved_drift = sum(1 for e in all_drift if e.status == "resolved")
    projection_accuracy = round(resolved_drift / total_drift, 3) if total_drift else None

    # ── 6. Authority level distribution ───────────────────────────────────
    authority_dist: dict[str, int] = {"level_1": 0, "level_2": 0, "level_3": 0, "unknown": 0}
    for case in all_cases:
        level = case.impact_triage.authority_level if case.impact_triage else "unknown"
        authority_dist[level] = authority_dist.get(level, 0) + 1

    # ── 7. Option generation rate ──────────────────────────────────────────
    cases_with_options = (
        db.query(DecisionOption.case_id)
        .filter(
            DecisionOption.case_id.in_(case_ids),
            DecisionOption.status.notin_(["no_option"]),
        )
        .distinct()
        .count()
    )
    option_gen_rate = round(cases_with_options / total, 3)

    return JSONResponse({
        "project_id":  project_id,
        "generated_at": utcnow().isoformat(),
        "total_cases": total,
        "metrics": {
            "closure_rate": {
                "value":       closure_rate,
                "label":       "Cases reaching validated/closed",
                "numerator":   closed,
                "denominator": total,
                "unit":        "ratio",
            },
            "validation_velocity": {
                "value":  avg_velocity,
                "label":  "Avg days from options_ready to validation",
                "unit":   "days",
                "sample": len(velocities),
            },
            "no_option_rate": {
                "value":       no_option_rate,
                "label":       "Cases where no viable option was found",
                "numerator":   no_option_count,
                "denominator": total,
                "unit":        "ratio",
            },
            "re_evaluation_rate": {
                "value":       re_evaluation_rate,
                "label":       "Cases that triggered drift re-evaluation",
                "numerator":   cases_with_re_eval,
                "denominator": total,
                "unit":        "ratio",
            },
            "projection_accuracy": {
                "value":       projection_accuracy,
                "label":       "Drift resolution rate (proxy for projection accuracy)",
                "numerator":   resolved_drift,
                "denominator": total_drift,
                "unit":        "ratio",
            },
            "option_generation_rate": {
                "value":       option_gen_rate,
                "label":       "Cases with at least one generated option",
                "numerator":   cases_with_options,
                "denominator": total,
                "unit":        "ratio",
            },
        },
        "authority_distribution": authority_dist,
    })


# ═══════════════════════════════════════════════════════════════════════════════
# Improvement 2 — Auto Impact Triage endpoints
# ═══════════════════════════════════════════════════════════════════════════════

@router.get("/{project_id}/signals/case-ready")
def get_case_ready_signals(
    request: Request,
    project_id: int,
    include_with_cases: bool = False,
    db: Session = Depends(get_db),
):
    """
    Return validated signals above the suggestion threshold (score >= 50)
    that do NOT yet have an active decision case.

    These are the signals the analyst should act on next.

    Query params:
      include_with_cases  bool (default false) — also include signals that
                          already have an active case (full portfolio view)

    Response items include:
      signal_id, score (0-100), level ('alert'|'suggest'|'low'),
      has_active_case, active_case_id, contributions {reason: points},
      dc_anchor_id, signal_snippet, intensity, direction, motivation
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    try:
        from packages.decisions.services.signal_scoring_service import (
            get_case_ready_signals,
            score_all_validated,
        )
        if include_with_cases:
            results = score_all_validated(db, project_id)
            results = [r for r in results if r.score >= 50]
        else:
            results = get_case_ready_signals(db, project_id)

        return JSONResponse({
            "project_id": project_id,
            "total":      len(results),
            "thresholds": {"alert": 75, "suggest": 50},
            "items":      [r.to_dict() for r in results],
        })
    except Exception as e:
        logger.error("Signal readiness scoring failed: %s", e)
        return JSONResponse({"error": internal_error_ref(e)}, status_code=500)


@router.get("/{project_id}/decisions/eligibility-rules")
def get_eligibility_rules(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """
    Return the eligibility rules configured for this project.

    If none configured, returns the built-in default rules.

    Each rule has:
      id, criterion, condition_type, condition_field,
      condition_operator, condition_values, result_when_match, note
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    from packages.decisions.services.eligibility_rule_engine import get_project_rules
    rules = get_project_rules(db, project_id)
    return JSONResponse({
        "project_id":    project_id,
        "rules":         rules,
        "total":         len(rules),
        "is_custom":     any("default_" not in r.get("id", "") for r in rules),
    })


@router.post("/{project_id}/decisions/eligibility-rules")
async def set_eligibility_rules(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """
    Save eligibility rules for this project.

    Body: {"rules": [{rule}, ...]}

    Rule fields:
      criterion          compliance_ok | risk_tolerance_ok |
                         policy_compatibility_ok | strategic_criticality_ok
      condition_type     dc_state | signal_field | always
      condition_field    (str) dimension for dc_state, attribute for signal_field
      condition_operator in | eq | neq | not_in
      condition_values   list[str] — values to match
      result_when_match  bool — flag value when condition matches
      note               (str, optional) — human explanation

    Returns the validated and saved rules list.
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)

    body = await request.json()
    rules = body.get("rules")
    if not isinstance(rules, list):
        return JSONResponse({"error": "'rules' must be a list"}, status_code=400)

    try:
        from packages.decisions.services.eligibility_rule_engine import set_project_rules
        saved = set_project_rules(db, project_id, rules, user.id)
        log_action(db, user, "updated",
                   f"Eligibility rules updated for project #{project_id}: {len(saved)} rules",
                   entity_type="app_settings", entity_id=f"eligibility_{project_id}",
                   project_id=project_id)
        db.commit()
        return JSONResponse({"rules": saved, "total": len(saved)})
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)


@router.patch("/{project_id}/decisions/{case_id}")
async def update_case(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """
    Update editable fields of a Decision Case.

    Editable fields: title, description, impact_scope, severity, owner_id,
                     collection_run_id, no_option_detected.

    Status transitions must use POST /{case_id}/transition instead.
    Closed and abandoned cases are read-only.
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)

    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Decision Case not found"}, status_code=404)

    if case.status in ("closed", "abandoned"):
        return JSONResponse({"error": "Closed/abandoned cases are read-only"}, status_code=409)

    body = await request.json()
    changed = []

    for field in ("title", "description", "impact_scope", "abandoned_reason"):
        if field in body:
            val = (body[field] or "").strip() or None
            setattr(case, field, val)
            changed.append(field)

    if "severity" in body:
        sev = body["severity"]
        if sev and sev not in DECISION_SEVERITY_LEVELS:
            return JSONResponse({"error": f"Invalid severity '{sev}'"}, status_code=400)
        case.severity = sev
        changed.append("severity")

    if "owner_id" in body:
        case.owner_id = body["owner_id"]
        changed.append("owner_id")

    if "collection_run_id" in body:
        case.collection_run_id = body["collection_run_id"]
        changed.append("collection_run_id")

    if "no_option_detected" in body:
        case.no_option_detected = bool(body["no_option_detected"])
        changed.append("no_option_detected")

    case.updated_at = utcnow()

    log_action(
        db, user, "updated",
        f"Decision Case #{case_id} updated — fields: {', '.join(changed)}",
        entity_type="decision_case", entity_id=str(case_id), project_id=project_id,
    )
    db.commit()
    db.refresh(case)
    return JSONResponse(_serialize_case(case))


@router.post("/{project_id}/decisions/{case_id}/transition")
async def transition_case(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """
    Transition a Decision Case to a new state.

    Required body fields:
      to_status  (str) — target state from DECISION_CASE_STATES

    Optional body fields:
      reason     (str) — required when transitioning to 'abandoned'

    Only valid transitions (per VALID_TRANSITIONS) are accepted.
    Attempting an invalid transition returns 409.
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
    to_status = (body.get("to_status") or "").strip()
    reason    = (body.get("reason")    or "").strip() or None

    if to_status not in DECISION_CASE_STATES:
        return JSONResponse({"error": f"Unknown status '{to_status}'"}, status_code=400)

    allowed = VALID_TRANSITIONS.get(case.status, set())
    if to_status not in allowed:
        return JSONResponse(
            {
                "error": (
                    f"Cannot transition from '{case.status}' to '{to_status}'. "
                    f"Allowed targets: {sorted(allowed) or 'none (terminal state)'}"
                )
            },
            status_code=409,
        )

    if to_status == "abandoned" and not reason:
        return JSONResponse({"error": "reason is required when abandoning a case"}, status_code=400)

    if case.status == "options_ready" and to_status == "qualified":
        from packages.decisions.services.validation_service import _reopen_options
        _reopen_options(db, case)
    old_status       = case.status
    case.status      = to_status
    case.status_changed_at = utcnow()
    case.updated_at  = utcnow()
    if to_status == "abandoned":
        case.abandoned_reason = reason

    not_prepared = []
    if old_status == "draft" and to_status == "qualified":
        # DOM-DL §4.1: the engine prepares the tree, the options, the level and the brief; the people decide
        from packages.decisions.services.case_preparation_service import prepare_case
        db.flush()
        not_prepared = prepare_case(db, case, user.id)

    log_action(
        db, user, "updated",
        f"Decision Case #{case_id} transitioned {old_status} → {to_status}"
        + (f" — {reason}" if reason else ""),
        entity_type="decision_case", entity_id=str(case_id), project_id=project_id,
    )
    db.commit()
    db.refresh(case)

    logger.info(
        "Decision Case #%d: %s → %s (project=%d, user=%d)",
        case_id, old_status, to_status, project_id, user.id,
    )
    return JSONResponse({"id": case_id, "status": case.status, "transitioned": True, "not_prepared": not_prepared})


@router.delete("/{project_id}/decisions/{case_id}")
def delete_case(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """
    Soft-delete a Decision Case by transitioning it to 'abandoned'.

    Only draft or qualified cases may be deleted this way.
    Validated / executing / monitoring cases must be explicitly abandoned
    via the transition endpoint with a stated reason.
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)

    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Decision Case not found"}, status_code=404)

    if case.status not in ("draft", "qualified"):
        return JSONResponse(
            {"error": (
                f"Cannot delete a case in '{case.status}' status. "
                "Use POST /transition with to_status=abandoned and provide a reason."
            )},
            status_code=409,
        )

    case.status           = "abandoned"
    case.abandoned_reason = "Deleted by analyst"
    case.status_changed_at = utcnow()
    case.updated_at       = utcnow()

    log_action(
        db, user, "deleted",
        f"Decision Case #{case_id} soft-deleted (→ abandoned)",
        entity_type="decision_case", entity_id=str(case_id), project_id=project_id,
    )
    db.commit()
    return JSONResponse({"id": case_id, "deleted": True, "status": "abandoned"})





# ══════════════════════════════════════════════════════════════════════════════
# Ph5 — Inter-cycle Learning + Decision Record (Gap 1)
# ══════════════════════════════════════════════════════════════════════════════

@router.get("/{project_id}/decisions/{case_id}/record")
def get_decision_record_api(
    request:    Request,
    project_id: int,
    case_id:    int,
    db: Session = Depends(get_db),
):
    """Ph5 DOM-DL — Exportable decision record (causal tree + options + HITL chain + projection + drift)."""
    from packages.decisions.services.inter_cycle_learning_service import generate_decision_record
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if not _require_project(db, project_id):
        return JSONResponse({"error": "Project not found"}, status_code=404)
    try:
        record = generate_decision_record(db, case_id)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=404)
    return JSONResponse({"ok": True, "data": record})


@router.post("/{project_id}/decisions/{case_id}/drift/{drift_id}/record-learning")
def record_discovery_learning_api(
    request:    Request,
    project_id: int,
    case_id:    int,
    drift_id:   int,
    payload:    Optional[dict] = Body(default=None),
    db: Session = Depends(get_db),
):
    """Ph5 DOM-DL — Record a Type 3 (Discovery) drift as portfolio learning.

    Optional JSON body {"discovered_dependency": {source_dc_id, target_dc_id,
    relation_type, weight}} also creates a PROPOSED DC-DC edge for analyst validation.
    """
    from packages.decisions.services.inter_cycle_learning_service import record_discovery_learning
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)
    # Optional body: {"discovered_dependency": {source_dc_id, target_dc_id, relation_type, weight}}
    body = payload or {}
    try:
        result = record_discovery_learning(
            db, drift_id, user.id,
            discovered_dependency=(body or {}).get("discovered_dependency"),
        )
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=404)
    if result.get("ok"):
        log_action(db, user, "record_learning",
                   f"Discovery learning recorded for drift #{drift_id}",
                   entity_type="drift_event", entity_id=str(drift_id),
                   project_id=project_id)
        db.commit()
    return JSONResponse(result)


@router.get("/{project_id}/decisions/admin/recalibrate-thresholds")
def recalibrate_euf_thresholds_api(
    request:    Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """Ph5 DOM-DL — Advisory EUF threshold recalibration. Returns recommendations only."""
    from packages.decisions.services.inter_cycle_learning_service import recalibrate_thresholds
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    return JSONResponse(recalibrate_thresholds(db, project_id))


# ══════════════════════════════════════════════════════════════════════════════
# Gap 2 — AI Policy Profile API
# ══════════════════════════════════════════════════════════════════════════════

@router.get("/{project_id}/decisions/admin/ai-policy")
def get_ai_policy_api(
    request:    Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """Return the active AI Policy Profile + full version history for this project."""
    from packages.decisions.services.ai_policy_service import get_active_profile, get_profile_history
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    profile = get_active_profile(db, project_id)
    history = get_profile_history(db, project_id)
    from packages.decisions.services.ai_policy_service import authorising_role
    return JSONResponse({"ok": True, "active": profile.to_dict() if profile else None, "history": history,
                         "can_authorise": authorising_role(db, project_id, user) is not None})


def _ai_scope(raw) -> dict:
    """{lever: 1 authorised | 0 excluded | {"pending_days": n} awaiting an approval}; anything else is left out."""
    out: dict = {}
    for lever, rule in (raw.items() if isinstance(raw, dict) else ()):
        if isinstance(rule, dict):
            out[str(lever).lower()] = {"pending_days": max(0, body_int(rule.get("pending_days")))}
        elif isinstance(rule, (int, float)):
            out[str(lever).lower()] = max(0.0, min(1.0, float(rule)))
    return out


@router.post("/{project_id}/decisions/admin/ai-policy")
async def create_or_revise_ai_policy_api(
    request:    Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """
    Create or revise the AI Policy Profile (Gap 2 — DOM-DL §5.4).

    Supersedes the current profile and propagates the new multiplier
    to all active FeasibilityScores in this project.
    """
    from packages.decisions.services.ai_policy_service import authorising_role, create_or_revise_profile
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    title = authorising_role(db, project_id, user)
    if title is None:
        return JSONResponse({"error": "Only the project's designated CDO authorises the AI Policy Profile "
                                      "(the project admin while no CDO is designated)."}, status_code=403)

    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON body"}, status_code=400)

    if not body.get("ai_posture"):
        return JSONResponse({"error": "ai_posture is required"}, status_code=400)
    if not body.get("revision_reason"):
        return JSONResponse({"error": "revision_reason is required"}, status_code=400)

    try:
        multiplier = float(body.get("global_multiplier", 1.0))
        deployability = float(body.get("deployability_threshold", 0.6))
    except (TypeError, ValueError):
        return JSONResponse({"error": "global_multiplier and deployability_threshold must be numbers"},
                            status_code=400)

    scope = _ai_scope(body.get("component_deployability"))
    profile = create_or_revise_profile(
        db,
        project_id              = project_id,
        authorized_by_user_id   = user.id,
        authorized_by_name      = getattr(user, "display_name", None) or user.username,
        authorization_role      = title,
        ai_posture              = body["ai_posture"],
        global_multiplier       = multiplier,
        deployability_threshold = deployability,
        regulatory_scope        = body.get("regulatory_scope", []),
        component_deployability = scope,
        constraints_narrative   = body.get("constraints_narrative"),
        constraints_json        = body.get("constraints_json", {}),
        revision_reason         = body["revision_reason"],
        revision_note           = body.get("revision_note"),
        effective_date          = body.get("effective_date"),
    )
    log_action(db, user, "create_ai_policy_profile",
               f"AI Policy Profile v{profile.version} created (posture={profile.ai_posture})",
               entity_type="project", entity_id=str(project_id), project_id=project_id)
    db.commit()
    return JSONResponse({"ok": True, "data": profile.to_dict()})


# ── Conflict arbitration endpoints (Sprint 2 P2) ─────────────────────────────

@router.get("/{project_id}/decisions/conflicts")
def list_conflicts(
    request: Request, project_id: int,
    status: str = "open",
    case_id: int = None,
    db: Session = Depends(get_db),
):
    """P2 — List inter-decision conflicts for the arbitration panel."""
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    from packages.decisions.services.conflict_service import get_conflicts
    conflicts = get_conflicts(
        db, project_id=project_id,
        case_id=case_id, status=status,
    )
    return JSONResponse({"ok": True, "conflicts": conflicts, "total": len(conflicts)})


@router.post("/{project_id}/decisions/conflicts/{conflict_id}/resolve")
async def resolve_conflict_endpoint(
    request: Request, project_id: int, conflict_id: int,
    db: Session = Depends(get_db),
):
    """P2 — Resolve a conflict with CDO arbitration note."""
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    body = await request.json()
    resolution = body.get("resolution", "").strip()
    if not resolution:
        return JSONResponse({"error": "resolution required"}, status_code=400)

    from packages.decisions.services.conflict_service import resolve_conflict
    ok = resolve_conflict(
        db, conflict_id=conflict_id, project_id=project_id,
        resolution=resolution, user_id=user.id,
    )
    if ok:
        db.commit()
        return JSONResponse({"ok": True})
    return JSONResponse({"error": "Conflict not found or already resolved"}, status_code=404)


# ── DOM-DL checks endpoint (Sprint 2) ────────────────────────────────────────

@router.get("/{project_id}/decisions/{case_id}/domdl-checks")
def get_domdl_checks(
    request: Request, project_id: int, case_id: int,
    db: Session = Depends(get_db),
):
    """
    Run all 5 DOM-DL principle checks on a Decision Case.
    Returns enrichment flags and warnings for the case detail view.
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    from packages.decisions.services.domdl_service import run_domdl_checks
    checks = run_domdl_checks(db, case_id=case_id, project_id=project_id)
    db.commit()  # flush any flag updates
    return JSONResponse({"ok": True, "case_id": case_id, "checks": checks})


@router.post("/{project_id}/decisions/{case_id}/satisficing-threshold")
async def set_satisficing_threshold(
    request: Request, project_id: int, case_id: int,
    db: Session = Depends(get_db),
):
    """Set the satisficing threshold for a Decision Case (P3)."""
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    body = await request.json()
    try:
        threshold = float(body.get("threshold"))
    except (TypeError, ValueError):
        threshold = -1.0
    if not 0 <= threshold <= 1:
        return JSONResponse({"error": "threshold must be [0,1]"}, status_code=400)

    from core.models.decisions import DecisionCase
    case = db.query(DecisionCase).filter(
        DecisionCase.id == case_id,
        DecisionCase.project_id == project_id,
    ).first()
    if not case:
        return JSONResponse({"error": "Not found"}, status_code=404)

    case.satisficing_threshold = float(threshold)
    db.commit()
    return JSONResponse({"ok": True, "threshold": threshold})


@router.post("/{project_id}/decisions/{case_id}/downstream-action")
async def link_downstream_action(
    request: Request, project_id: int, case_id: int,
    db: Session = Depends(get_db),
):
    """Link a downstream ExecutionTask to a Decision Case (P2 Artefact Utility)."""
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    body = await request.json()
    task_id = body.get("task_id")
    if not task_id:
        return JSONResponse({"error": "task_id required"}, status_code=400)

    from core.models.decisions import DecisionCase
    case = db.query(DecisionCase).filter(
        DecisionCase.id == case_id,
        DecisionCase.project_id == project_id,
    ).first()
    if not case:
        return JSONResponse({"error": "Not found"}, status_code=404)

    from core.models import ExecutionTask
    task = db.query(ExecutionTask.id).filter(ExecutionTask.id == body_int(task_id),
                                             ExecutionTask.case_id == case_id).first()
    if task is None:
        return JSONResponse({"error": "This task is not one of the case"}, status_code=400)
    case.downstream_action_id = task[0]
    db.commit()
    return JSONResponse({"ok": True})


@router.get("/{project_id}/decisions/domdl-orphans")
def get_orphan_decisions(
    request: Request, project_id: int,
    db: Session = Depends(get_db),
):
    """List validated decisions with no downstream action (P2 Artefact Utility audit)."""
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    from packages.decisions.services.domdl_service import warn_orphan_decisions, check_hitl_audit
    orphans  = warn_orphan_decisions(db, project_id)
    no_hitl  = check_hitl_audit(db, project_id)
    return JSONResponse({
        "ok":     True,
        "orphans": orphans,
        "no_hitl": no_hitl,
    })


# Fixed segments must be declared before this dynamic route (otherwise they are parsed as its parameter).
@router.get("/{project_id}/decisions/{case_id}")
def get_case(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """Return a single Decision Case with its current triage and brief status."""
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Decision Case not found"}, status_code=404)

    data = _serialize_case(case)

    # Inline brief and triage status for the detail view
    if case.brief:
        data["brief_status"]    = case.brief.status
        data["brief_snapshot_at"] = (
            case.brief.snapshot_at.isoformat() if case.brief.snapshot_at else None
        )
    if case.impact_triage:
        data["authority_level"] = case.impact_triage.authority_level

    return JSONResponse(data)

