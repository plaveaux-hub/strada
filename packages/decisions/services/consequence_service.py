"""
packages/decisions/services/consequence_service.py
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

DOM-DL WP10 — Consequence Projection & Drift Monitoring
=========================================================
Implements §7 of the DOM-DL paper: closing the governance loop with a
theory of change and three-type drift monitoring.

WP10a — Consequence Projection
  create_projection(db, case_id, user_id, projection_inputs)
      → ConsequenceProjection
  auto_project_from_case(db, case_id, user_id)
      → ConsequenceProjection  (heuristic auto-build from case context)

WP10b — Drift Monitoring & Re-evaluation
  check_drift(db, projection_id, user_id, observations)
      → list[DriftEvent]   (newly detected drift events)
  report_drift(db, projection_id, user_id, drift_inputs)
      → DriftEvent         (manually reported drift)
  assess_drift(db, drift_id, user_id, assessment)
      → DriftEvent         (root cause + corrective action)
  trigger_re_evaluation(db, drift_id, user_id)
      → dict               (re-runs feasibility on active option)
  get_drift_summary(db, case_id)
      → dict

Drift types (§7.3):
  Type 1 — Execution    plan followed but the expected effects do not materialise
                        (theory-of-change error: re-evaluate the option logic)
  Type 2 — Contextual   external context changed
  Type 3 — Discovery    structural assumption was wrong

Default drift thresholds:
  capability_maturity   → commitment status one step below the projected one triggers medium drift
                          (stored key kept for existing projections; it holds commitment statuses)
  resource_consumption  → >20% overrun triggers high drift
  timeline              → >30 days late triggers medium drift
"""

from __future__ import annotations
from core.timeutil import utcnow

import json
import logging
from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy.orm import Session
from core.ai_json import JSON_INVALID, safe_json_field

from core.models import (
    ConsequenceProjection,
    DriftEvent,
    DecisionCase,
    DecisionOption,
    DCStateIndicator,
    ValidationRecord,
    DRIFT_TYPES,
    DRIFT_STATUSES,
    DC_COMMITMENT_STATUSES,
)

logger = logging.getLogger("strada.decisions.consequence")


# ── Commitment status ordering for drift magnitude ────────────────────────────
# A decision is expected to move the commitment status of the capabilities it touches
# (not_met → partially_met → met). It never changes the commitment level itself.
_STATUS_ORDER = {v: i for i, v in enumerate(DC_COMMITMENT_STATUSES)}  # met=0 ... unknown=3
_STATUS_STEPS = ("met", "partially_met", "not_met")


# ── Helper ─────────────────────────────────────────────────────────────────────

def _j(val: Any) -> str:
    return json.dumps(val, ensure_ascii=False)

def _load(text_val: Optional[str], default: Any = None) -> Any:
    if not text_val:
        return default
    parsed = safe_json_field(text_val, default=JSON_INVALID)
    return default if parsed is JSON_INVALID else parsed


# ══════════════════════════════════════════════════════════════════════════════
# WP10a — Consequence Projection
# ══════════════════════════════════════════════════════════════════════════════

# What each ambition expects, and by when: a short option only stops the fall, a medium one gains a step, an
# ambitious one meets the commitment. The analyst corrects the dates and levels before the signature.
_HORIZON_DAYS = {"short": 30, "medium": 90, "ambitious": 180}


def _expected_status(variant: str, current: str) -> str:
    if variant == "ambitious":
        return "met"
    if current not in _STATUS_STEPS:
        return "partially_met"
    if variant == "short":
        return "partially_met" if current == "not_met" else current
    return _STATUS_STEPS[max(0, _STATUS_STEPS.index(current) - 1)]


def _capability_effects(db: Session, case: DecisionCase, variant: str, by: datetime) -> dict:
    """{dc: {before, projected, by, drift_threshold}} for the capabilities the case is about."""
    from packages.decisions.services.propagation_service import reach
    dcs = reach(db, case)["affected"]
    if not dcs:
        return {}
    worst: dict[str, str] = {}
    for ind in db.query(DCStateIndicator).filter(
            DCStateIndicator.project_id == case.project_id, DCStateIndicator.dc_anchor_id.in_(dcs),
            DCStateIndicator.dimension == "ppsd").all():
        known = worst.get(ind.dc_anchor_id)
        # the weakest assessed dimension; an unassessed one says nothing about the capability
        if ind.current_value in _STATUS_STEPS and (
                known is None or _STATUS_ORDER[ind.current_value] > _STATUS_ORDER[known]):
            worst[ind.dc_anchor_id] = ind.current_value
    return {dc: {"before": worst.get(dc, "unknown"), "projected": _expected_status(variant, worst.get(dc, "unknown")),
                 "by": by.date().isoformat(), "drift_threshold": 1} for dc in dcs}


