from core.timeutil import utcnow
from sqlalchemy import (
    Column, Integer, String, Text, Float, DateTime,
    ForeignKey, Boolean, UniqueConstraint
)
from sqlalchemy.orm import relationship
from packages.core.models.base import Base

# ══════════════════════════════════════════════
# SIGNAL MODEL (v0.14) — unified analytical unit
# ══════════════════════════════════════════════

SIGNAL_TEMPORALITIES = ("past", "present", "planned", "uncertain")
from core.constants import SIGNAL_PPSD  # noqa: F401 — re-exported for legacy imports
SIGNAL_MOTIVATIONS = ("risk", "lost_value", "value_capture", "constraint", "opportunity")
SIGNAL_DIRECTIONS = ("reinforcement", "degradation", "uncertain")
SIGNAL_AI_CONFIDENCE = ("high", "medium", "low")
# set_aside (m099): an undated signal the analyst set aside for good — it never enters the analysis
SIGNAL_STATUSES = ("proposed", "validated", "reformulated", "rejected", "deferred", "set_aside")
SIGNAL_INTENSITIES = ("strong", "moderate", "weak")
SIGNAL_CLASSES = ("contextual", "operational", "decision", "risk")        # v0.15
# expired (m099): a planned signal whose period is over, confirmed "expired without effect"
SIGNAL_TEMPORAL_STATUSES = ("active", "resolved", "superseded", "tension", "expired")  # v0.15
SIGNAL_ASSERTION_TYPES = ("declarative", "inferential")                    # v0.39
SIGNAL_STRONG_CLASSES  = ("decision", "contextual", "operational")         # v0.39 — eligible for is_strong


