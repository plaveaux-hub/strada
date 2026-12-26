"""
packages/decisions/services/pareto_service.py
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

DOM-DL WP7 — Pareto Front, Satisficing & AI Policy Profile
===========================================================

Implements §5 and §8 of the DOM-DL paper (Laveaux 2026):

  1. Pareto Front Computation
     Given a set of viable options (post-EUF), identifies the non-dominated
     subset across the 3D space: Usability (U) × Feasibility (F) × Reversibility (R).

     An option A dominates B if A ≥ B on ALL three dimensions and A > B on
     at least one.  The Pareto front is the set of options not dominated by any other.

  2. Delta of Perfection
     For each option on the Pareto front, computes its distance from the
     theoretical optimum (1.0, 1.0, 1.0) using a weighted Euclidean distance.
     Options closest to the optimum are ranked first.

  3. Satisficing threshold check
     Options meeting all three dimension thresholds are marked 'satisficing'.
     The analyst sees only satisficing options by default — the Pareto front
     without the full option space.

  4. AI Policy Profile propagation
     Reads the project-level AI Policy Profile from AppSettings and propagates
     the ai_deployability_multiplier to FeasibilityScore rows, then re-scores
     affected options via the EUF service.

Public API
----------
  compute_pareto_front(db, case_id, user_id, pareto_config) → ParetoResult
  propagate_ai_policy(db, case_id, project_id, user_id)     → AIPolicyResult
  get_pareto_summary(db, case_id)                            → dict

AppSettings keys consumed
--------------------------
  dom_dl.pareto.usability_weight    (default 0.40)
  dom_dl.pareto.feasibility_weight  (default 0.40)
  dom_dl.pareto.reversibility_weight (default 0.20)
  dom_dl.euf.sufficiency.<criterion> (default 0: no threshold of its own)
"""

from __future__ import annotations
from core.timeutil import utcnow

import logging
import math
from dataclasses import dataclass, field
from typing import Any, Optional

from sqlalchemy.orm import Session

from ..models import (
    DecisionOption,
)
from core.models import get_setting
from core.ai_json import safe_json_field

logger = logging.getLogger("strada.decisions.pareto")


# ── Default weights for Pareto distance ───────────────────────────────────────

_DEFAULT_PARETO_WEIGHTS = {
    "usability":    0.40,
    "feasibility":  0.40,
    "reversibility": 0.20,
}


# ── Data structures ────────────────────────────────────────────────────────────

@dataclass
class OptionPoint:
    """3D point in the EUF space for one option."""
    option_id:   int
    option:      DecisionOption
    usability:   float   # U axis [0, 1]
    feasibility: float   # F axis [0, 1]
    reversibility: float # R axis [0, 1]

    @property
    def coordinates(self) -> tuple[float, float, float]:
        return (self.usability, self.feasibility, self.reversibility)

    def dominates(self, other: "OptionPoint") -> bool:
        """True if self Pareto-dominates other (≥ on all axes, > on at least one)."""
        u_ok = self.usability   >= other.usability
        f_ok = self.feasibility >= other.feasibility
        r_ok = self.reversibility >= other.reversibility
        strict = (
            self.usability   > other.usability  or
            self.feasibility > other.feasibility or
            self.reversibility > other.reversibility
        )
        return u_ok and f_ok and r_ok and strict


@dataclass
class ParetoResult:
    """Return value from compute_pareto_front()."""
    case_id:           int
    total_options:     int
    front_size:        int
    satisficing_count: int
    ranked_option_ids: list[int]          # Pareto front options, ranked by delta
    dominated_option_ids: list[int]       # options NOT on the front
    no_satisficing:    bool               # True if no option meets all thresholds
    notes:             list[str] = field(default_factory=list)


@dataclass
class AIPolicyResult:
    """Return value from propagate_ai_policy()."""
    case_id:         int
    multiplier_used: float
    options_updated: int
    options_rescored: int
    notes:           list[str] = field(default_factory=list)


# ── Settings helpers ──────────────────────────────────────────────────────────

def _float_setting(db: Session, key: str, default: float,
                   tenant_id: str = "default") -> float:
    raw = get_setting(db, key, str(default), tenant_id)
    try:
        return float(raw)
    except (ValueError, TypeError):
        return default


def _load_pareto_weights(db: Session, tenant_id: str = "default") -> dict[str, float]:
    return {
        "usability":    _float_setting(db, "dom_dl.pareto.usability_weight",    0.40, tenant_id),
        "feasibility":  _float_setting(db, "dom_dl.pareto.feasibility_weight",  0.40, tenant_id),
        "reversibility": _float_setting(db, "dom_dl.pareto.reversibility_weight", 0.20, tenant_id),
    }