def _projection_of(db: Session, case: DecisionCase, user_id: Optional[int]) -> ConsequenceProjection:
    proj = db.query(ConsequenceProjection).filter(ConsequenceProjection.case_id == case.id).first()
    if proj is None:
        proj = ConsequenceProjection(case_id=case.id, tenant_id=getattr(case, "tenant_id", "default") or "default",
                                     created_by=user_id, created_at=utcnow(), is_active=False)
        db.add(proj)
    return proj


def auto_project_from_case(db: Session, case_id: int, user_id: int,
                           horizon_days: Optional[int] = None) -> ConsequenceProjection:
    """Draft the expected consequences of the selected option (DOM-DL §4.5): it is a proposal to correct, signed
    with the decision; nothing is followed before that. One projection per case, rewritten when the choice changes."""
    case = db.query(DecisionCase).filter(DecisionCase.id == case_id).first()
    if not case:
        raise ValueError(f"DecisionCase #{case_id} not found")
    option = db.query(DecisionOption).filter(DecisionOption.case_id == case_id,
                                             DecisionOption.status == "selected").first()
    variant = (option.variant if option else None) or "medium"
    horizon = utcnow() + timedelta(days=horizon_days or _HORIZON_DAYS.get(variant, 90))
    by = horizon.date().isoformat()

    resources: dict[str, dict] = {}
    if option:
        from packages.decisions.services.evaluation_service import cost_of, effort_of
        for name, amount in (("effort_days", effort_of(option)), ("cost", cost_of(option))):
            if amount:
                resources[name] = {"allocated": amount, "consumed_actual": None, "drift_threshold_pct": 0.20}

    proj = _projection_of(db, case, user_id)
    proj.capability_maturity = _j(_capability_effects(db, case, variant, horizon))
    proj.tension_resolution = _j({str(case.tension_id): "resolved"} if case.tension_id else {})
    proj.resource_consumption = _j(resources)
    proj.feature_unlocks = _j([{"capability": f, "expected_by": by} for f in _load(option.features, []) or []]
                              if option else [])
    proj.timeline = _j({"horizon_date": horizon.isoformat(), "drift_threshold_days": 30, "milestones": [],
                        "option_id": option.id if option else None})
    proj.drift_thresholds = _j({"capability_maturity": 1, "resource_consumption": 0.20, "timeline_days": 30})
    proj.horizon_date = horizon
    level = case.impact_triage.authority_level if case.impact_triage else None
    proj.monitoring_frequency = {"level_1": 30, "level_2": 14, "level_3": 7}.get(level, 30)
    proj.approved_by = proj.approved_at = None
    proj.is_active = False
    proj.updated_at = utcnow()
    db.flush()
    logger.info("Case #%d: consequences drafted (horizon=%s)", case_id, horizon.date())
    return proj


def approve_projection(db: Session, case: DecisionCase, record: ValidationRecord, user_id: int) -> ConsequenceProjection:
    """The consequences are approved with the decision and their follow-up starts. What the analyst corrected is kept;
    a missing projection, or one written for another option, is drafted first."""
    proj = db.query(ConsequenceProjection).filter(ConsequenceProjection.case_id == case.id).first()
    drafted_for = (_load(proj.timeline, {}) or {}).get("option_id") if proj else None
    if proj is None or (record.selected_option_id and drafted_for not in (None, record.selected_option_id)):
        proj = auto_project_from_case(db, case.id, user_id)
    proj.validation_record_id = record.id
    proj.approved_by, proj.approved_at = user_id, utcnow()
    proj.is_active, proj.updated_at = True, utcnow()
    db.flush()
    return proj


