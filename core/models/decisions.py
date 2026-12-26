from core.timeutil import utcnow
from sqlalchemy import (
    Column, Integer, String, Text, Float, DateTime,
    ForeignKey, Boolean, UniqueConstraint, Index
)
from sqlalchemy.orm import relationship
from packages.core.models.base import Base

# ── State / type vocabularies ─────────────────────────────────────────────────
# Previously defined in citizenship.py — moved here (decisions domain).
# citizenship/__init__.py re-exports them for backward compat.

DECISION_CASE_STATES = (
    "draft",          # Created but not yet qualified
    "qualified",      # Causal tree reviewed, brief drafted, ready for options
    "options_ready",  # Option set generated and EUF-evaluated
    "validated",      # Human-validated at the appropriate authority level
    "executing",      # Lever actions in progress
    "monitoring",     # Execution complete, drift tracking active
    "closed",         # All projections resolved, case archived
    "abandoned",      # Dropped before validation (no-option or scope change)
)

DECISION_TRIGGER_TYPES = (
    "continuous",    # Triggered by a live signal or tension
    "cadenced",      # Triggered by a scheduled governance review
    "manual",        # Analyst-initiated without a direct signal source
)

DECISION_SEVERITY_LEVELS = (
    "low",
    "medium",
    "high",
    "critical",
)

CAUSAL_NODE_TYPES = (
    "event",               # External event (regulatory change, org event…)
    "signal",              # Materialised STRADA signal
    "tension",             # Active STRADA tension
    "capability_impact",   # Effect on a data capability
    "constraint",          # Resource or policy constraint
    "resource_change",     # Budget / people / system availability change
)

BRIEF_STATUSES = (
    "draft",      # Auto-generated, not yet reviewed
    "reviewed",   # Analyst has edited and confirmed content
    "frozen",     # Snapshot taken at validation — immutable
)

IMPACT_AUTHORITY_LEVELS = (
    "level_1",   # Analyst can validate independently
    "level_2",   # CDO sign-off required
    "level_3",   # Executive committee required
)


class DecisionCase(Base):
    """
    The pivot unit of the DOM-DL decision loop.

    A DecisionCase is opened when a signal, tension, or cadenced review
    identifies a situation requiring governed action.  Every downstream
    object — causal tree, options, validations, projections, drift events —
    hangs off a DecisionCase.

    Lifecycle states (DECISION_CASE_STATES):
        draft → qualified → options_ready → validated → executing
        → monitoring → closed
        Any state → abandoned

    trigger_type:
        continuous  — spawned from a live Signal or SignalTension
        cadenced    — spawned from a CadencedReview (WP11)
        manual      — analyst-created without a direct source object

    impact_scope:
        Free-text description of the organisational perimeter affected.
        Structured scoping is handled by ImpactTriage.
    """
    __tablename__ = "decision_cases"

    id = Column(Integer, primary_key=True, autoincrement=True)

    # ── Project context ────────────────────────────────────────────────────
    project_id        = Column(Integer, ForeignKey("projects.id"),         nullable=False, index=True)
    collection_run_id = Column(Integer, ForeignKey("collection_runs.id"),   nullable=True,  index=True)

    # ── Trigger provenance (at most one of these is set) ──────────────────
    signal_id         = Column(Integer, ForeignKey("signals.id"),           nullable=True,  index=True)
    tension_id        = Column(Integer, ForeignKey("signal_tensions.id"),   nullable=True,  index=True)
    # cadenced_review_id added by WP11 migration

    # ── Classification ─────────────────────────────────────────────────────
    trigger_type  = Column(String(20),  nullable=False, default="continuous")  # DECISION_TRIGGER_TYPES
    severity      = Column(String(20),  nullable=True)                         # DECISION_SEVERITY_LEVELS
    impact_scope  = Column(Text,        nullable=True)                         # human-readable scope description
    title         = Column(String(300), nullable=False)                        # short label for lists
    description   = Column(Text,        nullable=True)

    # ── Ownership ──────────────────────────────────────────────────────────
    owner_id      = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)

    # ── State machine ──────────────────────────────────────────────────────
    status            = Column(String(30), nullable=False, default="draft", index=True)
    status_changed_at = Column(DateTime,   nullable=True)
    abandoned_reason  = Column(Text,       nullable=True)

    # ── No-option flag (set by WP6 Option Generator) ──────────────────────
    # True when the option engine finds no assembly satisfying all thresholds.
    no_option_detected = Column(Boolean, default=False, nullable=False)

    # ── Audit ──────────────────────────────────────────────────────────────
    tenant_id  = Column(String(50),  default="default", nullable=False)
    created_by = Column(Integer,     ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime,    default=utcnow, nullable=False)
    updated_at = Column(DateTime,    default=utcnow, onupdate=utcnow)

    # ── DOM-DL Principles (m080) ───────────────────────────────────────────
    # P1 — HITL: explicit human validation trace
    hitl_validated_by    = Column(Integer, ForeignKey("users.id"), nullable=True)
    hitl_validated_at    = Column(DateTime, nullable=True)
    # P2 — Artefact Utility: link to downstream execution task
    downstream_action_id = Column(Integer, ForeignKey("execution_tasks.id"), nullable=True)
    # P3 — Satisficing: minimum acceptability threshold [0,1]
    satisficing_threshold= Column(Float, nullable=True)

    # ── Relationships ──────────────────────────────────────────────────────
    project        = relationship("Project")
    collection_run = relationship("CollectionRun")
    signal         = relationship("Signal",        foreign_keys=[signal_id])
    tension        = relationship("SignalTension",  foreign_keys=[tension_id])
    owner          = relationship("User",           foreign_keys=[owner_id])
    creator        = relationship("User",           foreign_keys=[created_by])

    causal_trees   = relationship("CausalTree",    back_populates="case",
                                  cascade="all, delete-orphan",
                                  order_by="CausalTree.version")
    brief          = relationship("DecisionBrief", back_populates="case",
                                  uselist=False, cascade="all, delete-orphan")
    impact_triage  = relationship("ImpactTriage",  back_populates="case",
                                  uselist=False, cascade="all, delete-orphan")

    @property
    def current_causal_tree(self):
        """Return the active (is_current=True) causal tree, or None."""
        for t in self.causal_trees:
            if t.is_current:
                return t
        return None

    def __repr__(self):
        return f"<DecisionCase {self.id}: [{self.status}] {self.title!r}>"


# ── CausalTree ────────────────────────────────────────────────────────────────

class CausalTree(Base):
    """
    Versioned causal structure attached to a DecisionCase.

    DOM-DL phase 1 of the decision loop: before any option can be generated,
    the analyst must identify the root cause, secondary effects, and portfolio
    cascade through a structured causal tree.

    Each case can have multiple tree versions.  Only one version is current
    (is_current=True).  Older versions are preserved for audit.

    version:
        Auto-incremented integer per case.  Version 1 is the initial
        auto-generated draft.  Subsequent versions are analyst snapshots.

    auto_generated:
        True when the tree was built programmatically from validated signals
        and active tensions linked to the case.  False when the analyst has
        meaningfully edited it.
    """
    __tablename__ = "causal_trees"

    id         = Column(Integer, primary_key=True, autoincrement=True)
    case_id    = Column(Integer, ForeignKey("decision_cases.id"), nullable=False, index=True)

    # ── Versioning ─────────────────────────────────────────────────────────
    version        = Column(Integer,  nullable=False, default=1)
    is_current     = Column(Boolean,  nullable=False, default=True)
    auto_generated = Column(Boolean,  nullable=False, default=True)
    snapshot_label = Column(String(200), nullable=True)   # optional human label for this version

    # ── Summary fields (denormalised for brief generation) ─────────────────
    root_cause_summary = Column(Text, nullable=True)      # synthesised by analyst or AI
    cascade_summary    = Column(Text, nullable=True)       # portfolio-level cascade description

    # ── Audit ──────────────────────────────────────────────────────────────
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)

    # ── Relationships ──────────────────────────────────────────────────────
    case    = relationship("DecisionCase", back_populates="causal_trees")
    creator = relationship("User", foreign_keys=[created_by])
    nodes   = relationship("CausalNode", back_populates="tree",
                           cascade="all, delete-orphan",
                           order_by="CausalNode.id")
    edges   = relationship("CausalEdge", back_populates="tree",
                           cascade="all, delete-orphan",
                           order_by="CausalEdge.id")

    __table_args__ = (
        UniqueConstraint("case_id", "version", name="uq_causal_tree_version"),
    )

    def __repr__(self):
        return (
            f"<CausalTree case={self.case_id} "
            f"v{self.version} current={self.is_current}>"
        )


