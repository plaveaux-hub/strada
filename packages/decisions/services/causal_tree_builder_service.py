"""
packages/decisions/services/causal_tree_builder_service.py
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

STRADA Automation — Improvement 1
Causal tree auto-built from the linked STRADA artefacts
============================================================

Problem solved: CausalTree v1 is created empty. The analyst manually builds
each node (15-20 API calls, 45-60 min) while all the necessary artefacts
already exist in STRADA: source signal, active tensions, DC-DC relations,
indicateurs DCState.

This service reads those artefacts and automatically populates the causal tree in 5 steps:
  1. Root node (signal or manual event)
  2. Primary affected DC
  3. Tensions actives sur ce DC
  4. Capabilities that rely on it through the typed DC-DC relations (weight 4 and more)
  5. Constraints (degraded budget/roadmap)

The result is an editable CausalTree — a starting point, not a final result.
The analyst reviews rather than builds.

Public API
----------
  build_causal_tree(db, case_id, user_id, force=False) → BuildResult
  preview_build(db, case_id)                            → BuildPreview

BuildResult
-----------
  tree           CausalTree  — tree written to the database
  nodes_created  int
  edges_created  int
  steps          list[str]   — step log
  warnings       list[str]   — missing or ambiguous data
"""

from __future__ import annotations
from core.timeutil import utcnow

import logging
from dataclasses import dataclass, field
from typing import Any, Optional

from sqlalchemy.orm import Session

from core.models import (
    DecisionCase,
    CausalTree,
    CausalNode,
    CausalEdge,
    Signal,
    SignalTension,
    DOMNode,
    DCStateIndicator,
)

logger = logging.getLogger("strada.decisions.causal_tree_builder")

# ── Constants ──────────────────────────────────────────────────────────────────

# Max cascade DCs to add (noise control: relation graphs can be large)
_MAX_CASCADE_DCS = 4

# Budget/roadmap states that generate constraint nodes
_BUDGET_CONSTRAINT_STATES  = {"unfunded", "partial"}
_ROADMAP_CONSTRAINT_STATES = {"delayed", "on_hold"}

# Mapping: signal.intensity → CausalNode.severity_estimate
_INTENSITY_TO_SEVERITY = {
    "strong":   "high",
    "moderate": "medium",
    "weak":     "low",
}


# ══════════════════════════════════════════════════════════════════════════════
# Result types
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class BuildPreview:
    """
    What would be built — returned by preview_build() without writing.
    """
    source_signal:       Optional[dict]
    primary_dc:          Optional[dict]
    active_tensions:     list[dict]
    cascade_dcs:         list[dict]
    budget_constraints:  list[dict]
    roadmap_constraints: list[dict]
    estimated_nodes:     int
    estimated_edges:     int
    warnings:            list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_signal":       self.source_signal,
            "primary_dc":          self.primary_dc,
            "active_tensions":     self.active_tensions,
            "cascade_dcs":         self.cascade_dcs,
            "budget_constraints":  self.budget_constraints,
            "roadmap_constraints": self.roadmap_constraints,
            "estimated_nodes":     self.estimated_nodes,
            "estimated_edges":     self.estimated_edges,
            "warnings":            self.warnings,
        }


@dataclass
class BuildResult:
    """
    Result of build_causal_tree() — tree written to DB.
    """
    tree:          CausalTree
    nodes_created: int
    edges_created: int
    steps:         list[str]
    warnings:      list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "tree_id":       self.tree.id,
            "tree_version":  self.tree.version,
            "nodes_created": self.nodes_created,
            "edges_created": self.edges_created,
            "steps":         self.steps,
            "warnings":      self.warnings,
        }


# ══════════════════════════════════════════════════════════════════════════════
# Internal helpers
# ══════════════════════════════════════════════════════════════════════════════

