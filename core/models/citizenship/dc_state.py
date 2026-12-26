"""
core/models/citizenship/dc_state.py

DC state tracking: SDRISnapshot, DCStateIndicator, DCStateHistory, DCAccountability
and all DC_* dimension constants.
"""
from core.timeutil import utcnow

from sqlalchemy import (
    Column, Integer, String, Text, Float, DateTime,
    ForeignKey, UniqueConstraint, CheckConstraint, Index, text,
)
from sqlalchemy.orm import relationship
from packages.core.models.base import Base


# ── Enumerations ──────────────────────────────────────────────────────────────

DC_PPSD_DIMENSIONS  = ("people", "process", "system", "data")
# Level of commitment on a Data Capability wanted by management ("absent" = no commitment).
# These three levels say nothing about maturity: there is no 1-to-5 scale in DOM.
DC_COMMITMENT_LEVELS   = ("leading", "on_par", "basic", "absent")
DC_COMMITMENT_RANK     = {"absent": 0, "basic": 1, "on_par": 2, "leading": 3}
# Whether that commitment is currently met: computed from the current level against the commitment level.
DC_COMMITMENT_STATUSES = ("met", "partially_met", "not_met", "unknown")
DC_STATUS_SCORE        = {"met": 1.0, "partially_met": 0.5, "not_met": 0.0}   # "unknown" is not scored
# Ordinal rank of a status, for trends. Journal rows written before migration m094 hold level
# words (leading, on_par, ...): they are absent from this map and must be skipped by trend code.
DC_STATUS_RANK         = {"met": 3, "partially_met": 2, "not_met": 1, "unknown": 0}


def commitment_status_for(delivered_level, commitment_level) -> str:
    """Status obtained when a capability is at ``delivered_level`` against ``commitment_level``."""
    if commitment_level not in DC_COMMITMENT_RANK or delivered_level not in DC_COMMITMENT_RANK:
        return "unknown"
    gap = DC_COMMITMENT_RANK[commitment_level] - DC_COMMITMENT_RANK[delivered_level]
    if gap <= 0:
        return "met"
    if gap == 1 and delivered_level != "absent":
        return "partially_met"
    return "not_met"
DC_BUDGET_STATES    = ("funded", "partial", "unfunded", "unknown")
DC_ROADMAP_STATES   = ("planned", "in_progress", "delayed", "completed", "on_hold", "unknown")
DC_DO_CYCLE_STATES  = (
    "not_started",
    "impact_assessed",
    "analysis_completed",
    "evidences_demonstrated",
    "plan_established",
    "plan_transmitted",
)
DC_ACCOUNTABILITY_ROLES = ("accountable", "responsible")
GOVERNANCE_MODELS       = ("centralized", "federated", "hybrid")


class SDRISnapshot(Base):
    """
    Periodic snapshot of the SDRI (Strategic Data Risk Index) for a project.
    """
    __tablename__ = "sdri_snapshots"

    id           = Column(Integer, primary_key=True, autoincrement=True)
    project_id   = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    snapshot_at  = Column(DateTime, default=utcnow, nullable=False)

    sdri_score   = Column(Float, nullable=False, default=0.0)

    ppsd_score    = Column(Float, default=0.0)
    budget_score  = Column(Float, default=0.0)
    roadmap_score = Column(Float, default=0.0)

    dc_count      = Column(Integer, default=0)
    signal_count  = Column(Integer, default=0)
    tension_count = Column(Integer, default=0)

    mapping_consistency_rate = Column(Float, nullable=True)

    notes         = Column(Text, nullable=True)
    tenant_id     = Column(String(50), default="default")

    project = relationship("Project")

    def __repr__(self):
        return (
            f"<SDRISnapshot project={self.project_id} "
            f"at={self.snapshot_at.date()} score={self.sdri_score:.1f}>"
        )


class DCStateIndicator(Base):
    """
    Structured state of a Data Capability node across 4 operational dimensions.

    One record per (project, dc_anchor_id, dimension) — upserted on each update.
    History is preserved in DCStateHistory (immutable journal).

    Dimensions:
        ppsd       — per People/Process/System/Data: the commitment level wanted by management
                     (commitment_level) and whether it is met (current_value)
        budget     — financing alignment (funded / partial / unfunded / unknown)
        roadmap    — transformation status (planned / in_progress / delayed…)
        do_cycle   — Data Office analytical cycle state (5-step workflow)
    """
    __tablename__ = "dc_state_indicators"

    id           = Column(Integer, primary_key=True, autoincrement=True)
    project_id   = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    # m121 (V75-2): a row targets an anchor OR a native of the organisation — exactly one of the two.
    dc_anchor_id = Column(String(50), ForeignKey("dom_nodes.id"), nullable=True, index=True)
    native_id    = Column(Integer, ForeignKey("dc_natives.id", ondelete="CASCADE"), nullable=True, index=True)
    dimension    = Column(String(20), nullable=False)

    # ppsd: commitment status (met / partially_met / not_met / unknown), COMPUTED from the gap between
    # current_level and commitment_level — never entered. Other dimensions: their state.
    current_value = Column(String(50), nullable=False, default="unknown")
    ppsd_sub = Column(String(10), nullable=True)
    # ppsd only — the same pair as on matrix links and on BT / CC / BP nodes:
    #   current_level    where the organisation stands today (analyst assessment, moved by arbitrated signals)
    #   commitment_level the target: the level of commitment wanted by management
    # each leading / on_par / basic / absent (NULL = not set), each with its "why".
    current_level = Column(String(20), nullable=True)
    current_note = Column(Text, nullable=True)
    commitment_level = Column(String(20), nullable=True)
    commitment_note = Column(Text, nullable=True)

    budget_allocated  = Column(Integer, nullable=True)
    budget_consumed   = Column(Integer, nullable=True)
    budget_projected  = Column(Integer, nullable=True)
    budget_currency   = Column(String(10), default="EUR")

    analyst_note = Column(Text, nullable=True)
    signal_ids   = Column(Text, nullable=True)

    tenant_id    = Column(String(50), default="default")
    updated_by   = Column(Integer, ForeignKey("users.id"), nullable=True)
    updated_at   = Column(DateTime, default=utcnow, onupdate=utcnow)
    created_at   = Column(DateTime, default=utcnow)

    project  = relationship("Project")
    dc_node  = relationship("DOMNode", foreign_keys=[dc_anchor_id])
    updater  = relationship("User", foreign_keys=[updated_by])

    __table_args__ = (
        UniqueConstraint(
            "project_id", "dc_anchor_id", "dimension", "ppsd_sub",
            name="uq_dc_state_dim"
        ),
        CheckConstraint("(dc_anchor_id IS NULL AND native_id IS NOT NULL) OR "
                        "(dc_anchor_id IS NOT NULL AND native_id IS NULL)", name="ck_dc_state_indicators_target"),
        Index("uq_dc_state_native_dim", "project_id", "native_id", "dimension", "ppsd_sub", unique=True,
              sqlite_where=text("native_id IS NOT NULL"), postgresql_where=text("native_id IS NOT NULL")),
    )

    def __repr__(self):
        return (
            f"<DCStateIndicator dc={self.dc_anchor_id} "
            f"dim={self.dimension}/{self.ppsd_sub or '-'} "
            f"val={self.current_value}>"
        )


