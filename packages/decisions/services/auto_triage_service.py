"""
packages/decisions/services/auto_triage_service.py
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

STRADA Automation — Improvement 2
Impact Triage computed automatically from existing STRADA data
=========================================================================

Problem solved: the analyst manually enters 5 fields (affected_capabilities_count,
cascade_depth, has_budget_consequence, has_roadmap_impact, has_regulatory_implication)
that already exist in structured form in STRADA.

Ce service lit DCStateIndicator, CausalTree, Signal, SignalTension et ProjectEdge
pour calculer ces valeurs sans intervention humaine.

Only `has_regulatory_implication` is presented as a suggestion requiring
explicit confirmation — by design (regulatory judgement = human responsibility).

Public API
----------
  compute_auto_triage(db, case_id)  → AutoTriageResult
  apply_auto_triage(db, case_id, user_id, confirm_regulatory=None) → ImpactTriage

AutoTriageResult fields
-----------------------
  affected_capabilities_count   int      — number of DCs in the impact perimeter
  cascade_depth                 int      — longueur du plus long chemin causal
  has_budget_consequence        bool     — at least one DC with degraded budget
  has_roadmap_impact            bool     — at least one DC with a problematic roadmap
  has_regulatory_implication    bool     — heuristique (suggestion, pas certitude)
  reversibility_flag            bool     — True = reversible
  authority_level               str      — level_1 / level_2 / level_3
  confidence                    str      — high / medium / low (global)
  evidence                      dict     — {field: list[str]} detailed sources
  analyst_confirmation_required list[str]— fields to confirm manually
  regulatory_suggestion_score   int      — score brut ayant produit la suggestion (0-4)
"""

from __future__ import annotations
from core.timeutil import utcnow

import logging
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any, Optional

from sqlalchemy.orm import Session

from core.models import (
    DecisionCase,
    CausalTree,
    ImpactTriage,
    DCStateIndicator,
    Signal,
    ProjectEdge,
)

logger = logging.getLogger("strada.decisions.auto_triage")

# ── Thresholds ─────────────────────────────────────────────────────────────────

# Budget states that indicate a financial constraint on the capability
_BUDGET_DEGRADED = {"unfunded", "partial"}

# Roadmap states that indicate a scheduling / delivery problem
_ROADMAP_DEGRADED = {"delayed", "on_hold"}

# Minimum IMP/ICT score string to count as "significant" cascade edge
_SIGNIFICANT_IMPACT_VALUES = {"critical", "highly_significant", "significant"}

# Score threshold to suggest has_regulatory_implication = True
_REGULATORY_SUGGESTION_THRESHOLD = 3


# ══════════════════════════════════════════════════════════════════════════════
# Result dataclass
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class AutoTriageResult:
    """
    Computed triage with full evidence chain.

    evidence dict maps each field name to a list of human-readable source strings
    so the analyst can audit where each value came from.

    Example:
        evidence["has_budget_consequence"] = [
            "DC MANAGE.L2.3: budget_state=partial (project #12)"
        ]
    """
    affected_capabilities_count:   int
    cascade_depth:                 int
    has_budget_consequence:        bool
    has_roadmap_impact:            bool
    has_regulatory_implication:    bool    # heuristic suggestion
    reversibility_flag:            bool
    authority_level:               str
    confidence:                    str     # 'high' | 'medium' | 'low'
    evidence:                      dict[str, list[str]] = field(default_factory=dict)
    analyst_confirmation_required: list[str] = field(default_factory=list)
    regulatory_suggestion_score:   int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "affected_capabilities_count":   self.affected_capabilities_count,
            "cascade_depth":                 self.cascade_depth,
            "has_budget_consequence":        self.has_budget_consequence,
            "has_roadmap_impact":            self.has_roadmap_impact,
            "has_regulatory_implication":    self.has_regulatory_implication,
            "reversibility_flag":            self.reversibility_flag,
            "authority_level":               self.authority_level,
            "confidence":                    self.confidence,
            "evidence":                      self.evidence,
            "analyst_confirmation_required": self.analyst_confirmation_required,
            "regulatory_suggestion_score":   self.regulatory_suggestion_score,
        }