def create_projection(
    db: Session,
    case_id: int,
    user_id: int,
    projection_inputs: dict[str, Any],
) -> ConsequenceProjection:
    """
    Create or fully replace a ConsequenceProjection with analyst-supplied values.

    projection_inputs keys (all optional):
      capability_maturity   (dict) {dc_anchor_id: {before, projected, drift_threshold}}
      tension_resolution    (dict) {tension_id: projected_status}
      resource_consumption  (dict) {resource_type: {allocated, consumed_projected, drift_threshold_pct}}
      feature_unlocks       (list) [{dc_anchor_id, capability, expected_by}]
      timeline              (dict) {horizon_date, drift_threshold_days, milestones:[]}
      drift_thresholds      (dict)
      horizon_days          (int)  — alternative to timeline.horizon_date
      monitoring_frequency  (int)  — days between checks
    """
    case = db.query(DecisionCase).filter(DecisionCase.id == case_id).first()
    if not case:
        raise ValueError(f"DecisionCase #{case_id} not found")

    data = projection_inputs
    proj = _projection_of(db, case, user_id)
    if proj.approved_at is not None:
        raise ValueError("These consequences were approved with the decision and can no longer be rewritten: "
                         "record what is observed, or report a drift")
    for field, empty in (("capability_maturity", {}), ("tension_resolution", {}), ("resource_consumption", {}),
                         ("feature_unlocks", []), ("timeline", {}), ("drift_thresholds", {})):
        if not isinstance(data.get(field, empty), type(empty)):
            raise ValueError(f"{field} has the wrong form")
    try:
        horizon = _day(data.get("timeline", {}).get("horizon_date")) \
            or utcnow() + timedelta(days=int(data.get("horizon_days") or 90))
        proj.monitoring_frequency = max(1, int(data.get("monitoring_frequency") or 30))
    except (TypeError, ValueError):
        raise ValueError("horizon_days and monitoring_frequency must be numbers of days")
    drafted_for = (_load(proj.timeline, {}) or {}).get("option_id")
    proj.capability_maturity = _j(data.get("capability_maturity", {}))
    proj.tension_resolution = _j(data.get("tension_resolution", {}))
    proj.resource_consumption = _j(data.get("resource_consumption", {}))
    proj.feature_unlocks = _j(data.get("feature_unlocks", []))
    proj.timeline = _j({**data.get("timeline", {}), "option_id": drafted_for})
    proj.drift_thresholds = _j(data.get("drift_thresholds", {}))
    proj.horizon_date = horizon
    # Followed only once it is approved — or at once on a case validated before projections existed
    proj.is_active = case.status in ("validated", "executing", "monitoring")
    proj.updated_at = utcnow()
    db.flush()
    logger.info("Case #%d: ConsequenceProjection written by user #%d", case_id, user_id)
    return proj


def record_actuals(db: Session, proj: ConsequenceProjection, consumed: dict, reached: dict) -> list[DriftEvent]:
    """Write what was really consumed {name: amount} and when milestones were reached {label: date}, then check the
    drift. The plan itself is not touched. The caller commits."""
    resources, timeline = _load(proj.resource_consumption, {}) or {}, _load(proj.timeline, {}) or {}
    for name, amount in consumed.items():
        if name in resources and amount not in (None, ""):
            try:
                resources[name]["consumed_actual"] = max(0.0, float(str(amount).replace(",", ".")))
            except ValueError:
                raise ValueError(f"The amount consumed for '{name}' must be a number")
    milestones = milestones_of(timeline)
    for m in milestones:
        if reached.get(m["label"]):
            if _day(reached[m["label"]]) is None:
                raise ValueError(f"The date of '{m['label']}' is not a date")
            m["actual_date"] = reached[m["label"]]
    timeline["milestones"] = milestones
    proj.resource_consumption, proj.timeline = _j(resources), _j(timeline)
    return check_drift(db, proj.id, None, {})


def serialise_projection(proj: ConsequenceProjection) -> dict[str, Any]:
    return {
        "id":                   proj.id,
        "case_id":              proj.case_id,
        "validation_record_id": proj.validation_record_id,
        "capability_maturity":  _load(proj.capability_maturity,  {}),
        "tension_resolution":   _load(proj.tension_resolution,   {}),
        "resource_consumption": _load(proj.resource_consumption, {}),
        "feature_unlocks":      _load(proj.feature_unlocks,      []),
        "timeline":             _load(proj.timeline,             {}),
        "drift_thresholds":     _load(proj.drift_thresholds,     {}),
        "horizon_date":         proj.horizon_date.isoformat() if proj.horizon_date else None,
        "monitoring_frequency": proj.monitoring_frequency,
        "is_active":            proj.is_active,
        "approved_at":          proj.approved_at.isoformat() if proj.approved_at else None,
        "last_checked_at":      proj.last_checked_at.isoformat() if proj.last_checked_at else None,
        "created_at":           proj.created_at.isoformat() if proj.created_at else None,
    }


