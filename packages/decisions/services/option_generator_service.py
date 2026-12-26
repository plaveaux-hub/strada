"""
packages/decisions/services/option_generator_service.py
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

DOM-DL Option Generator — WP6 Session A
========================================
Generates 2–5 coherent DecisionOptions from a qualified DecisionCase,
assembles lever action sets, detects inter-lever conflicts, and marks
the no-option candidate when no coherent assembly can be produced.

WP6 Session B (next session) will add:
  - EUF computation pipeline (Eligibility → Usability → Feasibility)
  - Pareto front computation (WP7 stub hook)

Public API
----------
  generate_options(db, case_id, user_id, generator_config) → GenerationResult
  get_option_context(db, case_id)                           → OptionContext
  detect_conflicts(actions)                                 → list[str]
  mark_no_option(db, case, user_id, reason)                 → DecisionOption

Design principles
-----------------
  - Pure Python functions; no FastAPI dependencies.
  - All DB writes use passed Session; caller commits.
  - Deterministic: given the same context and config, produces the same
    option structure (so tests can assert on option count and shape).
  - Non-destructive: running it again adds the next-best sets of actions; a set
    already proposed on the case is never proposed twice.
  - Nothing is assumed about the case: levers are chosen from its facts
    (lever_needs), actions from the library of the project.
"""
from core.timeutil import utcnow

import itertools
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Optional

from sqlalchemy.orm import Session
from core.ai_json import safe_json_field
from core.models.decisions import ACTION_LEVERS
from packages.decisions.services.contingency_service import RESOURCE_TYPES

from ..models import (
    ActionLever,
    LeverActionTemplate,
    DecisionCase,
    DecisionOption,
    OptionLeverAction,
    Signal,
    SignalTension,
    DCStateIndicator,
)

logger = logging.getLogger("strada.decisions.option_generator")

# How many options to target per variant profile
TARGET_OPTION_COUNT = {
    "short":     1,
    "medium":    2,
    "ambitious": 1,
}
# Total target: 4 options (1 short + 2 medium + 1 ambitious)
# The generator may produce 2–5 depending on available templates.

# Minimum levers covered by at least one action to generate options
MIN_LEVERS_WITH_TEMPLATES = 2

# Conflict rules: pairs of (action_category_A, action_category_B) that are
# mutually incompatible within the same option.
# Rationale: hiring while reducing spend is incoherent; deploying a new
# system while decommissioning the same system type is contradictory.
CONFLICT_PAIRS: list[tuple[str, str]] = [
    ("hire_contract",              "reduce_spend"),
    ("hire_contract",              "insource_outsource"),
    ("deploy_tool",                "decommission_system"),
    ("add_initiative",             "cancel_initiative"),
    ("add_initiative",             "pause_initiative"),
    ("accelerate_delivery",        "defer_investment"),
    ("reallocate_budget",          "request_additional_funding"),
    ("introduce_control",          "retire_process"),
    ("build_pipeline",             "archive_dataset"),
    ("restructure_team",           "reallocate_resource"),
]


# ── Data structures ────────────────────────────────────────────────────────────

@dataclass
class OptionContext:
    """
    All information the generator needs about a case, pre-loaded in one pass.
    Avoids N+1 queries inside the generation loop.
    """
    case: DecisionCase
    levers: list[ActionLever]                          # project levers, active only
    templates_by_lever: dict[int, list[LeverActionTemplate]]  # lever_id → templates
    affected_dc_anchors: list[str]                     # from causal tree nodes
    active_tensions: list[SignalTension]               # tensions linked to case
    source_signal: Optional[Signal]                    # if case was spawned from signal
    dc_commitment_status_map: dict[str, dict[str, str]]         # dc_anchor_id → {dimension: value}
    existing_option_run: int                           # highest generator_run seen
    constraint_needs: dict[str, float] = field(default_factory=dict)   # {"budget"|"roadmap": points}


@dataclass
class GenerationResult:
    """Return value from generate_options()."""
    options_created: int
    variants: list[str]
    no_option: bool
    no_option_reason: Optional[str]
    conflict_warnings: list[str]
    generator_run: int
    option_ids: list[int]


# ── Context loader ─────────────────────────────────────────────────────────────