def _load_satisficing_thresholds(db: Session, tenant_id: str = "default") -> dict[str, float]:
    """Load per-dimension satisficing thresholds (same as EUF thresholds by default)."""
    return {
        "usability":    _float_setting(db, "dom_dl.euf.usability.threshold",   0.45, tenant_id),
        "feasibility":  _float_setting(db, "dom_dl.euf.feasibility.threshold",  0.45, tenant_id),
        "reversibility": _float_setting(db, "dom_dl.pareto.reversibility_min", 0.30, tenant_id),
    }


# ── Core Pareto algorithms ────────────────────────────────────────────────────

def _build_option_points(options: list[DecisionOption]) -> list[OptionPoint]:
    """
    Build OptionPoint objects from viable options.
    Only options with all three scores available are included.
    """
    points: list[OptionPoint] = []
    for opt in options:
        u = opt.usability.total_score    if opt.usability    else None
        f = opt.feasibility.total_score  if opt.feasibility  else None
        r = opt.reversibility_score

        if u is None or f is None or r is None:
            logger.debug("Option #%d skipped — missing EUF scores", opt.id)
            continue

        points.append(OptionPoint(
            option_id    = opt.id,
            option       = opt,
            usability    = float(u),
            feasibility  = float(f),
            reversibility = float(r),
        ))
    return points


def _compute_non_dominated(points: list[OptionPoint]) -> tuple[list[OptionPoint], list[OptionPoint]]:
    """
    Identify the non-dominated (Pareto) front.

    Returns (front, dominated):
        front     — options not dominated by any other
        dominated — options dominated by at least one option on the front
    """
    front:     list[OptionPoint] = []
    dominated: list[OptionPoint] = []

    for candidate in points:
        is_dominated = False
        for other in points:
            if other.option_id == candidate.option_id:
                continue
            if other.dominates(candidate):
                is_dominated = True
                break
        if is_dominated:
            dominated.append(candidate)
        else:
            front.append(candidate)

    return front, dominated


def _delta_of_perfection(
    point: OptionPoint,
    weights: dict[str, float],
) -> float:
    """
    Weighted Euclidean distance from (1.0, 1.0, 1.0) — the theoretical optimum.

    delta = sqrt(
        w_u * (1 - U)² + w_f * (1 - F)² + w_r * (1 - R)²
    )

    Normalised to [0, 1] by dividing by sqrt(w_u + w_f + w_r).
    Lower is better: delta = 0.0 means perfect option on all dimensions.
    """
    w_u = weights.get("usability",    0.40)
    w_f = weights.get("feasibility",  0.40)
    w_r = weights.get("reversibility", 0.20)

    raw = math.sqrt(
        w_u * (1.0 - point.usability)   ** 2 +
        w_f * (1.0 - point.feasibility) ** 2 +
        w_r * (1.0 - point.reversibility) ** 2
    )

    # Normalisation factor: max possible distance
    max_dist = math.sqrt(w_u + w_f + w_r)
    if max_dist == 0:
        return 0.0

    return round(raw / max_dist, 4)


def _is_satisficing(
    point: OptionPoint,
    thresholds: dict[str, float],
) -> bool:
    """
    DOM-DL satisficing check: option meets minimum sufficiency threshold
    on ALL three dimensions simultaneously.
    """
    return (
        point.usability    >= thresholds.get("usability",    0.45) and
        point.feasibility  >= thresholds.get("feasibility",  0.45) and
        point.reversibility >= thresholds.get("reversibility", 0.30)
    )


# ── Main Pareto computation ────────────────────────────────────────────────────

def _incomplete(option: DecisionOption) -> bool:
    """Does the option have criteria nobody assessed? (An option evaluated before that was recorded has none.)"""
    from packages.decisions.services.evaluation_service import unassessed
    return isinstance(option.evaluation, str) and bool(unassessed(option))


def option_is_sufficient(db: Session, option: DecisionOption, tenant_id: str = "default") -> bool:
    """Is an option above every sufficiency threshold (total scores, and any set per criterion)?"""
    if _incomplete(option):
        return False                            # not known yet is not sufficient
    points = _build_option_points([option])
    return bool(points) and _is_satisficing(points[0], _load_satisficing_thresholds(db, tenant_id)) \
        and not criteria_below_sufficiency(db, option)