class Signal(Base):
    """
    The central analytical unit for document analysis (v0.14+).

    Replaces the ScoreProposal + NodeProposal duality.
    A Signal is any information extracted from a document passage that
    indicates a real or potential change in the organisation's ability
    to operate a DOM Data Capability.

    The AI characterises — the analyst arbitrates (status, intensity, dc_anchor).
    Structural application (create/enrich node) is handled post-arbitration.
    """
    __tablename__ = "signals"

    id = Column(Integer, primary_key=True, autoincrement=True)
    analysis_run_id = Column(Integer, ForeignKey("analysis_runs.id"), nullable=False, index=True)
    # V75-1 step 3 (m126): a signal promoted from a replay's shadow signal keeps the link to it
    promoted_from_id = Column(Integer, ForeignKey("signals.id", ondelete="SET NULL"), nullable=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)

    # ── Provenance ──────────────────────────────────
    source_passage_id = Column(Integer, ForeignKey("document_passages.id"), nullable=True, index=True)
    raw_excerpt = Column(Text)                      # exact text that triggered the signal

    # ── AI characterisation ─────────────────────────
    description = Column(Text, nullable=False)       # what is happening, natural language
    signal_class = Column(String(20), nullable=True) # contextual/operational/decision/risk (v0.15+)
    temporality = Column(String(20))                 # past/present/planned/uncertain
    ppsd_dimension = Column(String(10))              # people/process/system/data
    # m123 (V75-3): a signal about a lever — budget or roadmap — rather than a component; ppsd_dimension then
    # stays NULL unless the analyst names the component the lever ends up affecting
    lever = Column(String(10), nullable=True)
    motivation = Column(String(30))                  # risk/lost_value/value_capture/constraint/opportunity
    direction = Column(String(20))                   # reinforcement/degradation/uncertain
    ai_confidence = Column(String(10))               # high/medium/low

    # ── Lifecycle (v0.15+) ──────────────────────────
    temporal_status = Column(String(20), default="active")  # active/resolved/superseded/tension

    # ── Cross-document tracking (v0.15+) ────────────
    frequency = Column(Integer, default=1)           # count of docs where this signal was detected
    source_document_ids = Column(Text, nullable=True) # JSON: [doc_id, ...] — all docs confirming signal
    canonical_signal_id = Column(Integer, ForeignKey("signals.id"), nullable=True)  # points to merged canonical

    # ── Tensions (v0.15+) ───────────────────────────
    tension_with_signal_ids = Column(Text, nullable=True)  # JSON: [signal_id, ...] — contradicting signals

    # ── DOM anchoring ───────────────────────────────
    dc_anchor_id = Column(String(50))                # DOMNode.id of primary DC affected
    dc_candidates = Column(Text)                     # JSON: [{id, label, rationale}]

    # ── Glossary grounding ──────────────────────────
    glossary_terms_matched   = Column(Text)          # JSON: [term names]
    glossary_term_id         = Column(Integer, ForeignKey("glossary_terms.id"), nullable=True)  # GAP-02 v0.20
    use_glossary_grounding   = Column(Boolean, default=False)  # True if glossary index was injected  # ── Structural action (optional — replaces NodeProposal) ──
    action_type = Column(String(10))                 # create / enrich / None
    target_level = Column(String(5))                 # BT / CC / BP / DC / RE
    existing_node_id = Column(String(50))
    existing_node_type = Column(String(20))
    proposed_name = Column(String(300))
    proposed_desc = Column(Text)
    parent_node_id = Column(String(50))

    # ── Analyst arbitration (Moment 1) ──────────────
    status = Column(String(20), default="proposed")  # proposed/validated/reformulated/rejected/deferred
    intensity = Column(String(10))                   # strong/moderate/weak — analyst-assigned
    analyst_note = Column(Text)                      # free-text rationale
    final_name = Column(String(300))                 # corrected node name (reformulate)
    final_desc = Column(Text)                        # corrected description (reformulate)
    reviewed_by = Column(String(100))
    reviewed_at = Column(DateTime)

    # ── Application (if structural action validated) ─
    created_node_id = Column(String(50))
    created_node_type = Column(String(20))
    applied_at = Column(DateTime)
    applied_by = Column(String(100))
    application_action = Column(String(20))          # validated/reformulated/rejected

    created_at = Column(DateTime, default=utcnow)

    # Temporal Evolution fields (v0.30)
    collection_run_id    = Column(Integer, ForeignKey("collection_runs.id"), nullable=True, index=True)
    period_label         = Column(String(100), nullable=True)  # denormalised for query convenience
    supersedes_signal_id = Column(Integer, ForeignKey("signals.id"), nullable=True)
    # Points to the signal from the previous cycle that this signal updates/replaces

    # DOM metadata & SKOS discount (v0.32)
    metadata_confidence = Column(Float, nullable=True)     # from source passage chunk_metadata
    discount_factor     = Column(Float, default=0.5)       # SKOS mapping quality multiplier (0.5–1.0)

    # Strong / weak signal (v0.39)
    assertion_type      = Column(String(20), nullable=True)
    # declarative | inferential | None (legacy signals treated as inferential)

    # R-LLM-8: LLM provenance — auditable back to exact model+prompt that produced this signal
    llm_backend   = Column(String(20),  nullable=True)   # anthropic | ollama | mock
    llm_model_id  = Column(String(60),  nullable=True)   # e.g. claude-sonnet-4-5 | mistral
    llm_prompt_ver= Column(String(16),  nullable=True)   # 8-char hash of NODE_DETECTION_SYSTEM_PROMPT
    # Assessment of a BT / CC / BP as STATED in the source passage (never guessed): where the
    # organisation says it stands today, the level it wants, why, and who carries the element.
    # A transcription of the organisation's own view, applied to the node only when the analyst
    # validates the signal (see packages/documents/services/node_assessment_service.py).
    assess_current_level = Column(String(20), nullable=True)
    assess_current_note  = Column(Text, nullable=True)
    assess_target_level  = Column(String(20), nullable=True)
    assess_target_note   = Column(Text, nullable=True)
    assess_carried_by    = Column(String(160), nullable=True)
    # declarative = document STATES something is or will be (assertion)
    # inferential = document ALLOWS DEDUCTION of impact (inference requiring arbitration)

    # ── Times (m099, see core/temporal.py) ──────────────────────────
    # What the signal is ABOUT: an event (from == to) or a period, "YYYY" / "YYYY-QN" / "YYYY-HN" /
    # "YYYY-MM" / "YYYY-MM-DD". Stated in the passage, else inherited from the document's period
    # (or date). An undated signal cannot be validated and never enters the TIF.
    valid_from   = Column(String(20), nullable=True)
    valid_to     = Column(String(20), nullable=True)
    valid_source = Column(String(20), nullable=True)   # stated | document_coverage | document_date | analyst
    stated_on    = Column(String(20), nullable=True)   # when it was stated: the source document's date
    # An undated signal the analyst set aside for good (status "set_aside"), knowingly: what
    # depended on it (cases, causal trees, tensions, DC history) was shown before confirming.
    set_aside_reason = Column(Text, nullable=True)
    set_aside_at     = Column(DateTime, nullable=True)
    set_aside_by     = Column(String(200), nullable=True)
    # A planned signal whose period is over: expired_tension (its realization depends on a DC:
    # a tension was opened) | expired_no_effect_proposed | expired_no_effect (confirmed) | kept
    promise_state    = Column(String(30), nullable=True)
    # Replaced by a newer version of its document (m100): current until superseded_on (the date
    # the newer version was written), then temporal_status "superseded". History stands.
    superseded_on             = Column(String(20), nullable=True)
    superseded_by_document_id = Column(Integer, nullable=True)

    # ── Relationships ────────────────────────────────────────────────────
    analysis_run      = relationship("AnalysisRun", backref="signals", foreign_keys="Signal.analysis_run_id")
    passage           = relationship("DocumentPassage", foreign_keys=[source_passage_id])
    glossary_term     = relationship("GlossaryTerm", foreign_keys=[glossary_term_id])
    collection_run    = relationship("CollectionRun", foreign_keys=[collection_run_id])
    supersedes_signal = relationship("Signal", remote_side="Signal.id", foreign_keys=[supersedes_signal_id])

    @property
    def is_strong(self) -> bool:
        """True when the signal is a direct organisational assertion (v0.39).
        Computed — never stored. Drives the Strong signal workflow in the UI.
        """
        return (
            self.assertion_type == "declarative"
            and self.signal_class in ("decision", "contextual", "operational")
        )

    def __repr__(self):
        return f"<Signal {self.signal_class}/{self.ppsd_dimension}/{self.direction} dc={self.dc_anchor_id} status={self.status}>"