def _dc_label(db: Session, dc_anchor_id: str) -> str:
    """Resolve a DC anchor ID to a human label (FR preferred, EN fallback)."""
    if not dc_anchor_id:
        return dc_anchor_id or "unknown"
    dom_node = db.query(DOMNode).filter(DOMNode.id == dc_anchor_id).first()
    if not dom_node:
        return dc_anchor_id
    return (dom_node.label_en or dom_node.label_fr or dc_anchor_id)[:120]


def _make_node(
    db: Session,
    tree: CausalTree,
    node_type: str,
    label: str,
    description: Optional[str] = None,
    is_root_cause: bool = False,
    ref_signal_id: Optional[int] = None,
    ref_tension_id: Optional[int] = None,
    ref_dc_anchor_id: Optional[str] = None,
    severity_estimate: Optional[str] = None,
    analyst_note: Optional[str] = None,
) -> CausalNode:
    """Create and flush a CausalNode."""
    node = CausalNode(
        tree_id          = tree.id,
        node_type        = node_type,
        label            = label[:300],
        description      = (description or "")[:500] or None,
        is_root_cause    = is_root_cause,
        ref_signal_id    = ref_signal_id,
        ref_tension_id   = ref_tension_id,
        ref_dc_anchor_id = ref_dc_anchor_id,
        severity_estimate = severity_estimate,
        analyst_note     = analyst_note,
        created_at       = utcnow(),
        updated_at       = utcnow(),
    )
    db.add(node)
    db.flush()
    return node


def _make_edge(
    db: Session,
    tree: CausalTree,
    source: CausalNode,
    target: CausalNode,
    edge_type: str = "causes",
    label: Optional[str] = None,
    weight: Optional[float] = None,
) -> CausalEdge:
    """Create and flush a CausalEdge."""
    edge = CausalEdge(
        tree_id        = tree.id,
        source_node_id = source.id,
        target_node_id = target.id,
        edge_type      = edge_type,
        weight         = weight,
        label          = label,
        created_at     = utcnow(),
    )
    db.add(edge)
    db.flush()
    return edge


def _archive_current_tree(db: Session, case_id: int, user_id: int) -> Optional[CausalTree]:
    """
    Freeze the current tree (is_current=False, snapshot_label='Auto-build snapshot').
    Returns the frozen tree, or None if no current tree existed.
    """
    current = (
        db.query(CausalTree)
        .filter(CausalTree.case_id == case_id, CausalTree.is_current.is_(True))
        .first()
    )
    if current:
        current.is_current     = False
        current.snapshot_label = f"Pre-auto-build snapshot (v{current.version})"
        db.flush()
    return current


def _next_tree_version(db: Session, case_id: int) -> int:
    from sqlalchemy import func
    max_v = (
        db.query(func.max(CausalTree.version))
        .filter(CausalTree.case_id == case_id)
        .scalar()
    )
    return (max_v or 0) + 1


def _get_cascade_dcs(
    db: Session,
    project_id: int,
    primary_dc_id: str,
    existing_dc_ids: set[str],
) -> list[tuple[str, str, dict]]:
    """The capabilities that rely on the primary one through the typed DC-DC relations of the project (DOM-DL §4.2),
    strongest first: [(dc_id, label, {type, weight, …})]."""
    from packages.decisions.services.propagation_service import dependents
    found = [d for d in dependents(db, project_id, [primary_dc_id], depth=1) if d["dc"] not in existing_dc_ids]
    return [(d["dc"], _dc_label(db, d["dc"]), d) for d in found[:_MAX_CASCADE_DCS]]


