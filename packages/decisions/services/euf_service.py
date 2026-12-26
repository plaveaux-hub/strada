"""
packages/decisions/services/euf_service.py
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

DOM-DL EUF Pipeline — WP6 Session B
=====================================
Implements the three-dimensional evaluation framework from the DOM-DL paper
(Laveaux 2026, §5): Eligibility → Usability → Feasibility.

Pipeline contract
-----------------
  run_euf_pipeline(db, option_id, user_id, euf_config)
      → EUFResult

The pipeline runs sequentially:
  1. Eligibility  — eliminatory filter (boolean flags → passed/conditioned/eliminated)
  2. Usability    — weighted value score [0.0–1.0] (only if Eligibility passed/conditioned)
  3. Feasibility  — weighted execution viability [0.0–1.0] (only if Usability meets threshold)

An option that fails Eligibility is immediately eliminated; its Usability and
Feasibility scores are not computed (satisficing, not exhaustive evaluation).

Threshold storage
-----------------
All thresholds are read from AppSettings (key-value store) so they can be
configured at runtime via the admin console (WP12). Sensible defaults are
hardcoded as fallbacks — the system is operational without any admin configuration.

Default thresholds:
  dom_dl.euf.eligibility.threshold      = 0.0  (all four flags must pass)
  dom_dl.euf.usability.threshold        = 0.45
  dom_dl.euf.feasibility.threshold      = 0.45  (sufficiency)
  dom_dl.euf.usability.eliminatory      = 0.15  (per sub-criterion floor; DF §5.5)
  dom_dl.euf.feasibility.eliminatory    = 0.15
  dom_dl.euf.reversibility.sensitivity  = 0.5   (weight of reversibility in score)
  dom_dl.euf.usability.weights          = JSON  (default equal weights)
  dom_dl.euf.feasibility.weights        = JSON  (default equal weights)

WP7 hook
--------
After Feasibility, `run_euf_pipeline` calls `_apply_reversibility_score()`
which computes the DOM-DL Preferential Reversibility score on the option.
The Pareto front computation (WP7) reads `option.reversibility_score`, written here. ΔP (`option.delta_of_perfection`)
and `pareto_rank` are written by the Pareto step only.
"""

from __future__ import annotations
from core.timeutil import utcnow

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Optional

from sqlalchemy.orm import Session

from ..models import (
    DecisionOption,
    EligibilityCheck,
    UsabilityScore,
    FeasibilityScore,
)
from core.models import get_setting
from core.ai_json import JSON_INVALID, safe_json_field

logger = logging.getLogger("strada.decisions.euf")


# ── Default thresholds and weights ────────────────────────────────────────────

_DEFAULT_USABILITY_WEIGHTS: dict[str, float] = {
    "reusability":              0.25,
    "governability":            0.30,
    "cost_value_ratio":         0.30,
    "feature_unlock_potential": 0.15,
}

_DEFAULT_FEASIBILITY_WEIGHTS: dict[str, float] = {
    "dependencies_bound":      0.20,
    "data_prerequisites_met":  0.15,
    "skill_prerequisites_met": 0.20,
    "budget_available":        0.25,
    "effort_absorbable":       0.20,
}

# Minimum sub-criterion score below which a deficit flag is raised
_DEFICIT_THRESHOLD = 0.4

# DOM-DL §5.5: every sub-criterion carries TWO thresholds.
#   eliminatory — below it the option is disqualified (default floor, per-criterion override)
#   sufficiency — the dimension threshold (dom_dl.euf.<dim>.threshold): at or above it the
#                 option is "good enough"; between the two it sits in the satisficing zone:
#                 kept, deprioritised, with its deficit annotated for the decision-maker.
_DEFAULT_ELIMINATORY = 0.15

# Conflict flag written on an option that is viable but under a sufficiency threshold
BELOW_SUFFICIENCY_FLAG = "below_sufficiency"

# AI deployability multiplier range [1.0, 1.5]
_AI_MULTIPLIER_MIN = 1.0
_AI_MULTIPLIER_MAX = 1.5


# ── Settings helpers ──────────────────────────────────────────────────────────

def _get_float_setting(
    db: Session,
    key: str,
    default: float,
    tenant_id: str = "default",
) -> float:
    raw = get_setting(db, key, str(default), tenant_id)
    try:
        return float(raw)
    except (ValueError, TypeError):
        return default