# ══════════════════════════════════════════════════════════════════════════════
# ══════════════════════════════════════════════════════════════════════════════
# TEMPORAL INTELLIGENCE FRAMEWORK — Phase 1 (v0.23 — TIF)
# Author: Pascal Laveaux
# ══════════════════════════════════════════════════════════════════════════════

SIGNAL_TARGET_TYPES = ("anchor", "native")


class SignalDCTarget(Base):
    """
    The DCs a signal is attached to (V75-2, m122, SPEC-native-dc-review §4): one or more DC anchors, OR one or more
    native DCs — never both (R1, enforced by the service). A signal with no row is attached to its
    ``signals.dc_anchor_id`` alone, as before; rows are written when the analyst attaches the signal to natives or
    to several anchors. A native-attached signal counts for the native's anchors through its mappings (R2).
    """
    __tablename__ = "signal_dc_targets"

    id          = Column(Integer, primary_key=True, autoincrement=True)
    signal_id   = Column(Integer, ForeignKey("signals.id", ondelete="CASCADE"), nullable=False, index=True)
    target_type = Column(String(10), nullable=False)     # SIGNAL_TARGET_TYPES
    target_id   = Column(String(50), nullable=False)     # DOM id, or the native id as text
    created_at  = Column(DateTime, default=utcnow)

    __table_args__ = (UniqueConstraint("signal_id", "target_type", "target_id", name="uq_signal_dc_target"),)


ANCHOR_CHECK_VERDICTS = ("confirmed", "to_check", "to_identify", "undecided")