# ── CausalNode ────────────────────────────────────────────────────────────────

class CausalNode(Base):
    """
    A typed node inside a CausalTree.

    node_type (CAUSAL_NODE_TYPES):
        event              — external event that initiated the causal chain
        signal             — links to an existing STRADA Signal
        tension            — links to an existing SignalTension
        capability_impact  — effect materialised on a DC (links to DOMNode)
        constraint         — resource or policy constraint bounding options
        resource_change    — budget / people / system availability shift

    For typed nodes that reference STRADA objects, the corresponding
    ref_* FK is populated; the others are NULL.

    is_root_cause:
        True for the single node identified as the primary cause.
        Only one node per tree should carry this flag.
    """
    __tablename__ = "causal_nodes"

    id      = Column(Integer, primary_key=True, autoincrement=True)
    tree_id = Column(Integer, ForeignKey("causal_trees.id"), nullable=False, index=True)

    # ── Type and label ─────────────────────────────────────────────────────
    node_type    = Column(String(30), nullable=False)    # CAUSAL_NODE_TYPES
    label        = Column(String(300), nullable=False)
    description  = Column(Text, nullable=True)
    is_root_cause = Column(Boolean, nullable=False, default=False)

    # ── Optional references to existing STRADA objects ─────────────────────
    ref_signal_id    = Column(Integer, ForeignKey("signals.id"),        nullable=True)
    ref_tension_id   = Column(Integer, ForeignKey("signal_tensions.id"), nullable=True)
    ref_dc_anchor_id = Column(String(50), ForeignKey("dom_nodes.id"),   nullable=True)

    # ── Analyst metadata ───────────────────────────────────────────────────
    severity_estimate = Column(String(20), nullable=True)   # low / medium / high / critical
    analyst_note      = Column(Text, nullable=True)

    # ── Audit ──────────────────────────────────────────────────────────────
    created_at = Column(DateTime, default=utcnow, nullable=False)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    # ── Relationships ──────────────────────────────────────────────────────
    tree       = relationship("CausalTree",    back_populates="nodes")
    ref_signal = relationship("Signal",        foreign_keys=[ref_signal_id])
    ref_tension = relationship("SignalTension", foreign_keys=[ref_tension_id])
    ref_dc     = relationship("DOMNode",       foreign_keys=[ref_dc_anchor_id])

    def __repr__(self):
        return f"<CausalNode {self.id}: [{self.node_type}] {self.label!r}>"


# ── CausalEdge ────────────────────────────────────────────────────────────────

class CausalEdge(Base):
    """
    Directed causal relationship between two CausalNodes in the same tree.

    source_node_id → target_node_id means: the source node causally
    contributes to (or triggers) the target node.

    edge_type:
        causes        — direct causal relationship
        amplifies     — source worsens an already-present target
        constrains    — source limits the response space for target
        correlates    — observed correlation without confirmed causation

    weight:
        Optional analyst-supplied strength estimate in [0.0, 1.0].
        Used for visual emphasis; not yet consumed by the option engine.
    """
    __tablename__ = "causal_edges"

    id             = Column(Integer, primary_key=True, autoincrement=True)
    tree_id        = Column(Integer, ForeignKey("causal_trees.id"), nullable=False, index=True)
    source_node_id = Column(Integer, ForeignKey("causal_nodes.id"), nullable=False)
    target_node_id = Column(Integer, ForeignKey("causal_nodes.id"), nullable=False)

    # ── Edge metadata ──────────────────────────────────────────────────────
    edge_type  = Column(String(30), nullable=False, default="causes")
    weight     = Column(Float, nullable=True)           # 0.0 – 1.0
    label      = Column(String(200), nullable=True)     # optional human-readable label
    analyst_note = Column(Text, nullable=True)

    # ── Audit ──────────────────────────────────────────────────────────────
    created_at = Column(DateTime, default=utcnow, nullable=False)

    # ── Relationships ──────────────────────────────────────────────────────
    tree        = relationship("CausalTree",  back_populates="edges")
    source_node = relationship("CausalNode",  foreign_keys=[source_node_id])
    target_node = relationship("CausalNode",  foreign_keys=[target_node_id])

    __table_args__ = (
        UniqueConstraint(
            "tree_id", "source_node_id", "target_node_id",
            name="uq_causal_edge"
        ),
    )

    def __repr__(self):
        return (
            f"<CausalEdge {self.source_node_id}→{self.target_node_id} "
            f"[{self.edge_type}]>"
        )


# ── DecisionBrief ─────────────────────────────────────────────────────────────

class DecisionBrief(Base):
    """
    Structured, versionable briefing document attached to a DecisionCase.

    DOM-DL mandates that every validated decision is accompanied by a
    traceable brief that references source artefacts and is frozen
    (snapshot_at is set) at validation time.

    The brief is auto-generated as a draft (status='draft') when the case
    reaches 'qualified' state.  The analyst then edits it before validation.
    At validation, the service calls freeze_brief() which sets status='frozen'
    and snapshot_at.

    sections (JSON):
        A dict matching the DOM-DL brief structure:
        {
            "context":              "...",
            "causal_tree_summary":  "...",
            "impacted_capabilities": [...],
            "constraints":          [...],
            "candidate_options":    [...],
            "authority_level":      "level_1 | level_2 | level_3",
            "recommendation_status": "pending | recommended | no_option"
        }
        Each key is populated progressively: auto-generated fields first,
        analyst-edited fields override them.

    source_artefacts (JSON):
        List of {type, id, label} dicts referencing the STRADA objects
        (signals, tensions, passages, collection_run) consumed to build
        this brief.  Required for DOM-DL Artefact Utility principle.
    """
    __tablename__ = "decision_briefs"

    id      = Column(Integer, primary_key=True, autoincrement=True)
    case_id = Column(Integer, ForeignKey("decision_cases.id"), nullable=False, unique=True, index=True)

    # ── Content ────────────────────────────────────────────────────────────
    title             = Column(String(300), nullable=False)
    sections          = Column(Text, nullable=True)     # JSON dict — see docstring
    source_artefacts  = Column(Text, nullable=True)     # JSON list — see docstring
    analyst_notes     = Column(Text, nullable=True)     # free-text analyst additions

    # ── Status ─────────────────────────────────────────────────────────────
    status      = Column(String(20), nullable=False, default="draft")   # BRIEF_STATUSES
    snapshot_at = Column(DateTime,  nullable=True)                      # set at freeze

    # ── Audit ──────────────────────────────────────────────────────────────
    tenant_id   = Column(String(50), default="default", nullable=False)
    created_by  = Column(Integer, ForeignKey("users.id"), nullable=True)
    updated_by  = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at  = Column(DateTime, default=utcnow, nullable=False)
    updated_at  = Column(DateTime, default=utcnow, onupdate=utcnow)

    # ── Relationships ──────────────────────────────────────────────────────
    case    = relationship("DecisionCase", back_populates="brief")
    creator = relationship("User", foreign_keys=[created_by])
    updater = relationship("User", foreign_keys=[updated_by])

    def freeze(self):
        """Freeze the brief at validation time.  Called by the validation service."""
        self.status      = "frozen"
        self.snapshot_at = utcnow()

    def __repr__(self):
        return (
            f"<DecisionBrief case={self.case_id} "
            f"status={self.status!r}>"
        )


# ── ImpactTriage ──────────────────────────────────────────────────────────────

