"""
ORM models for the email_ingestion package.

EmailIngestionSystemConfig   — singleton: connector credentials, schedule, global limits
EmailIngestionProjectConfig  — per-project: routing rules, storage prefs, notifications
EmailIngestionPermission     — per-user/project: view_log, trigger_run, configure
EmailIngestionLog            — immutable audit trail (one row per processed email)
"""
from core.timeutil import utcnow
import json
from core.ai_json import safe_json_field
from datetime import datetime
from sqlalchemy import Column, Integer, String, Text, Boolean, DateTime, ForeignKey
from core.crypto_store import EncryptedText
from sqlalchemy.orm import relationship
from core.database import Base


# ── System config (singleton, id=1) ──────────────────────────────────────────

class EmailIngestionSystemConfig(Base):
    __tablename__ = "email_ingestion_system_config"

    id                    = Column(Integer, primary_key=True, default=1)
    connector_type        = Column(String(20),  nullable=False, default="imap")
    imap_host             = Column(String(300))
    imap_port             = Column(Integer,  default=993)
    imap_user             = Column(String(300))
    imap_password         = Column(EncryptedText)
    imap_folder           = Column(String(200), default="INBOX")
    gmail_connected       = Column(Boolean,  default=False)
    gmail_account         = Column(String(300))
    gmail_token           = Column(EncryptedText)
    outlook_connected     = Column(Boolean,  default=False)
    outlook_account       = Column(String(300))
    outlook_token         = Column(EncryptedText)
    webhook_secret        = Column(EncryptedText)
    poll_schedule_minutes = Column(Integer,  default=15)
    max_attachment_mb     = Column(Integer,  default=25)
    allowed_filetypes     = Column(Text, default='["pdf","docx","xlsx","pptx","txt","csv"]')
    enabled_project_ids   = Column(Text, default="[]")
    last_saved            = Column(DateTime)

    @property
    def allowed_filetypes_list(self):
        return safe_json_field(self.allowed_filetypes, default=["pdf","docx","xlsx","pptx","txt","csv"], expect_type=list)

    @property
    def enabled_project_ids_list(self):
        return safe_json_field(self.enabled_project_ids, default=[], expect_type=list)

    def is_project_enabled(self, project_id: int) -> bool:
        return project_id in self.enabled_project_ids_list

    def to_dict(self):
        return {
            "connector_type":        self.connector_type,
            "imap_host":             self.imap_host,
            "imap_port":             self.imap_port,
            "imap_user":             self.imap_user,
            "imap_folder":           self.imap_folder,
            "gmail_connected":       self.gmail_connected,
            "gmail_account":         self.gmail_account,
            "outlook_connected":     self.outlook_connected,
            "outlook_account":       self.outlook_account,
            "poll_schedule_minutes": self.poll_schedule_minutes,
            "max_attachment_mb":     self.max_attachment_mb,
            "allowed_filetypes":     self.allowed_filetypes_list,
            "enabled_project_ids":   self.enabled_project_ids_list,
            "last_saved":            self.last_saved.isoformat() if self.last_saved else None,
        }


# ── Project config (one row per project) ─────────────────────────────────────

class EmailIngestionProjectConfig(Base):
    __tablename__ = "email_ingestion_project_config"

    project_id        = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    routing_mode      = Column(String(30),  default="all")
    subject_prefix    = Column(String(100))
    allowed_senders   = Column(Text, default="[]")
    blocked_senders   = Column(Text, default="[]")
    allowed_filetypes = Column(Text, default="[]")   # empty → use system defaults
    store_attachments = Column(Boolean, default=True)
    store_email_body  = Column(Boolean, default=False)
    store_thread      = Column(Boolean, default=False)
    extract_metadata  = Column(Boolean, default=True)
    ai_analysis       = Column(Boolean, default=False)
    notify_ingest     = Column(Boolean, default=True)
    digest            = Column(String(10), default="none")
    generated_address = Column(String(300))
    webhook_url       = Column(Text)
    last_saved        = Column(DateTime)
    last_poll_at      = Column(DateTime)

    log_entries = relationship(
        "EmailIngestionLog",
        primaryjoin="EmailIngestionProjectConfig.project_id == EmailIngestionLog.project_id",
        foreign_keys="[EmailIngestionLog.project_id]",
        back_populates="project_config",
        cascade="all, delete-orphan",
        order_by="EmailIngestionLog.received_at.desc()",
    )
    permissions = relationship(
        "EmailIngestionPermission",
        primaryjoin="EmailIngestionProjectConfig.project_id == EmailIngestionPermission.project_id",
        foreign_keys="[EmailIngestionPermission.project_id]",
        cascade="all, delete-orphan",
    )

    @property
    def allowed_senders_list(self):
        return safe_json_field(self.allowed_senders, default=[], expect_type=list)

    @property
    def blocked_senders_list(self):
        return safe_json_field(self.blocked_senders, default=[], expect_type=list)

    @property
    def allowed_filetypes_list(self):
        return safe_json_field(self.allowed_filetypes, default=[], expect_type=list)

    def effective_filetypes(self, system_config) -> list:
        """Return project overrides if set, otherwise system defaults."""
        ft = self.allowed_filetypes_list
        return ft if ft else system_config.allowed_filetypes_list

    def effective_max_mb(self, system_config) -> int:
        return system_config.max_attachment_mb

    def to_dict(self):
        return {
            "project_id":       self.project_id,
            "routing_mode":     self.routing_mode,
            "subject_prefix":   self.subject_prefix,
            "allowed_senders":  self.allowed_senders_list,
            "blocked_senders":  self.blocked_senders_list,
            "allowed_filetypes":self.allowed_filetypes_list,
            "store_attachments":self.store_attachments,
            "store_email_body": self.store_email_body,
            "store_thread":     self.store_thread,
            "extract_metadata": self.extract_metadata,
            "ai_analysis":      self.ai_analysis,
            "notify_ingest":    self.notify_ingest,
            "digest":           self.digest,
            "generated_address":self.generated_address,
            "webhook_url":      self.webhook_url,
            "last_saved":       self.last_saved.isoformat() if self.last_saved else None,
            "last_poll_at":     self.last_poll_at.isoformat() if self.last_poll_at else None,
        }