def _get_json_setting(
    db: Session,
    key: str,
    default: dict,
    tenant_id: str = "default",
) -> dict:
    raw = get_setting(db, key, "", tenant_id)
    if not raw:
        return default
    parsed = safe_json_field(raw, default=JSON_INVALID)
    return parsed if isinstance(parsed, dict) else default


def _load_thresholds(db: Session, tenant_id: str = "default") -> dict[str, Any]:
    """Load all EUF thresholds from AppSettings with hardcoded fallbacks."""
    return {
        "usability_threshold":       _get_float_setting(db, "dom_dl.euf.usability.threshold",       0.45, tenant_id),
        "feasibility_threshold":     _get_float_setting(db, "dom_dl.euf.feasibility.threshold",     0.45, tenant_id),
        "usability_eliminatory":     _get_float_setting(db, "dom_dl.euf.usability.eliminatory",     _DEFAULT_ELIMINATORY, tenant_id),
        "feasibility_eliminatory":   _get_float_setting(db, "dom_dl.euf.feasibility.eliminatory",   _DEFAULT_ELIMINATORY, tenant_id),
        "usability_eliminatory_by_criterion":   _get_json_setting(db, "dom_dl.euf.usability.eliminatory_by_criterion",   {}, tenant_id),
        "feasibility_eliminatory_by_criterion": _get_json_setting(db, "dom_dl.euf.feasibility.eliminatory_by_criterion", {}, tenant_id),
        "reversibility_sensitivity": _get_float_setting(db, "dom_dl.euf.reversibility.sensitivity", 0.50, tenant_id),
        "usability_weights":         _get_json_setting( db, "dom_dl.euf.usability.weights",         _DEFAULT_USABILITY_WEIGHTS,  tenant_id),
        "feasibility_weights":       _get_json_setting( db, "dom_dl.euf.feasibility.weights",       _DEFAULT_FEASIBILITY_WEIGHTS, tenant_id),
    }


# ── Result dataclass ──────────────────────────────────────────────────────────

@dataclass
class EUFResult:
    """
    Return value from run_euf_pipeline().

    Mirrors the three EUF dimensions; None means not evaluated
    (e.g. feasibility is None when eligibility eliminated the option).
    """
    option_id:          int
    eligibility_result: str                    # passed / conditioned / eliminated
    eligibility_id:     Optional[int] = None
    usability_score:    Optional[float] = None
    usability_id:       Optional[int] = None
    usability_meets:    Optional[bool] = None
    feasibility_score:  Optional[float] = None
    feasibility_id:     Optional[int] = None
    feasibility_meets:  Optional[bool] = None
    reversibility_score: Optional[float] = None
    option_is_viable:   bool = False
    value_deficits:     list[str] = field(default_factory=list)
    fragility_flags:    list[str] = field(default_factory=list)
    pipeline_notes:     list[str] = field(default_factory=list)
    # dimensions ("usability", "feasibility") where the option is viable but below the
    # sufficiency threshold (satisficing zone)
    satisficing_zone:   list[str] = field(default_factory=list)
    # sub-criteria that fell under their eliminatory threshold (empty unless eliminated)
    eliminated_by:      list[str] = field(default_factory=list)


# ── 1. Eligibility ────────────────────────────────────────────────────────────