def get_option_context(db: Session, case_id: int) -> OptionContext:
    """
    Pre-load all data needed for option generation in a minimal number of queries.
    Called once before generate_options(); also useful for API introspection.
    """
    case = db.query(DecisionCase).filter(DecisionCase.id == case_id).first()
    if not case:
        raise ValueError(f"DecisionCase #{case_id} not found")

    # Active levers for this project
    levers = (
        db.query(ActionLever)
        .filter(
            ActionLever.project_id == case.project_id,
            ActionLever.is_active == True,  # noqa: E712
        )
        .order_by(ActionLever.sort_order)
        .all()
    )

    lever_ids = [lv.id for lv in levers]

    # Templates per lever (active only)
    all_templates = (
        db.query(LeverActionTemplate)
        .filter(
            LeverActionTemplate.lever_id.in_(lever_ids),
            LeverActionTemplate.is_active == True,  # noqa: E712
        )
        .all()
    ) if lever_ids else []

    templates_by_lever: dict[int, list[LeverActionTemplate]] = {}
    for t in all_templates:
        templates_by_lever.setdefault(t.lever_id, []).append(t)

    # Affected DC anchors — from capability_impact nodes in the current causal tree
    # Affected capabilities: the anchors of the case and what its causal tree names
    from packages.decisions.services.propagation_service import reach
    affected_dc_anchors: list[str] = reach(db, case)["affected"]

    active_tensions: list[SignalTension] = []
    if case.tension_id:
        tension = case.tension
        if tension:
            active_tensions = [tension]

    # Source signal
    source_signal: Optional[Signal] = case.signal if case.signal_id else None

    # Current PPSD commitment statuses of the affected DCs (attribute name kept)
    dc_commitment_status_map: dict[str, dict[str, str]] = {}
    if affected_dc_anchors:
        indicators = (
            db.query(DCStateIndicator)
            .filter(
                DCStateIndicator.project_id == case.project_id,
                DCStateIndicator.dc_anchor_id.in_(affected_dc_anchors),
                DCStateIndicator.dimension == "ppsd",
            )
            .all()
        )
        for ind in indicators:
            dc_commitment_status_map.setdefault(ind.dc_anchor_id, {})[
                ind.ppsd_sub or "overall"
            ] = ind.current_value

    # Highest existing generator_run
    constraint_needs: dict[str, float] = {}
    for dimension, held in (("budget", ("unfunded", "partial")), ("roadmap", ("delayed", "on_hold"))):
        if affected_dc_anchors and db.query(DCStateIndicator.id).filter(
                DCStateIndicator.project_id == case.project_id, DCStateIndicator.dimension == dimension,
                DCStateIndicator.dc_anchor_id.in_(affected_dc_anchors),
                DCStateIndicator.current_value.in_(held)).first():
            constraint_needs[dimension] = 2

    existing_options = (
        db.query(DecisionOption)
        .filter(DecisionOption.case_id == case_id)
        .all()
    )
    existing_run = max((o.generator_run or 0 for o in existing_options), default=0)

    return OptionContext(
        case=case,
        levers=levers,
        templates_by_lever=templates_by_lever,
        affected_dc_anchors=affected_dc_anchors,
        active_tensions=active_tensions,
        source_signal=source_signal,
        dc_commitment_status_map=dc_commitment_status_map,
        existing_option_run=existing_run,
        constraint_needs=constraint_needs,
    )


# ── Conflict detection ─────────────────────────────────────────────────────────

def detect_conflicts(
    actions: list[dict[str, Any]],
) -> list[str]:
    """
    Detect inter-lever conflicts within a proposed set of actions.

    Each action dict must have at minimum:
        category      (str)   — one of LEVER_ACTION_CATEGORIES
        lever_name    (str)   — one of ACTION_LEVERS
        resource_type (str|None)
        resource_delta (float|None)  — positive = consumes, negative = frees

    Returns a list of human-readable conflict descriptions.
    An empty list means the action set is coherent.
    """
    conflicts: list[str] = []
    categories = [a.get("category", "") for a in actions]
    cat_set = set(categories)

    # Category-pair conflicts
    for cat_a, cat_b in CONFLICT_PAIRS:
        if cat_a in cat_set and cat_b in cat_set:
            conflicts.append(
                f"Conflict: '{cat_a}' and '{cat_b}' are mutually incompatible "
                f"in the same option."
            )

    # Resource capacity conflicts: two actions consuming the same resource type
    return conflicts