# ══════════════════════════════════════════════════════════════════════════════
# Internal helpers
# ══════════════════════════════════════════════════════════════════════════════

def _get_dc_ids_from_case(db: Session, case: DecisionCase) -> list[str]:
    """
    Collect all DC anchor IDs relevant to this case.

    Priority order:
      1. CausalNodes of type 'capability_impact' in the current tree
      2. dc_anchor_id from the source signal
      3. dc_anchor_id from the source tension
    """
    dc_ids: list[str] = []
    evidence_sources: list[str] = []

    # Source 1: CausalTree
    tree = _get_current_tree(db, case.id)
    if tree:
        capability_nodes = [
            n for n in tree.nodes
            if n.node_type == "capability_impact" and n.ref_dc_anchor_id
        ]
        for n in capability_nodes:
            if n.ref_dc_anchor_id not in dc_ids:
                dc_ids.append(n.ref_dc_anchor_id)
                evidence_sources.append(
                    f"causal_tree_node '{n.label}' → DC {n.ref_dc_anchor_id}"
                )

    # Source 2: Signal dc_anchor_id
    if case.signal and case.signal.dc_anchor_id:
        if case.signal.dc_anchor_id not in dc_ids:
            dc_ids.append(case.signal.dc_anchor_id)
            evidence_sources.append(
                f"source_signal #{case.signal_id} → DC {case.signal.dc_anchor_id}"
            )

    # Source 3: Tension dc_anchor_id
    if case.tension and case.tension.dc_anchor_id:
        if case.tension.dc_anchor_id not in dc_ids:
            dc_ids.append(case.tension.dc_anchor_id)
            evidence_sources.append(
                f"source_tension #{case.tension_id} → DC {case.tension.dc_anchor_id}"
            )

    return dc_ids, evidence_sources


def _get_current_tree(db: Session, case_id: int) -> Optional[CausalTree]:
    """Return the current (is_current=True) CausalTree for a case, or None."""
    return (
        db.query(CausalTree)
        .filter(CausalTree.case_id == case_id, CausalTree.is_current.is_(True))
        .first()
    )


def _compute_cascade_depth(tree: Optional[CausalTree]) -> tuple[int, list[str]]:
    """
    BFS from root-cause nodes to compute the longest causal chain depth.

    Returns (depth, evidence_list).
    depth=0 if no tree or no edges.
    """
    if not tree or not tree.nodes:
        return 0, ["no causal tree nodes — cascade_depth defaulted to 0"]

    # Build adjacency list (directed: source → targets)
    adjacency: dict[int, list[int]] = defaultdict(list)
    for edge in tree.edges:
        adjacency[edge.source_node_id].append(edge.target_node_id)

    if not adjacency:
        return 0, [f"causal tree has {len(tree.nodes)} node(s) but no edges — depth=0"]

    # BFS from all root-cause nodes (or from all nodes if none marked)
    root_nodes = [n.id for n in tree.nodes if n.is_root_cause]
    if not root_nodes:
        # Fallback: nodes with no incoming edges
        incoming = {t for targets in adjacency.values() for t in targets}
        root_nodes = [n.id for n in tree.nodes if n.id not in incoming]
        if not root_nodes:
            root_nodes = [tree.nodes[0].id]

    max_depth = 0
    for start_id in root_nodes:
        queue: deque[tuple[int, int]] = deque([(start_id, 0)])
        visited: set[int] = set()
        while queue:
            node_id, depth = queue.popleft()
            if node_id in visited:
                continue
            visited.add(node_id)
            max_depth = max(max_depth, depth)
            for child_id in adjacency.get(node_id, []):
                queue.append((child_id, depth + 1))

    evidence = [
        f"causal tree v{tree.version}: {len(tree.nodes)} nodes, "
        f"{len(tree.edges)} edges → longest chain = {max_depth}"
    ]
    return max_depth, evidence