def _get_dc_constraints(
    db: Session,
    project_id: int,
    dc_ids: list[str],
) -> tuple[list[tuple[str, str, str]], list[tuple[str, str, str]]]:
    """
    Read DCStateIndicator for the given DCs and return:
      budget_constraints:  list of (dc_anchor_id, dc_label, budget_value)
      roadmap_constraints: list of (dc_anchor_id, dc_label, roadmap_value)
    """
    budget_constraints:  list[tuple[str, str, str]] = []
    roadmap_constraints: list[tuple[str, str, str]] = []

    if not dc_ids:
        return budget_constraints, roadmap_constraints

    indicators = (
        db.query(DCStateIndicator)
        .filter(
            DCStateIndicator.project_id == project_id,
            DCStateIndicator.dc_anchor_id.in_(dc_ids),
            DCStateIndicator.dimension.in_(["budget", "roadmap"]),
        )
        .all()
    )

    for ind in indicators:
        label = _dc_label(db, ind.dc_anchor_id)
        if ind.dimension == "budget" and ind.current_value in _BUDGET_CONSTRAINT_STATES:
            budget_constraints.append((ind.dc_anchor_id, label, ind.current_value))
        elif ind.dimension == "roadmap" and ind.current_value in _ROADMAP_CONSTRAINT_STATES:
            roadmap_constraints.append((ind.dc_anchor_id, label, ind.current_value))

    return budget_constraints, roadmap_constraints


# ══════════════════════════════════════════════════════════════════════════════
# Public API
# ══════════════════════════════════════════════════════════════════════════════

def preview_build(db: Session, case_id: int) -> BuildPreview:
    """
    Compute what build_causal_tree() would create, WITHOUT writing anything.

    Use this to show the analyst a summary before they confirm.
    """
    case = db.query(DecisionCase).filter(DecisionCase.id == case_id).first()
    if not case:
        raise ValueError(f"DecisionCase #{case_id} not found")

    warnings: list[str] = []
    project_id = case.project_id

    # Signal source
    signal_info = None
    primary_dc_id: Optional[str] = None

    if case.signal:
        sig = case.signal
        signal_info = {
            "id":          sig.id,
            "description": (sig.description or "")[:150],
            "dc_anchor_id": sig.dc_anchor_id,
            "intensity":   sig.intensity,
            "direction":   sig.direction,
            "motivation":  sig.motivation,
        }
        primary_dc_id = sig.dc_anchor_id
    else:
        warnings.append(
            "No source signal — root node will be built from case title. "
            "Consider linking a signal for richer auto-build."
        )

    # Primary DC
    primary_dc_info = None
    if primary_dc_id:
        primary_dc_info = {
            "id":    primary_dc_id,
            "label": _dc_label(db, primary_dc_id),
        }
    else:
        warnings.append(
            "No DC anchor ID found on signal or case. "
            "Cascade and constraint steps will be skipped."
        )

    # Tensions
    tension_infos: list[dict] = []
    if case.tension:
        t = case.tension
        tension_infos.append({
            "id":          t.id,
            "dc_anchor_id": t.dc_anchor_id,
            "severity":    t.severity,
            "status":      t.status,
        })
    if primary_dc_id:
        extra_tensions = (
            db.query(SignalTension)
            .filter(
                SignalTension.project_id == project_id,
                SignalTension.dc_anchor_id == primary_dc_id,
                SignalTension.status == "active",
            )
            .limit(3)
            .all()
        )
        existing_ids = {t["id"] for t in tension_infos}
        for t in extra_tensions:
            if t.id not in existing_ids:
                tension_infos.append({
                    "id":          t.id,
                    "dc_anchor_id": t.dc_anchor_id,
                    "severity":    t.severity,
                    "status":      t.status,
                })

    # Cascade DCs
    cascade_infos: list[dict] = []
    if primary_dc_id:
        existing_ids_set = {primary_dc_id}
        cascades = _get_cascade_dcs(db, project_id, primary_dc_id, existing_ids_set)
        cascade_infos = [
            {"id": dc_id, "label": label, "impact": f"{impact['type']}, weight {impact['weight']}"}
            for dc_id, label, impact in cascades
        ]

    # Constraints
    all_dc_ids = (
        [primary_dc_id] if primary_dc_id else []
    ) + [c["id"] for c in cascade_infos]
    budget_constraints, roadmap_constraints = _get_dc_constraints(
        db, project_id, all_dc_ids
    )

    # Estimate counts
    n_nodes = (
        1  # root (signal or event)
        + (1 if primary_dc_id else 0)
        + len(tension_infos)
        + len(cascade_infos)
        + len(budget_constraints)
        + len(roadmap_constraints)
    )
    n_edges = (
        (1 if primary_dc_id else 0)          # root → primary DC
        + len(tension_infos)                  # root → each tension
        + len(cascade_infos)                  # primary DC → each cascade DC
        + len(budget_constraints)             # each constraint → its DC
        + len(roadmap_constraints)
    )

    return BuildPreview(
        source_signal       = signal_info,
        primary_dc          = primary_dc_info,
        active_tensions     = tension_infos,
        cascade_dcs         = cascade_infos,
        budget_constraints  = [
            {"dc_id": dc_id, "label": label, "budget_state": val}
            for dc_id, label, val in budget_constraints
        ],
        roadmap_constraints = [
            {"dc_id": dc_id, "label": label, "roadmap_state": val}
            for dc_id, label, val in roadmap_constraints
        ],
        estimated_nodes     = n_nodes,
        estimated_edges     = n_edges,
        warnings            = warnings,
    )