# ── Option builders ────────────────────────────────────────────────────────────

# How many levers an ambition moves, and how many actions on each (first levers first)
_SHAPE = {"short": (1, 1), "medium": (1, 1, 1), "ambitious": (2, 2, 1, 1)}
_POOL = 5                       # the best actions of a lever looked at when composing


def lever_needs(ctx: OptionContext) -> dict[str, float]:
    """{lever: need}, from the facts of the case: the dimension or lever its signal is about, the sides of its
    tensions, the commitments its capabilities do not meet, their budget and roadmap states."""
    need: dict[str, float] = {}

    def add(name: Optional[str], points: float) -> None:
        if name and name.title() in ACTION_LEVERS:
            need[name.title()] = need.get(name.title(), 0) + points

    if ctx.source_signal is not None:
        add(ctx.source_signal.ppsd_dimension, 3)
        add(ctx.source_signal.lever, 3)
    for tension in ctx.active_tensions:
        add(tension.dimension_a, 2)
        add(tension.dimension_b, 2)
    worst: dict[str, int] = {}
    for states in ctx.dc_commitment_status_map.values():
        for sub, value in states.items():
            worst[sub] = max(worst.get(sub, 0), {"not_met": 2, "partially_met": 1}.get(value, 0))
    for sub, points in worst.items():
        add(sub, points)
    for lever, points in ctx.constraint_needs.items():
        add(lever, points)
    return {k: v for k, v in need.items() if v > 0}


def _words(text: Optional[str]) -> set[str]:
    return {w for w in re.findall(r"[a-zà-ÿ]{5,}", (text or "").lower())}