def _compute_affected_count(db: Session, case: DecisionCase) -> tuple[int, list[str]]:
    """Capabilities reached (DOM-DL §4.4 counts capabilities, never processes): what the case is about, what its
    causal tree names, and what relies on them through the typed DC-DC relations. Processes are evidence only."""
    from packages.decisions.services.propagation_service import reach
    found = reach(db, case)
    if not found["affected"]:
        return 1, ["no DC anchor IDs found — count=1 (minimum)"]
    evidence = [f"capabilities of the case: {', '.join(found['affected'])}"]
    if found["dependents"]:
        evidence.append("they are relied on by: " + ", ".join(
            f"{d['dc']} ({d['type']}, weight {d['weight']})" for d in found["dependents"][:8]))
    processes = db.query(ProjectEdge.source_id).filter(
        ProjectEdge.project_id == case.project_id, ProjectEdge.target_type == "dom_node",
        ProjectEdge.target_id.in_(found["affected"])).distinct().count()
    if processes:
        evidence.append(f"{processes} process(es) use them (information, not counted)")
    return found["count"], evidence


def _compute_budget_flag(
    db: Session,
    dc_ids: list[str],
    project_id: int,
) -> tuple[bool, list[str]]:
    """True if any affected DC has a degraded budget indicator."""
    if not dc_ids:
        return False, ["no DC IDs — has_budget_consequence=False"]

    indicators = (
        db.query(DCStateIndicator)
        .filter(
            DCStateIndicator.project_id == project_id,
            DCStateIndicator.dc_anchor_id.in_(dc_ids),
            DCStateIndicator.dimension == "budget",
            DCStateIndicator.current_value.in_(list(_BUDGET_DEGRADED)),
        )
        .all()
    )

    if not indicators:
        return False, [
            f"budget indicators for {dc_ids}: no degraded state "
            f"(checked: {_BUDGET_DEGRADED})"
        ]

    evidence = [
        f"DC {ind.dc_anchor_id}: budget_state={ind.current_value}"
        for ind in indicators
    ]
    return True, evidence


def _compute_roadmap_flag(
    db: Session,
    dc_ids: list[str],
    project_id: int,
) -> tuple[bool, list[str]]:
    """True if any affected DC has a degraded roadmap indicator."""
    if not dc_ids:
        return False, ["no DC IDs — has_roadmap_impact=False"]

    indicators = (
        db.query(DCStateIndicator)
        .filter(
            DCStateIndicator.project_id == project_id,
            DCStateIndicator.dc_anchor_id.in_(dc_ids),
            DCStateIndicator.dimension == "roadmap",
            DCStateIndicator.current_value.in_(list(_ROADMAP_DEGRADED)),
        )
        .all()
    )

    if not indicators:
        return False, [
            f"roadmap indicators for {dc_ids}: no degraded state "
            f"(checked: {_ROADMAP_DEGRADED})"
        ]

    evidence = [
        f"DC {ind.dc_anchor_id}: roadmap_state={ind.current_value}"
        for ind in indicators
    ]
    return True, evidence


def _compute_regulatory_suggestion(
    case: DecisionCase,
) -> tuple[bool, int, list[str]]:
    """
    Heuristic composite score → suggestion for has_regulatory_implication.

    This is a SUGGESTION, not a computed fact. The analyst must confirm.
    Score 0-4; threshold >= 3 → suggest True.

    Scoring rationale:
      signal.motivation='risk'       +2  (risk signals most likely regulatory)
      signal.signal_class='risk'     +1  (risk class double-counts deliberately)
      signal.direction='degradation' +1  (degradation = negative event = escalation risk)
    """
    signal: Optional[Signal] = case.signal
    if not signal:
        return False, 0, ["no source signal — regulatory suggestion=False (score=0)"]

    score = 0
    evidence: list[str] = []

    if signal.motivation == "risk":
        score += 2
        evidence.append("signal.motivation='risk' (+2)")
    if signal.signal_class == "risk":
        score += 1
        evidence.append("signal.signal_class='risk' (+1)")
    if signal.direction == "degradation":
        score += 1
        evidence.append("signal.direction='degradation' (+1)")

    suggestion = score >= _REGULATORY_SUGGESTION_THRESHOLD
    if not evidence:
        evidence.append(
            f"signal #{signal.id}: motivation={signal.motivation}, "
            f"class={signal.signal_class}, direction={signal.direction} → score={score}"
        )
    evidence.append(
        f"regulatory_suggestion_score={score} "
        f"(threshold={_REGULATORY_SUGGESTION_THRESHOLD}) → suggest={suggestion}"
    )
    return suggestion, score, evidence