class ImpactTriage(Base):
    """
    Computed authority-level routing for a DecisionCase.

    DOM-DL requires that the authority level required to validate a decision
    is calculated from the case's actual impact profile — not left to
    subjective judgement.

    authority_level (IMPACT_AUTHORITY_LEVELS):
        level_1  — Analyst can validate independently (localised, reversible)
        level_2  — CDO sign-off required (significant portfolio impact)
        level_3  — Executive committee required (strategic / irreversible)

    Scoring inputs (stored for audit and explainability):
        affected_capabilities_count  — number of DC nodes in the impact perimeter
        cascade_depth                — longest causal chain depth in the tree
        has_regulatory_implication   — regulatory flag raised by analyst
        has_budget_consequence       — cost impact above project threshold
        has_roadmap_impact           — touches committed milestones
        reversibility_flag           — False = irreversible commitment involved

    justification:
        Human-readable explanation of why this authority level was assigned.
        Auto-generated from scoring inputs; editable by analyst.
    """
    __tablename__ = "impact_triages"

    id      = Column(Integer, primary_key=True, autoincrement=True)
    case_id = Column(Integer, ForeignKey("decision_cases.id"), nullable=False, unique=True, index=True)

    # ── Computed authority level ───────────────────────────────────────────
    computed_level = Column(String(20), nullable=True)      # m130: as computed, whatever is decided afterwards
    authority_level = Column(String(20), nullable=True)    # IMPACT_AUTHORITY_LEVELS

    # ── Scoring inputs (stored for traceability) ───────────────────────────
    affected_capabilities_count = Column(Integer,  nullable=True, default=0)
    cascade_depth               = Column(Integer,  nullable=True, default=0)
    has_regulatory_implication  = Column(Boolean,  nullable=False, default=False)
    has_budget_consequence      = Column(Boolean,  nullable=False, default=False)
    has_roadmap_impact          = Column(Boolean,  nullable=False, default=False)
    reversibility_flag          = Column(Boolean,  nullable=False, default=True)
    # True = reversible (lower authority needed); False = irreversible (escalate)

    # ── Explainability ────────────────────────────────────────────────────
    justification      = Column(Text, nullable=True)   # auto-generated, analyst-editable
    analyst_override   = Column(Boolean, nullable=False, default=False)
    # True when analyst manually overrode the computed authority level
    override_reason    = Column(Text, nullable=True)

    # ── Audit ──────────────────────────────────────────────────────────────
    tenant_id  = Column(String(50), default="default", nullable=False)
    computed_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    computed_at = Column(DateTime, default=utcnow, nullable=False)
    updated_at  = Column(DateTime, default=utcnow, onupdate=utcnow)

    # ── Relationships ──────────────────────────────────────────────────────
    case     = relationship("DecisionCase", back_populates="impact_triage")
    assessor = relationship("User", foreign_keys=[computed_by])

    def __repr__(self):
        return (
            f"<ImpactTriage case={self.case_id} "
            f"authority={self.authority_level} "
            f"override={self.analyst_override}>"
        )

# ══════════════════════════════════════════════════════════════════════════════
# DOM-DL — Option Intelligence  (WP5)
# ══════════════════════════════════════════════════════════════════════════════
#
# Implements the option generation substrate of the DOM-DL decision loop.
# All objects in this section attach to DecisionCase (WP1) and to each other;
# no existing STRADA tables are modified.
#
# Object map:
#   ActionLever          — one of the six DOM-DL action levers (static reference)
#   LeverActionTemplate  — reusable action pattern per lever
#   DecisionOption       — a candidate option assembled from lever actions
#   OptionLeverAction    — join: which templates a given option activates
#   EligibilityCheck     — pass/eliminate per option on compliance rules
#   UsabilityScore       — weighted value profile per option
#   FeasibilityScore     — execution viability per option
#
# Migration: migrations/m057_option_intelligence.py
# ══════════════════════════════════════════════════════════════════════════════

# ── Vocabularies ──────────────────────────────────────────────────────────────

ACTION_LEVERS = (
    "People",    # workforce, skills, roles, responsibilities
    "Process",   # governance workflows, operating procedures, controls
    "System",    # technology platforms, tools, integrations
    "Data",      # data assets, pipelines, quality, lineage
    "Budget",    # funding allocation, cost envelope, investment
    "Roadmap",   # milestones, sequencing, prioritisation
)

# DOM-DL §5.4: what AI changes in the EXECUTION of an action (never in its evaluation)
AI_ABILITY_LEVELS = ("none", "augmentation", "acceleration", "unblocking")

LEVER_ACTION_CATEGORIES = (
    # People
    "reallocate_resource",
    "hire_contract",
    "train_upskill",
    "reassign_role",
    "restructure_team",
    # Process
    "introduce_control",
    "redesign_workflow",
    "retire_process",
    "automate_step",
    "enforce_standard",
    # System
    "deploy_tool",
    "integrate_platform",
    "decommission_system",
    "upgrade_component",
    "configure_capability",
    # Data
    "remediate_quality",
    "build_pipeline",
    "establish_lineage",
    "govern_access",
    "archive_dataset",
    # Budget
    "reallocate_budget",
    "request_additional_funding",
    "reduce_spend",
    "defer_investment",
    "insource_outsource",
    # Roadmap
    "shift_milestone",
    "add_initiative",
    "pause_initiative",
    "accelerate_delivery",
    "cancel_initiative",
)

OPTION_STATUSES = (
    "draft",       # being assembled by the option generator
    "generated",   # fully assembled, ready for EUF evaluation
    "eligible",    # passed EligibilityCheck
    "ineligible",  # eliminated by EligibilityCheck
    "usable",      # passed Usability (U >= threshold), Feasibility not yet evaluated
    "unusable",    # eliminated at Usability: value deficits too large
    "feasible",    # passed Feasibility: viable option, candidate for the Pareto front
    "infeasible",  # eliminated at Feasibility: cannot be delivered as designed
    "selected",    # chosen by analyst / validation workflow
    "rejected",    # explicitly rejected by analyst
    "no_option",   # placeholder when no coherent assembly emerges
)

# Statuses of an option that was eliminated by one of the three E/U/F filters.
NON_VIABLE_OPTION_STATUSES = ("ineligible", "unusable", "infeasible")

OPTION_VARIANTS = (
    "short",      # minimal intervention, lowest effort/cost
    "medium",     # balanced effort/impact
    "ambitious",  # maximum impact, highest effort/cost/reversibility risk
)

ELIGIBILITY_RESULTS = (
    "passed",
    "conditioned",   # passes with stated conditions
    "eliminated",    # hard incompatibility — cannot proceed
)

# ── ActionLever ───────────────────────────────────────────────────────────────

class ActionLever(Base):
    """
    One of the six DOM-DL action levers: People, Process, System,
    Data, Budget, Roadmap.

    This is a project-scoped reference table seeded at project creation
    (one row per lever per project) by the migration.  It is not a global
    singleton because future versions may carry project-level lever weights
    or policy overrides.

    lever_name  : one of ACTION_LEVERS
    description : human-readable purpose of this lever in context
    is_active   : soft-disable a lever for a specific project if policy forbids it
    """
    __tablename__ = "action_levers"

    id          = Column(Integer, primary_key=True, autoincrement=True)
    project_id  = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    lever_name  = Column(String(30),  nullable=False)   # ACTION_LEVERS
    description = Column(Text,        nullable=True)
    is_active   = Column(Boolean,     nullable=False, default=True)
    sort_order  = Column(Integer,     nullable=False, default=0)

    # Audit
    tenant_id   = Column(String(50),  default="default", nullable=False)
    created_at  = Column(DateTime,    default=utcnow, nullable=False)

    project   = relationship("Project")
    templates = relationship("LeverActionTemplate", back_populates="lever",
                             cascade="all, delete-orphan",
                             order_by="LeverActionTemplate.label")

    __table_args__ = (
        UniqueConstraint("project_id", "lever_name", name="uq_action_lever_project"),
    )

    def __repr__(self):
        return f"<ActionLever {self.lever_name} project={self.project_id}>"


# ── LeverActionTemplate ───────────────────────────────────────────────────────