class DCStateHistory(Base):
    """
    Immutable journal of all DCStateIndicator mutations.

    Every update to a DCStateIndicator appends one record here.
    Records are never deleted or modified — they form the temporal spine
    of DC trajectory analysis.
    """
    __tablename__ = "dc_state_history"

    id           = Column(Integer, primary_key=True, autoincrement=True)
    project_id   = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    # m121: the anchor or the native whose state changed; the history outlives a deleted native
    dc_anchor_id = Column(String(50), ForeignKey("dom_nodes.id"), nullable=True, index=True)
    native_id    = Column(Integer, ForeignKey("dc_natives.id", ondelete="SET NULL"), nullable=True, index=True)
    dimension    = Column(String(20), nullable=False)
    ppsd_sub     = Column(String(10), nullable=True)

    version      = Column(Integer, nullable=False, default=1)

    previous_value = Column(String(50), nullable=True)
    new_value      = Column(String(50), nullable=False)

    budget_allocated  = Column(Integer, nullable=True)
    budget_consumed   = Column(Integer, nullable=True)
    budget_projected  = Column(Integer, nullable=True)

    change_reason  = Column(Text, nullable=True)
    changed_by     = Column(String(200), nullable=True)
    changed_at     = Column(DateTime, default=utcnow, nullable=False, index=True)
    # The day the change is true of the organisation (m099): the validity of the signals behind
    # it ("YYYY-MM-DD"). changed_at is when it was recorded. The TIF reads effective_on first.
    effective_on   = Column(String(10), nullable=True)

    signal_ids     = Column(Text, nullable=True)
    tenant_id      = Column(String(50), default="default")

    project  = relationship("Project")
    dc_node  = relationship("DOMNode", foreign_keys=[dc_anchor_id])

    __table_args__ = (
        UniqueConstraint(
            "project_id", "dc_anchor_id", "dimension", "ppsd_sub", "version",
            name="uq_dc_state_history_ver"
        ),
        Index("uq_dc_state_history_native_ver", "project_id", "native_id", "dimension", "ppsd_sub", "version",
              unique=True, sqlite_where=text("native_id IS NOT NULL"), postgresql_where=text("native_id IS NOT NULL")),
    )

    def __repr__(self):
        return (
            f"<DCStateHistory dc={self.dc_anchor_id} "
            f"dim={self.dimension} v{self.version} "
            f"{self.previous_value}→{self.new_value}>"
        )


class DCAccountability(Base):
    """
    Accountable and Responsible party assignments per DC node, per project.

    Governance invariant: CDO / Data Office is ALWAYS Accountable on all DC.
    """
    __tablename__ = "dc_accountability"

    id           = Column(Integer, primary_key=True, autoincrement=True)
    project_id   = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    dc_anchor_id = Column(String(50), ForeignKey("dom_nodes.id"), nullable=False, index=True)

    role         = Column(String(20), nullable=False)
    governance_model = Column(String(20), default="centralized")

    party_type   = Column(String(20), nullable=False)
    user_id      = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    org_unit_id  = Column(Integer, ForeignKey("org_units.id"), nullable=True, index=True)
    party_name   = Column(String(300), nullable=True)

    valid_from   = Column(String(10), nullable=True)
    valid_to     = Column(String(10), nullable=True)
    notes        = Column(Text, nullable=True)

    tenant_id    = Column(String(50), default="default")
    assigned_by  = Column(Integer, ForeignKey("users.id"), nullable=True)
    assigned_at  = Column(DateTime, default=utcnow)
    created_at   = Column(DateTime, default=utcnow)

    project   = relationship("Project")
    dc_node   = relationship("DOMNode", foreign_keys=[dc_anchor_id])
    user      = relationship("User", foreign_keys=[user_id])
    org_unit  = relationship("OrgUnit", foreign_keys=[org_unit_id])
    assigner  = relationship("User", foreign_keys=[assigned_by])

    def __repr__(self):
        party = (
            f"user:{self.user_id}" if self.party_type == "user"
            else f"ou:{self.org_unit_id}" if self.party_type == "org_unit"
            else self.party_name or "?"
        )
        return f"<DCAccountability dc={self.dc_anchor_id} {self.role}={party}>"