def _compute_reversibility_flag(db: Session, case_id: int) -> tuple[bool, list[str]]:
    """
    False (irreversible) if any selected option has reversibility_score < 0.30.
    True by default (conservative) if no selected options yet.
    """
    from core.models import DecisionOption

    selected = (
        db.query(DecisionOption)
        .filter(
            DecisionOption.case_id == case_id,
            DecisionOption.status == "selected",
            DecisionOption.reversibility_score.isnot(None),
        )
        .all()
    )

    if not selected:
        return True, ["no selected options yet — reversibility_flag=True (conservative default)"]

    irreversible = [
        o for o in selected if o.reversibility_score < 0.30
    ]
    if irreversible:
        evidence = [
            f"option #{o.id} '{o.title}': reversibility_score={o.reversibility_score:.3f} < 0.30"
            for o in irreversible
        ]
        return False, evidence

    evidence = [
        f"option #{o.id}: reversibility_score={o.reversibility_score:.3f} ≥ 0.30"
        for o in selected
    ]
    return True, evidence


def _derive_authority_level(
    affected_count: int,
    cascade_depth: int,
    has_regulatory: bool,
    has_budget: bool,
    has_roadmap: bool,
    reversibility: bool,
    db=None,
) -> str:
    """
    Mirror of _compute_authority_level in api/routes/decisions/cases.py.

    G-10: thresholds are now configurable via AppSettings so admins can
    tune escalation sensitivity without touching the code.

    AppSettings keys (all under dom_dl.authority_matrix.*):
      level3_caps_min        — affected_count threshold for Level 3 (default 6)
      level3_cascade_min     — cascade_depth threshold for Level 3 (default 3)
      level2_caps_min        — affected_count threshold for Level 2 (default 3)
      level2_cascade_min     — cascade_depth threshold for Level 2 (default 2)

    level_3: regulatory, irreversible, cascade≥level3_cascade_min, caps≥level3_caps_min
    level_2: budget, roadmap, cascade≥level2_cascade_min, caps≥level2_caps_min
    level_1: everything else
    """
    # Load configurable thresholds (graceful fallback to hardcoded defaults)
    _l3_caps = 6
    _l3_casc = 3
    _l2_caps = 3
    _l2_casc = 2
    if db is not None:
        try:
            from core.models import get_setting as _gs
            _l3_caps = int(_gs(db, "dom_dl.authority_matrix.level3_caps_min",  default="6"))
            _l3_casc = int(_gs(db, "dom_dl.authority_matrix.level3_cascade_min", default="3"))
            _l2_caps = int(_gs(db, "dom_dl.authority_matrix.level2_caps_min",  default="3"))
            _l2_casc = int(_gs(db, "dom_dl.authority_matrix.level2_cascade_min", default="2"))
        except Exception as e:
            logger.debug("auto_triage: authority thresholds not read, defaults used: %s", e)

    if (
        has_regulatory
        or not reversibility
        or cascade_depth >= _l3_casc
        or affected_count >= _l3_caps
    ):
        return "level_3"
    if (
        has_budget
        or has_roadmap
        or cascade_depth >= _l2_casc
        or affected_count >= _l2_caps
    ):
        return "level_2"
    return "level_1"


def _compute_confidence(
    tree: Optional[CausalTree],
    dc_ids: list[str],
    has_signal: bool,
) -> str:
    """
    Global confidence in the auto-computed triage.

    high   — causal tree populated + signal + DCs identified
    medium — partial data (tree empty but signal+DC available)
    low    — minimal data (no causal tree, no signal)
    """
    has_tree_with_nodes = tree and len(tree.nodes) > 0
    if has_tree_with_nodes and has_signal and dc_ids:
        return "high"
    if has_signal and dc_ids:
        return "medium"
    return "low"