class LeverActionTemplate(Base):
    """
    A reusable action pattern associated with one ActionLever.

    Templates are the building blocks the Option Generator (WP6) combines
    into DecisionOptions.  They carry enough structure for conflict detection
    (resource_type, resource_delta) and feasibility pre-checks.

    category      : one of LEVER_ACTION_CATEGORIES
    label         : human-readable short name (e.g. "Reallocate 2 FTE")
    description   : what this action does in concrete terms
    resource_type : what primary resource this action consumes or frees
                    (fte / budget_eur / milestone / data_asset / system_slot)
    resource_delta: signed float — positive = consumes, negative = frees
                    e.g. +2.0 FTE consumed, -50000 budget freed
    effort_days   : estimated analyst/project effort to implement
    reversible    : True if the action can be undone without major cost
    requires_approval_level : authority level needed to execute (level_1/2/3)
    tags          : JSON list of free tags for search/grouping
    """
    __tablename__ = "lever_action_templates"

    id          = Column(Integer, primary_key=True, autoincrement=True)
    lever_id    = Column(Integer, ForeignKey("action_levers.id"), nullable=False, index=True)
    project_id  = Column(Integer, ForeignKey("projects.id"),      nullable=False, index=True)

    # Identity
    category    = Column(String(50),  nullable=False)   # LEVER_ACTION_CATEGORIES
    label       = Column(String(200), nullable=False)
    description = Column(Text,        nullable=True)

    cost_estimate  = Column(Float,       nullable=True)   # indicative, in the currency of the project (m130)
    ai_ability     = Column(String(20),  nullable=True)   # AI_ABILITY_LEVELS (DOM-DL §5.4)
    skills         = Column(Text,        nullable=True)   # DOM-related skills needed, comma separated
    # Resource signature (for conflict detection in WP6)
    resource_type  = Column(String(50),  nullable=True)   # fte / budget_eur / milestone / …
    resource_delta = Column(Float,       nullable=True)   # signed — positive = consumption
    effort_days    = Column(Float,       nullable=True)   # implementation effort estimate

    # Preference flags
    reversible                  = Column(Boolean, nullable=False, default=True)
    requires_approval_level     = Column(String(20), nullable=True)  # level_1 / level_2 / level_3

    # Metadata
    tags       = Column(Text, nullable=True)   # JSON list of strings
    is_active  = Column(Boolean, nullable=False, default=True)

    # Audit
    tenant_id  = Column(String(50), default="default", nullable=False)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    lever   = relationship("ActionLever", back_populates="templates")
    project = relationship("Project")
    creator = relationship("User", foreign_keys=[created_by])

    def __repr__(self):
        return f"<LeverActionTemplate {self.lever.lever_name if self.lever else '?'}: {self.label!r}>"


# ── DecisionOption ────────────────────────────────────────────────────────────

class DecisionOption(Base):
    """
    A candidate option for resolving a DecisionCase.

    A DecisionOption is an assembly of lever actions (via OptionLeverAction)
    that collectively represent one coherent response to the case.  The Option
    Generator (WP6) produces 2–5 options per qualified case, each with a
    distinct variant profile (short / medium / ambitious).

    variant       : short | medium | ambitious
    status        : draft → generated → eligible | ineligible → usable | unusable
                    → feasible | infeasible → selected | rejected
                    A special 'no_option' row is created when the generator
                    finds no coherent assembly.

    hypotheses    : JSON list of strings — assumptions this option rests on
    dependencies  : JSON list of {type, id, label} — what must be true/done first
    critical_resources : JSON list of {type, quantity, label} — key constraints

    pareto_rank   : set by WP7 Pareto engine — position in the non-dominated front
                    (null until WP7 runs)
    delta_of_perfection : float [0,1] — how far from the theoretical optimum
                    (null until WP7 runs)
    reversibility_score : float [0,1] — 1.0 = fully reversible, 0.0 = irreversible
    """
    __tablename__ = "decision_options"

    id       = Column(Integer, primary_key=True, autoincrement=True)
    case_id  = Column(Integer, ForeignKey("decision_cases.id"), nullable=False, index=True)

    # Identity
    title       = Column(String(300), nullable=False)
    description = Column(Text,        nullable=True)
    variant     = Column(String(20),  nullable=False, default="medium")  # OPTION_VARIANTS
    status      = Column(String(20),  nullable=False, default="draft",   index=True)

    # Structured rationale
    hypotheses         = Column(Text, nullable=True)   # JSON list[str]
    dependencies       = Column(Text, nullable=True)   # JSON list[{type,id,label}]
    critical_resources = Column(Text, nullable=True)   # JSON list[{type,quantity,label}]
    conflict_flags     = Column(Text, nullable=True)   # JSON list[str] — detected conflicts

    # Pareto / satisficing metadata (set by WP7)
    pareto_rank             = Column(Integer, nullable=True)
    delta_of_perfection     = Column(Float,   nullable=True)   # 0.0–1.0
    # DOM-DL ADH-02: geometric Pareto distance to the ideal point. Separated
    # from delta_of_perfection, which the DF (§5.5) defines as a cost-ratio
    # vs a configured perfection tolerance — the two measures coexist.
    pareto_distance         = Column(Float,   nullable=True)
    reversibility_score     = Column(Float,   nullable=True)   # 0.0–1.0

    # Generator provenance
    auto_generated  = Column(Boolean, nullable=False, default=True)
    generator_run   = Column(Integer, nullable=True)   # iteration counter

    # Analyst notes
    analyst_note    = Column(Text, nullable=True)
    rejection_reason = Column(Text, nullable=True)   # set when status → rejected

    # DOM-DL P4+P5 (m080) — Contingency of Means + Preferential Reversibility
    # m130 — the inputs of the evaluation (evaluation_service)
    features      = Column(Text, nullable=True)   # JSON list[str]; NULL = not assessed, [] = none
    preconditions = Column(Text, nullable=True)   # JSON {data|skills: [{label, ready: true|false|null}]}
    assessments   = Column(Text, nullable=True)   # JSON {criterion: {value, note, by, at}} — a person's judgement
    evaluation    = Column(Text, nullable=True)   # JSON {criterion: {value, basis, evidence}} — last run
    reversibility_justification = Column(Text,  nullable=True)  # required if score < 0.3
    contingency_score           = Column(Float, nullable=True)  # [0,1] dependence on external means

    # Audit
    tenant_id   = Column(String(50), default="default", nullable=False)
    created_by  = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at  = Column(DateTime, default=utcnow, nullable=False)
    updated_at  = Column(DateTime, default=utcnow, onupdate=utcnow)

    # Relationships
    case             = relationship("DecisionCase")
    creator          = relationship("User", foreign_keys=[created_by])
    lever_actions    = relationship("OptionLeverAction", back_populates="option",
                                   cascade="all, delete-orphan",
                                   order_by="OptionLeverAction.lever_name")
    eligibility      = relationship("EligibilityCheck",  back_populates="option",
                                   uselist=False, cascade="all, delete-orphan")
    usability        = relationship("UsabilityScore",    back_populates="option",
                                   uselist=False, cascade="all, delete-orphan")
    feasibility      = relationship("FeasibilityScore",  back_populates="option",
                                   uselist=False, cascade="all, delete-orphan")

    @property
    def is_viable(self) -> bool:
        """True if the option has passed eligibility and has usability + feasibility scores."""
        if self.eligibility and self.eligibility.result == "eliminated":
            return False
        return self.usability is not None and self.feasibility is not None

    def __repr__(self):
        return (
            f"<DecisionOption {self.id} case={self.case_id} "
            f"[{self.variant}] {self.status!r}: {self.title!r}>"
        )


# ── OptionLeverAction ─────────────────────────────────────────────────────────

class OptionLeverAction(Base):
    """
    Join table: which LeverActionTemplates a DecisionOption activates,
    and with what parameters.

    An option can use at most one action per lever (the Option Generator
    enforces this; the DB allows multiples for edge cases where a lever
    has coordinated sub-actions).

    quantity_override : overrides the template's resource_delta for this
                        specific option (e.g. "allocate 3 FTE" vs the
                        template's default of 2 FTE)
    note             : option-specific annotation on why this action was chosen
    """
    __tablename__ = "option_lever_actions"

    id          = Column(Integer, primary_key=True, autoincrement=True)
    option_id   = Column(Integer, ForeignKey("decision_options.id"), nullable=False, index=True)
    template_id = Column(Integer, ForeignKey("lever_action_templates.id"), nullable=True)

    # Denormalised for fast reads even if template is later deactivated
    lever_name  = Column(String(30),  nullable=False)   # ACTION_LEVERS
    action_label = Column(String(200), nullable=False)   # copied from template or free text

    # Override / customisation
    quantity_override = Column(Float,  nullable=True)
    # m130: copied from the template when the option is built, then the option's own
    effort_days       = Column(Float,   nullable=True)
    cost              = Column(Float,   nullable=True)
    reversible        = Column(Boolean, nullable=True)
    ai_ability        = Column(String(20), nullable=True)
    note              = Column(Text,   nullable=True)

    # Audit
    created_at  = Column(DateTime, default=utcnow, nullable=False)

    option   = relationship("DecisionOption",       back_populates="lever_actions")
    template = relationship("LeverActionTemplate",  foreign_keys=[template_id])

    __table_args__ = (
        Index("ix_option_lever_actions_option", "option_id"),
    )

    def __repr__(self):
        return (
            f"<OptionLeverAction option={self.option_id} "
            f"lever={self.lever_name}: {self.action_label!r}>"
        )


# ── EligibilityCheck ──────────────────────────────────────────────────────────