# ── Step extractors ───────────────────────────────────────────────────────────

def _step1_root_node(
    db: Session,
    tree: "CausalTree",
    case: "DecisionCase",
    signal: Optional["Signal"],
    steps: list[str],
    warnings: list[str],
) -> tuple[Optional["CausalNode"], int]:
    """
    Step 1: Create the root node from the source signal or case title fallback.
    Returns (root_node, nodes_created).
    """
    if signal:
        label    = (signal.description or case.title or f"Signal #{signal.id}")[:300]
        severity = _INTENSITY_TO_SEVERITY.get(signal.intensity or "", None)
        root_node = _make_node(
            db, tree,
            node_type         = "signal",
            label             = label,
            description       = (
                f"Signal #{signal.id} — {signal.ppsd_dimension or 'unknown'} dimension, "
                f"{signal.direction or 'unknown'} direction"
            ),
            is_root_cause     = True,
            ref_signal_id     = signal.id,
            severity_estimate = severity,
            analyst_note      = f"Auto-generated from source signal #{signal.id}",
        )
        steps.append(
            f"Step 1 — Root node: signal #{signal.id} "
            f"[intensity={signal.intensity}, direction={signal.direction}]"
        )
    else:
        root_node = _make_node(
            db, tree,
            node_type         = "event",
            label             = case.title[:300],
            description       = case.description,
            is_root_cause     = True,
            severity_estimate = case.severity,
            analyst_note      = "Auto-generated from case title (no source signal)",
        )
        warnings.append(
            "No source signal — root node built from case title. "
            "Link a signal for a richer auto-build."
        )
        steps.append("Step 1 — Root node: event from case title (no signal)")

    return root_node, 1


def _step2_primary_dc(
    db: Session,
    tree: "CausalTree",
    case: "DecisionCase",
    signal: Optional["Signal"],
    root_node: "CausalNode",
    steps: list[str],
    warnings: list[str],
) -> tuple[Optional[str], Optional["CausalNode"], int, int]:
    """
    Step 2: Resolve and attach the primary DC node.
    Returns (primary_dc_id, primary_dc_node, nodes_created, edges_created).
    """
    primary_dc_id: Optional[str] = None
    if signal and signal.dc_anchor_id:
        primary_dc_id = signal.dc_anchor_id
    elif case.tension and case.tension.dc_anchor_id:
        primary_dc_id = case.tension.dc_anchor_id

    if not primary_dc_id:
        warnings.append(
            "No DC anchor ID found — steps 3 (tensions), 4 (cascade), 5 (constraints) skipped."
        )
        steps.append("Step 2 — Primary DC: not found (no dc_anchor_id on signal or tension)")
        return None, None, 0, 0

    dc_lbl = _dc_label(db, primary_dc_id)
    primary_dc_node = _make_node(
        db, tree,
        node_type        = "capability_impact",
        label            = dc_lbl,
        description      = f"Primary data capability affected: {primary_dc_id}",
        ref_dc_anchor_id = primary_dc_id,
        analyst_note     = "Auto-generated from signal/tension DC anchor",
    )
    _make_edge(db, tree, root_node, primary_dc_node, edge_type="causes")
    steps.append(f"Step 2 — Primary DC: {dc_lbl} ({primary_dc_id})")
    return primary_dc_id, primary_dc_node, 1, 1