class SignalAnchorCheck(Base):
    """
    Anchor check of a signal (V75-4, m124, SPEC-native-dc-review §7): does the nature and intent of the signal match
    its DC anchor? One row per signal, rewritten at each check. ``to_check`` carries better-fitting candidates and a
    one-line reason quoting the specification section that supports them; ``to_identify`` is a People signal that
    does not say which work its people do. Nothing is re-anchored automatically (R4): the analyst re-anchors the
    signal or keeps its anchor, which sets ``resolution``.
    """
    __tablename__ = "signal_anchor_checks"

    id          = Column(Integer, primary_key=True, autoincrement=True)
    signal_id   = Column(Integer, ForeignKey("signals.id", ondelete="CASCADE"), nullable=False, unique=True)
    project_id  = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    run_id      = Column(Integer, nullable=True, index=True)
    anchor_id   = Column(String(50), nullable=True)      # the anchor checked
    verdict     = Column(String(20), nullable=False)     # ANCHOR_CHECK_VERDICTS
    candidates  = Column(Text, nullable=True)            # JSON [{id, label, section}] — best-fitting first
    reason      = Column(Text, nullable=True)
    method      = Column(String(20), nullable=True)      # sections / lexical / roles
    provenance  = Column(String(120), nullable=True)     # backend:model of the judge, or "rules" (P2)
    checked_at  = Column(DateTime, default=utcnow)
    resolution  = Column(String(20), nullable=True)      # kept / re_anchored
    resolved_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    resolved_at = Column(DateTime, nullable=True)


class SignalRevision(Base):
    """
    Immutable audit trail of every revision made to a validated signal.

    Two revision types (TIF taxonomy):
      late_arrival_fact         — A new document surfaces and changes what is
                                  known about a past state. The signal is
                                  corrected because the factual reality was
                                  incompletely documented at the time. Reveals
                                  documentation discipline.

      analytical_reinterpretation — The documented facts have not changed, but
                                  the analyst's understanding of their
                                  significance has evolved. Same signal,
                                  different classification. Reveals analytical
                                  maturity — a DO that revises its
                                  interpretations is a DO that learns.

    Preserves knowledge_at_capture (what was believed at time of original
    capture) alongside the corrected value — enabling the audit question:
    "given what was known at this date, was the decision taken rational?"
    """
    __tablename__ = "signal_revisions"

    id              = Column(Integer, primary_key=True, autoincrement=True)
    signal_id       = Column(Integer, ForeignKey("signals.id"), nullable=False, index=True)
    project_id      = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)

    # Who revised and when
    revised_at      = Column(DateTime, default=utcnow, nullable=False)
    revised_by      = Column(Integer, ForeignKey("users.id"), nullable=True)

    # Type of revision
    revision_type   = Column(String(40), nullable=False)
    # late_arrival_fact | analytical_reinterpretation

    # Which field was changed and what the values were
    field_changed   = Column(String(50), nullable=False)
    # e.g. direction, ppsd_dimension, intensity, dc_anchor_id, status
    old_value       = Column(Text, nullable=True)   # value at capture time
    new_value       = Column(Text, nullable=True)   # corrected value

    # When the revised information/understanding became available
    knowledge_date  = Column(DateTime, nullable=True)

    revision_reason = Column(Text, nullable=True)   # analyst note

    # Audit
    tenant_id       = Column(String(50), default="default")

    # Relationships
    signal          = relationship("Signal", foreign_keys=[signal_id])
    revisor         = relationship("User",   foreign_keys=[revised_by])

    def __repr__(self):
        return (
            f"<SignalRevision signal={self.signal_id} "
            f"type={self.revision_type} field={self.field_changed}>"
        )