def criteria_below_sufficiency(db: Session, option: DecisionOption) -> list[str]:
    """Criteria under the sufficiency threshold the project set for them (dom_dl.euf.sufficiency.<criterion>, 0 = none)."""
    from packages.decisions.services.evaluation_service import FEASIBILITY, USABILITY
    out = []
    for names, scores in ((USABILITY, option.usability), (FEASIBILITY, option.feasibility)):
        for name in names:
            value = getattr(scores, name, None) if scores else None
            if value is not None and value < _float_setting(db, f"dom_dl.euf.sufficiency.{name}", 0.0):
                out.append(name)
    return out


def _option_cost(option: DecisionOption) -> float:
    """Effort of the option in person-days, from its own actions (DOM-DL §5.5)."""
    from packages.decisions.services.evaluation_service import effort_of
    return effort_of(option) or 0.5


def _delta_of_perfection_cost_ratio(
    front_with_score: list[tuple[float, OptionPoint]],
    thresholds: dict[str, float],
) -> Optional[float]:
    """DOM-DL ADH-02 — ΔP as defined by the DF (§5.5).

    ΔP = (cost of the optimal option / cost of the sufficient option) − 1

      - optimal    : the option with the highest weighted EUF total score
      - sufficient : the lowest-cost option that satisfies ALL sufficiency
                     thresholds (the "good enough" option)

    Returns the ratio (>= 0 normally; 0 when optimal == sufficient or cheaper),
    or None when there is no satisficing option to compare against.

    Interpretation against perfection tolerance (handled by the caller):
      ΔP > tolerance  → the optimal option costs disproportionately more than a
                        sufficient one; prefer the sufficient option.
      ΔP <= tolerance → the optimal option is within reach; it may be preferred.
    """
    if not front_with_score:
        return None

    # Optimal = best weighted score (front_with_score is sorted best-first).
    optimal_pt = front_with_score[0][1]

    # Sufficient = lowest-cost option meeting all sufficiency thresholds.
    satisficing = [pt for _s, pt in front_with_score if _is_satisficing(pt, thresholds)]
    if not satisficing:
        return None
    sufficient_pt = min(satisficing, key=lambda pt: _option_cost(pt.option))

    cost_optimal    = _option_cost(optimal_pt.option)
    cost_sufficient = _option_cost(sufficient_pt.option)
    if cost_sufficient <= 0:
        return None

    ratio = (cost_optimal / cost_sufficient) - 1.0
    # ΔP is a non-negative "extra cost for perfection"; clamp tiny negatives to 0.
    return round(max(0.0, ratio), 4)


