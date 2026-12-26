"""
core/models/citizenship/org_units.py

Organisational unit graph: OrgUnit, OrgUnitRelation, OrgUnitDCLink
and the associated type/relation constants.
"""
from core.timeutil import utcnow

from sqlalchemy import (
    Column, Integer, String, Text, DateTime,
    ForeignKey, Boolean, UniqueConstraint,
)
from sqlalchemy.orm import relationship
from packages.core.models.base import Base


ORG_UNIT_TYPES = (
    "enterprise", "holding", "headquarters", "region", "country",
    "business_unit", "division", "department", "team", "committee",
    "cdo_office", "cfo_office", "cto_office", "data_office", "legal",
    "hr", "it_digital", "operations", "finance", "governance", "audit",
    "person", "role", "custom",
)

ORG_RELATION_TYPES = (
    "part_of",
    "member_of",
    "reports_to",
    "functional_link",
    "serves",
    "sponsors",
    "co_owns",
    "collaborates",
    "delegates_to",
    "represents",
)


class OrgUnit(Base):
    """
    Organisational unit within a project scope.

    No longer constrained to a strict tree — units are linked via
    OrgUnitRelation (a directed graph with named relation types).
    parent_id is kept for backward compatibility but OrgUnitRelation
    is the authoritative source of relationships.
    """
    __tablename__ = "org_units"

    id          = Column(Integer, primary_key=True, autoincrement=True)
    project_id  = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    name        = Column(String(300), nullable=False)
    type        = Column(String(50), default="custom")
    territory   = Column(String(200), nullable=True)
    description = Column(Text, nullable=True)
    parent_id   = Column(Integer, ForeignKey("org_units.id"), nullable=True, index=True)
    valid_from  = Column(String(10), nullable=True)
    valid_to    = Column(String(10), nullable=True)
    source      = Column(String(20), default="manual")
    status      = Column(String(20), default="active")
    notes       = Column(Text, nullable=True)
    responsible_name = Column(String(300), nullable=True)
    tenant_id   = Column(String(50), default="default")
    created_at  = Column(DateTime, default=utcnow)
    updated_at  = Column(DateTime, default=utcnow, onupdate=utcnow)
    created_by  = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)

    project  = relationship("Project")
    parent   = relationship("OrgUnit", remote_side=[id], backref="children")

    def __repr__(self):
        return f"<OrgUnit {self.type}: {self.name}>"


class OrgUnitRelation(Base):
    """
    Named directed relationship between two OrgUnits.

    Replaces the strict parent_id tree with a flexible directed graph.
    Multiple relation types are supported simultaneously.
    """
    __tablename__ = "org_unit_relations"

    id            = Column(Integer, primary_key=True, autoincrement=True)
    project_id    = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    source_ou_id  = Column(Integer, ForeignKey("org_units.id"), nullable=False, index=True)
    target_ou_id  = Column(Integer, ForeignKey("org_units.id"), nullable=False, index=True)
    # Legacy aliases kept for backward compat
    child_ou_id   = Column(Integer, ForeignKey("org_units.id"), nullable=True, index=True)
    parent_ou_id  = Column(Integer, ForeignKey("org_units.id"), nullable=True, index=True)
    relation_type = Column(String(30), nullable=False, default="part_of")
    is_primary    = Column(Boolean, default=True)
    valid_from    = Column(String(10), nullable=True)
    valid_to      = Column(String(10), nullable=True)
    change_type   = Column(String(30), default="created")
    change_reason = Column(Text, nullable=True)
    source        = Column(String(20), default="manual")
    signal_id     = Column(Integer, ForeignKey("signals.id"), nullable=True, index=True)
    tenant_id     = Column(String(50), default="default")
    created_at    = Column(DateTime, default=utcnow)

    project    = relationship("Project")
    source_ou  = relationship("OrgUnit", foreign_keys=[source_ou_id])
    target_ou  = relationship("OrgUnit", foreign_keys=[target_ou_id])
    child_ou   = relationship("OrgUnit", foreign_keys=[child_ou_id])
    parent_ou  = relationship("OrgUnit", foreign_keys=[parent_ou_id])
    signal     = relationship("Signal", foreign_keys=[signal_id])


class OrgUnitDCLink(Base):
    """
    Links an OrgUnit to a DOM DC with a RACI role.
    Bridges the organisational model with the Data Capability model.
    """
    __tablename__ = "org_unit_dc_links"

    id           = Column(Integer, primary_key=True, autoincrement=True)
    project_id   = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    org_unit_id  = Column(Integer, ForeignKey("org_units.id"), nullable=False, index=True)
    dom_dc_id    = Column(String(20), ForeignKey("dom_nodes.id"), nullable=False, index=True)
    dc_mapping_id = Column(Integer, ForeignKey("dc_mappings.id"), nullable=True, index=True)
    raci_role    = Column(String(5), nullable=False)
    valid_from   = Column(String(10), nullable=True)
    valid_to     = Column(String(10), nullable=True)
    notes        = Column(Text, nullable=True)
    source       = Column(String(20), default="manual")
    tenant_id    = Column(String(50), default="default")
    created_at   = Column(DateTime, default=utcnow)
    updated_at   = Column(DateTime, default=utcnow, onupdate=utcnow)

    project    = relationship("Project")
    org_unit   = relationship("OrgUnit")
    dom_dc     = relationship("DOMNode", foreign_keys=[dom_dc_id])
    dc_mapping = relationship("DCMapping", foreign_keys=[dc_mapping_id])

    __table_args__ = (
        UniqueConstraint("project_id", "org_unit_id", "dom_dc_id", "raci_role",
                         name="uq_ou_dc_raci"),
    )

    def __repr__(self):
        return f"<OrgUnitDCLink {self.org_unit_id}→{self.dom_dc_id} ({self.raci_role})>"