class EligibilityCheck(Base):
    """
    Eligibility evaluation for a DecisionOption.

    DOM-DL treats eligibility as an eliminatory filter that runs before
    usability and feasibility scoring.  An option eliminated here cannot
    proceed regardless of how attractive it looks on other dimensions.

    result (ELIGIBILITY_RESULTS):
        passed      — no rule violations; option may proceed to EUF scoring
        conditioned — passes with stated conditions (stored in conditions field)
        eliminated  — hard incompatibility; option cannot proceed

    Sub-criteria (each stored as boolean flag + optional note):
        compliance_ok          — compatible with regulatory/policy constraints
        risk_tolerance_ok      — within the project's risk appetite
        policy_compatibility_ok — not blocked by explicit governance policy
        strategic_criticality_ok — does not jeopardise a critical capability

    criteria_detail : JSON list of {criterion, result, note} — full per-rule trace
    conditions      : JSON list of strings — conditions attached to a 'conditioned' result
    elimination_reason : human-readable explanation of why the option was eliminated
    """
    __tablename__ = "eligibility_checks"

    id        = Column(Integer, primary_key=True, autoincrement=True)
    option_id = Column(Integer, ForeignKey("decision_options.id"), nullable=False, unique=True, index=True)

    # Summary result
    result = Column(String(20), nullable=False, default="passed")   # ELIGIBILITY_RESULTS

    # Sub-criteria flags
    compliance_ok           = Column(Boolean, nullable=False, default=True)
    risk_tolerance_ok       = Column(Boolean, nullable=False, default=True)
    policy_compatibility_ok = Column(Boolean, nullable=False, default=True)
    strategic_criticality_ok = Column(Boolean, nullable=False, default=True)

    # Detail and rationale
    criteria_detail    = Column(Text, nullable=True)   # JSON list[{criterion,result,note}]
    conditions         = Column(Text, nullable=True)   # JSON list[str] — for 'conditioned'
    elimination_reason = Column(Text, nullable=True)   # human-readable — for 'eliminated'

    # Audit
    tenant_id   = Column(String(50), default="default", nullable=False)
    evaluated_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    evaluated_at = Column(DateTime, default=utcnow, nullable=False)
    updated_at   = Column(DateTime, default=utcnow, onupdate=utcnow)

    option    = relationship("DecisionOption", back_populates="eligibility")
    evaluator = relationship("User", foreign_keys=[evaluated_by])

    @property
    def is_eliminated(self) -> bool:
        return self.result == "eliminated"

    def __repr__(self):
        return f"<EligibilityCheck option={self.option_id} result={self.result!r}>"


# ── UsabilityScore ────────────────────────────────────────────────────────────

class UsabilityScore(Base):
    """
    Usability (value) profile for a DecisionOption.

    DOM-DL treats usability as a weighted multi-criteria score that shows
    *what an option delivers* rather than just a single opaque number.
    Each sub-criterion is scored 0.0–1.0 and carries its own weight.

    Sub-criteria:
        reusability            — can this option address similar future cases?
        governability          — how well can execution be monitored/controlled?
        cost_value_ratio       — net value relative to resource cost
        feature_unlock_potential — does this option enable downstream capabilities?

    total_score : weighted sum of sub-criteria (0.0–1.0)
                  = Σ(sub_score × weight) / Σ(weights)
    weights     : JSON {criterion: float} — configurable per project (WP12)
    value_deficits : JSON list[str] — sub-criteria below threshold, shown to decision-maker
    """
    __tablename__ = "usability_scores"

    id        = Column(Integer, primary_key=True, autoincrement=True)
    option_id = Column(Integer, ForeignKey("decision_options.id"), nullable=False, unique=True, index=True)

    # Sub-criteria scores [0.0–1.0]
    reusability             = Column(Float, nullable=True)
    governability           = Column(Float, nullable=True)
    cost_value_ratio        = Column(Float, nullable=True)
    feature_unlock_potential = Column(Float, nullable=True)

    # Aggregation
    total_score    = Column(Float, nullable=True)       # weighted sum
    weights        = Column(Text,  nullable=True)        # JSON {criterion: float}
    meets_threshold = Column(Boolean, nullable=True)    # True if total_score ≥ configured threshold
    threshold_used  = Column(Float, nullable=True)      # threshold value at time of evaluation

    # Explainability
    value_deficits  = Column(Text, nullable=True)   # JSON list[str] — sub-criteria below threshold
    scoring_notes   = Column(Text, nullable=True)

    # Audit
    tenant_id    = Column(String(50), default="default", nullable=False)
    evaluated_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    evaluated_at = Column(DateTime, default=utcnow, nullable=False)
    updated_at   = Column(DateTime, default=utcnow, onupdate=utcnow)

    option    = relationship("DecisionOption", back_populates="usability")
    evaluator = relationship("User", foreign_keys=[evaluated_by])

    def __repr__(self):
        score = f"{self.total_score:.2f}" if self.total_score is not None else "?"
        return f"<UsabilityScore option={self.option_id} score={score}>"


# ── FeasibilityScore ──────────────────────────────────────────────────────────

class FeasibilityScore(Base):
    """
    Feasibility (execution viability) profile for a DecisionOption.

    DOM-DL distinguishes feasibility from usability: a usable option is
    one that *should* be done; a feasible option is one that *can* be done
    given current resources and constraints.  A good idea that cannot be
    executed is not a viable option.

    Sub-criteria:
        dependencies_bound     — critical dependencies are under the team's control
        data_prerequisites_met — required data assets exist and are accessible
        skill_prerequisites_met — required skills are available or acquirable
        budget_available       — funding is allocated or can be obtained
        effort_absorbable      — team can absorb the effort without overloading
        ai_deployability       — option components can be AI-assisted (DOM-DL AI profile)

    ai_deployability_multiplier : float [1.0–1.5] — bonus multiplier on total score
                                   when AI can meaningfully accelerate execution.
                                   Set by the AI Policy Profile (WP7).

    resource_dependency_map : JSON {resource_type: {available, required, gap}}
                               — structured resource gap analysis per option

    fragility_flags : JSON list[str] — sub-criteria that collapse if one assumption fails.
                      Shown to decision-maker as "this option is fragile under X"
    """
    __tablename__ = "feasibility_scores"

    id        = Column(Integer, primary_key=True, autoincrement=True)
    option_id = Column(Integer, ForeignKey("decision_options.id"), nullable=False, unique=True, index=True)

    # Sub-criteria scores [0.0–1.0]
    dependencies_bound      = Column(Float, nullable=True)
    data_prerequisites_met  = Column(Float, nullable=True)
    skill_prerequisites_met = Column(Float, nullable=True)
    budget_available        = Column(Float, nullable=True)
    effort_absorbable       = Column(Float, nullable=True)
    ai_deployability        = Column(Float, nullable=True)
    # DOM-DL ADH-01: per-precondition provenance (JSON):
    # {"dependencies_bound": "derived"|"assessed"|"defaulted", ...}
    # The DF (§5.3) requires the three preconditions to be assessed, not
    # defaulted; this records what was assessed vs derived vs defaulted so
    # the analyst can see the basis of each precondition score.
    precondition_provenance = Column(Text, nullable=True)

    # AI Policy Profile multiplier (set by WP7)
    ai_deployability_multiplier = Column(Float, nullable=True, default=1.0)

    # Aggregation
    total_score    = Column(Float, nullable=True)
    weights        = Column(Text,  nullable=True)       # JSON {criterion: float}
    meets_threshold = Column(Boolean, nullable=True)
    threshold_used  = Column(Float, nullable=True)

    # Explainability
    resource_dependency_map = Column(Text, nullable=True)   # JSON dict
    fragility_flags         = Column(Text, nullable=True)   # JSON list[str]
    scoring_notes           = Column(Text, nullable=True)

    # Audit
    tenant_id    = Column(String(50), default="default", nullable=False)
    evaluated_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    evaluated_at = Column(DateTime, default=utcnow, nullable=False)
    updated_at   = Column(DateTime, default=utcnow, onupdate=utcnow)

    option    = relationship("DecisionOption", back_populates="feasibility")
    evaluator = relationship("User", foreign_keys=[evaluated_by])

    def __repr__(self):
        score = f"{self.total_score:.2f}" if self.total_score is not None else "?"
        ai    = f"×{self.ai_deployability_multiplier:.1f}" if self.ai_deployability_multiplier else ""
        return f"<FeasibilityScore option={self.option_id} score={score}{ai}>"