def compute_pareto_front(
    db: Session,
    case_id: int,
    user_id: int,
    pareto_config: Optional[dict[str, Any]] = None,
) -> ParetoResult:
    """
    Compute the Pareto front for all viable options of a DecisionCase.

    Steps:
      1. Load all feasible options (status='feasible') with EUF scores
      2. Build 3D (U, F, R) points
      3. Identify non-dominated front
      4. Compute Delta of Perfection per front option
      5. Rank by ascending delta (closest to optimum first)
      6. Check satisficing threshold on ranked options
      7. Write pareto_rank and delta_of_perfection back to DecisionOption rows

    Parameters
    ----------
    pareto_config:
        tenant_id          (str)   — for AppSettings lookup
        include_ineligible (bool)  — include ineligible options (default False)

    Side effects
    ------------
    - option.pareto_rank written for all evaluated options
      (front options get 1..N; dominated options get None)
    - option.delta_of_perfection overwritten with Pareto-distance value
    - Caller commits
    """
    cfg       = pareto_config or {}
    tenant_id = cfg.get("tenant_id", "default")

    weights    = _load_pareto_weights(db, tenant_id)
    thresholds = _load_satisficing_thresholds(db, tenant_id)

    # Load options
    status_filter = ["feasible", "selected"]
    if cfg.get("include_ineligible", False):
        status_filter.extend(["ineligible", "unusable", "infeasible"])

    options = (
        db.query(DecisionOption)
        .filter(
            DecisionOption.case_id == case_id,
            DecisionOption.status.in_(status_filter),
        )
        .all()
    )

    notes: list[str] = []
    for option in options:                      # a rank of an earlier run never survives
        option.pareto_rank = option.pareto_distance = option.delta_of_perfection = None
    db.query(DecisionOption).filter(
        DecisionOption.case_id == case_id, DecisionOption.status.notin_(status_filter)).update(
        {DecisionOption.pareto_rank: None, DecisionOption.delta_of_perfection: None}, synchronize_session="fetch")

    if not options:
        notes.append("No feasible options found — Pareto front is empty.")
        return ParetoResult(
            case_id           = case_id,
            total_options     = 0,
            front_size        = 0,
            satisficing_count = 0,
            ranked_option_ids = [],
            dominated_option_ids = [],
            no_satisficing    = True,
            notes             = notes,
        )

    # An option with criteria nobody assessed would be ranked on the few that are known, often the good ones:
    # as soon as one option is fully assessed, only those are compared; before that the ranking is provisional.
    points = _build_option_points(options)
    complete = [pt for pt in points if not _incomplete(pt.option)]
    if complete and len(complete) < len(points):
        notes.append(f"{len(points) - len(complete)} option(s) left out of the ranking: criteria not assessed.")
        points = complete
    elif points and not complete:
        notes.append("Provisional ranking: every option still has criteria to assess.")

    if not points:
        notes.append(
            f"Found {len(options)} option(s) but none have complete EUF scores. "
            "Run EUF pipeline first."
        )
        return ParetoResult(
            case_id           = case_id,
            total_options     = len(options),
            front_size        = 0,
            satisficing_count = 0,
            ranked_option_ids = [],
            dominated_option_ids = [o.id for o in options],
            no_satisficing    = True,
            notes             = notes,
        )

    # Compute Pareto front
    front, dominated = _compute_non_dominated(points)

    # Compute geometric Pareto distance for front options and sort (ranking basis)
    front_with_dist: list[tuple[float, OptionPoint]] = []
    for pt in front:
        dist = _delta_of_perfection(pt, weights)
        front_with_dist.append((dist, pt))

    front_with_dist.sort(key=lambda x: x[0])  # ascending distance = best first
    # Keep the legacy alias so downstream references continue to work.
    front_with_delta = front_with_dist

    # ── DOM-DL ADH-02 — ΔP as the DF cost-ratio (not the geometric distance) ──
    # The geometric distance to the ideal point is the Pareto *distance* and is
    # stored as such. delta_of_perfection now carries the DF (§5.5) cost-ratio:
    # the extra cost of the optimal option relative to a sufficient one.
    perfection_tolerance = _float_setting(
        db, "dom_dl.euf.perfection_tolerance", 0.30, tenant_id
    )
    delta_p_ratio = _delta_of_perfection_cost_ratio(front_with_dist, thresholds)

    # Write pareto_rank, pareto_distance (geometric) and delta_of_perfection (ΔP)
    for rank, (dist, pt) in enumerate(front_with_dist, start=1):
        pt.option.pareto_rank         = rank
        pt.option.pareto_distance     = dist
        pt.option.delta_of_perfection = delta_p_ratio
        pt.option.updated_at          = utcnow()

    # Clear rank for dominated options (still record their geometric distance)
    for pt in dominated:
        pt.option.pareto_rank         = None
        pt.option.pareto_distance     = _delta_of_perfection(pt, weights)
        pt.option.delta_of_perfection = delta_p_ratio
        pt.option.updated_at          = utcnow()

    # Satisficing check
    satisficing_points = [
        pt for _, pt in front_with_delta
        if _is_satisficing(pt, thresholds)
    ]
    satisficing_count = len(satisficing_points)
    no_satisficing    = satisficing_count == 0

    ranked_ids   = [pt.option_id for _, pt in front_with_delta]
    dominated_ids = [pt.option_id for pt in dominated]

    # Log
    notes.append(
        f"Pareto front: {len(front_with_delta)} option(s) out of {len(points)} evaluated."
    )
    notes.append(
        f"Satisficing (all thresholds met): {satisficing_count} option(s)."
    )
    if no_satisficing:
        notes.append(
            "No option meets all satisficing thresholds simultaneously. "
            "DOM-DL no-satisficing path: consider relaxing a threshold or "
            "acquiring resources (WP9 validation workflow)."
        )
    if front_with_delta:
        best_delta, best_pt = front_with_delta[0]
        notes.append(
            f"Best option: #{best_pt.option_id} "
            f"(U={best_pt.usability:.3f}, F={best_pt.feasibility:.3f}, "
            f"R={best_pt.reversibility:.3f}, dist={best_delta:.4f})"
        )

    # DOM-DL ADH-02 — Delta of Perfection decision rule (DF §5.5)
    if delta_p_ratio is not None:
        if delta_p_ratio > perfection_tolerance:
            notes.append(
                f"Delta of Perfection ΔP={delta_p_ratio:.2f} exceeds tolerance "
                f"{perfection_tolerance:.2f}: the optimal option costs "
                f"disproportionately more than a sufficient one — DOM-DL prefers "
                f"the sufficient (good-enough) option."
            )
        else:
            notes.append(
                f"Delta of Perfection ΔP={delta_p_ratio:.2f} is within tolerance "
                f"{perfection_tolerance:.2f}: the optimal option is within reach "
                f"and may be preferred."
            )

    logger.info(
        "Case #%d Pareto: %d options evaluated, front=%d, satisficing=%d",
        case_id, len(points), len(front), satisficing_count,
    )

    return ParetoResult(
        case_id           = case_id,
        total_options     = len(options),
        front_size        = len(front),
        satisficing_count = satisficing_count,
        ranked_option_ids = ranked_ids,
        dominated_option_ids = dominated_ids,
        no_satisficing    = no_satisficing,
        notes             = notes,
    )