def compute_eligibility(
    db: Session,
    option: DecisionOption,
    user_id: int,
    eligibility_inputs: Optional[dict[str, Any]] = None,
) -> EligibilityCheck:
    """
    Evaluate Eligibility for a DecisionOption.

    eligibility_inputs (all optional, default True):
        compliance_ok           (bool)
        risk_tolerance_ok       (bool)
        policy_compatibility_ok (bool)
        strategic_criticality_ok (bool)
        conditions              (list[str]) — conditions for 'conditioned' result
        notes                   (dict[criterion → str]) — per-criterion rationale

    Logic:
        All four flags True           → passed
        Any flag False with condition → conditioned (constraint noted)
        Any flag False without condition → eliminated (hard incompatibility)

    Upserts: if an EligibilityCheck already exists for this option, it is
    overwritten (idempotent recompute).
    """
    inputs = eligibility_inputs or {}
    tenant_id = getattr(option, "tenant_id", "default") or "default"

    flags = {
        "compliance_ok":            bool(inputs.get("compliance_ok",            True)),
        "risk_tolerance_ok":        bool(inputs.get("risk_tolerance_ok",        True)),
        "policy_compatibility_ok":  bool(inputs.get("policy_compatibility_ok",  True)),
        "strategic_criticality_ok": bool(inputs.get("strategic_criticality_ok", True)),
    }

    conditions:  list[str] = inputs.get("conditions", [])
    notes_map:   dict[str, str] = inputs.get("notes", {})
    failed_flags = [k for k, v in flags.items() if not v]

    # Determine result
    if not failed_flags:
        result = "passed"
        elimination_reason = None
    elif conditions:
        result = "conditioned"
        elimination_reason = None
    else:
        result = "eliminated"
        elimination_reason = (
            "Hard incompatibility on: " + ", ".join(failed_flags) + ". "
            + "; ".join(
                f"{f}: {notes_map[f]}" for f in failed_flags if f in notes_map
            )
        )

    # Build criteria_detail trace
    criteria_detail = []
    for criterion, ok in flags.items():
        criteria_detail.append({
            "criterion": criterion,
            "result":    "passed" if ok else ("conditioned" if conditions else "eliminated"),
            "note":      notes_map.get(criterion, ""),
        })

    # Upsert
    check = option.eligibility
    if check is None:
        check = EligibilityCheck(
            option_id    = option.id,
            tenant_id    = tenant_id,
            evaluated_by = user_id,
            evaluated_at = utcnow(),
        )
        db.add(check)
        option.eligibility = check
    else:
        check.evaluated_by = user_id
        check.evaluated_at = utcnow()

    check.result                    = result
    check.compliance_ok             = flags["compliance_ok"]
    check.risk_tolerance_ok         = flags["risk_tolerance_ok"]
    check.policy_compatibility_ok   = flags["policy_compatibility_ok"]
    check.strategic_criticality_ok  = flags["strategic_criticality_ok"]
    check.criteria_detail           = json.dumps(criteria_detail,  ensure_ascii=False)
    check.conditions                = json.dumps(conditions,       ensure_ascii=False) if conditions else None
    check.elimination_reason        = elimination_reason
    check.updated_at                = utcnow()

    # Propagate to option status
    if result == "eliminated":
        option.status     = "ineligible"
        option.updated_at = utcnow()
    elif option.status == "generated":
        option.status     = "eligible"
        option.updated_at = utcnow()

    logger.info(
        "Option #%d Eligibility: %s (failed=%s)",
        option.id, result, failed_flags or "none",
    )
    return check


# ── 2. Usability ──────────────────────────────────────────────────────────────

def criteria_below_eliminatory(
    sub_scores: dict[str, Optional[float]],
    default_floor: float,
    by_criterion: Optional[dict[str, Any]] = None,
) -> list[str]:
    """Names of the sub-criteria whose score is under their eliminatory threshold.

    Sub-criteria without a score are ignored (nothing to disqualify on).
    `by_criterion` overrides the default floor for individual sub-criteria.
    """
    by_criterion = by_criterion or {}
    out: list[str] = []
    for criterion, score in sub_scores.items():
        if score is None:
            continue
        try:
            floor = float(by_criterion.get(criterion, default_floor))
        except (TypeError, ValueError):
            floor = default_floor
        if score < floor:
            out.append(criterion)
    return out


def set_below_sufficiency_flag(option: DecisionOption, dimension: str, below: bool) -> bool:
    """Add or remove the 'below_sufficiency:<dimension>' conflict flag. Returns True if changed."""
    flag = f"{BELOW_SUFFICIENCY_FLAG}:{dimension}"
    try:
        flags = safe_json_field(option.conflict_flags, default=[])
    except (json.JSONDecodeError, TypeError):
        flags = []
    present = flag in flags
    if below and not present:
        flags.append(flag)
    elif not below and present:
        flags.remove(flag)
    else:
        return False
    option.conflict_flags = json.dumps(flags)
    return True


def _weighted_score(
    sub_scores: dict[str, Optional[float]],
    weights: dict[str, float],
) -> tuple[float, list[str]]:
    """
    Compute weighted average of sub-criteria scores.
    Returns (total_score, value_deficits).
    Sub-criteria with None score are excluded from computation.
    """
    total_weight = 0.0
    weighted_sum = 0.0
    deficits: list[str] = []

    for criterion, weight in weights.items():
        score = sub_scores.get(criterion)
        if score is None:
            continue
        weighted_sum  += score * weight
        total_weight  += weight
        if score < _DEFICIT_THRESHOLD:
            deficits.append(
                f"{criterion.replace('_', ' ')} is below threshold "
                f"({score:.2f} < {_DEFICIT_THRESHOLD})"
            )

    if total_weight == 0:
        return 0.0, deficits

    return round(weighted_sum / total_weight, 4), deficits