# ══════════════════════════════════════════════════════════════════════════════
# WP10b — Drift Monitoring & Re-evaluation
# ══════════════════════════════════════════════════════════════════════════════

def raise_drift(db: Session, proj: ConsequenceProjection, drift_type: str, severity: str, dimension: str, entity: str,
                description: str, projected=None, observed=None, magnitude=None, by: str = "system"):
    """Record a drift once: while the same one is open, a new check updates it instead of adding another.
    Returns the new event, or None when an open one was updated."""
    known = db.query(DriftEvent).filter(
        DriftEvent.projection_id == proj.id, DriftEvent.drift_type == drift_type,
        DriftEvent.affected_dimension == dimension, DriftEvent.affected_entity_id == str(entity)[:200],
        DriftEvent.status.in_(["detected", "assessed", "accepted"])).first()
    if known is not None and known.status == "accepted" and known.observed_value == observed:
        return None
    if known is not None and known.status != "accepted":
        known.severity, known.description = severity, description
        known.observed_value, known.deviation_magnitude = observed, magnitude
        known.updated_at = utcnow()
        return None
    ev = DriftEvent(projection_id=proj.id, case_id=proj.case_id, drift_type=drift_type, severity=severity,
                    status="detected", affected_dimension=dimension, affected_entity_id=str(entity)[:200],
                    affected_entity_label=str(entity)[:300], projected_value=projected, observed_value=observed,
                    deviation_magnitude=magnitude, description=description, detected_at=utcnow(), detected_by=by,
                    tenant_id=getattr(proj.case, "tenant_id", "default") or "default", created_at=utcnow())
    db.add(ev)
    db.flush()
    logger.warning("Case #%s: %s drift on %s %s", proj.case_id, drift_type, dimension, entity)
    return ev


def _day(raw) -> Optional[datetime]:
    """A date written in a projection, or None."""
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).replace(tzinfo=None) if raw else None
    except ValueError:
        return None


def _capability_drift(db: Session, proj, observed: Optional[dict], thresholds: dict) -> list:
    expected = _load(proj.capability_maturity, {}) or {}
    if not expected:
        return []
    if observed is None:
        observed = {}
        for ind in db.query(DCStateIndicator).filter(
                DCStateIndicator.project_id == proj.case.project_id, DCStateIndicator.dimension == "ppsd",
                DCStateIndicator.dc_anchor_id.in_(list(expected))).all():
            observed.setdefault(ind.dc_anchor_id, {})[ind.ppsd_sub or "overall"] = ind.current_value
    out, now = [], utcnow()
    for dc, plan in expected.items():
        assessed = [v for v in (observed.get(dc) or {}).values() if v in _STATUS_STEPS]
        if plan.get("projected") not in _STATUS_STEPS or not assessed:
            continue            # nobody assessed it: that is not a drift
        worst = max(assessed, key=lambda v: _STATUS_ORDER[v])
        due = _day(plan.get("by"))
        # Before the date the effect is only expected: the capability drifts if it got worse than it was
        reference = plan["projected"] if due is None or now >= due else plan.get("before")
        if reference not in _STATUS_STEPS:
            continue
        drop = _STATUS_ORDER[worst] - _STATUS_ORDER[reference]
        if drop < int(plan.get("drift_threshold", thresholds.get("capability_maturity", 1))):
            continue
        out.append(raise_drift(
            db, proj, "execution", "high" if drop >= 2 else "medium", "capability_maturity", dc,
            f"DC {dc} commitment status is {drop} step(s) below what was expected ({reference} → {worst}). "
            "Check the option logic before blaming execution.",
            projected=reference, observed=worst, magnitude=round(min(1.0, drop / (len(_STATUS_STEPS) - 1)), 4)))
    return out


