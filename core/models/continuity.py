"""
core/models/continuity.py
=========================
Objects that make the DOM postulate observable: continuity of the management of the
data capability portfolio across successive architectural modes.

  OperatingModelEpoch  a period during which one operating mode was in force, bounded by ruptures
  LegacyItem           the "sediment" of past regimes (asset, vocabulary, artefact, skill, platform)
  Framework            a framework the organisation relies on (DAMA, TOGAF, Data Mesh, ...)
  FrameworkCoverage    how much a framework matters for a given DC anchor (indispensable/useful/optional)
  ExComDecision        the Level-3 decision taken outside STRADA, recorded back on the case

Every object is keyed to a DC anchor (dc_anchor_id) where it concerns a capability, never to the
organisation's current vocabulary, so the history stays comparable across ruptures.
"""
from core.timeutil import utcnow

from sqlalchemy import (
    Column, Date, DateTime, ForeignKey, Integer, Numeric, String, Text, UniqueConstraint,
)

from packages.core.models.base import Base

# Operating modes of the DOM ontology (observedOperatingModel / targetOperatingModel)
OPERATING_MODES = ("centralized", "federated", "shared", "emerging", "shadow", "absent")

RUPTURE_TRIGGERS = (
    "reorganisation", "cdo_change", "framework_change", "merger_acquisition",
    "platform_change", "regulation", "strategy_change", "other",
)

LEGACY_KINDS = ("asset", "vocabulary", "artefact", "skill", "platform")
LEGACY_STATUSES = ("kept", "migrate", "decommission", "decommissioned")

FRAMEWORK_RATINGS = ("indispensable", "useful", "optional")

EXCOM_OUTCOMES = ("approved", "approved_amended", "rejected", "deferred")


class OperatingModelEpoch(Base):
    __tablename__ = "operating_model_epochs"

    id             = Column(Integer, primary_key=True, autoincrement=True)
    project_id     = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    mode_observed  = Column(String(20), nullable=False)             # OPERATING_MODES
    mode_target    = Column(String(20), nullable=True)              # OPERATING_MODES
    started_on     = Column(Date, nullable=False)
    ended_on       = Column(Date, nullable=True)                    # NULL = current epoch
    rupture_trigger = Column(String(30), nullable=True)             # why the PREVIOUS epoch ended
    label          = Column(String(200), nullable=True)             # the organisation's own name for it
    notes          = Column(Text, nullable=True)
    created_by     = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at     = Column(DateTime, default=utcnow)
    updated_at     = Column(DateTime, default=utcnow, onupdate=utcnow)


class LegacyItem(Base):
    __tablename__ = "legacy_items"

    id             = Column(Integer, primary_key=True, autoincrement=True)
    project_id     = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    epoch_id       = Column(Integer, ForeignKey("operating_model_epochs.id"), nullable=True, index=True)
    dc_anchor_id   = Column(String(20), ForeignKey("dom_nodes.id"), nullable=True, index=True)
    kind           = Column(String(20), nullable=False)             # LEGACY_KINDS
    label          = Column(String(300), nullable=False)
    status         = Column(String(20), nullable=False, default="kept")   # LEGACY_STATUSES
    annual_cost    = Column(Numeric(14, 2), nullable=True)
    decision_case_id = Column(Integer, ForeignKey("decision_cases.id"), nullable=True)
    decided_on     = Column(Date, nullable=True)
    notes          = Column(Text, nullable=True)
    created_by     = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at     = Column(DateTime, default=utcnow)
    updated_at     = Column(DateTime, default=utcnow, onupdate=utcnow)


class Framework(Base):
    __tablename__ = "frameworks"

    id          = Column(Integer, primary_key=True, autoincrement=True)
    project_id  = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    name        = Column(String(200), nullable=False)
    version     = Column(String(50), nullable=True)
    description = Column(Text, nullable=True)
    created_by  = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at  = Column(DateTime, default=utcnow)

    __table_args__ = (UniqueConstraint("project_id", "name", name="uq_framework_project_name"),)


class FrameworkCoverage(Base):
    __tablename__ = "framework_coverages"

    id           = Column(Integer, primary_key=True, autoincrement=True)
    framework_id = Column(Integer, ForeignKey("frameworks.id"), nullable=False, index=True)
    dc_anchor_id = Column(String(20), ForeignKey("dom_nodes.id"), nullable=False, index=True)
    rating       = Column(String(20), nullable=False)               # FRAMEWORK_RATINGS
    rationale    = Column(Text, nullable=True)
    updated_at   = Column(DateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (UniqueConstraint("framework_id", "dc_anchor_id", name="uq_framework_coverage"),)


class ExComDecision(Base):
    __tablename__ = "excom_decisions"

    id          = Column(Integer, primary_key=True, autoincrement=True)
    project_id  = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    case_id     = Column(Integer, ForeignKey("decision_cases.id"), nullable=False, index=True)
    outcome     = Column(String(20), nullable=False)                # EXCOM_OUTCOMES
    decided_by  = Column(String(300), nullable=False)               # the committee / people, as named by the organisation
    decided_on  = Column(Date, nullable=False)
    rationale   = Column(Text, nullable=True)
    reference   = Column(String(300), nullable=True)                # minutes reference, document id
    recorded_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    recorded_at = Column(DateTime, default=utcnow)