def _ranked(ctx: OptionContext, lever: ActionLever, variant: str) -> list[LeverActionTemplate]:
    """The actions of a lever, the most fitting first: what speaks of the case, then what fits the ambition."""
    said = _words(ctx.case.title) | _words(ctx.case.description)
    if ctx.source_signal is not None:
        said |= _words(ctx.source_signal.description)
    pool = ctx.templates_by_lever.get(lever.id, [])
    efforts = sorted(t.effort_days or 0 for t in pool)
    middle = efforts[len(efforts) // 2] if efforts else 0

    def fit(t: LeverActionTemplate) -> tuple:
        effort = t.effort_days or 0
        by_ambition = {"short": effort, "medium": abs(effort - middle), "ambitious": -effort}[variant]
        safe = 0 if t.reversible or variant == "ambitious" else 1
        return (safe, -len(said & (_words(t.label) | _words(t.skills) | _words(t.description))), by_ambition, t.id)
    return sorted(pool, key=fit)


def _compose(ctx: OptionContext, variant: str, used: set[frozenset]) -> Optional[dict[str, list[LeverActionTemplate]]]:
    """The best set of actions for an ambition that is free of conflict and not proposed yet; None when there is
    none left."""
    needs = lever_needs(ctx)
    levers = sorted((lv for lv in ctx.levers if ctx.templates_by_lever.get(lv.id)),
                    key=lambda lv: (-needs.get(lv.lever_name.title(), 0), lv.sort_order or 0))
    shape = _SHAPE.get(variant, _SHAPE["medium"])
    levers = levers[:len(shape)]
    picks = []
    for lever, count in zip(levers, shape):
        ranked = _ranked(ctx, lever, variant)[:_POOL]
        picks.append([(sum(ranks), [ranked[r] for r in ranks])
                      for ranks in itertools.combinations(range(len(ranked)), min(count, len(ranked)))])

    def order(combo) -> int:
        """The best actions first, but a set that repeats what is already proposed comes after a different one."""
        ids = {t.id for _, templates in combo for t in templates}
        return sum(rank for rank, _ in combo) + 2 * max((len(ids & u) for u in used), default=0)

    for combo in sorted(itertools.product(*picks), key=order):
        chosen = [t for _, templates in combo for t in templates]
        if not chosen or frozenset(t.id for t in chosen) in used:
            continue
        if not detect_conflicts([{"category": t.category} for t in chosen]):
            return {lever.lever_name: templates for lever, (_, templates) in zip(levers, combo)}
    return None


def _build_option_metadata(
    ctx: OptionContext,
    variant: str,
    lever_selections: dict[str, list[LeverActionTemplate]],
) -> dict[str, Any]:
    """
    Derive structured metadata (hypotheses, dependencies, critical_resources)
    from the case context and selected templates.
    """
    hypotheses: list[str] = []
    dependencies: list[dict] = []
    critical_resources: list[dict] = []

    # Hypotheses from causal context
    if ctx.affected_dc_anchors:
        hypotheses.append(
            f"The root cause affects {len(ctx.affected_dc_anchors)} "
            f"data capability anchor(s): {', '.join(ctx.affected_dc_anchors[:3])}"
            + (" and others." if len(ctx.affected_dc_anchors) > 3 else ".")
        )

    if ctx.active_tensions:
        hypotheses.append(
            f"Resolution requires addressing {len(ctx.active_tensions)} "
            f"active signal tension(s) on the affected DC(s)."
        )

    if variant == "short":
        hypotheses.append(
            "Conservative intervention: minimal resource commitment, "
            "fully reversible, expected partial resolution."
        )
    elif variant == "ambitious":
        hypotheses.append(
            "Structural intervention: full resource commitment across all levers, "
            "may involve irreversible commitments."
        )

    # Dependencies from templates
    for lever_name, templates in lever_selections.items():
        for t in templates:
            if t.requires_approval_level and t.requires_approval_level != "level_1":
                dependencies.append({
                    "type":  "approval",
                    "label": f"{lever_name} — {t.label} requires {t.requires_approval_level} approval",
                })

    # Critical resources from template signatures
    for lever_name, templates in lever_selections.items():
        for t in templates:
            if t.resource_type and (t.resource_delta or 0) > 0:
                kind = t.resource_type.lower()
                critical_resources.append({"type": kind if kind in RESOURCE_TYPES else "capacity",
                                           "quantity": t.resource_delta, "label": f"{t.resource_type} — {t.label}"})

    return {
        "hypotheses":         hypotheses,
        "dependencies":       dependencies,
        "critical_resources": critical_resources,
    }


def _build_option_title(variant: str, selections: dict[str, list[LeverActionTemplate]]) -> str:
    """The ambition and what is done, not only which levers: two options of a case must be told apart."""
    prefix = {"short": "Minimal", "medium": "Balanced", "ambitious": "Structural"}.get(variant, variant.title())
    labels = [t.label for templates in selections.values() for t in templates]
    more = f" (+{len(labels) - 2})" if len(labels) > 2 else ""
    return f"{prefix} — {'; '.join(labels[:2])}{more}"[:300]


# ── Main generation entry point ────────────────────────────────────────────────

def _create_option(db: Session, ctx: OptionContext, variant: str, selections: dict, run: int,
                   user_id: int) -> DecisionOption:
    from packages.decisions.services.selection_service import action_from_template
    case, meta = ctx.case, _build_option_metadata(ctx, variant, selections)
    chosen = [t for templates in selections.values() for t in templates]
    skills = sorted({x.strip() for t in chosen for x in (t.skills or "").split(",") if x.strip()})
    option = DecisionOption(
        case_id=case.id, title=_build_option_title(variant, selections), variant=variant, status="generated",
        description=f"Proposed by the generator, run #{run}. Levers: {', '.join(selections)}.",
        hypotheses=json.dumps(meta["hypotheses"], ensure_ascii=False),
        dependencies=json.dumps(meta["dependencies"], ensure_ascii=False),
        critical_resources=json.dumps(meta["critical_resources"], ensure_ascii=False),
        preconditions=json.dumps({"skills": [{"label": x, "ready": None} for x in skills]}, ensure_ascii=False),
        conflict_flags="[]", auto_generated=True, generator_run=run, created_by=user_id,
        created_at=utcnow(), updated_at=utcnow(), tenant_id=getattr(case, "tenant_id", "default") or "default")
    db.add(option)
    db.flush()
    option.lever_actions = [action_from_template(t) for t in chosen]
    db.flush()
    return option


def _proposed_sets(db: Session, case_id: int) -> set[frozenset]:
    """The sets of library actions already proposed on the case, rejected ones included."""
    sets: dict[int, set] = {}
    for oid, tid in db.query(OptionLeverAction.option_id, OptionLeverAction.template_id).join(
            DecisionOption, DecisionOption.id == OptionLeverAction.option_id).filter(DecisionOption.case_id == case_id):
        sets.setdefault(oid, set()).add(tid)
    return {frozenset(v) for v in sets.values()}


def generate_options(
    db: Session,
    case_id: int,
    user_id: int,
    generator_config: Optional[dict[str, Any]] = None,
) -> GenerationResult:
    """
    Propose options for a case: one minimal, two balanced, one structural (DOM-DL §4.3), then evaluate and rank them.

    generator_config: variants (list), max_per_variant (int).
    Running it again adds the next-best sets. The options are compared in 'options_ready'; the triage is computed at
    the same time, so that the level of the signature is known. The caller commits.
    """
    from packages.decisions.services.action_library_service import ensure_library
    from packages.decisions.services.auto_triage_service import refresh_triage
    from packages.decisions.services.evaluation_service import rerun_case
    from packages.decisions.services.selection_service import refresh_no_option
    cfg = generator_config if isinstance(generator_config, dict) else {}
    case = db.query(DecisionCase).filter(DecisionCase.id == case_id).first()
    if not case:
        raise ValueError(f"DecisionCase #{case_id} not found")
    if case.status not in ("qualified", "options_ready"):
        raise ValueError(f"Cannot generate options for a case in '{case.status}' status. "
                         "Case must be in 'qualified' or 'options_ready' state.")
    ensure_library(db, case.project_id)
    ctx = get_option_context(db, case_id)
    run = ctx.existing_option_run + 1

    covered = [lv for lv in ctx.levers if ctx.templates_by_lever.get(lv.id)]
    created: list[DecisionOption] = []
    if len(covered) >= MIN_LEVERS_WITH_TEMPLATES:
        used = _proposed_sets(db, case_id)
        for variant in cfg.get("variants") or list(TARGET_OPTION_COUNT):
            if variant not in TARGET_OPTION_COUNT:
                raise ValueError(f"Unknown variant '{variant}'")
            for _ in range(int(cfg.get("max_per_variant") or TARGET_OPTION_COUNT[variant])):
                selections = _compose(ctx, variant, used)
                if selections is None:
                    break
                used.add(frozenset(t.id for templates in selections.values() for t in templates))
                created.append(_create_option(db, ctx, variant, selections, run, user_id))
    if not created:
        reason = ("The action library covers fewer than two levers: add actions to it, or write the option by hand."
                  if len(covered) < MIN_LEVERS_WITH_TEMPLATES else
                  "No new set of actions free of conflict is left in the library: add actions to it, or write the "
                  "option by hand.")
        if db.query(DecisionOption.id).filter(DecisionOption.case_id == case_id, DecisionOption.status.notin_(
                ["rejected", "no_option"])).first():
            return GenerationResult(0, [], False, reason, [reason], run, [])     # what exists stays comparable
        sentinel = mark_no_option(db, case, user_id, reason=reason, generator_run=run)
        db.flush()
        refresh_triage(db, case, user_id)
        return GenerationResult(1, [], True, reason, [], run, [sentinel.id])

    # Real options replace the "no viable option" mark of an earlier run
    for mark in db.query(DecisionOption).filter(DecisionOption.case_id == case_id,
                                                DecisionOption.status == "no_option"):
        mark.status, mark.rejection_reason, mark.updated_at = "rejected", f"Options proposed by run #{run}", utcnow()
    rerun_case(db, case_id, user_id)
    refresh_no_option(db, case)
    if case.status != "options_ready":
        case.status, case.status_changed_at = "options_ready", utcnow()
    case.updated_at = utcnow()
    db.flush()
    refresh_triage(db, case, user_id)
    logger.info("Case #%d: %d option(s) proposed, run=%d", case_id, len(created), run)
    return GenerationResult(len(created), [o.variant for o in created], False, None, [], run, [o.id for o in created])


# ── No-option handler ──────────────────────────────────────────────────────────

def mark_no_option(
    db: Session,
    case: DecisionCase,
    user_id: int,
    reason: str,
    generator_run: int = 1,
) -> DecisionOption:
    """
    Create a sentinel DecisionOption with status='no_option' and update
    the case flag.

    DOM-DL requires that even the absence of viable options is an explicit
    governed object — not a silent failure. The analyst must then choose one of:
      1. Accept inaction risk
      2. Relax a constraint
      3. Acquire resources

    This function creates the sentinel; the validation workflow (WP9) handles
    the three response paths.
    """
    sentinel = DecisionOption(
        case_id        = case.id,
        title          = "No viable option — human review required",
        description    = reason,
        variant        = "medium",
        status         = "no_option",
        conflict_flags = json.dumps([reason], ensure_ascii=False),
        auto_generated = True,
        generator_run  = generator_run,
        created_by     = user_id,
        created_at     = utcnow(),
        updated_at     = utcnow(),
        tenant_id      = getattr(case, "tenant_id", "default") or "default",
    )
    db.add(sentinel)

    case.no_option_detected = True
    case.status = "options_ready"
    case.status_changed_at = utcnow()
    case.updated_at = utcnow()

    logger.warning(
        "Case #%d: no-option sentinel created. Reason: %s",
        case.id, reason[:120],
    )

    return sentinel


# ── Utility helpers ────────────────────────────────────────────────────────────

def get_options_for_case(
    db: Session,
    case_id: int,
    include_rejected: bool = False,
    include_no_option: bool = True,
) -> list[DecisionOption]:
    """
    Fetch all options for a case, optionally filtering rejected ones.
    Returns options ordered by: variant priority (short→medium→ambitious), then id.
    """
    variant_order = {"short": 0, "medium": 1, "ambitious": 2, "no_option": 3}

    q = db.query(DecisionOption).filter(DecisionOption.case_id == case_id)

    if not include_rejected:
        q = q.filter(DecisionOption.status != "rejected")
    if not include_no_option:
        q = q.filter(DecisionOption.status != "no_option")

    options = q.order_by(DecisionOption.generator_run.desc(), DecisionOption.id).all()

    # Sort by variant within the latest run
    latest_run = max((o.generator_run or 0 for o in options), default=0)
    current_run = [o for o in options if (o.generator_run or 0) == latest_run]
    other_runs  = [o for o in options if (o.generator_run or 0) != latest_run]

    current_run.sort(key=lambda o: (variant_order.get(o.variant, 99), o.id))
    return current_run + other_runs


def summarise_option(option: DecisionOption) -> dict[str, Any]:
    """
    Return a compact serialisable dict for an option — used by the API
    and the brief generator.
    """
    def safe_json(field) -> Any:
        if not field:
            return []
        try:
            return safe_json_field(field, default=[])
        except (json.JSONDecodeError, TypeError):
            return []

    from packages.decisions.services.evaluation_service import unassessed
    lever_actions = [
        {"lever": ola.lever_name, "action": ola.action_label, "effort_days": ola.effort_days}
        for ola in (option.lever_actions or [])
    ]

    return {
        "id":               option.id,
        "case_id":          option.case_id,
        "title":            option.title,
        "variant":          option.variant,
        "status":           option.status,
        "generator_run":    option.generator_run,
        "auto_generated":   option.auto_generated,
        "lever_actions":    lever_actions,
        "hypotheses":       safe_json(option.hypotheses),
        "dependencies":     safe_json(option.dependencies),
        "critical_resources": safe_json(option.critical_resources),
        "conflict_flags":   safe_json(option.conflict_flags),
        "pareto_rank":      option.pareto_rank,
        "delta_of_perfection": option.delta_of_perfection,
        "reversibility_score": option.reversibility_score,
        "contingency_score": option.contingency_score,
        "not_assessed":     unassessed(option),
        "is_viable":        option.is_viable,
        "analyst_note":     option.analyst_note,
        "rejection_reason": option.rejection_reason,
        "created_at":       option.created_at.isoformat() if option.created_at else None,
    }