# ══════════════════════════════════════════════════════════════════════════════
# DOM-DL — Validation Workflow  (WP9)
# ══════════════════════════════════════════════════════════════════════════════
#
# Implements the HITL (Human-in-the-Loop) validation chain from the DOM-DL paper.
# No decision becomes operative without an explicit, named, dated, motivated
# human validation at the correct authority level.
#
# Object map:
#   ValidationRecord — one validation action per case per authority level
#
# Migration: migrations/m058_validation_workflow.py
# ══════════════════════════════════════════════════════════════════════════════

VALIDATION_ACTIONS = (
    "approve",           # Validates the selected option at this authority level
    "reject",            # Sends the case back to options_ready
    "request_rework",    # Sends the case back to qualified (re-generate options)
    "escalate",          # Forwards to the next authority level
    "accept_no_option",  # Validates the no-option path (accept inaction risk)
)

VALIDATION_AUTHORITY_LEVELS = (
    "analyst",   # level_1 cases — autonomous analyst decision
    "cdo",       # level_2 cases — CDO sign-off
    "excom",     # level_3 cases — Executive committee
)

VALIDATION_STATUSES = (
    "pending",    # Awaiting action at this level
    "complete",   # Action taken — see action field
    "superseded", # A subsequent rework/reject created a new validation chain
)


class ValidationRecord(Base):
    """
    One validation action on a DecisionCase at a given authority level.

    DOM-DL mandates: AI prepares, human decides.  Every decision that
    becomes operative must carry at least one ValidationRecord with
    action='approve' or action='accept_no_option'.

    A case may accumulate multiple ValidationRecords across its lifecycle:
      - Initial approval at level_1
      - Escalation record (action='escalate') pointing to the next level
      - Approval at level_2 or level_3
      - Rework records when the analyst sends the case back

    Sequential chain example (level_3 case):
        Record 1: analyst  → escalate   (status=complete)
        Record 2: cdo      → escalate   (status=complete)
        Record 3: excom    → approve    (status=complete)

    Fields:
        authority_level   — who acted (analyst / cdo / excom)
        action            — what they did (VALIDATION_ACTIONS)
        validator_id      — FK to User who performed the action
        validator_name    — denormalised display name (preserved if user deleted)
        reason            — mandatory justification text
        selected_option_id — FK to the DecisionOption being approved
                             (None for reject/rework/escalate)
        snapshot_at       — timestamp of the action (immutable)
        sla_deadline      — optional deadline set by escalation rules
    """
    __tablename__ = "validation_records"

    id      = Column(Integer, primary_key=True, autoincrement=True)
    case_id = Column(Integer, ForeignKey("decision_cases.id"), nullable=False, index=True)

    # Authority and action
    authority_level    = Column(String(20), nullable=False)   # VALIDATION_AUTHORITY_LEVELS
    action             = Column(String(30), nullable=False)   # VALIDATION_ACTIONS
    status             = Column(String(20), nullable=False, default="complete")  # VALIDATION_STATUSES

    # Who acted
    validator_id       = Column(Integer, ForeignKey("users.id"), nullable=True)
    validator_name     = Column(String(200), nullable=True)  # denormalised

    # Justification — mandatory for all actions
    reason             = Column(Text, nullable=False)

    # External evidence anchor (Level-3 / excom records).
    # STRADA records, it does not host, Level-3 authority: the Executive
    # Committee validates outside the instrument, through the mediated
    # decision pack (PDF/PPTX). This field traces that external act back
    # into the validation chain (meeting date, minutes reference, deck
    # version) — closing the Artefact Utility loop (DOM-DL Principle 2).
    external_evidence_ref = Column(Text, nullable=True)

    # What was approved (null for non-approve actions)
    selected_option_id = Column(Integer, ForeignKey("decision_options.id"), nullable=True)

    # Timing
    snapshot_at        = Column(DateTime, nullable=False, default=utcnow)
    sla_deadline       = Column(DateTime, nullable=True)   # set by authority rules

    # Audit
    tenant_id          = Column(String(50), default="default", nullable=False)
    created_at         = Column(DateTime, default=utcnow, nullable=False)

    # Relationships
    case            = relationship("DecisionCase")
    validator       = relationship("User", foreign_keys=[validator_id])
    selected_option = relationship("DecisionOption", foreign_keys=[selected_option_id])

    def __repr__(self):
        return (
            f"<ValidationRecord case={self.case_id} "
            f"level={self.authority_level} action={self.action}>"
        )


# ══════════════════════════════════════════════════════════════════════════════
# DOM-DL — Consequence Projection & Drift Monitoring  (WP10)
# ══════════════════════════════════════════════════════════════════════════════
#
# Implements §7 of the DOM-DL paper: closing the decision loop with a
# theory of change (ConsequenceProjection) and three types of drift monitoring.
#
# Object map:
#   ConsequenceProjection — expected outcomes at validation time
#   DriftEvent            — detected deviation between projection and reality
#
# Migration: migrations/m059_consequence_drift.py
# ══════════════════════════════════════════════════════════════════════════════

DRIFT_TYPES = (
    "execution",    # Type 1 — an action was not completed as planned
    "contextual",   # Type 2 — external context changed (budget, policy, org)
    "discovery",    # Type 3 — a structural assumption was wrong
)

DRIFT_SEVERITIES = (
    "low",
    "medium",
    "high",
    "critical",
)

DRIFT_STATUSES = (
    "detected",     # Drift identified, not yet assessed
    "assessed",     # Root cause understood, response chosen
    "resolved",     # Corrective action complete
    "accepted",     # Drift accepted as permanent — case learning recorded
)


class ConsequenceProjection(Base):
    """
    Theory of change for a validated DecisionCase.

    Created at validation time (WP9 approve action) and used as the
    reference baseline for drift detection.  Each projection dimension
    carries a before_value (current state) and projected_value (expected
    state after option execution), plus a drift_threshold (the maximum
    acceptable deviation before a DriftEvent is triggered).

    Dimensions stored as JSON blobs to avoid schema churn as the
    projection model evolves:

      capability_maturity   — {dc_anchor_id: {before, projected, drift_threshold}} holding commitment
                              statuses (column name kept; DOM has no maturity scale)
      tension_resolution    — {tension_id: projected_status}
      resource_consumption  — {resource_type: {allocated, consumed_projected}}
      feature_unlocks       — [{dc_anchor_id, capability, expected_by}]
      timeline              — {milestone: {expected_date, drift_threshold_days}}
      drift_thresholds      — {dimension: threshold_value}

    horizon_date: when the full projection is expected to be realized.
    monitoring_frequency: how often drift checks should run (days).
    """
    __tablename__ = "consequence_projections"

    id      = Column(Integer, primary_key=True, autoincrement=True)
    case_id = Column(Integer, ForeignKey("decision_cases.id"), nullable=False,
                     unique=True, index=True)

    # Linked validation record that triggered this projection
    validation_record_id = Column(Integer, ForeignKey("validation_records.id"),
                                  nullable=True)

    # Projection dimensions (JSON blobs)
    capability_maturity  = Column(Text, nullable=True)   # JSON
    tension_resolution   = Column(Text, nullable=True)   # JSON
    resource_consumption = Column(Text, nullable=True)   # JSON
    feature_unlocks      = Column(Text, nullable=True)   # JSON
    timeline             = Column(Text, nullable=True)   # JSON
    drift_thresholds     = Column(Text, nullable=True)   # JSON

    # Monitoring settings
    horizon_date          = Column(DateTime, nullable=True)
    monitoring_frequency  = Column(Integer, nullable=False, default=30)  # days
    last_checked_at       = Column(DateTime, nullable=True)

    # Status
    approved_by = Column(Integer, ForeignKey("users.id"), nullable=True)   # m130: approved with the signature
    approved_at = Column(DateTime, nullable=True)
    is_active   = Column(Boolean, nullable=False, default=True)
    closed_at   = Column(DateTime, nullable=True)
    closed_reason = Column(Text, nullable=True)

    # Audit
    tenant_id   = Column(String(50), default="default", nullable=False)
    created_by  = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at  = Column(DateTime, default=utcnow, nullable=False)
    updated_at  = Column(DateTime, default=utcnow, onupdate=utcnow)

    # Relationships
    case               = relationship("DecisionCase")
    validation_record  = relationship("ValidationRecord",
                                      foreign_keys=[validation_record_id])
    creator            = relationship("User", foreign_keys=[created_by])
    drift_events       = relationship("DriftEvent", back_populates="projection",
                                      cascade="all, delete-orphan",
                                      order_by="DriftEvent.detected_at")

    def __repr__(self):
        return (
            f"<ConsequenceProjection case={self.case_id} "
            f"active={self.is_active}>"
        )