def _tension_drift(db: Session, proj) -> list:
    """A tension the decision was to resolve is still active after the horizon."""
    from core.models import SignalTension
    if proj.horizon_date is None or utcnow() < proj.horizon_date:
        return []
    out = []
    for tid, wanted in (_load(proj.tension_resolution, {}) or {}).items():
        tension = db.get(SignalTension, int(tid)) if str(tid).isdigit() else None
        if tension is not None and wanted == "resolved" and tension.status == "active":
            out.append(raise_drift(db, proj, "execution", "medium", "tension_resolution", f"Tension #{tid}",
                                   f"Tension #{tid} was expected to be resolved by {proj.horizon_date.date()} "
                                   "and is still active.", projected="resolved", observed="active"))
    return out


def _resource_drift(db: Session, proj, observed: dict, thresholds: dict) -> list:
    out = []
    for name, plan in (_load(proj.resource_consumption, {}) or {}).items():
        allocated = float(plan.get("allocated") or 0)
        actual = float((observed.get(name) or {}).get("consumed_actual") or plan.get("consumed_actual") or 0)
        if allocated <= 0 or actual <= 0:
            continue
        over = (actual - allocated) / allocated
        if over > float(plan.get("drift_threshold_pct", thresholds.get("resource_consumption", 0.20))):
            out.append(raise_drift(
                db, proj, "contextual", "critical" if over > 0.5 else "high" if over > 0.3 else "medium",
                "resource_consumption", name,
                f"Resource '{name}' overrun: {actual:.1f} consumed vs {allocated:.1f} planned ({over:.0%} over).",
                projected=str(allocated), observed=str(actual), magnitude=round(min(1.0, over), 4)))
    return out


def milestones_of(timeline: dict) -> list:
    """[{label, expected_date, actual_date}], from the list form or the older {label: {...}} one."""
    raw = timeline.get("milestones") or []
    if isinstance(raw, dict):
        raw = [{"label": k, **(v if isinstance(v, dict) else {})} for k, v in raw.items()]
    return [m for m in raw if isinstance(m, dict) and m.get("label")]


def _timeline_drift(db: Session, proj, observed: dict, thresholds: dict) -> list:
    plan, out = _load(proj.timeline, {}) or {}, []
    tolerance = int(plan.get("drift_threshold_days", thresholds.get("timeline_days", 30)))
    for m in milestones_of(plan):
        expected = _day(m.get("expected_date"))
        actual = _day((observed.get(m["label"]) or {}).get("actual_date") or m.get("actual_date"))
        if expected is None:
            continue
        late = ((actual or utcnow()) - expected).days
        if late > tolerance:
            out.append(raise_drift(
                db, proj, "execution", "high" if late > tolerance * 2 else "medium", "timeline", m["label"],
                f"Milestone '{m['label']}' " + (f"was reached {late} days late" if actual else f"is {late} days overdue")
                + f" (tolerance: {tolerance} days).", projected=expected.date().isoformat(),
                observed=actual.date().isoformat() if actual else None,
                magnitude=round(min(1.0, late / max(tolerance * 3, 1)), 4)))
    return out


def check_drift(db: Session, projection_id: int, user_id: Optional[int], observations: dict[str, Any]) -> list[DriftEvent]:
    """Compare what was expected with what is observed (DOM-DL §4.5–4.6) and return the NEW drift events.

    observations (optional): capability_maturity {dc: {dimension: status}} (default: the current indicators),
    resource_consumption {name: {consumed_actual}}, timeline {milestone: {actual_date}},
    execution_blockage {task_id, title, reason}. Inactive projection: nothing. The caller commits."""
    proj = db.query(ConsequenceProjection).filter(ConsequenceProjection.id == projection_id).first()
    if not proj or not proj.is_active:
        return []
    obs = observations if isinstance(observations, dict) else {}
    limits = _load(proj.drift_thresholds, {}) or {}
    found = [
        *_capability_drift(db, proj, obs.get("capability_maturity"), limits),
        *_tension_drift(db, proj),
        *_resource_drift(db, proj, obs.get("resource_consumption") or {}, limits),
        *_timeline_drift(db, proj, obs.get("timeline") or {}, limits),
    ]
    blocked = obs.get("execution_blockage")
    if blocked:
        found.append(raise_drift(db, proj, "execution", "medium", "timeline", f"Task #{blocked.get('task_id')}",
                                 f"Task blocked: {blocked.get('title') or ''} {blocked.get('reason') or ''}".strip()))
    events = [e for e in found if e is not None]
    proj.last_checked_at = proj.updated_at = utcnow()
    db.flush()
    _add_annotations(db, proj, events)
    return events