def _step3_tensions(
    db: Session,
    tree: "CausalTree",
    case: "DecisionCase",
    project_id: int,
    primary_dc_id: str,
    root_node: "CausalNode",
    steps: list[str],
) -> tuple[int, int]:
    """
    Step 3: Add active tension nodes on the primary DC.
    Returns (nodes_created, edges_created).
    """
    seen_ids: set[int] = set()
    linked: list["SignalTension"] = []

    if case.tension and case.tension.status == "active":
        linked.append(case.tension)
        seen_ids.add(case.tension.id)

    extra = (
        db.query(SignalTension)
        .filter(
            SignalTension.project_id   == project_id,
            SignalTension.dc_anchor_id == primary_dc_id,
            SignalTension.status       == "active",
        )
        .limit(5)
        .all()
    )
    for t in extra:
        if t.id not in seen_ids:
            linked.append(t)
            seen_ids.add(t.id)

    nodes_created = edges_created = 0
    for tension in linked:
        tension_label = (
            tension.reason[:200] if tension.reason
            else (
                f"Tension: {tension.direction_a or '?'} vs {tension.direction_b or '?'} "
                f"on {_dc_label(db, tension.dc_anchor_id)}"
            )
        )
        tension_node = _make_node(
            db, tree,
            node_type         = "tension",
            label             = tension_label,
            description       = (
                f"Active tension #{tension.id} [severity={tension.severity}] "
                + (f"expired promise: signal #{tension.signal_a_id}, realization #{tension.re_node_id}"
                   if tension.kind == "expired_promise"
                   else f"between signal #{tension.signal_a_id} and #{tension.signal_b_id}")
            ),
            ref_tension_id    = tension.id,
            severity_estimate = tension.severity,
            analyst_note      = "Auto-generated from active SignalTension",
        )
        nodes_created += 1
        _make_edge(db, tree, root_node, tension_node, edge_type="amplifies")
        edges_created += 1

    steps.append(
        f"Step 3 — Tensions: {len(linked)} active tension(s) added"
        if linked else "Step 3 — Tensions: none found on primary DC"
    )
    return nodes_created, edges_created


def _step4_cascade_dcs(
    db: Session,
    tree: "CausalTree",
    project_id: int,
    primary_dc_id: str,
    primary_dc_node: "CausalNode",
    steps: list[str],
) -> tuple[dict, int, int]:
    """
    Step 4: Add the capabilities that rely on the primary one (DC-DC relations).
    Returns (cascade_dc_nodes {dc_id: node}, nodes_created, edges_created).
    """
    cascade_dc_nodes: dict[str, "CausalNode"] = {}

    cascades = _get_cascade_dcs(db, project_id, primary_dc_id, {primary_dc_id})
    nodes_created = edges_created = 0

    for dc_id, dc_lbl, rel in cascades:
        cascade_node = _make_node(
            db, tree,
            node_type        = "capability_impact",
            label            = dc_lbl,
            description      = f"Relies on {primary_dc_id} ({rel['type']}, weight {rel['weight']}): {dc_id}",
            ref_dc_anchor_id = dc_id,
            analyst_note     = f"Auto-generated from the DC-DC relation {primary_dc_id} → {dc_id}",
        )
        nodes_created += 1
        _make_edge(
            db, tree,
            primary_dc_node, cascade_node,
            edge_type = "causes",
            label     = f"{rel['type']}, weight {rel['weight']}",
            weight    = round(min(1.0, rel["weight"] / 5), 2),
        )
        edges_created += 1
        cascade_dc_nodes[dc_id] = cascade_node

    steps.append(
        f"Step 4 — Cascade DCs: {len(cascades)} dependent capability/ies added from the DC-DC relations"
        if cascades else "Step 4 — Cascade DCs: no capability relies on it through a strong relation"
    )
    return cascade_dc_nodes, nodes_created, edges_created


