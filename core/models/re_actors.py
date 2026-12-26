"""Realization actors: the people who carry a Realization (PM, architect, business owner, sponsor).

A person is a Stakeholder (the project's registry of named individuals, with or without a STRADA
account) or, optionally, a STRADA user. Several people may hold a role; one is the primary holder.
"""
from core.timeutil import utcnow

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import relationship

from packages.core.models.base import Base

RE_ACTOR_ROLES = ("project_manager", "architect", "business_owner", "sponsor")
RE_ACTOR_PARTY_TYPES = ("stakeholder", "user")
RE_ACTOR_SOURCES = ("manual", "ai_proposal", "legacy")


class RealizationActor(Base):
    __tablename__ = "re_actors"

    id             = Column(Integer, primary_key=True, autoincrement=True)
    project_id     = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    re_node_id     = Column(Integer, ForeignKey("project_nodes.id"), nullable=False, index=True)
    role           = Column(String(20), nullable=False)          # RE_ACTOR_ROLES
    party_type     = Column(String(12), nullable=False)          # RE_ACTOR_PARTY_TYPES
    stakeholder_id = Column(Integer, ForeignKey("stakeholders.id"), nullable=True, index=True)
    user_id        = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    is_primary     = Column(Boolean, nullable=False, default=False)
    source         = Column(String(12), nullable=False, default="manual")   # RE_ACTOR_SOURCES
    created_by     = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at     = Column(DateTime, default=utcnow)

    stakeholder = relationship("Stakeholder", foreign_keys=[stakeholder_id])
    user        = relationship("User", foreign_keys=[user_id])