def compute_usability(
    db: Session,
    option: DecisionOption,
    user_id: int,
    usability_inputs: Optional[dict[str, Any]] = None,
    thresholds: Optional[dict[str, Any]] = None,
) -> UsabilityScore:
    """
    Score the usability (value profile) of a DecisionOption.

    usability_inputs (all optional, default heuristic from variant):
        reusability             (float 0–1)
        governability           (float 0–1)
        cost_value_ratio        (float 0–1)
        feature_unlock_potential (float 0–1)
        scoring_notes           (str)

    The values come from evaluation_service (assessed by a person, or derived from facts); a missing one is left
    out of the weighted total, never replaced by a constant.

    Upserts: idempotent recompute.
    """
    inputs = usability_inputs or {}
    thr    = thresholds or {}
    threshold      = thr.get("usability_threshold", 0.45)
    weights        = thr.get("usability_weights", _DEFAULT_USABILITY_WEIGHTS)
    tenant_id      = getattr(option, "tenant_id", "default") or "default"

    # A criterion nobody assessed and nothing supports has no value (evaluation_service): it stays out of the total
    sub_scores: dict[str, Optional[float]] = {
        c: _clamp(inputs[c]) if inputs.get(c) is not None else None
        for c in ("reusability", "governability", "cost_value_ratio", "feature_unlock_potential")
    }

    total_score, deficits = _weighted_score(sub_scores, weights)
    if all(v is None for v in sub_scores.values()):
        total_score = None                      # nothing known: no score, rather than a zero
    meets = total_score is not None and total_score >= threshold

    # Upsert
    score_obj = option.usability
    if score_obj is None:
        score_obj = UsabilityScore(
            option_id    = option.id,
            tenant_id    = tenant_id,
            evaluated_by = user_id,
            evaluated_at = utcnow(),
        )
        db.add(score_obj)
        option.usability = score_obj
    else:
        score_obj.evaluated_by = user_id
        score_obj.evaluated_at = utcnow()

    score_obj.reusability              = sub_scores["reusability"]
    score_obj.governability            = sub_scores["governability"]
    score_obj.cost_value_ratio         = sub_scores["cost_value_ratio"]
    score_obj.feature_unlock_potential = sub_scores["feature_unlock_potential"]
    score_obj.total_score              = total_score
    score_obj.weights                  = json.dumps(weights,  ensure_ascii=False)
    score_obj.meets_threshold          = meets
    score_obj.threshold_used           = threshold
    score_obj.value_deficits           = json.dumps(deficits, ensure_ascii=False)
    score_obj.scoring_notes            = inputs.get("scoring_notes")
    score_obj.updated_at               = utcnow()

    logger.info(
        "Option #%d Usability: %s (threshold=%.2f, meets=%s, deficits=%d)",
        option.id, total_score, threshold, meets, len(deficits),
    )
    return score_obj


# ── 3. Feasibility ────────────────────────────────────────────────────────────

