"""
core/models/whatif.py — What-If simulation mode (F-04, commissioned 17 November 2026).

See IA Markdowns/SPEC-what-if.md.

DCNative           a capability as the organisation names and runs it. Linked to DC anchors through
                   DCMapping.native_id — many-to-many, either side possibly empty (a native without
                   anchor has no mapping row). It may carry its own levels (DCNativeLevel).
DCNativeLevel      current and target commitment level of a native on one PPSD dimension.
DCPrerequisite     project layer of the prerequisites: the minimum level a source DC must hold
                   before a dependent DC can be raised on a dimension. Adds to, overrides or waives
                   the defaults of the DOM taxonomy (read from the OWL, core/taxonomy_prerequisites).
WhatIfScenario     a list of mutations applied to a copy of today's picture; always recomputed,
                   never written to live data. Promoted, it becomes an option of a decision case.
"""
from core.timeutil import utcnow

from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint

from packages.core.models.base import Base

PPSD = ("people", "process", "system", "data")
PREREQ_DIMENSIONS = (*PPSD, "all")
PREREQ_ACTIONS = ("add", "override", "waive")
PREREQ_MIN_LEVELS = ("basic", "on_par", "leading")
SCENARIO_STATUSES = ("draft", "shared", "promoted", "archived")


class DCNative(Base):
    __tablename__ = "dc_natives"

    id          = Column(Integer, primary_key=True, autoincrement=True)
    project_id  = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    name        = Column(String(500), nullable=False)
    owner_ou_id = Column(Integer, ForeignKey("org_units.id", ondelete="SET NULL"), nullable=True)
    assigned_to = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)   # m128: own holder
    description = Column(Text, nullable=True)
    created_by  = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at  = Column(DateTime, default=utcnow)
    updated_at  = Column(DateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (UniqueConstraint("project_id", "name", name="uq_dc_native_name"),)


class DCNativeLevel(Base):
    __tablename__ = "dc_native_levels"

    id            = Column(Integer, primary_key=True, autoincrement=True)
    native_id     = Column(Integer, ForeignKey("dc_natives.id", ondelete="CASCADE"), nullable=False, index=True)
    dimension     = Column(String(10), nullable=False)        # PPSD
    current_level = Column(String(20), nullable=True)         # absent | basic | on_par | leading
    current_note  = Column(Text, nullable=True)
    target_level  = Column(String(20), nullable=True)
    target_note   = Column(Text, nullable=True)
    updated_by    = Column(Integer, ForeignKey("users.id"), nullable=True)
    updated_at    = Column(DateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (UniqueConstraint("native_id", "dimension", name="uq_dc_native_level"),)


class DCPrerequisite(Base):
    """Project layer. Nodes are written "a:<dc anchor id>" or "n:<native id>"."""
    __tablename__ = "dc_prerequisites"

    id         = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    source     = Column(String(60), nullable=False)
    target     = Column(String(60), nullable=False)
    dimension  = Column(String(10), nullable=False, default="all")    # PREREQ_DIMENSIONS
    min_level  = Column(String(20), nullable=True)                    # None for a waiver
    action     = Column(String(10), nullable=False, default="add")    # PREREQ_ACTIONS
    why        = Column(Text, nullable=False)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow)

    __table_args__ = (UniqueConstraint("project_id", "source", "target", "dimension", name="uq_dc_prerequisite"),)


class WhatIfScenario(Base):
    __tablename__ = "whatif_scenarios"

    id                 = Column(Integer, primary_key=True, autoincrement=True)
    project_id         = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    name               = Column(String(200), nullable=False)
    purpose            = Column(Text, nullable=True)
    checkpoints        = Column(Text, nullable=False, default="[]")   # JSON list of dates (any precision)
    mutations          = Column(Text, nullable=False, default="[]")   # JSON list, applied in order
    status             = Column(String(12), nullable=False, default="draft")
    promoted_case_id   = Column(Integer, ForeignKey("decision_cases.id", ondelete="SET NULL"), nullable=True)
    promoted_option_id = Column(Integer, ForeignKey("decision_options.id", ondelete="SET NULL"), nullable=True)
    last_computed_at   = Column(DateTime, nullable=True)
    created_by         = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at         = Column(DateTime, default=utcnow)
    updated_at         = Column(DateTime, default=utcnow, onupdate=utcnow)