def _add_annotations(db: Session, proj, events: list) -> None:
    """Add to a drift what the team wrote about the capability concerned."""
    try:
        from core.pipeline.annotation_prompt_injector import get_annotation_injection
        for ev in events:
            if ev.affected_dimension != "capability_maturity":
                continue
            inj = get_annotation_injection(project_id=proj.case.project_id, object_type="dc_anchor",
                                           object_id=str(ev.affected_entity_id), db=db, max_tokens=300)
            if not inj.is_empty:
                ev.description = (ev.description or "").rstrip() + "\n\n[Governance context]\n" + inj.section.strip()
    except Exception as exc:
        logger.debug("check_drift: annotation enrichment skipped — %s", exc)


def reopen_case(db: Session, case: DecisionCase) -> bool:
    """The approved option no longer holds: the case goes back to the comparison of its options. False when it was
    already there. The follow-up of the old consequences stops; the validation record stays as it was signed."""
    if case.status not in ("validated", "executing", "monitoring"):
        return False
    from packages.decisions.services.validation_service import _reopen_options
    _reopen_options(db, case)
    case.status = "options_ready"
    case.status_changed_at = case.updated_at = utcnow()
    return True


def report_drift(
    db: Session,
    projection_id: int,
    user_id: int,
    drift_inputs: dict[str, Any],
) -> DriftEvent:
    """
    Manually report a drift event (analyst-driven, not system-detected).

    Required drift_inputs:
      drift_type         execution | contextual | discovery
      description        (str)
      affected_dimension (str)

    Optional:
      severity           low | medium | high | critical  (default: medium)
      affected_entity_id (str)
      observed_value     (str)
      projected_value    (str)
    """
    proj = db.query(ConsequenceProjection).filter(
        ConsequenceProjection.id == projection_id
    ).first()
    if not proj:
        raise ValueError(f"ConsequenceProjection #{projection_id} not found")

    drift_type = drift_inputs.get("drift_type", "contextual")
    if drift_type not in DRIFT_TYPES:
        raise ValueError(f"Invalid drift_type '{drift_type}'")

    from core.models import User as UserModel
    user = db.query(UserModel).filter(UserModel.id == user_id).first()
    reporter_name = user.display_name or user.username if user else str(user_id)

    ev = DriftEvent(
        projection_id        = projection_id,
        case_id              = proj.case_id,
        drift_type           = drift_type,
        severity             = drift_inputs.get("severity", "medium"),
        status               = "detected",
        affected_dimension   = drift_inputs.get("affected_dimension"),
        affected_entity_id   = drift_inputs.get("affected_entity_id"),
        affected_entity_label = drift_inputs.get("affected_entity_label"),
        projected_value      = drift_inputs.get("projected_value"),
        observed_value       = drift_inputs.get("observed_value"),
        deviation_magnitude  = drift_inputs.get("deviation_magnitude"),
        description          = drift_inputs.get("description", ""),
        detected_at          = utcnow(),
        detected_by          = reporter_name,
        tenant_id            = getattr(proj.case, "tenant_id", "default") or "default",
        created_at           = utcnow(),
    )
    db.add(ev)
    db.flush()

    logger.info(
        "Case #%d: manual drift reported [%s] by %s",
        proj.case_id, drift_type, reporter_name,
    )
    return ev


def assess_drift(
    db: Session,
    drift_id: int,
    user_id: int,
    assessment: dict[str, Any],
) -> DriftEvent:
    """
    Record root cause and corrective action for a DriftEvent.

    assessment keys:
      root_cause         (str, required)
      corrective_action  (str, required)
      new_status         assessed | resolved | accepted  (default: assessed)
    """
    ev = db.query(DriftEvent).filter(DriftEvent.id == drift_id).first()
    if not ev:
        raise ValueError(f"DriftEvent #{drift_id} not found")

    root_cause        = (assessment.get("root_cause") or "").strip()
    corrective_action = (assessment.get("corrective_action") or "").strip()
    if not root_cause:
        raise ValueError("root_cause is required for drift assessment")

    new_status = assessment.get("new_status", "assessed")
    if new_status not in DRIFT_STATUSES:
        raise ValueError(f"Invalid status '{new_status}'")

    ev.root_cause        = root_cause
    ev.corrective_action = corrective_action
    ev.status            = new_status
    ev.assessed_by       = user_id
    ev.assessed_at       = utcnow()
    if new_status == "resolved":
        ev.resolved_at = utcnow()
    ev.updated_at        = utcnow()

    logger.info("DriftEvent #%d assessed — status=%s", drift_id, new_status)
    return ev