class DriftEvent(Base):
    """
    A detected deviation between a ConsequenceProjection and observed reality.

    DOM-DL defines three drift types (§7.3):
      Type 1 — Execution Drift
          An action was not completed as planned.
          Response: accelerate, reassign, or accept partial outcome.

      Type 2 — Contextual Drift
          External context changed (budget cut, regulatory change,
          org restructuring, key resource lost).
          Response: re-evaluate option feasibility; may trigger
          re-evaluation of the case (WP10b re-evaluation triggers).

      Type 3 — Discovery Drift
          A structural assumption in the causal tree was wrong.
          Response: update the causal tree; may require a new case.
          Triggers update of the dependency map (inter-cycle learning).

    affected_dimension: which projection dimension drifted
        (capability_maturity / tension_resolution / resource_consumption /
         feature_unlocks / timeline)

    observed_value / projected_value: what was expected vs. what was found.
    deviation_magnitude: normalised distance [0,1] between expected and observed.

    re_evaluation_triggered: True if this drift caused a feasibility re-run
        on the active option (WP10b).
    """
    __tablename__ = "drift_events"

    id            = Column(Integer, primary_key=True, autoincrement=True)
    projection_id = Column(Integer, ForeignKey("consequence_projections.id"),
                           nullable=False, index=True)
    case_id       = Column(Integer, ForeignKey("decision_cases.id"),
                           nullable=False, index=True)

    # Drift classification
    drift_type         = Column(String(20), nullable=False)   # DRIFT_TYPES
    severity           = Column(String(20), nullable=False, default="medium")
    status             = Column(String(20), nullable=False, default="detected",
                                index=True)

    # What drifted
    affected_dimension = Column(String(50), nullable=True)
    affected_entity_id = Column(String(100), nullable=True)  # dc_anchor_id, tension_id, etc.
    affected_entity_label = Column(String(300), nullable=True)

    # Values
    projected_value      = Column(Text, nullable=True)   # JSON or string
    observed_value       = Column(Text, nullable=True)   # JSON or string
    deviation_magnitude  = Column(Float, nullable=True)  # 0.0–1.0

    # Human response
    description          = Column(Text, nullable=True)   # analyst-written drift description
    root_cause           = Column(Text, nullable=True)
    corrective_action    = Column(Text, nullable=True)
    assessed_by          = Column(Integer, ForeignKey("users.id"), nullable=True)
    assessed_at          = Column(DateTime, nullable=True)
    resolved_at          = Column(DateTime, nullable=True)

    # Re-evaluation trigger (WP10b)
    re_evaluation_triggered = Column(Boolean, nullable=False, default=False)
    re_evaluation_result    = Column(Text, nullable=True)  # JSON summary

    # Detection metadata
    detected_at        = Column(DateTime, nullable=False, default=utcnow)
    detected_by        = Column(String(50), nullable=False, default="system")
    # "system" = automatic; user display_name = manual report

    # Audit
    tenant_id   = Column(String(50), default="default", nullable=False)
    created_at  = Column(DateTime, default=utcnow, nullable=False)
    updated_at  = Column(DateTime, default=utcnow, onupdate=utcnow)

    # Relationships
    projection = relationship("ConsequenceProjection", back_populates="drift_events")
    case       = relationship("DecisionCase")
    assessor   = relationship("User", foreign_keys=[assessed_by])

    def __repr__(self):
        return (
            f"<DriftEvent case={self.case_id} "
            f"type={self.drift_type} severity={self.severity} "
            f"status={self.status}>"
        )


# ══════════════════════════════════════════════════════════════════════════════
# DOM-DL — Cadenced Governance  (WP11)
# ══════════════════════════════════════════════════════════════════════════════
#
# Implements §4 (cadenced regime) of the DOM-DL paper: structured portfolio
# governance reviews aligned on quarterly/semi-annual/annual cycles.
#
# Object map:
#   CadencedReview — one governance cycle snapshot (portfolio + cases)
#
# Migration: migrations/m060_cadenced_review.py
# ══════════════════════════════════════════════════════════════════════════════

CADENCE_FREQUENCIES = (
    "monthly",
    "quarterly",
    "semi_annual",
    "annual",
)

CADENCED_REVIEW_STATUSES = (
    "draft",       # Being prepared
    "published",   # Available to stakeholders
    "presented",   # Presented to ExCom
    "closed",      # Archived
)


class CadencedReview(Base):
    """
    A structured portfolio governance review for a project.

    DOM-DL cadenced regime: unlike the continuous regime (triggered by
    signals and tensions), the cadenced regime is time-driven.  A CadencedReview
    captures the portfolio state at a given point in time and prepares strategic
    decision cases for ExCom presentation.

    Fields:
      review_label    — human label, e.g. "Q2 2026 Governance Review"
      frequency       — monthly / quarterly / semi_annual / annual
      period_start/end — date range covered by this review
      portfolio_snapshot — JSON: {bt_alignment, roadmap_exposure, budget_risk,
                                   sdri_score, tensions_count, decision_summary}
      strategic_cases — JSON: list of {case_id, title, status, authority_level,
                                        selected_option, pareto_rank}
      executive_notes — free-text analyst narrative for ExCom
      agenda_items    — JSON: list of {item, owner, decision_required}
    """
    __tablename__ = "cadenced_reviews"

    id         = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)

    # Identity
    review_label  = Column(String(200), nullable=False)
    frequency     = Column(String(20),  nullable=False, default="quarterly")
    status        = Column(String(20),  nullable=False, default="draft")

    # Period
    period_start  = Column(String(20),  nullable=True)   # YYYY-MM or YYYY-QN
    period_end    = Column(String(20),  nullable=True)
    review_date   = Column(DateTime,    nullable=True)   # when presented

    # Content (JSON blobs)
    portfolio_snapshot = Column(Text, nullable=True)   # full ExCom payload snapshot
    strategic_cases    = Column(Text, nullable=True)   # decision cases for ExCom
    executive_notes    = Column(Text, nullable=True)
    agenda_items       = Column(Text, nullable=True)
    budget_envelope    = Column(Text, nullable=True)   # JSON: {total, allocated, available}
    reversibility_flags = Column(Text, nullable=True)  # JSON: list[{case_id, option, flag}]

    # Audit
    tenant_id   = Column(String(50), default="default", nullable=False)
    created_by  = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at  = Column(DateTime, default=utcnow, nullable=False)
    updated_at  = Column(DateTime, default=utcnow, onupdate=utcnow)

    project = relationship("Project")
    creator = relationship("User", foreign_keys=[created_by])

    def __repr__(self):
        return f"<CadencedReview {self.review_label!r} [{self.status}]>"


# ══════════════════════════════════════════════════════════════════════════════
# DOM-DL — Execution Tracking  (Module 4.2)
#
# Implements granular action-level tracking for validated DecisionCases
# in state "executing".
#
# Object map:
#   ExecutionTask — one concrete action to carry out, attached to an
#                   OptionLeverAction (or free-standing when the option
#                   has no lever structure).
#
# Lifecycle: pending → in_progress → done | blocked | cancelled
#
# Each ExecutionTask can raise a DriftEvent (Type 1 — Execution Drift)
# when marked blocked or overdue, closing the loop with WP10.
#
# Migration: migrations/m061_execution_tracking.py
# ══════════════════════════════════════════════════════════════════════════════

EXECUTION_TASK_STATUSES = (
    "pending",      # Not yet started
    "in_progress",  # Work under way
    "done",         # Completed successfully
    "blocked",      # Cannot proceed — blockage reported
    "cancelled",    # Dropped (e.g. option reworked)
)

EXECUTION_TASK_PRIORITIES = (
    "low",
    "medium",
    "high",
    "critical",
)


