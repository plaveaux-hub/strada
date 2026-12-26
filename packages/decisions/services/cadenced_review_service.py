"""
packages/decisions/services/cadenced_review_service.py
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

DOM-DL WP11 — Cadenced Governance & ExCom Decision Pack
=========================================================
Implements §4 (cadenced regime) of the DOM-DL paper.

Unlike the continuous regime (signals → case → option → validate),
the cadenced regime is time-driven:
  1. A CadencedReview is created for a governance cycle (quarterly, annual…)
  2. The portfolio snapshot is taken (extends existing ExCom payload)
  3. Strategic Decision Cases are surfaced for ExCom presentation
  4. The ExCom Decision Pack is assembled (trade-offs, budget, reversibility)
  5. The review is published / presented / closed

Public API
----------
  create_review(db, project_id, user_id, inputs)  → CadencedReview
  build_snapshot(db, review_id, user_id)           → CadencedReview  (takes portfolio snapshot)
  get_decision_pack(db, review_id)                 → dict             (ExCom Decision Pack)
  publish_review(db, review_id, user_id)           → CadencedReview
  list_reviews(db, project_id)                     → list[dict]
  serialise_review(review)                         → dict

ExCom Decision Pack structure
------------------------------
  {
    "review":           {label, period, frequency, status},
    "portfolio":        {sdri, bt_alignment_summary, tensions, signals},
    "critical_cases":   [{case_id, title, status, authority, option, pareto, reversible}],
    "trade_offs":       [{case_id, option_id, u_score, f_score, r_score, delta}],
    "budget_envelope":  {total, allocated, available, cases_with_budget_impact},
    "reversibility_flags": [{case_id, option_title, reversibility_score, flag}],
    "no_option_cases":  [{case_id, title}],
    "recommendation_summary": str,
  }
"""

from __future__ import annotations
from core.timeutil import utcnow

import json
import logging
from datetime import datetime
from typing import Any, Optional

from sqlalchemy.orm import Session
from core.ai_json import JSON_INVALID, safe_json_field

from core.models import (
    CadencedReview,
    DecisionCase,
    DecisionOption,
    CADENCED_REVIEW_STATUSES,
    CADENCE_FREQUENCIES,
)

logger = logging.getLogger("strada.decisions.cadenced")


# ── Helpers ────────────────────────────────────────────────────────────────────

def _j(val: Any) -> str:
    return json.dumps(val, ensure_ascii=False)

def _load(text_val: Optional[str], default: Any = None) -> Any:
    if not text_val:
        return default
    parsed = safe_json_field(text_val, default=JSON_INVALID)
    return default if parsed is JSON_INVALID else parsed


# ── Strategic cases loader ─────────────────────────────────────────────────────

def _load_strategic_cases(db: Session, project_id: int) -> list[dict]:
    """
    Load all non-closed, non-abandoned cases with their key decision data.
    Prioritises: validated > options_ready > qualified > draft.
    """
    cases = (
        db.query(DecisionCase)
        .filter(
            DecisionCase.project_id == project_id,
            DecisionCase.status.notin_(["closed", "abandoned"]),
        )
        .order_by(DecisionCase.updated_at.desc())
        .all()
    )

    result: list[dict] = []
    for case in cases:
        triage = case.impact_triage

        # Find best option (selected > feasible, highest pareto rank)
        selected_opt = None
        all_opts = [
            o for o in (case.impact_triage and [] or [])
        ]
        # Query options directly
        opts = (
            db.query(DecisionOption)
            .filter(
                DecisionOption.case_id == case.id,
                DecisionOption.status.in_(["selected", "feasible"]),
            )
            .order_by(
                DecisionOption.pareto_rank.asc().nullslast(),
                DecisionOption.id,
            )
            .first()
        )
        selected_opt = opts

        result.append({
            "case_id":        case.id,
            "title":          case.title,
            "status":         case.status,
            "severity":       case.severity,
            "trigger_type":   case.trigger_type,
            "authority_level": triage.authority_level if triage else None,
            "no_option":      case.no_option_detected,
            "selected_option": {
                "id":          selected_opt.id,
                "title":       selected_opt.title,
                "variant":     selected_opt.variant,
                "pareto_rank": selected_opt.pareto_rank,
                "reversibility_score": round(selected_opt.reversibility_score, 3)
                    if selected_opt.reversibility_score is not None else None,
                "usability":   round(selected_opt.usability.total_score, 3)
                    if selected_opt.usability and selected_opt.usability.total_score else None,
                "feasibility": round(selected_opt.feasibility.total_score, 3)
                    if selected_opt.feasibility and selected_opt.feasibility.total_score else None,
            } if selected_opt else None,
            "updated_at": case.updated_at.isoformat() if case.updated_at else None,
        })

    return result