def compute_feasibility(
    db: Session,
    option: DecisionOption,
    user_id: int,
    feasibility_inputs: Optional[dict[str, Any]] = None,
    thresholds: Optional[dict[str, Any]] = None,
) -> FeasibilityScore:
    """
    Score the feasibility (execution viability) of a DecisionOption.

    feasibility_inputs (all optional, default heuristic from variant):
        dependencies_bound      (float 0–1)
        data_prerequisites_met  (float 0–1)
        skill_prerequisites_met (float 0–1)
        budget_available        (float 0–1)
        effort_absorbable       (float 0–1)
        ai_deployability        (float 0–1)
        ai_deployability_multiplier (float 1.0–1.5, default 1.0)
        resource_dependency_map (dict {resource_type: {available, required}})
        scoring_notes           (str)

    AI-deployability
    ----------------
    One rule: the effort the project can absorb is multiplied by ai_deployability_multiplier (1.0–1.5, from the
    part of the option's effort the AI policy authorises), and nothing else is.

    Fragility detection
    -------------------
    A sub-criterion with score < 0.30 is marked as a fragility flag:
    "this option collapses if [criterion] assumption fails".

    Upserts: idempotent recompute.
    """
    inputs    = feasibility_inputs or {}
    thr       = thresholds or {}
    threshold = thr.get("feasibility_threshold", 0.45)
    weights   = thr.get("feasibility_weights", _DEFAULT_FEASIBILITY_WEIGHTS)
    tenant_id = getattr(option, "tenant_id", "default") or "default"

    _CRITERIA = ("dependencies_bound", "data_prerequisites_met", "skill_prerequisites_met", "budget_available",
                 "effort_absorbable")
    sub_scores: dict[str, Optional[float]] = {
        c: _clamp(inputs[c]) if inputs.get(c) is not None else None for c in (*_CRITERIA, "ai_deployability")
    }
    # Where each value comes from: 'assessed' by a person, 'derived' from facts, 'not_assessed'
    basis = inputs.get("basis") or {}
    provenance = {c: "not_assessed" if sub_scores[c] is None else basis.get(c, "assessed") for c in _CRITERIA}

    # AI-deployability (DOM-DL §5.4) acts on the Effort only: it speeds up the execution of an option, it does not
    # bring a missing budget, skill or dependency. evaluation_service has already applied it to what it derives.
    ai_multiplier = max(_AI_MULTIPLIER_MIN, min(_AI_MULTIPLIER_MAX, float(inputs.get("ai_deployability_multiplier")
                                                                          or 1.0)))
    if not inputs.get("ai_applied") and sub_scores["effort_absorbable"] is not None:
        sub_scores["effort_absorbable"] = _clamp(sub_scores["effort_absorbable"] * ai_multiplier)

    raw_score, _ = _weighted_score(
        {k: v for k, v in sub_scores.items() if k != "ai_deployability"},
        weights,
    )

    known = any(sub_scores[c] is not None for c in _CRITERIA)
    total_score = round(raw_score, 4) if known else None        # nothing known: no score, rather than a zero

    # Fragility flags (score < 0.30)
    fragility_flags: list[str] = []
    for criterion, score in sub_scores.items():
        if criterion != "ai_deployability" and score is not None and score < 0.30:
            fragility_flags.append(
                f"Fragile: '{criterion.replace('_', ' ')}' score is critically low "
                f"({score:.2f}). Option collapses if this assumption fails."
            )

    # Resource dependency map
    rdm_raw = inputs.get("resource_dependency_map", {})
    rdm: dict[str, Any] = {}
    if rdm_raw and isinstance(rdm_raw, dict):
        for rtype, rdata in rdm_raw.items():
            available = float(rdata.get("available", 0))
            required  = float(rdata.get("required",  0))
            rdm[rtype] = {
                "available": available,
                "required":  required,
                "gap":       round(required - available, 2),
                "covered":   available >= required,
            }

    meets = total_score is not None and total_score >= threshold

    # Upsert
    score_obj = option.feasibility
    if score_obj is None:
        score_obj = FeasibilityScore(
            option_id    = option.id,
            tenant_id    = tenant_id,
            evaluated_by = user_id,
            evaluated_at = utcnow(),
        )
        db.add(score_obj)
        option.feasibility = score_obj
    else:
        score_obj.evaluated_by = user_id
        score_obj.evaluated_at = utcnow()

    score_obj.dependencies_bound      = sub_scores["dependencies_bound"]
    score_obj.data_prerequisites_met  = sub_scores["data_prerequisites_met"]
    score_obj.skill_prerequisites_met = sub_scores["skill_prerequisites_met"]
    score_obj.budget_available        = sub_scores["budget_available"]
    score_obj.effort_absorbable       = sub_scores["effort_absorbable"]
    score_obj.ai_deployability        = sub_scores["ai_deployability"]
    score_obj.ai_deployability_multiplier = ai_multiplier
    score_obj.total_score             = total_score
    score_obj.weights                 = json.dumps(weights,          ensure_ascii=False)
    score_obj.meets_threshold         = meets
    score_obj.threshold_used          = threshold
    score_obj.resource_dependency_map = json.dumps(rdm,              ensure_ascii=False) if rdm else None
    score_obj.fragility_flags         = json.dumps(fragility_flags,  ensure_ascii=False)
    score_obj.precondition_provenance = json.dumps(provenance,  ensure_ascii=False)
    score_obj.scoring_notes           = inputs.get("scoring_notes")
    score_obj.updated_at              = utcnow()

    logger.info(
        "Option #%d Feasibility: %s (raw=%.3f ai_mult=%.2f threshold=%.2f meets=%s fragile=%d)",
        option.id, total_score, raw_score, ai_multiplier, threshold, meets, len(fragility_flags),
    )
    return score_obj


# ── 4. Reversibility score (WP7 hook) ─────────────────────────────────────────