class ExecutionTask(Base):
    """
    One concrete action to execute as part of a validated DecisionOption.

    An ExecutionTask is the lowest-level tracking unit in STRADA's DOM-DL
    decision loop.  It maps to one OptionLeverAction (a People / Process /
    System / Data / Budget / Roadmap action) and tracks real-world progress.

    Typical lifecycle:
        analyst creates tasks when case transitions to "executing"
        → assignee marks in_progress
        → assignee marks done (or blocked)
        → if blocked: system may raise a DriftEvent Type 1

    option_lever_action_id:
        FK to OptionLeverAction.  May be None for free-standing tasks
        (when the selected option has no structured lever actions).

    case_id / option_id:
        Denormalised for fast filtering — avoid multi-join queries on lists.

    lever_name:
        Copied from OptionLeverAction for display; kept even if the
        linked record is later removed.

    due_date:
        Hard deadline.  Tasks overdue with status != done|cancelled are
        surfaced as execution risk in the Projection tab.

    completion_pct:
        Optional 0–100 progress indicator set by the assignee.

    blockage_reason / blockage_reported_at:
        Set when status = blocked.  Used to auto-create DriftEvent Type 1.

    drift_event_id:
        FK to the DriftEvent created when this task was blocked or went
        overdue.  Null until a drift event is created.
    """
    __tablename__ = "execution_tasks"

    id       = Column(Integer, primary_key=True, autoincrement=True)
    case_id  = Column(Integer, ForeignKey("decision_cases.id"),   nullable=False, index=True)
    option_id = Column(Integer, ForeignKey("decision_options.id"), nullable=True,  index=True)
    option_lever_action_id = Column(
        Integer, ForeignKey("option_lever_actions.id"), nullable=True, index=True
    )

    # ── Content ───────────────────────────────────────────────────────────
    title        = Column(String(300), nullable=False)
    description  = Column(Text,        nullable=True)
    lever_name   = Column(String(30),  nullable=True)   # copied from OptionLeverAction
    priority     = Column(String(20),  nullable=False, default="medium")

    # ── Ownership & timing ────────────────────────────────────────────────
    assignee_id  = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    due_date     = Column(DateTime, nullable=True)
    started_at   = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)

    # ── Status & progress ─────────────────────────────────────────────────
    status          = Column(String(20), nullable=False, default="pending", index=True)
    completion_pct  = Column(Integer,    nullable=True)  # 0–100

    # ── Blockage ──────────────────────────────────────────────────────────
    blockage_reason      = Column(Text,     nullable=True)
    blockage_reported_at = Column(DateTime, nullable=True)

    # ── Drift linkage (created when blocked/overdue) ──────────────────────
    drift_event_id = Column(
        Integer, ForeignKey("drift_events.id"), nullable=True, index=True
    )

    # ── Completion note ───────────────────────────────────────────────────
    completion_note = Column(Text, nullable=True)

    # ── Audit ─────────────────────────────────────────────────────────────
    tenant_id  = Column(String(50),  default="default", nullable=False)
    created_by = Column(Integer,     ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime,    default=utcnow, nullable=False)
    updated_at = Column(DateTime,    default=utcnow, onupdate=utcnow)

    # ── Relationships ─────────────────────────────────────────────────────
    case               = relationship("DecisionCase",      foreign_keys=[case_id])
    option             = relationship("DecisionOption",    foreign_keys=[option_id])
    lever_action       = relationship("OptionLeverAction", foreign_keys=[option_lever_action_id])
    assignee           = relationship("User",              foreign_keys=[assignee_id])
    creator            = relationship("User",              foreign_keys=[created_by])
    drift_event        = relationship("DriftEvent",        foreign_keys=[drift_event_id])

    __table_args__ = (
        Index("ix_execution_tasks_case_status", "case_id", "status"),
    )

    @property
    def is_overdue(self) -> bool:
        if self.due_date and self.status not in ("done", "cancelled"):
            return utcnow() > self.due_date
        return False

    @property
    def progress(self) -> int:
        """Return completion_pct if set, else infer from status."""
        if self.completion_pct is not None:
            return self.completion_pct
        return {"pending": 0, "in_progress": 50, "done": 100,
                "blocked": 0, "cancelled": 0}.get(self.status, 0)

    def __repr__(self):
        return (
            f"<ExecutionTask case={self.case_id} "
            f"[{self.status}] {self.title!r}>"
        )


# ── DOM-DL Gap 2: AI Policy Profile ──────────────────────────────────────────
#
# DOM-DL §5.4 requires the AI Policy Profile to be:
#   - versioned (each revision = new row, one active per project)
#   - dated and authorized by a named role (HITL P1 — CDO level required)
#   - propagated to re-evaluate active options on every revision
#
# Replaces the single scalar setting dom_dl.ai_policy.multiplier.

AI_POSTURE_LEVELS = ("low", "moderate", "progressive", "advanced")

class AIPolicyProfile(Base):
    """
    Versioned AI Policy Profile for a project.

    Governs the effective IA-deployability of all DecisionOptions.
    Every revision creates a new row (the previous one is superseded).

    Lifecycle:
        1. CDO/admin creates/revises profile → new row, is_active=True
        2. Previous active profile → is_active=False, superseded_date=now
        3. pareto_service.propagate_ai_policy() re-evaluates all active options
        4. propagated_to_options JSON records which options were updated
    """
    __tablename__  = "ai_policy_profiles"
    __table_args__ = {"extend_existing": True}

    id                      = Column(Integer, primary_key=True, autoincrement=True)
    project_id              = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"),
                                     nullable=False, index=True)

    # Versioning
    version                 = Column(String(20),  nullable=False, default="1.0")
    is_active               = Column(Boolean,      nullable=False, default=True)
    effective_date          = Column(String(10),   nullable=False)   # ISO date YYYY-MM-DD
    superseded_date         = Column(String(10),   nullable=True)

    # Authorization
    authorized_by_user_id   = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"),
                                     nullable=True)
    authorized_by_name      = Column(String(200), nullable=True)
    authorization_role      = Column(String(50),  nullable=False, default="cdo")

    # Strategic posture: low | moderate | progressive | advanced
    ai_posture              = Column(String(20),  nullable=False, default="moderate")

    # Regulatory scope — JSON list e.g. ["EU_AI_Act", "NIST_AI_RMF"]
    regulatory_scope        = Column(Text, nullable=True)

    # Component-level deployability — JSON dict
    # {component: {level: "augmentation|acceleration|unblocking", approved: bool}}
    component_deployability = Column(Text, nullable=True)

    # Global multiplier applied to FeasibilityScore.ai_deployability (0.5–1.5)
    global_multiplier       = Column(Float,   nullable=False, default=1.0)

    # Threshold below which an option component is conditioned (0–1)
    deployability_threshold = Column(Float,   nullable=False, default=0.6)

    # Governance constraints
    constraints_narrative   = Column(Text, nullable=True)
    constraints_json        = Column(Text, nullable=True)

    # Change record
    revision_reason         = Column(Text, nullable=True)
    revision_note           = Column(Text, nullable=True)

    # Propagation tracking
    propagated_to_options   = Column(Text,     nullable=True)   # JSON list[int]
    propagated_at           = Column(DateTime,  nullable=True)

    # Audit
    tenant_id               = Column(String(50), nullable=False, default="default")
    created_at              = Column(DateTime,   default=utcnow, nullable=False)
    updated_at              = Column(DateTime,   default=utcnow,
                                     onupdate=utcnow, nullable=False)

    # Relationships
    project                 = relationship("Project")
    authorized_by           = relationship("User", foreign_keys=[authorized_by_user_id])

    def get_regulatory_scope(self) -> list:
        from core.ai_json import safe_json_field
        return safe_json_field(self.regulatory_scope, default=[], expect_type=list)

    def get_component_deployability(self) -> dict:
        from core.ai_json import safe_json_field
        return safe_json_field(self.component_deployability, default={}, expect_type=dict)

    def get_constraints(self) -> dict:
        from core.ai_json import safe_json_field
        return safe_json_field(self.constraints_json, default={}, expect_type=dict)

    def to_dict(self) -> dict:
        return {
            "id":                      self.id,
            "project_id":              self.project_id,
            "version":                 self.version,
            "is_active":               self.is_active,
            "effective_date":          self.effective_date,
            "superseded_date":         self.superseded_date,
            "authorized_by_name":      self.authorized_by_name,
            "authorization_role":      self.authorization_role,
            "ai_posture":              self.ai_posture,
            "regulatory_scope":        self.get_regulatory_scope(),
            "component_deployability": self.get_component_deployability(),
            "global_multiplier":       self.global_multiplier,
            "deployability_threshold": self.deployability_threshold,
            "constraints_narrative":   self.constraints_narrative,
            "revision_reason":         self.revision_reason,
            "propagated_at":           self.propagated_at.isoformat() if self.propagated_at else None,
            "created_at":              self.created_at.isoformat() if self.created_at else None,
        }

    def __repr__(self):
        return (
            f"<AIPolicyProfile v{self.version} project={self.project_id} "
            f"posture={self.ai_posture} active={self.is_active}>"
        )