def trigger_re_evaluation(db: Session, drift_id: int, user_id: int) -> dict[str, Any]:
    """Evaluate the approved option again after a drift (DOM-DL §4.6). When it no longer holds, the case is open
    again for a choice. The result is kept on the drift event. The caller commits."""
    ev = db.query(DriftEvent).filter(DriftEvent.id == drift_id).first()
    if not ev:
        raise ValueError(f"DriftEvent #{drift_id} not found")
    case = ev.case
    option = db.query(DecisionOption).filter(DecisionOption.case_id == case.id,
                                             DecisionOption.status == "selected").first()
    if option is None:
        result = {"status": "skipped", "notes": ["The case has no approved option: nothing to evaluate again."]}
    else:
        from packages.decisions.services.evaluation_service import rerun_case
        from packages.decisions.services.selection_service import is_sufficient
        rerun_case(db, case.id, user_id)
        score = option.feasibility.total_score if option.feasibility else None
        viable, sufficient = option.status == "selected", is_sufficient(db, option)
        notes = [f"Option #{option.id}: feasibility {score:.2f}." if score is not None
                 else f"Option #{option.id} was eliminated before the feasibility."]
        if not viable:
            notes.append("It is no longer viable: the case is open again for a choice."
                         if reopen_case(db, case) else "It is no longer viable.")
        elif not sufficient:
            notes.append("It is viable but under a sufficiency threshold.")
        result = {"status": "completed", "option_id": option.id, "feasibility_score": score, "still_viable": viable,
                  "sufficient": sufficient, "case_status": case.status, "notes": notes}
    ev.re_evaluation_triggered = True
    ev.re_evaluation_result = _j(result)
    ev.updated_at = utcnow()
    db.flush()
    return {"drift_id": drift_id, "re_evaluated": option is not None, **result}


def get_drift_summary(db: Session, case_id: int) -> dict[str, Any]:
    """Return a compact drift summary for the UI."""
    proj = (
        db.query(ConsequenceProjection)
        .filter(ConsequenceProjection.case_id == case_id)
        .first()
    )
    if not proj:
        return {"has_projection": False, "drift_events": []}

    events = (
        db.query(DriftEvent)
        .filter(DriftEvent.projection_id == proj.id)
        .order_by(DriftEvent.detected_at.desc())
        .all()
    )

    return {
        "has_projection":    True,
        "projection_id":     proj.id,
        "is_active":         proj.is_active,
        "horizon_date":      proj.horizon_date.isoformat() if proj.horizon_date else None,
        "last_checked_at":   proj.last_checked_at.isoformat() if proj.last_checked_at else None,
        "monitoring_freq":   proj.monitoring_frequency,
        "drift_events": [
            {
                "id":                ev.id,
                "drift_type":        ev.drift_type,
                "severity":          ev.severity,
                "status":            ev.status,
                "affected_dimension": ev.affected_dimension,
                "affected_entity":   ev.affected_entity_label or ev.affected_entity_id,
                "description":       ev.description,
                "detected_at":       ev.detected_at.isoformat() if ev.detected_at else None,
                "detected_by":       ev.detected_by,
                "re_evaluation_triggered": ev.re_evaluation_triggered,
                "root_cause":        ev.root_cause,
                "corrective_action": ev.corrective_action,
            }
            for ev in events
        ],
        "counts": {
            "total":     len(events),
            "detected":  sum(1 for e in events if e.status == "detected"),
            "assessed":  sum(1 for e in events if e.status == "assessed"),
            "resolved":  sum(1 for e in events if e.status == "resolved"),
            "critical":  sum(1 for e in events if e.severity == "critical"),
            "high":      sum(1 for e in events if e.severity == "high"),
        },
    }