def _apply_reversibility_score(
    option: DecisionOption,
    thresholds: dict[str, Any],
) -> float:
    """
    Compute and store the DOM-DL Preferential Reversibility score.

    Score is derived from:
      - Template reversibility flags (from OptionLeverAction → LeverActionTemplate)
      - ImpactTriage.reversibility_flag on the parent case
      - Sensitivity weight from thresholds

    Returns score in [0.0, 1.0] where 1.0 = fully reversible.
    Written to option.reversibility_score for WP7 Pareto computation.

    The Delta of Perfection (gap from ideal) is also written here as a
    placeholder; WP7 will overwrite it with the actual Pareto-front distance.
    """
    sensitivity = thresholds.get("reversibility_sensitivity", 0.5)

    lever_actions = option.lever_actions or []
    if not lever_actions:
        # No lever actions → treat as neutral reversibility
        raw_rev = 0.5
    else:
        reversible_count = sum(
            1 for ola in lever_actions
            if (ola.reversible if ola.reversible is not None else (ola.template and ola.template.reversible))
        )
        raw_rev = reversible_count / len(lever_actions)

    # Blend with case-level triage flag
    case = option.case
    triage_flag: float = 1.0
    if case and case.impact_triage:
        triage_flag = 1.0 if case.impact_triage.reversibility_flag else 0.0

    # Weighted blend: template reversibility (1-sensitivity) + triage (sensitivity)
    rev_score = round(
        raw_rev * (1.0 - sensitivity) + triage_flag * sensitivity,
        4,
    )

    option.reversibility_score  = rev_score
    # ΔP (cost of the optimal option / cost of the sufficient option − 1, DF §5.5)
    # is a property of the whole option set: it is computed by pareto_service and
    # never here. Leave it unset so a stale per-option placeholder cannot be shown.
    option.delta_of_perfection  = None
    option.updated_at           = utcnow()

    return rev_score


# ── Main pipeline entry point ──────────────────────────────────────────────────

def _pipeline_inputs(db: Session, option: DecisionOption, cfg: dict[str, Any]) -> dict[str, dict]:
    """What each criterion is worth and why (evaluation_service); an explicit value of the caller comes first."""
    from packages.decisions.services import evaluation_service as ev_svc
    ev = ev_svc.evaluate(db, option)
    values = {c: (ev.get(c) or {}).get("value") for c in ev_svc.CRITERIA}
    ai = ev.get("ai") or {}
    return {
        "eligibility": {**ev_svc.eligibility_inputs(ev), **(cfg.get("eligibility") or {})},
        "usability": {**{c: values[c] for c in ev_svc.USABILITY}, **(cfg.get("usability") or {})},
        "feasibility": {
            **{c: values[c] for c in ev_svc.FEASIBILITY},
            "basis": {c: (ev.get(c) or {}).get("basis", "not_assessed") for c in ev_svc.FEASIBILITY},
            "ai_deployability": ai.get("authorised"), "ai_deployability_multiplier": ai.get("multiplier", 1.0),
            "ai_applied": True, **(cfg.get("feasibility") or {}),
        },
    }


