"""
core/models/citizenship/collaboration.py

Inter-analyst collaboration: ProjectNotification and WorkAnnotation.
"""
from core.timeutil import utcnow

from sqlalchemy import (
    Column, Integer, String, Text, DateTime,
    ForeignKey, Boolean, Float, Index,
)
from core.crypto_store import EncryptedText
from sqlalchemy.orm import relationship
from packages.core.models.base import Base


PROJECT_NOTIFICATION_TYPES = (
    "dc_assigned",
    "dc_modified",
    "signal_created",
    "member_added",
)


class ProjectNotification(Base):
    """
    Inter-analyst notification for project events.
    Created automatically by services during collaborative actions.
    """
    __tablename__ = "project_notifications"

    id           = Column(Integer, primary_key=True, autoincrement=True)
    project_id   = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    recipient_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    sender_id    = Column(Integer, ForeignKey("users.id"), nullable=True)
    type         = Column(String(50), nullable=False)
    object_type  = Column(String(50), nullable=True)
    object_id    = Column(String(100), nullable=True)
    message      = Column(Text, nullable=True)
    read_at      = Column(DateTime, nullable=True)
    created_at   = Column(DateTime, default=utcnow)
    tenant_id    = Column(String(50), default="default")

    project   = relationship("Project")
    recipient = relationship("User", foreign_keys=[recipient_id])
    sender    = relationship("User", foreign_keys=[sender_id])

    @property
    def is_read(self) -> bool:
        return self.read_at is not None

    def __repr__(self):
        return f"<ProjectNotification {self.type} → user={self.recipient_id} project={self.project_id}>"


ANNOTATION_TYPES = ("note", "question", "message")


class WorkAnnotation(Base):
    """
    Annotation or inter-user message attached to any STRADA business object.

    object_type  : signal | edge | dc_anchor | re_staging | document | …
    object_id    : string PK / anchor id of the target object
    annotation_type : note | question | message
    body         : free text; may contain @username mentions
    parent_id    : NULL = root of a thread; non-null = reply to that root
    resolved     : True when the thread is closed (root only — replies inherit)
    """
    __tablename__ = "work_annotations"

    id              = Column(Integer,     primary_key=True, autoincrement=True)
    project_id      = Column(Integer,     ForeignKey("projects.id"),         nullable=False, index=True)
    object_type     = Column(String(50),  nullable=False)
    object_id       = Column(String(100), nullable=False)
    object_label    = Column(Text,        nullable=True)
    annotation_type = Column(String(20),  nullable=False, default="note")
    body            = Column(Text,        nullable=False)
    author_id       = Column(Integer,     ForeignKey("users.id"),            nullable=False)
    parent_id       = Column(Integer,     ForeignKey("work_annotations.id"), nullable=True, index=True)
    resolved        = Column(Boolean,     nullable=False, default=False)
    resolved_by     = Column(Integer,     ForeignKey("users.id"),            nullable=True)
    resolved_at     = Column(DateTime,    nullable=True)
    created_at      = Column(DateTime,    default=utcnow)
    updated_at      = Column(DateTime,    default=utcnow, onupdate=utcnow)
    tenant_id       = Column(String(50),  default="default")

    # ── LLM Enrichment Layer (WP-A) ──────────────────────────────────────────
    llm_eligible    = Column(Boolean,     nullable=False, default=False)
    llm_role        = Column(String(20),  nullable=True)
    llm_weight      = Column(Float,       nullable=True)

    # Catalogue drift (m073) — set when the annotated object is modified
    stale        = Column(Boolean,  default=False)
    stale_since  = Column(DateTime, nullable=True)

    project  = relationship("Project")
    author   = relationship("User",           foreign_keys=[author_id])
    resolver = relationship("User",           foreign_keys=[resolved_by])
    parent   = relationship("WorkAnnotation", foreign_keys=[parent_id],
                            remote_side="WorkAnnotation.id")
    replies  = relationship("WorkAnnotation", foreign_keys=[parent_id],
                            back_populates="parent", order_by="WorkAnnotation.created_at")

    __table_args__ = (
        Index("ix_work_annotations_object", "object_type", "object_id"),
    )

    @property
    def is_root(self) -> bool:
        return self.parent_id is None

    def __repr__(self):
        return f"<WorkAnnotation {self.annotation_type} obj={self.object_type}:{self.object_id}>"


# ── Option D: Notification channels (m074) ───────────────────────────────────

class ProjectWebhookConfig(Base):
    """Per-project webhook endpoint for outbound notifications."""
    __tablename__ = "project_webhook_configs"

    id            = Column(Integer, primary_key=True)
    project_id    = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    name          = Column(String(100), nullable=False)
    url           = Column(String(500), nullable=False)
    secret        = Column(EncryptedText, nullable=True)  # HMAC signing key
    platform      = Column(String(20), default="generic")  # slack | teams | generic
    events        = Column(Text, default="[]")           # JSON list of event types
    enabled       = Column(Boolean, default=True)
    created_at    = Column(DateTime, default=utcnow)
    last_fired_at = Column(DateTime, nullable=True)
    last_status   = Column(String(20), nullable=True)    # ok | error | timeout

    project = relationship("Project")


class WebhookDeliveryLog(Base):
    """Delivery attempt log for webhook calls."""
    __tablename__ = "webhook_delivery_log"

    id           = Column(Integer, primary_key=True)
    webhook_id   = Column(Integer, ForeignKey("project_webhook_configs.id"),
                          nullable=False, index=True)
    event_type   = Column(String(50), nullable=False)
    payload_hash = Column(String(64), nullable=True)
    http_status  = Column(Integer, nullable=True)
    attempt      = Column(Integer, default=1)
    success      = Column(Boolean, default=False)
    fired_at     = Column(DateTime, default=utcnow)
    error_msg    = Column(String(500), nullable=True)

    webhook = relationship("ProjectWebhookConfig")