class FutureProjection(Base):
    """
    Snapshot of what was projected for a DC anchor at a point in time.

    Enables comparison of past projections against realized outcomes —
    the core mechanism for measuring Data Office effectiveness and
    predictive accuracy over multiple analytical cycles.

    'as it will be'  = current_projection (what we anticipate NOW for T+N)
    'as it was'      = this record after horizon_date passes and realized_state
                       is filled in (what we anticipated THEN for this period)
    """
    __tablename__ = "future_projections"

    id              = Column(Integer, primary_key=True, autoincrement=True)
    project_id      = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    dc_anchor_id    = Column(String(50), ForeignKey("dom_nodes.id"), nullable=False, index=True)
    # m125 (V75-7b): a projection of a native DC — dc_anchor_id then holds its first anchor
    native_id       = Column(Integer, ForeignKey("dc_natives.id", ondelete="SET NULL"), nullable=True, index=True)

    # When this projection was made
    projected_at    = Column(DateTime, default=utcnow, nullable=False)
    analyst_id      = Column(Integer, ForeignKey("users.id"), nullable=True)

    # Horizon: how far forward was this projection
    horizon_periods = Column(Integer, nullable=False, default=2)  # in N-units (quarters by default)
    horizon_date    = Column(DateTime, nullable=True)             # absolute target date

    # The projected state (JSON — mirroring DCStateIndicator structure)
    projected_state = Column(Text, nullable=False)
    # JSON: {ppsd: "partially_met", budget: "funded", roadmap: "in_progress", do_cycle: "..."}
    # ("ppsd" holds a commitment status: met / partially_met / not_met)

    # Basis for this projection
    projection_basis = Column(Text, nullable=True)
    # Signal IDs and analyst assumptions driving this projection

    # Realized state — filled in when horizon period is reached
    realized_state  = Column(Text, nullable=True)   # JSON — same structure as projected_state
    realized_at     = Column(DateTime, nullable=True)

    # Accuracy score — computed post-realization
    accuracy_score  = Column(Float, nullable=True)  # 0.0–1.0

    # Temporal Evolution (v0.30)
    baseline_run_id = Column(Integer, ForeignKey("collection_runs.id"), nullable=True)
    # The CollectionRun used as the reference state when this projection was made

    # Audit
    tenant_id       = Column(String(50), default="default")
    created_at      = Column(DateTime, default=utcnow)

    # Relationships
    project         = relationship("Project")
    analyst         = relationship("User", foreign_keys=[analyst_id])
    baseline_run    = relationship("CollectionRun", foreign_keys=[baseline_run_id])

    def __repr__(self):
        return (
            f"<FutureProjection dc={self.dc_anchor_id} "
            f"at={self.projected_at} horizon={self.horizon_periods}>"
        )


# DC category → default window N (quarters)
DC_CATEGORY_WINDOW_N = {
    "governance":    5,  # 4–6 quarters
    "architecture":  4,  # 3–4 quarters
    "quality":       2,  # 2–3 quarters
    "reporting":     2,  # 2 quarters
    "culture":       6,  # 6–8 quarters
}
DC_CATEGORY_DEFAULT_N = 4  # fallback


class DCPerformanceWindow(Base):
    """
    Pre-computed sliding window metrics per DC anchor (TIF Phase 2 target).

    Phase 1 populates: predictive_accuracy, stability_index, silent_drift.
    Phase 2 adds:      response_velocity, decision_effectiveness.

    Computed by the TIF background job — not written by routes.
    One record per (project, dc_anchor, computation run).
    """
    __tablename__ = "dc_performance_windows"

    id              = Column(Integer, primary_key=True, autoincrement=True)
    project_id      = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    dc_anchor_id    = Column(String(50), ForeignKey("dom_nodes.id"), nullable=False, index=True)

    computed_at     = Column(DateTime, default=utcnow, nullable=False)
    window_n        = Column(Integer, nullable=False)   # N periods used

    # Phase 1 metrics
    predictive_accuracy       = Column(Float, nullable=True)  # 0.0–1.0
    stability_index           = Column(Float, nullable=True)  # 0.0–1.0 (1 = stable)
    silent_drift              = Column(Boolean, default=False)
    factual_revision_rate     = Column(Float, nullable=True)  # late_arrival_fact frequency
    interpretive_revision_rate = Column(Float, nullable=True) # analytical_reinterpretation frequency

    # Phase 2 metrics (nullable until Phase 2)
    response_velocity_days    = Column(Float, nullable=True)
    decision_count            = Column(Integer, nullable=True)
    effective_decisions       = Column(Integer, nullable=True)

    # Audit
    tenant_id       = Column(String(50), default="default")

    def __repr__(self):
        return (
            f"<DCPerformanceWindow dc={self.dc_anchor_id} "
            f"n={self.window_n} acc={self.predictive_accuracy}>"
        )


# MEMBER SCOPES & PENDING INDICATOR UPDATES (v0.21 — GAP-03)
# ══════════════════════════════════════════════════════════════════════════════

MEMBER_SCOPE_TYPES   = ("dc_anchor", "dom_level", "project")
MEMBER_ACCESS_LEVELS = ("view", "propose", "edit")
PENDING_UPDATE_STATUSES = ("pending", "approved", "rejected", "expired")