def run_euf_pipeline(
    db: Session,
    option_id: int,
    user_id: int,
    euf_config: Optional[dict[str, Any]] = None,
) -> EUFResult:
    """
    Run the full EUF pipeline for a single DecisionOption.

    Parameters
    ----------
    db         : SQLAlchemy session (caller commits)
    option_id  : ID of the DecisionOption to evaluate
    user_id    : user triggering the evaluation (for audit)
    euf_config : optional overrides for inputs and thresholds:
        eligibility  : dict — passed to compute_eligibility()
        usability    : dict — passed to compute_usability()
        feasibility  : dict — passed to compute_feasibility()
        tenant_id    : str  — for AppSettings lookup (default: "default")

    Returns
    -------
    EUFResult with all dimension scores and the final is_viable flag.

    Side effects
    ------------
    - EligibilityCheck, UsabilityScore, FeasibilityScore rows upserted
    - option.status updated (eligible / ineligible / usable / feasible)
    - option.reversibility_score and delta_of_perfection written
    - Caller must commit

    Pipeline halt conditions
    ------------------------
    - Eligibility = eliminated  → stop; no Usability or Feasibility computed
    - Usability not met         → stop; no Feasibility computed
      (DOM-DL satisficing: don't assess executability of a low-value option)
    """
    cfg       = euf_config or {}
    tenant_id = cfg.get("tenant_id", "default")

    option = (
        db.query(DecisionOption)
        .filter(DecisionOption.id == option_id)
        .first()
    )
    if not option:
        raise ValueError(f"DecisionOption #{option_id} not found")

    if option.status == "no_option":
        return EUFResult(
            option_id          = option_id,
            eligibility_result = "eliminated",
            pipeline_notes     = ["No-option sentinel — EUF pipeline skipped."],
        )

    # Load thresholds (AppSettings + hardcoded fallbacks)
    thresholds = _load_thresholds(db, tenant_id)
    notes: list[str] = []
    was_selected = option.status == "selected"

    inputs = _pipeline_inputs(db, option, cfg)

    # ── Step 1: Eligibility ────────────────────────────────────────────────
    eli = compute_eligibility(
        db, option, user_id,
        eligibility_inputs=inputs["eligibility"],
    )
    db.flush()

    if eli.result == "eliminated":
        notes.append(f"Pipeline halted at Eligibility: {eli.elimination_reason}")
        return EUFResult(
            option_id          = option_id,
            eligibility_result = "eliminated",
            eligibility_id     = eli.id,
            option_is_viable   = False,
            pipeline_notes     = notes,
        )

    notes.append(f"Eligibility: {eli.result}")

    # ── Step 2: Usability ──────────────────────────────────────────────────
    usa = compute_usability(
        db, option, user_id,
        usability_inputs=inputs["usability"],
        thresholds=thresholds,
    )
    db.flush()

    deficits = []
    if usa.value_deficits:
        try:
            deficits = safe_json_field(usa.value_deficits, default=[])
        except (json.JSONDecodeError, TypeError):
            deficits = []

    usa_subs = {
        "reusability":              usa.reusability,
        "governability":            usa.governability,
        "cost_value_ratio":         usa.cost_value_ratio,
        "feature_unlock_potential": usa.feature_unlock_potential,
    }
    usa_elim = criteria_below_eliminatory(
        usa_subs,
        thresholds.get("usability_eliminatory", _DEFAULT_ELIMINATORY),
        thresholds.get("usability_eliminatory_by_criterion"),
    )
    zone: list[str] = []

    if usa_elim:
        notes.append(
            f"Pipeline halted at Usability: {', '.join(c.replace('_', ' ') for c in usa_elim)} "
            f"under the eliminatory threshold. "
            f"Deficits: {'; '.join(deficits[:2]) or 'none identified'}."
        )
        option.status     = "unusable"
        option.updated_at = utcnow()
        return EUFResult(
            option_id          = option_id,
            eligibility_result = eli.result,
            eligibility_id     = eli.id,
            usability_score    = usa.total_score,
            usability_id       = usa.id,
            usability_meets    = False,
            option_is_viable   = False,
            value_deficits     = deficits,
            eliminated_by      = usa_elim,
            pipeline_notes     = notes,
        )

    if usa.meets_threshold:
        notes.append(f"Usability: {_shown(usa.total_score)} ✓")
    else:
        # Satisficing zone: not eliminated, deprioritised, deficit annotated (DF §5.2)
        zone.append("usability")
        notes.append(
            f"Usability: {_shown(usa.total_score)} < sufficiency={usa.threshold_used:.2f} "
            f"— satisficing zone, deficit annotated: {'; '.join(deficits[:2]) or 'none identified'}."
        )
    set_below_sufficiency_flag(option, "usability", usa.total_score is not None and not usa.meets_threshold)
    option.status     = "usable"
    option.updated_at = utcnow()

    # ── Step 3: Feasibility ────────────────────────────────────────────────
    fea = compute_feasibility(
        db, option, user_id,
        feasibility_inputs=inputs["feasibility"],
        thresholds=thresholds,
    )
    db.flush()

    fragility: list[str] = []
    if fea.fragility_flags:
        try:
            fragility = safe_json_field(fea.fragility_flags, default=[])
        except (json.JSONDecodeError, TypeError):
            fragility = []

    # ── Step 4: Reversibility (WP7 hook) ──────────────────────────────────
    rev_score = _apply_reversibility_score(option, thresholds)

    # Final viability determination: only the eliminatory threshold disqualifies
    fea_subs = {
        "dependencies_bound":      fea.dependencies_bound,
        "data_prerequisites_met":  fea.data_prerequisites_met,
        "skill_prerequisites_met": fea.skill_prerequisites_met,
        "budget_available":        fea.budget_available,
        "effort_absorbable":       fea.effort_absorbable,
    }
    fea_elim = criteria_below_eliminatory(
        fea_subs,
        thresholds.get("feasibility_eliminatory", _DEFAULT_ELIMINATORY),
        thresholds.get("feasibility_eliminatory_by_criterion"),
    )
    is_viable = not fea_elim
    set_below_sufficiency_flag(option, "feasibility",
                               is_viable and fea.total_score is not None and not fea.meets_threshold)
    if is_viable:
        option.status     = "selected" if was_selected else "feasible"
        option.updated_at = utcnow()
        if fea.meets_threshold:
            notes.append(f"Feasibility: {_shown(fea.total_score)} ✓ → option is viable")
        else:
            zone.append("feasibility")
            notes.append(
                f"Feasibility: {_shown(fea.total_score)} < sufficiency={fea.threshold_used:.2f} "
                f"→ viable but in the satisficing zone (not a sufficient option)"
            )
    else:
        option.status     = "infeasible"
        option.updated_at = utcnow()
        notes.append(
            f"Feasibility: {', '.join(c.replace('_', ' ') for c in fea_elim)} "
            f"under the eliminatory threshold → option not feasible"
        )

    if fragility:
        notes.append(f"Fragility warnings: {len(fragility)}")

    notes.append(f"Reversibility score: {rev_score:.3f}")

    logger.info(
        "Option #%d EUF complete — eli=%s usa=%.3f fea=%.3f rev=%.3f viable=%s",
        option.id, eli.result,
        usa.total_score or 0,
        fea.total_score or 0,
        rev_score, is_viable,
    )

    return EUFResult(
        option_id           = option_id,
        eligibility_result  = eli.result,
        eligibility_id      = eli.id,
        usability_score     = usa.total_score,
        usability_id        = usa.id,
        usability_meets     = usa.meets_threshold,
        feasibility_score   = fea.total_score,
        feasibility_id      = fea.id,
        feasibility_meets   = fea.meets_threshold,
        reversibility_score = rev_score,
        option_is_viable    = is_viable,
        value_deficits      = deficits,
        fragility_flags     = fragility,
        pipeline_notes      = notes,
        satisficing_zone    = zone,
        eliminated_by       = fea_elim,
    )