def _step5_constraints(
    db: Session,
    tree: "CausalTree",
    project_id: int,
    primary_dc_id: str,
    primary_dc_node: "CausalNode",
    cascade_dc_nodes: dict,
    steps: list[str],
) -> tuple[int, int]:
    """
    Step 5: Add budget and roadmap constraint nodes for all affected DCs.
    Returns (nodes_created, edges_created).
    """
    all_dc_ids = ([primary_dc_id] if primary_dc_id else []) + list(cascade_dc_nodes.keys())
    budget_constraints, roadmap_constraints = _get_dc_constraints(db, project_id, all_dc_ids)

    nodes_created = edges_created = 0

    def _dc_node(dc_id: str) -> Optional["CausalNode"]:
        if dc_id == primary_dc_id:
            return primary_dc_node
        return cascade_dc_nodes.get(dc_id)

    for dc_id, dc_lbl, budget_val in budget_constraints:
        target = _dc_node(dc_id)
        if target is None:
            continue
        constraint_node = _make_node(
            db, tree,
            node_type    = "constraint",
            label        = f"Budget constraint: {dc_lbl} ({budget_val})",
            description  = f"DC {dc_id} has budget_state='{budget_val}', limiting response options",
            analyst_note = "Auto-generated from DCStateIndicator budget dimension",
        )
        nodes_created += 1
        _make_edge(db, tree, constraint_node, target, edge_type="constrains", label=f"budget={budget_val}")
        edges_created += 1

    for dc_id, dc_lbl, roadmap_val in roadmap_constraints:
        target = _dc_node(dc_id)
        if target is None:
            continue
        resource_node = _make_node(
            db, tree,
            node_type    = "resource_change",
            label        = f"Roadmap delay: {dc_lbl} ({roadmap_val})",
            description  = f"DC {dc_id} has roadmap_state='{roadmap_val}', affecting delivery timeline",
            analyst_note = "Auto-generated from DCStateIndicator roadmap dimension",
        )
        nodes_created += 1
        _make_edge(db, tree, resource_node, target, edge_type="constrains", label=f"roadmap={roadmap_val}")
        edges_created += 1

    total = len(budget_constraints) + len(roadmap_constraints)
    steps.append(
        f"Step 5 — Constraints: {len(budget_constraints)} budget, "
        f"{len(roadmap_constraints)} roadmap constraint node(s) added"
        if total else "Step 5 — Constraints: none detected on affected DCs"
    )
    return nodes_created, edges_created


# ── Public API ────────────────────────────────────────────────────────────────