class ProjectMemberScope(Base):
    """
    Restricts a project member to a sub-set of the project graph.

    Complements ProjectMember.role (admin/analyst/readonly) with fine-grained
    data-scope control. Multiple scope rows per member are allowed — the
    effective scope is the UNION of all active rows.

    Members without any scope rows are treated as full scope (backward compat).

    access_level:
        view    → read-only on scoped nodes
        propose → generates PendingIndicatorUpdate instead of direct write
        edit    → full edit rights within scope
    """
    __tablename__ = "project_member_scopes"

    id           = Column(Integer, primary_key=True, autoincrement=True)
    project_id   = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    user_id      = Column(Integer, ForeignKey("users.id"),    nullable=False, index=True)

    # Scope definition
    scope_type   = Column(String(20), nullable=False, default="dc_anchor")
    scope_value  = Column(String(100), nullable=False)

    # Permission level within scope
    access_level = Column(String(10), nullable=False, default="edit")

    # Metadata
    granted_by   = Column(Integer, ForeignKey("users.id"), nullable=True)
    granted_at   = Column(DateTime, default=utcnow)
    valid_until  = Column(DateTime, nullable=True)
    notes        = Column(Text, nullable=True)
    tenant_id    = Column(String(50), default="default")

    # Relationships
    project  = relationship("Project")
    user     = relationship("User", foreign_keys=[user_id])
    grantor  = relationship("User", foreign_keys=[granted_by])

    __table_args__ = (
        UniqueConstraint("project_id", "user_id", "scope_type", "scope_value",
                         name="uq_member_scope"),
    )

    def __repr__(self):
        return (
            f"<ProjectMemberScope project={self.project_id} user={self.user_id} "
            f"{self.scope_type}={self.scope_value} level={self.access_level}>"
        )

    @property
    def is_active(self) -> bool:
        """True if scope has not expired."""
        if self.valid_until is None:
            return True
        return utcnow() <= self.valid_until


class PendingIndicatorUpdate(Base):
    """
    Queue of proposed DCStateIndicator mutations from 'propose'-level members.

    Generated when a member with access_level='propose' attempts to update a
    DC indicator. An Accountable party must approve or reject before any
    mutation occurs on DCStateIndicator.

    Lifecycle: pending → approved | rejected | expired
    """
    __tablename__ = "pending_indicator_updates"

    id           = Column(Integer, primary_key=True, autoincrement=True)
    project_id   = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    dc_anchor_id = Column(String(50), nullable=False, index=True)

    # Proposed change
    proposed_by    = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    proposed_at    = Column(DateTime, default=utcnow)
    dimension      = Column(String(20), nullable=False)  # ppsd/budget/roadmap/do_cycle
    ppsd_sub       = Column(String(20), nullable=True)   # people/process/system/data
    proposed_value = Column(String(50), nullable=False)  # new value
    current_value  = Column(String(50), nullable=True)   # snapshot at proposal time
    rationale      = Column(Text, nullable=True)

    # Validation
    status        = Column(String(20), nullable=False, default="pending")
    reviewed_by   = Column(Integer, ForeignKey("users.id"), nullable=True)
    reviewed_at   = Column(DateTime, nullable=True)
    review_note   = Column(Text, nullable=True)

    # Link to applied indicator (set on approve)
    applied_indicator_id = Column(Integer, ForeignKey("dc_state_indicators.id"), nullable=True)

    # Expiry
    expires_at    = Column(DateTime, nullable=True)

    # Audit
    tenant_id     = Column(String(50), default="default")

    # Relationships
    project    = relationship("Project")
    proposer   = relationship("User", foreign_keys=[proposed_by])
    reviewer   = relationship("User", foreign_keys=[reviewed_by])

    def __repr__(self):
        return (
            f"<PendingIndicatorUpdate dc={self.dc_anchor_id} "
            f"dim={self.dimension} status={self.status}>"
        )

    @property
    def is_expired(self) -> bool:
        if self.expires_at is None:
            return False
        return utcnow() > self.expires_at


# ══════════════════════════════════════════════════════════════════════════════
# SIGNAL TENSIONS (v0.21 — GAP-05)
# ══════════════════════════════════════════════════════════════════════════════

SIGNAL_TENSION_STATUSES = ("active", "resolved", "superseded")


