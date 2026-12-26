"""
core/models/citizenship/stakeholders.py

Stakeholder model, RACI assignments, DC mapping & DC-DOM edges.
Also provides get_data_roles_from_taxonomy() and the DataCitizenshipRole alias.
"""
from core.timeutil import utcnow

from sqlalchemy import (
    Column, Integer, String, Text, Float, DateTime,
    ForeignKey, UniqueConstraint, Boolean,
)
from sqlalchemy.orm import relationship
from packages.core.models.base import Base

from core.constants import RACI_VALUES  # noqa: F401 — re-exported for legacy imports


def get_data_roles_from_taxonomy(db_session) -> list:
    """
    Return deduplicated, sorted list of stakeholder roles from S9 of the DOM taxonomy.
    Each S9 item_text has the form "Role Name - context description"; we extract the
    part before the first dash/em-dash separator.
    Falls back to a minimal default list if the taxonomy is empty.
    """
    import re as _re
    from sqlalchemy import text as sa_text
    rows = db_session.execute(sa_text("""
        SELECT DISTINCT dsi.item_text
        FROM dom_section_items dsi
        JOIN dom_sections ds ON dsi.section_id = ds.id
        WHERE ds.section_number = 9
    """)).fetchall()

    roles = set()
    for (item_text,) in rows:
        part = _re.split(r'\s[-\u2014]{1,2}\s', item_text)[0].strip()
        if part:
            roles.add(part)

    if not roles:
        return ["Chief Data Officer", "Data Owner", "Data Steward",
                "Data Engineer", "Data Architect", "Data Scientist", "Other"]

    return sorted(roles)


class Stakeholder(Base):
    """
    Unified stakeholder model — merges DataCitizenshipRole (manual/AI matrix)
    and OrgUnit(type='person') (signal extraction) into a single canonical record.

    A stakeholder is any named individual with a data-governance role in the
    Data Operating Model — Data Owner, Steward, CDO, etc.

    Sources:
        manual      — added directly in the UI
        ai          — extracted from document signals (replaces OrgUnit/person)
        excel       — imported from an Excel/CSV file
        ldap        — synced from Active Directory / LDAP
        api         — pushed by an external HR / SIRH system

    RACI assignments are stored in CitizenshipRaci (stakeholder × DC node).
    Signal evidence is tracked in SignalStakeholderLink.
    """
    __tablename__ = "stakeholders"

    id           = Column(Integer, primary_key=True, autoincrement=True)
    project_id   = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)

    # ── Identity ────────────────────────────────────────────────────────────
    full_name    = Column(String(200), nullable=False)
    job_title    = Column(String(200), nullable=True)
    data_role    = Column(String(100), nullable=False, default="Other")

    # ── Organisation ────────────────────────────────────────────────────────
    department       = Column(String(200), nullable=True)
    parent_dept      = Column(String(200), nullable=True)
    org_unit_id      = Column(Integer, ForeignKey("org_units.id"), nullable=True)
    org_path         = Column(Text, nullable=True)

    # ── Contact ─────────────────────────────────────────────────────────────
    email        = Column(String(320), nullable=True)
    phone        = Column(String(50),  nullable=True)
    linkedin_url = Column(String(500), nullable=True)

    # ── Provenance ──────────────────────────────────────────────────────────
    source       = Column(String(20), default="manual")
    external_id  = Column(String(200), nullable=True)
    confidence   = Column(Float, default=1.0)

    # ── Status ──────────────────────────────────────────────────────────────
    status       = Column(String(20), default="active")
    notes        = Column(Text, nullable=True)
    sort_order   = Column(Integer, default=0)

    # ── Audit ───────────────────────────────────────────────────────────────
    tenant_id    = Column(String(50), default="default")
    created_at   = Column(DateTime, default=utcnow)
    updated_at   = Column(DateTime, default=utcnow, onupdate=utcnow)
    created_by   = Column(Integer, ForeignKey("users.id"), nullable=True)

    # ── Relationships ────────────────────────────────────────────────────────
    raci_entries  = relationship("CitizenshipRaci", back_populates="stakeholder",
                                 cascade="all, delete-orphan")
    signal_links  = relationship("SignalStakeholderLink", back_populates="stakeholder",
                                 cascade="all, delete-orphan")
    org_unit      = relationship("OrgUnit", foreign_keys=[org_unit_id])

    def __repr__(self):
        return f"<Stakeholder {self.full_name} [{self.data_role}] src={self.source} project={self.project_id}>"


# Backward-compat alias
DataCitizenshipRole = Stakeholder


class CitizenshipRaci(Base):
    """
    Junction table: one row per (stakeholder × DC node) RACI assignment.
    dc_node_id references dom_nodes.id (any level: L1/L2/L3).
    raci_value: R / A / C / I / — (em-dash = not involved)
    """
    __tablename__ = "citizenship_raci"

    id             = Column(Integer, primary_key=True, autoincrement=True)
    stakeholder_id = Column(Integer, ForeignKey("stakeholders.id",
                            ondelete="CASCADE"), nullable=False)
    dc_node_id     = Column(String(50), ForeignKey("dom_nodes.id"), nullable=False)
    raci_value     = Column(String(1), nullable=False, default="—")

    stakeholder = relationship("Stakeholder", back_populates="raci_entries")
    dc_node     = relationship("DOMNode")

    __table_args__ = (
        __import__('sqlalchemy').UniqueConstraint("stakeholder_id", "dc_node_id"),
    )

    def __repr__(self):
        return f"<CitizenshipRaci stakeholder={self.stakeholder_id} dc={self.dc_node_id} {self.raci_value}>"