def _build_budget_envelope(db: Session, project_id: int, strategic_cases: list[dict]) -> dict[str, Any]:
    """What the open decisions ask for, against what the project said it has, and what its realizations already
    commit on the capabilities concerned. Figures nobody gave are left out, not replaced."""
    from core.models import DCRELink, REPlan
    from packages.decisions.services import evaluation_service as ev
    from packages.decisions.services.action_library_service import means
    from packages.decisions.services.propagation_service import reach
    from packages.matrices.services.re_plan_service import COMMITTED_LIFECYCLES
    effort = cost = 0.0
    without_cost, dcs = 0, set()
    for c in strategic_cases:
        case = db.get(DecisionCase, c["case_id"])
        dcs |= set(reach(db, case)["affected"])
        option = db.get(DecisionOption, c["selected_option"]["id"]) if c.get("selected_option") else None
        if option is not None:
            effort += ev.effort_of(option) or 0
            amount = ev.cost_of(option)
            cost += amount or 0
            without_cost += amount is None
    out: dict[str, Any] = {
        "cases_with_budget_impact": sum(1 for c in strategic_cases
                                        if c.get("authority_level") in ("level_2", "level_3")),
        "level_3_cases": sum(1 for c in strategic_cases if c.get("authority_level") == "level_3"),
        "no_option_cases": sum(1 for c in strategic_cases if c.get("no_option")),
        "effort_days_requested": round(effort, 1), "cost_requested": round(cost, 2),
        "options_without_cost": without_cost,
    }
    have = means(db, project_id)
    if have["capacity_days"] is not None:
        out["capacity_days_available"] = have["capacity_days"]
    if have["budget"] is not None:
        out["budget_available"] = have["budget"]
    if dcs:
        plans = db.query(REPlan).join(DCRELink, DCRELink.re_node_id == REPlan.re_node_id).filter(
            DCRELink.project_id == project_id, DCRELink.dc_node_id.in_(dcs), DCRELink.dc_action.isnot(None)).distinct()
        committed: dict[str, float] = {}
        for p in plans:
            if p.lifecycle in COMMITTED_LIFECYCLES and p.build_budget is not None:
                committed[p.currency or "—"] = committed.get(p.currency or "—", 0.0) + float(p.build_budget)
        for currency, amount in sorted(committed.items()):
            out[f"build_budget_committed_{currency}"] = round(amount, 2)
    return out


def _build_reversibility_flags(strategic_cases: list[dict]) -> list[dict]:
    """Surface low-reversibility options for ExCom attention."""
    flags: list[dict] = []
    for case in strategic_cases:
        opt = case.get("selected_option")
        if not opt:
            continue
        rev = opt.get("reversibility_score")
        if rev is not None and rev < 0.40:
            flags.append({
                "case_id":          case["case_id"],
                "case_title":       case["title"],
                "option_id":        opt["id"],
                "option_title":     opt["title"],
                "reversibility":    rev,
                "flag":             "irreversible_commitment",
                "attention":        rev < 0.20,  # critical if < 0.20
            })
    return sorted(flags, key=lambda x: x["reversibility"])


def _build_trade_offs(strategic_cases: list[dict]) -> list[dict]:
    """Build U × F × R trade-off table for ExCom."""
    trade_offs: list[dict] = []
    for case in strategic_cases:
        opt = case.get("selected_option")
        if not opt:
            continue
        trade_offs.append({
            "case_id":   case["case_id"],
            "case_title": case["title"][:60],
            "option_id": opt["id"],
            "variant":   opt.get("variant"),
            "usability": opt.get("usability"),
            "feasibility": opt.get("feasibility"),
            "reversibility": opt.get("reversibility_score"),
            "pareto_rank": opt.get("pareto_rank"),
            "authority_level": case.get("authority_level"),
        })
    return sorted(trade_offs, key=lambda x: (x.get("pareto_rank") or 99, x["case_id"]))