class SignalTension(Base):
    """
    Authoritative record of a validated tension between two signals.

    A tension is a structural contradiction: two validated signals share
    the same DC anchor but carry opposing directions (reinforcement vs
    degradation). Each row represents one canonical pair, ordered so
    signal_a_id < signal_b_id (enforced by application layer + UNIQUE constraint).

    Lifecycle:
        active     → tension detected, unacknowledged by analyst
        resolved   → analyst documented how the contradiction was resolved
        superseded → one signal was subsequently rejected or superseded

    This table supersedes the fragile JSON field Signal.tension_with_signal_ids
    for aggregation queries (EXCOM dashboard, TIF propagation).
    The JSON field is preserved for rapid single-signal lookup.
    """
    __tablename__ = "signal_tensions"

    id              = Column(Integer, primary_key=True, autoincrement=True)
    project_id      = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    signal_a_id     = Column(Integer, ForeignKey("signals.id"), nullable=False, index=True)
    signal_b_id     = Column(Integer, ForeignKey("signals.id"), nullable=True, index=True)   # None for an expired promise
    dc_anchor_id    = Column(String(50), nullable=False, index=True)
    # contradiction: two signals on the same DC pull in opposite directions.
    # expired_promise (m099): a planned signal whose period is over, linked to a realization that
    # relies on this DC — announced vs. observed. signal_b_id is None, re_node_id is the realization.
    # rupture (m123, V75-3): a validated signal justified a drop of a component's current level that lowers the
    # DC's effective level or breaks its commitment; rupture_exposure: one realization that relied on the DC and
    # no longer gets the level it needs (child of the rupture); recovery / enablement (status "recorded"): the
    # rise that compensates ruptures, and the realizations it makes able to rely on the DC — risk management.
    kind            = Column(String(20), default="contradiction", nullable=True)
    re_node_id      = Column(Integer, ForeignKey("project_nodes.id"), nullable=True, index=True)
    native_id         = Column(Integer, ForeignKey("dc_natives.id", ondelete="SET NULL"), nullable=True, index=True)
    parent_tension_id = Column(Integer, ForeignKey("signal_tensions.id", ondelete="CASCADE"), nullable=True,
                               index=True)
    level_before      = Column(String(20), nullable=True)    # component level (rupture / recovery)
    level_after       = Column(String(20), nullable=True)
    effective_before  = Column(String(20), nullable=True)    # DC effective level: lowest of the four components
    effective_after   = Column(String(20), nullable=True)
    occurred_on       = Column(String(10), nullable=True)    # the date of the change (signal validity)
    expected_recovery_on = Column(String(10), nullable=True)

    # Tension characterisation (denormalised for query performance)
    dimension_a     = Column(String(10), nullable=True)   # ppsd_dimension of signal_a
    dimension_b     = Column(String(10), nullable=True)
    direction_a     = Column(String(20), nullable=True)
    direction_b     = Column(String(20), nullable=True)
    class_a         = Column(String(20), nullable=True)   # signal_class
    class_b         = Column(String(20), nullable=True)
    reason          = Column(Text,       nullable=True)

    # Lifecycle
    status          = Column(String(20), default="active", nullable=False)
    detected_at     = Column(DateTime,   default=utcnow)
    resolved_at     = Column(DateTime,   nullable=True)
    resolved_by     = Column(String(200), nullable=True)
    resolution_note = Column(Text,       nullable=True)

    # GAP-05 analyst workflow (m032)
    severity         = Column(String(10),  default="medium", nullable=True)  # low/medium/high
    acknowledged_at  = Column(DateTime,    nullable=True)
    acknowledged_by  = Column(String(200), nullable=True)
    escalated_at     = Column(DateTime,    nullable=True)
    escalated_by     = Column(String(200), nullable=True)
    analyst_note     = Column(Text,        nullable=True)

    # Audit
    tenant_id       = Column(String(50), default="default")

    # Relationships
    project   = relationship("Project")
    signal_a  = relationship("Signal", foreign_keys=[signal_a_id])
    signal_b  = relationship("Signal", foreign_keys=[signal_b_id])

    __table_args__ = (
        UniqueConstraint("project_id", "signal_a_id", "signal_b_id",
                         name="uq_signal_tension_pair"),
    )

    def __repr__(self):
        return (
            f"<SignalTension dc={self.dc_anchor_id} "
            f"#{self.signal_a_id}↔#{self.signal_b_id} {self.status}>"
        )