def run_euf_pipeline_for_case(
    db: Session,
    case_id: int,
    user_id: int,
    euf_config: Optional[dict[str, Any]] = None,
) -> list[EUFResult]:
    """
    Run EUF pipeline for all generated/eligible options of a case.

    Skips rejected and no_option options.
    Returns list of EUFResult in option id order.
    Caller commits once after all options are evaluated.
    """
    from ..models import DecisionOption  # local import avoids circular

    options = (
        db.query(DecisionOption)
        .filter(
            DecisionOption.case_id == case_id,
            DecisionOption.status.notin_(["rejected", "no_option", "draft"]),
        )
        .order_by(DecisionOption.id)
        .all()
    )

    results: list[EUFResult] = []
    for opt in options:
        try:
            result = run_euf_pipeline(db, opt.id, user_id, euf_config)
            results.append(result)
        except Exception as exc:
            logger.error(
                "EUF pipeline failed for option #%d (case #%d): %s",
                opt.id, case_id, exc,
            )
            results.append(EUFResult(
                option_id          = opt.id,
                eligibility_result = "eliminated",
                pipeline_notes     = [f"Pipeline error: {exc}"],
            ))

    viable_count = sum(1 for r in results if r.option_is_viable)
    logger.info(
        "Case #%d: EUF complete — %d/%d options viable",
        case_id, viable_count, len(results),
    )
    return results


# ── Utility ───────────────────────────────────────────────────────────────────

def _shown(score: Optional[float]) -> str:
    return "not assessed" if score is None else f"{score:.3f}"


def _clamp(value: Any, lo: float = 0.0, hi: float = 1.0) -> Optional[float]:
    """Clamp a numeric value to [lo, hi], return None for non-numeric input."""
    if value is None:
        return None
    try:
        return max(lo, min(hi, float(value)))
    except (TypeError, ValueError):
        return None


def summarise_euf(result: EUFResult) -> dict[str, Any]:
    """Compact serialisable dict for API responses."""
    return {
        "option_id":          result.option_id,
        "eligibility":        result.eligibility_result,
        "usability":          round(result.usability_score, 3) if result.usability_score is not None else None,
        "usability_meets":    result.usability_meets,
        "feasibility":        round(result.feasibility_score, 3) if result.feasibility_score is not None else None,
        "feasibility_meets":  result.feasibility_meets,
        "reversibility":      round(result.reversibility_score, 3) if result.reversibility_score is not None else None,
        "is_viable":          result.option_is_viable,
        "value_deficits":     result.value_deficits,
        "fragility_flags":    result.fragility_flags,
        "notes":              result.pipeline_notes,
    }