def _build_recommendation_summary(
    strategic_cases: list[dict],
    reversibility_flags: list[dict],
) -> str:
    """Auto-generate a plain-text recommendation summary for ExCom."""
    total    = len(strategic_cases)
    validated = sum(1 for c in strategic_cases if c["status"] == "validated")
    pending  = sum(1 for c in strategic_cases if c["status"] == "options_ready")
    no_opt   = sum(1 for c in strategic_cases if c.get("no_option"))
    irrev    = sum(1 for f in reversibility_flags if f.get("attention"))

    parts: list[str] = []
    if total == 0:
        return "No active decision cases for this review period."

    parts.append(
        f"{total} active decision case(s): "
        f"{validated} validated, {pending} pending validation"
        + (f", {no_opt} no-option" if no_opt else "") + "."
    )
    if irrev:
        parts.append(
            f"⚠ {irrev} option(s) involve irreversible commitments "
            "requiring ExCom attention."
        )
    if pending:
        parts.append(
            f"{pending} case(s) require validation before execution can proceed."
        )
    return " ".join(parts)


# ══════════════════════════════════════════════════════════════════════════════
# Public API
# ══════════════════════════════════════════════════════════════════════════════

def create_review(
    db: Session,
    project_id: int,
    user_id: int,
    inputs: dict[str, Any],
) -> CadencedReview:
    """
    Create a new CadencedReview.

    Required inputs:
      review_label  (str)

    Optional inputs:
      frequency     monthly | quarterly | semi_annual | annual (default: quarterly)
      period_start  (str)  YYYY-MM or YYYY-QN
      period_end    (str)
      review_date   (ISO 8601 datetime str)
      executive_notes (str)
      agenda_items  (list[{item, owner, decision_required}])
    """
    label = (inputs.get("review_label") or "").strip()
    if not label:
        raise ValueError("review_label is required")

    frequency = inputs.get("frequency", "quarterly")
    if frequency not in CADENCE_FREQUENCIES:
        raise ValueError(f"Invalid frequency '{frequency}'")

    review_date = None
    raw_date = inputs.get("review_date")
    if raw_date:
        try:
            review_date = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
        except (ValueError, TypeError):
            pass

    from core.models import Project
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise ValueError(f"Project #{project_id} not found")

    review = CadencedReview(
        project_id      = project_id,
        review_label    = label,
        frequency       = frequency,
        status          = "draft",
        period_start    = inputs.get("period_start"),
        period_end      = inputs.get("period_end"),
        review_date     = review_date,
        executive_notes = (inputs.get("executive_notes") or "").strip() or None,
        agenda_items    = _j(inputs.get("agenda_items", [])),
        tenant_id       = getattr(project, "tenant_id", "default") or "default",
        created_by      = user_id,
        created_at      = utcnow(),
        updated_at      = utcnow(),
    )
    db.add(review)
    db.flush()

    logger.info(
        "CadencedReview #%s created for project #%s: %s",
        review.id, project_id, label,
    )
    return review


def build_snapshot(
    db: Session,
    review_id: int,
    user_id: int,
) -> CadencedReview:
    """
    Take a portfolio snapshot for a CadencedReview.

    Calls the existing get_excom_payload() and enriches it with decision cases.
    Stores the result in review.portfolio_snapshot and review.strategic_cases.
    """
    review = db.query(CadencedReview).filter(CadencedReview.id == review_id).first()
    if not review:
        raise ValueError(f"CadencedReview #{review_id} not found")

    project_id = review.project_id

    # ── 1. Existing ExCom payload ──────────────────────────────────────────
    try:
        from packages.excom.services.excom_service import get_excom_payload
        excom_data = get_excom_payload(db, project_id=project_id)
    except Exception as exc:
        logger.warning("ExCom payload build failed: %s", exc)
        excom_data = {}

    # Compact summary for storage (avoid storing the full payload verbatim)
    portfolio_snapshot = {
        "sdri_current":   excom_data.get("sdri_current"),
        "sdri_delta":     excom_data.get("sdri_delta"),
        "tensions_count": len(excom_data.get("tensions_excom", [])),
        "bt_count":       len(excom_data.get("bt_alignment", [])),
        "roadmap_exposed": sum(
            1 for r in excom_data.get("roadmap_exposure", [])
            if r.get("exposed")
        ),
        "snapshot_at": utcnow().isoformat(),
    }

    # ── 2. Strategic cases ─────────────────────────────────────────────────
    strategic_cases = _load_strategic_cases(db, project_id)

    # ── 3. Budget envelope ─────────────────────────────────────────────────
    budget_envelope = _build_budget_envelope(db, project_id, strategic_cases)

    # ── 4. Reversibility flags ─────────────────────────────────────────────
    rev_flags = _build_reversibility_flags(strategic_cases)

    review.portfolio_snapshot  = _j(portfolio_snapshot)
    review.strategic_cases     = _j(strategic_cases)
    review.budget_envelope     = _j(budget_envelope)
    review.reversibility_flags = _j(rev_flags)
    review.updated_at          = utcnow()
    db.flush()

    logger.info(
        "CadencedReview #%d: snapshot built — %d cases, %d rev flags",
        review_id, len(strategic_cases), len(rev_flags),
    )
    return review