class DCMapping(Base):
    """
    Maps a project DC (ProjectNode, level=data_capability) or a BU
    (ProjectNode, level=business_unit) DC to a canonical DOM DomNode DC.

    coverage:  full / partial / none
    source:    manual / ai / owl_s13
    status:    proposed / validated / rejected
    """
    __tablename__ = "dc_mappings"

    id            = Column(Integer, primary_key=True, autoincrement=True)
    project_id    = Column(Integer, ForeignKey("projects.id"), nullable=False)
    project_node_id = Column(Integer, ForeignKey("project_nodes.id"), nullable=True)
    ou_name        = Column(String(500), nullable=False)
    osu_name       = Column(String(200), nullable=True)
    dom_dc_id     = Column(String(20), ForeignKey("dom_nodes.id"), nullable=False)
    # The native capability this row maps (m102). Many-to-many: one native, several anchors;
    # one anchor, several natives. A native without anchor simply has no mapping row.
    native_id     = Column(Integer, ForeignKey("dc_natives.id", ondelete="SET NULL"), nullable=True, index=True)
    coverage      = Column(String(20), default="partial")
    # m121 (V75-2): which part of the anchor the native covers (free text, not a weight), and which of the four
    # components it covers — coverage share = 25 % per covered component; NULL = unknown, to review
    perimeter      = Column(Text, nullable=True)
    covers_people  = Column(Boolean, nullable=True, default=True)
    covers_process = Column(Boolean, nullable=True, default=True)
    covers_system  = Column(Boolean, nullable=True, default=True)
    covers_data    = Column(Boolean, nullable=True, default=True)
    source        = Column(String(20), default="manual")
    confidence    = Column(String(10), nullable=True)
    notes         = Column(Text, nullable=True)
    status        = Column(String(20), default="proposed")
    tenant_id     = Column(String(50), default="default")
    created_at    = Column(DateTime, default=utcnow)
    updated_at    = Column(DateTime, default=utcnow, onupdate=utcnow)
    created_by    = Column(Integer, ForeignKey("users.id"), nullable=True)

    project      = relationship("Project")
    project_node = relationship("ProjectNode", foreign_keys=[project_node_id])
    dom_dc       = relationship("DOMNode", foreign_keys=[dom_dc_id])

    def __repr__(self):
        return f"<DCMapping {self.ou_name} → {self.dom_dc_id} ({self.coverage})>"


class DCDOMEdge(Base):
    """
    Directed dependency edge between two DOM Data Capabilities.
    Extracted from S13 narrative via AI, validated by analyst.

    relation_type: feeds / depends_on / conditions / substitutes / improves
    weight: 1-5 (propagation strength — analyst-assigned)
    """
    __tablename__ = "dc_dom_edges"

    id              = Column(Integer, primary_key=True, autoincrement=True)
    source_dc_id    = Column(String(20), ForeignKey("dom_nodes.id"), nullable=False)
    target_dc_id    = Column(String(20), ForeignKey("dom_nodes.id"), nullable=False)
    relation_type   = Column(String(30), default="depends_on")
    weight          = Column(Integer, default=3)
    # The 1-to-5 "min_cmmi_source" column added by m054 is no longer mapped: DOM has no such scale.
    direction       = Column(String(20), default="unidirectional")
    source_section  = Column(String(10), default="S13")
    excerpt         = Column(Text, nullable=True)
    status          = Column(String(20), default="proposed")
    notes           = Column(Text, nullable=True)
    tenant_id       = Column(String(50), default="default")
    created_at      = Column(DateTime, default=utcnow)
    updated_at      = Column(DateTime, default=utcnow, onupdate=utcnow)

    source_dc = relationship("DOMNode", foreign_keys=[source_dc_id])
    target_dc = relationship("DOMNode", foreign_keys=[target_dc_id])

    __table_args__ = (
        UniqueConstraint("source_dc_id", "target_dc_id", "relation_type", name="uq_dc_dom_edge"),
    )

    def __repr__(self):
        return f"<DCDOMEdge {self.source_dc_id} -{self.relation_type}→ {self.target_dc_id}>"


class SignalStakeholderLink(Base):
    """
    Links a validated Signal (ppsd_dimension='people') to a Stakeholder —
    created automatically during AI extraction or manually by an analyst.
    """
    __tablename__ = "signal_stakeholder_links"

    id             = Column(Integer, primary_key=True, autoincrement=True)
    project_id     = Column(Integer, ForeignKey("projects.id"),    nullable=False, index=True)
    signal_id      = Column(Integer, ForeignKey("signals.id"),     nullable=False, index=True)
    stakeholder_id = Column(Integer, ForeignKey("stakeholders.id"), nullable=False, index=True)

    inferred_role = Column(String(100), nullable=True)
    confidence    = Column(Float, default=0.8)
    source        = Column(String(20), default="ai_extracted")

    tenant_id    = Column(String(50), default="default")
    created_at   = Column(DateTime, default=utcnow)

    project     = relationship("Project")
    signal      = relationship("Signal",      foreign_keys=[signal_id])
    stakeholder = relationship("Stakeholder", foreign_keys=[stakeholder_id],
                               back_populates="signal_links")

    __table_args__ = (
        UniqueConstraint("signal_id", "stakeholder_id", name="uq_signal_stakeholder"),
    )

    def __repr__(self):
        return (
            f"<SignalStakeholderLink signal={self.signal_id} "
            f"→ stakeholder={self.stakeholder_id} role={self.inferred_role}>"
        )