# ══════════════════════════════════════════════════════════════════════════════
# Public API
# ══════════════════════════════════════════════════════════════════════════════

def compute_auto_triage(db: Session, case_id: int) -> AutoTriageResult:
    """
    Compute an ImpactTriage automatically from STRADA data.

    Does NOT write to the database — returns an AutoTriageResult for the
    analyst to review before calling apply_auto_triage().

    Raises ValueError if the case does not exist.
    """
    case = db.query(DecisionCase).filter(DecisionCase.id == case_id).first()
    if not case:
        raise ValueError(f"DecisionCase #{case_id} not found")

    project_id = case.project_id
    evidence: dict[str, list[str]] = {}
    analyst_confirmation_required: list[str] = []

    # ── 1. Collect DC IDs ─────────────────────────────────────────────────
    dc_ids, dc_evidence = _get_dc_ids_from_case(db, case)
    evidence["dc_scope"] = dc_evidence

    # ── 2. Current causal tree ────────────────────────────────────────────
    tree = _get_current_tree(db, case_id)

    # ── 3. Affected capabilities count ───────────────────────────────────
    affected_count, cap_ev = _compute_affected_count(db, case)
    evidence["affected_capabilities_count"] = cap_ev

    # ── 4. Cascade depth ─────────────────────────────────────────────────
    cascade_depth, depth_ev = _compute_cascade_depth(tree)
    evidence["cascade_depth"] = depth_ev

    # ── 5. Budget consequence ─────────────────────────────────────────────
    has_budget, budget_ev = _compute_budget_flag(db, dc_ids, project_id)
    evidence["has_budget_consequence"] = budget_ev

    # ── 6. Roadmap impact ─────────────────────────────────────────────────
    has_roadmap, roadmap_ev = _compute_roadmap_flag(db, dc_ids, project_id)
    evidence["has_roadmap_impact"] = roadmap_ev

    # ── 7. Regulatory suggestion (heuristic) ─────────────────────────────
    suggest_regulatory, reg_score, reg_ev = _compute_regulatory_suggestion(case)
    evidence["has_regulatory_implication"] = reg_ev
    # Always requires confirmation — it's a suggestion, not a fact
    analyst_confirmation_required.append("has_regulatory_implication")

    # ── 8. Reversibility flag ─────────────────────────────────────────────
    reversibility, rev_ev = _compute_reversibility_flag(db, case_id)
    evidence["reversibility_flag"] = rev_ev

    # ── 9. Derived fields ─────────────────────────────────────────────────
    authority_level = _derive_authority_level(
        affected_count, cascade_depth,
        suggest_regulatory, has_budget, has_roadmap,
        reversibility,
        db=db,
    )

    if case.no_option_detected and authority_level != "level_3":
        authority_level = "level_3"
        evidence["no_sufficient_option"] = ["no option is sufficient: the decision goes to level 3 (DOM-DL §4.4)"]

    confidence = _compute_confidence(tree, dc_ids, bool(getattr(case, "signal_id", None)))

    logger.info(
        "AutoTriage case #%d: caps=%d depth=%d budget=%s roadmap=%s "
        "regulatory_suggestion=%s(%d) rev=%s → %s [%s]",
        case_id, affected_count, cascade_depth,
        has_budget, has_roadmap, suggest_regulatory, reg_score,
        reversibility, authority_level, confidence,
    )

    return AutoTriageResult(
        affected_capabilities_count   = affected_count,
        cascade_depth                 = cascade_depth,
        has_budget_consequence        = has_budget,
        has_roadmap_impact            = has_roadmap,
        has_regulatory_implication    = suggest_regulatory,
        reversibility_flag            = reversibility,
        authority_level               = authority_level,
        confidence                    = confidence,
        evidence                      = evidence,
        analyst_confirmation_required = analyst_confirmation_required,
        regulatory_suggestion_score   = reg_score,
    )