def get_decision_pack(db: Session, review_id: int) -> dict[str, Any]:
    """
    Assemble the ExCom Decision Pack for a CadencedReview.

    This is the structured pack the ExCom receives — not a monitoring dashboard
    but actionable arbitration material.

    Returns the full pack dict. Does NOT mutate the database.
    """
    review = db.query(CadencedReview).filter(CadencedReview.id == review_id).first()
    if not review:
        raise ValueError(f"CadencedReview #{review_id} not found")

    portfolio    = _load(review.portfolio_snapshot, {})
    strat_cases  = _load(review.strategic_cases,    [])
    budget_env   = _load(review.budget_envelope,    {})
    rev_flags    = _load(review.reversibility_flags, [])
    agenda       = _load(review.agenda_items,        [])

    # Build derived views
    trade_offs   = _build_trade_offs(strat_cases)
    rec_summary  = _build_recommendation_summary(strat_cases, rev_flags)
    no_opt_cases = [c for c in strat_cases if c.get("no_option")]

    # Critical cases: level_3 or critical severity
    critical_cases = [
        c for c in strat_cases
        if c.get("authority_level") == "level_3"
        or c.get("severity") == "critical"
    ]

    return {
        "review": {
            "id":           review.id,
            "label":        review.review_label,
            "frequency":    review.frequency,
            "period_start": review.period_start,
            "period_end":   review.period_end,
            "review_date":  review.review_date.isoformat() if review.review_date else None,
            "status":       review.status,
        },
        "portfolio":           portfolio,
        "critical_cases":      critical_cases,
        "candidate_options":   trade_offs,
        "trade_offs":          trade_offs,
        "budget_envelope":     budget_env,
        "reversibility_flags": rev_flags,
        "no_option_cases":     no_opt_cases,
        "executive_notes":     review.executive_notes,
        "agenda_items":        agenda,
        "recommendation_summary": rec_summary,
        "generated_at":        utcnow().isoformat(),
    }


def publish_review(
    db: Session,
    review_id: int,
    user_id: int,
    new_status: str = "published",
) -> CadencedReview:
    """Advance a review to published / presented / closed."""
    review = db.query(CadencedReview).filter(CadencedReview.id == review_id).first()
    if not review:
        raise ValueError(f"CadencedReview #{review_id} not found")
    if new_status not in CADENCED_REVIEW_STATUSES:
        raise ValueError(f"Invalid status '{new_status}'")

    review.status     = new_status
    review.updated_at = utcnow()
    if new_status == "presented" and not review.review_date:
        review.review_date = utcnow()

    db.flush()
    logger.info("CadencedReview #%d → %s", review_id, new_status)
    return review


def list_reviews(db: Session, project_id: int) -> list[dict[str, Any]]:
    """List all reviews for a project, newest first."""
    reviews = (
        db.query(CadencedReview)
        .filter(CadencedReview.project_id == project_id)
        .order_by(CadencedReview.created_at.desc())
        .all()
    )
    return [serialise_review(r) for r in reviews]


def serialise_review(review: CadencedReview) -> dict[str, Any]:
    """Compact dict for list views and API responses."""
    portfolio = _load(review.portfolio_snapshot, {})
    strat     = _load(review.strategic_cases, [])
    return {
        "id":            review.id,
        "project_id":    review.project_id,
        "review_label":  review.review_label,
        "frequency":     review.frequency,
        "status":        review.status,
        "period_start":  review.period_start,
        "period_end":    review.period_end,
        "review_date":   review.review_date.isoformat() if review.review_date else None,
        "created_at":    review.created_at.isoformat() if review.created_at else None,
        "updated_at":    review.updated_at.isoformat() if review.updated_at else None,
        "cases_count":   len(strat),
        "sdri_current":  portfolio.get("sdri_current"),
        "snapshot_at":   portfolio.get("snapshot_at"),
        "has_snapshot":  bool(review.portfolio_snapshot),
    }