# ── Permissions (one row per user/project) ────────────────────────────────────

class EmailIngestionPermission(Base):
    __tablename__ = "email_ingestion_permissions"

    project_id      = Column(Integer, ForeignKey("projects.id",  ondelete="CASCADE"), primary_key=True)
    user_id         = Column(Integer, ForeignKey("users.id",     ondelete="CASCADE"), primary_key=True)
    can_view_log    = Column(Boolean, nullable=False, default=True)
    can_trigger_run = Column(Boolean, nullable=False, default=False)
    can_configure   = Column(Boolean, nullable=False, default=False)
    granted_by      = Column(Integer, ForeignKey("users.id"), nullable=True)
    granted_at      = Column(DateTime, default=utcnow)

    user    = relationship("User", foreign_keys=[user_id])
    grantor = relationship("User", foreign_keys=[granted_by])

    def to_dict(self):
        return {
            "project_id":      self.project_id,
            "user_id":         self.user_id,
            "can_view_log":    self.can_view_log,
            "can_trigger_run": self.can_trigger_run,
            "can_configure":   self.can_configure,
            "granted_at":      self.granted_at.isoformat() if self.granted_at else None,
        }


# ── Ingestion log (one row per processed email) ───────────────────────────────

class EmailIngestionLog(Base):
    __tablename__ = "email_ingestion_log"

    id               = Column(Integer, primary_key=True, autoincrement=True)
    project_id       = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"),
                              nullable=False, index=True)
    message_id       = Column(String(500))
    thread_id        = Column(String(500), index=True)
    received_at      = Column(DateTime, nullable=False, default=utcnow, index=True)
    subject          = Column(Text)
    sender           = Column(String(500))
    sender_name      = Column(String(300))
    recipients_to    = Column(Text, default="[]")
    recipients_cc    = Column(Text, default="[]")
    body_text        = Column(Text)
    body_html        = Column(Text)
    status           = Column(String(20), nullable=False, default="pending", index=True)
    status_detail    = Column(Text)
    attachment_count = Column(Integer, default=0)
    document_ids     = Column(Text, default="[]")

    project_config = relationship(
        "EmailIngestionProjectConfig",
        primaryjoin="EmailIngestionLog.project_id == EmailIngestionProjectConfig.project_id",
        foreign_keys=[project_id],
        back_populates="log_entries",
    )

    @property
    def recipients_to_list(self):
        return safe_json_field(self.recipients_to, default=[], expect_type=list)

    @property
    def recipients_cc_list(self):
        return safe_json_field(self.recipients_cc, default=[], expect_type=list)

    @property
    def document_ids_list(self):
        return safe_json_field(self.document_ids, default=[], expect_type=list)

    def to_dict(self):
        return {
            "id":               self.id,
            "project_id":       self.project_id,
            "message_id":       self.message_id,
            "thread_id":        self.thread_id,
            "received_at":      self.received_at.isoformat() if self.received_at else None,
            "subject":          self.subject,
            "sender":           self.sender,
            "sender_name":      self.sender_name,
            "recipients_to":    self.recipients_to_list,
            "recipients_cc":    self.recipients_cc_list,
            "status":           self.status,
            "status_detail":    self.status_detail,
            "attachment_count": self.attachment_count,
            "document_ids":     self.document_ids_list,
        }

# Names re-exported by this package.
__all__ = [
    "json",
    "safe_json_field",
    "datetime",
    "Column",
    "Integer",
    "String",
    "Text",
    "Boolean",
    "DateTime",
    "ForeignKey",
    "relationship",
    "Base",
]