def apply_auto_triage(
    db: Session,
    case_id: int,
    user_id: int,
    confirm_regulatory: Optional[bool] = None,
    analyst_overrides: Optional[dict] = None,
) -> ImpactTriage:
    """
    Compute auto triage and write it to the ImpactTriage table.

    Parameters
    ----------
    confirm_regulatory : bool | None
        If None: uses the heuristic suggestion.
        If True/False: analyst explicitly confirms or denies.
        This field is always required to be explicitly set in production use —
        passing None is accepted only in batch/test scenarios.

    analyst_overrides : dict | None
        Optional field-level overrides applied AFTER auto computation.
        Keys: any field name in AutoTriageResult (except authority_level,
        confidence, evidence — those are always recomputed).
        Example: {"has_regulatory_implication": True, "cascade_depth": 4}

    Returns the written ImpactTriage (committed by caller — this function uses flush).
    """

    case = db.query(DecisionCase).filter(DecisionCase.id == case_id).first()
    if not case:
        raise ValueError(f"DecisionCase #{case_id} not found")

    result = compute_auto_triage(db, case_id)

    # Apply analyst overrides
    overrides = analyst_overrides or {}
    affected_count = int(overrides.get("affected_capabilities_count",
                                        result.affected_capabilities_count))
    cascade_depth  = int(overrides.get("cascade_depth",  result.cascade_depth))
    has_budget     = bool(overrides.get("has_budget_consequence", result.has_budget_consequence))
    has_roadmap    = bool(overrides.get("has_roadmap_impact",     result.has_roadmap_impact))
    reversibility  = bool(overrides.get("reversibility_flag",     result.reversibility_flag))

    # Regulatory: explicit confirmation wins; heuristic is fallback
    if confirm_regulatory is not None:
        has_regulatory = bool(confirm_regulatory)
    else:
        has_regulatory = result.has_regulatory_implication

    # Re-derive authority after overrides
    authority_level = _derive_authority_level(
        affected_count, cascade_depth,
        has_regulatory, has_budget, has_roadmap,
        reversibility,
        db=db,
    )

    # Build justification
    justification_parts: list[str] = [
        f"Auto-computed from STRADA data (confidence: {result.confidence}).",
    ]
    if overrides:
        justification_parts.append(
            f"Analyst overrides applied: {list(overrides.keys())}."
        )
    if confirm_regulatory is not None:
        conf_label = "confirmed" if confirm_regulatory else "denied"
        justification_parts.append(
            f"Regulatory implication {conf_label} by analyst "
            f"(suggestion score was {result.regulatory_suggestion_score}/4)."
        )
    elif result.has_regulatory_implication:
        justification_parts.append(
            f"Regulatory implication: HEURISTIC SUGGESTION "
            f"(score {result.regulatory_suggestion_score}/4) — awaiting analyst confirmation."
        )

    reasons: list[str] = []
    if not reversibility:     reasons.append("irreversible commitment")
    if has_regulatory:        reasons.append("regulatory implication")
    if has_budget:            reasons.append("budget consequence")
    if has_roadmap:           reasons.append("roadmap impact")
    if cascade_depth >= 2:    reasons.append(f"cascade depth {cascade_depth}")
    if affected_count >= 3:   reasons.append(f"{affected_count} capabilities affected")

    if reasons:
        justification_parts.append("Escalating factors: " + "; ".join(reasons) + ".")
    else:
        justification_parts.append("No escalating factors detected.")

    justification_parts.append(
        f"Authority level {authority_level} assigned."
    )

    justification = " ".join(justification_parts)

    # Upsert ImpactTriage
    triage = case.impact_triage
    is_new = triage is None
    if is_new:
        tenant_id = getattr(case, "tenant_id", "default") or "default"
        triage = ImpactTriage(
            case_id    = case_id,
            tenant_id  = tenant_id,
            computed_by = user_id,
            computed_at = utcnow(),
        )
        db.add(triage)

    if case.no_option_detected:
        authority_level = "level_3"
    triage.computed_level = authority_level
    triage.affected_capabilities_count = affected_count
    triage.cascade_depth               = cascade_depth
    triage.has_budget_consequence      = has_budget
    triage.has_roadmap_impact          = has_roadmap
    triage.has_regulatory_implication  = has_regulatory
    triage.reversibility_flag          = reversibility
    triage.authority_level             = authority_level
    triage.justification               = justification
    triage.analyst_override            = bool(overrides or confirm_regulatory is not None)
    triage.override_reason             = (
        f"auto_triage: {list(overrides.keys())}" if overrides else None
    )
    triage.computed_by                 = user_id
    triage.computed_at                 = utcnow()
    triage.updated_at                  = utcnow()

    db.flush()

    logger.info(
        "AutoTriage applied to case #%d: %s (new=%s, overrides=%s)",
        case_id, authority_level, is_new, bool(overrides),
    )
    return triage