# ── AI Policy Profile propagation ─────────────────────────────────────────────

def propagate_ai_policy(
    db: Session,
    case_id: int,
    project_id: int,
    user_id: int,
    ai_policy_config: Optional[dict[str, Any]] = None,
) -> AIPolicyResult:
    """Evaluate the options of a case again under the project's active AI policy profile. Same rule as anywhere
    else (evaluation_service.ai_effect): the multiplier acts on the Effort, for the authorised part of it."""
    from packages.decisions.services.evaluation_service import rerun_case
    options = db.query(DecisionOption).filter(
        DecisionOption.case_id == case_id, DecisionOption.status.notin_(["rejected", "no_option", "draft"])).all()
    before = {o.id: o.feasibility.total_score if o.feasibility else None for o in options}
    rerun_case(db, case_id, user_id)
    multipliers = [o.feasibility.ai_deployability_multiplier or 1.0 for o in options if o.feasibility]
    changed = sum(1 for o in options if o.feasibility and o.feasibility.total_score != before[o.id])
    return AIPolicyResult(case_id=case_id, multiplier_used=max(multipliers, default=1.0),
                          options_updated=len(multipliers), options_rescored=changed,
                          notes=[f"{len(multipliers)} option(s) evaluated again under the AI policy, {changed} changed."])


def get_pareto_summary(db: Session, case_id: int) -> dict[str, Any]:
    """
    Return a compact Pareto summary for the API and UI.
    Does NOT recompute — reads stored pareto_rank and delta values.
    """
    options = (
        db.query(DecisionOption)
        .filter(
            DecisionOption.case_id == case_id,
            DecisionOption.status.notin_(["rejected", "no_option"]),
        )
        .order_by(
            DecisionOption.pareto_rank.asc().nullslast(),
            DecisionOption.id,
        )
        .all()
    )

    front_options     = [o for o in options if o.pareto_rank is not None]
    dominated_options = [o for o in options if o.pareto_rank is None and o.status == "feasible"]

    def _point(o: DecisionOption) -> dict:
        return {
            "id":                  o.id,
            "title":               o.title,
            "variant":             o.variant,
            "status":              o.status,
            "pareto_rank":         o.pareto_rank,
            "delta_of_perfection": round(o.delta_of_perfection, 4) if o.delta_of_perfection is not None else None,
            "pareto_distance":     round(o.pareto_distance, 4) if o.pareto_distance is not None else None,
            "reversibility_score": round(o.reversibility_score, 3) if o.reversibility_score is not None else None,
            "usability":           round(o.usability.total_score, 3) if o.usability and o.usability.total_score is not None else None,
            "feasibility":         round(o.feasibility.total_score, 3) if o.feasibility and o.feasibility.total_score is not None else None,
        }

    return {
        "case_id":          case_id,
        "front":            [_point(o) for o in front_options],
        "dominated":        [_point(o) for o in dominated_options],
        "front_size":       len(front_options),
        "no_satisficing":   not any(
            o.pareto_rank is not None and o.status == "feasible"
            for o in options
        ),
    }


def summarise_pareto(result: ParetoResult) -> dict[str, Any]:
    """Compact serialisable dict for API responses."""
    return {
        "case_id":              result.case_id,
        "total_options":        result.total_options,
        "front_size":           result.front_size,
        "satisficing_count":    result.satisficing_count,
        "no_satisficing":       result.no_satisficing,
        "ranked_option_ids":    result.ranked_option_ids,
        "dominated_option_ids": result.dominated_option_ids,
        "notes":                result.notes,
    }