def build_causal_tree(
    db: Session,
    case_id: int,
    user_id: int,
    force: bool = False,
) -> BuildResult:
    """
    Auto-build a CausalTree from STRADA artefacts and write it to the database.

    Parameters
    ----------
    force : bool
        If False (default): raises ValueError if a non-empty current tree exists.
        If True: archives the current tree first, then creates a new version.

    Returns BuildResult with the written tree and step log.
    The caller must call db.commit().

    Delegates each build step to a focused private function:
      _step1_root_node       — signal or case-title event
      _step2_primary_dc      — DC anchor resolution + edge to root
      _step3_tensions        — active tensions on primary DC
      _step4_cascade_dcs     — capabilities relying on the primary DC
      _step5_constraints     — budget / roadmap constraint nodes
    """
    case = db.query(DecisionCase).filter(DecisionCase.id == case_id).first()
    if not case:
        raise ValueError(f"DecisionCase #{case_id} not found")

    project_id    = case.project_id
    steps:    list[str] = []
    warnings: list[str] = []
    nodes_created = 0
    edges_created = 0

    # Guard: existing non-empty tree
    existing_tree = (
        db.query(CausalTree)
        .filter(CausalTree.case_id == case_id, CausalTree.is_current.is_(True))
        .first()
    )
    if existing_tree and existing_tree.nodes and not force:
        raise ValueError(
            f"A non-empty causal tree (v{existing_tree.version}, "
            f"{len(existing_tree.nodes)} nodes) already exists. "
            "Pass force=True to archive it and create a new auto-built version."
        )

    if existing_tree:
        _archive_current_tree(db, case_id, user_id)
        steps.append(
            f"Archived existing tree v{existing_tree.version} "
            f"({len(existing_tree.nodes)} nodes, {len(existing_tree.edges)} edges)"
        )

    # Create the CausalTree record
    new_version = _next_tree_version(db, case_id)
    tree = CausalTree(
        case_id        = case_id,
        version        = new_version,
        is_current     = True,
        auto_generated = True,
        created_by     = user_id,
        created_at     = utcnow(),
    )
    db.add(tree)
    db.flush()
    steps.append(f"Created CausalTree v{new_version}")

    signal: Optional[Signal] = case.signal if case.signal_id else None

    # Step 1
    root_node, n = _step1_root_node(db, tree, case, signal, steps, warnings)
    nodes_created += n

    # Step 2
    primary_dc_id, primary_dc_node, n, e = _step2_primary_dc(
        db, tree, case, signal, root_node, steps, warnings
    )
    nodes_created += n
    edges_created += e

    # Steps 3–5 only run when a primary DC was resolved
    cascade_dc_nodes: dict = {}
    total_constraints = 0

    if primary_dc_id and primary_dc_node:
        n, e = _step3_tensions(db, tree, case, project_id, primary_dc_id, root_node, steps)
        nodes_created += n
        edges_created += e

        cascade_dc_nodes, n, e = _step4_cascade_dcs(
            db, tree, project_id, primary_dc_id, primary_dc_node, steps
        )
        nodes_created += n
        edges_created += e

        n, e = _step5_constraints(
            db, tree, project_id, primary_dc_id, primary_dc_node, cascade_dc_nodes, steps
        )
        nodes_created += n
        edges_created += e
        total_constraints = n  # constraints = nodes created in step 5
    else:
        steps += [
            "Step 3 — Tensions: skipped (no primary DC)",
            "Step 4 — Cascade DCs: skipped (no primary DC)",
            "Step 5 — Constraints: skipped (no primary DC)",
        ]

    # Finalize tree metadata
    root_label    = (
        f"Signal #{signal.id}: {(signal.description or '')[:80]}"
        if signal else case.title[:80]
    )
    primary_label = _dc_label(db, primary_dc_id) if primary_dc_id else "unknown"

    tree.root_cause_summary = f"{root_label} — affecting {primary_label}"
    tree.cascade_summary    = (
        f"{len(cascade_dc_nodes)} dependent capability/ies identified through the DC-DC relations; "
        f"{total_constraints} constraint(s) detected."
        if cascade_dc_nodes or total_constraints
        else "No cascade or constraints detected."
    )

    db.flush()
    steps.append(
        f"Complete: {nodes_created} nodes, {edges_created} edges created (tree v{new_version})"
    )

    logger.info(
        "CausalTree v%d auto-built for case #%d: %d nodes, %d edges",
        new_version, case_id, nodes_created, edges_created,
    )

    return BuildResult(
        tree          = tree,
        nodes_created = nodes_created,
        edges_created = edges_created,
        steps         = steps,
        warnings      = warnings,
    )