_LEVELS = ("level_1", "level_2", "level_3")


def refresh_triage(db: Session, case: DecisionCase, user_id: int) -> ImpactTriage:
    """Compute the triage of a case again after something changed (its options, the choice, its relations).

    A level a person set is kept as long as the facts do not ask for more than they did when it was set; the answer
    given on the regulatory question is always kept."""
    old = case.impact_triage
    manual = bool(old and old.analyst_override)
    previous = (old.authority_level, old.computed_level or old.authority_level, old.override_reason) if old else None
    regulatory = old.has_regulatory_implication if manual else None
    triage = apply_auto_triage(db, case.id, user_id, confirm_regulatory=regulatory)
    if previous and previous[2]:
        level, computed, reason = previous
        if _LEVELS.index(triage.computed_level) > _LEVELS.index(computed):
            level = max(level, triage.computed_level)
        triage.authority_level, triage.override_reason, triage.analyst_override = level, reason, True
    db.flush()
    db.refresh(case, ["impact_triage"])
    return triage


def set_level(db: Session, case: DecisionCase, level: str, reason: str, user) -> ImpactTriage:
    """Decide the authority level by hand. Raising it is open to whoever writes in the case; going under the
    computed level is a decision of the CDO. Raises PermissionError / ValueError. The caller commits."""
    from packages.decisions.services.validation_service import signing_rights
    triage = case.impact_triage or apply_auto_triage(db, case.id, user.id)
    if level not in _LEVELS:
        raise ValueError(f"Invalid authority_level '{level}'")
    if not (reason or "").strip():
        raise ValueError("override_reason is required")
    computed = triage.computed_level or triage.authority_level
    if _LEVELS.index(level) < _LEVELS.index(computed) and "cdo" not in signing_rights(db, case.project_id, user):
        raise PermissionError(f"The computed level is {computed}: only the CDO can lower it")
    triage.computed_level = computed
    triage.authority_level, triage.override_reason = level, reason.strip()
    triage.analyst_override, triage.updated_at = True, utcnow()
    return triage


def apply_answers(db: Session, case: DecisionCase, user, answers: dict) -> ImpactTriage:
    """Compute the triage with what a person answered. The regulatory question is the analyst's to answer; another
    answer can raise the level, and takes it under what the facts give only for the CDO. The caller commits."""
    from packages.decisions.services.validation_service import signing_rights
    given: dict = {}
    for key in ("affected_capabilities_count", "cascade_depth"):
        if str(answers.get(key) if answers.get(key) is not None else "").strip().isdigit():
            given[key] = int(answers[key])
    for key in ("has_budget_consequence", "has_roadmap_impact", "reversibility_flag"):
        if key in answers:
            given[key] = bool(answers[key])
    regulatory = bool(answers["has_regulatory_implication"]) if "has_regulatory_implication" in answers else None
    triage = apply_auto_triage(db, case.id, user.id, confirm_regulatory=regulatory)
    computed = triage.computed_level
    if given:
        triage = apply_auto_triage(db, case.id, user.id, confirm_regulatory=regulatory, analyst_overrides=given)
        triage.computed_level = computed
        if triage.authority_level < computed and "cdo" not in signing_rights(db, case.project_id, user):
            triage.authority_level = computed
            triage.justification = f"{triage.justification or ''} Kept at {computed}: only the CDO can go under it."
    db.flush()
    return triage
