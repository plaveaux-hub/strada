"""Pydantic v2 request schemas for packages/email_ingestion/api/v1.py."""
from typing import Optional, List
from pydantic import BaseModel, Field


class SystemConfigUpdate(BaseModel):
    connector_type: str = "imap"
    imap_host: str = ""
    imap_port: int = Field(993, ge=1, le=65535)
    imap_user: str = ""
    imap_password: str = ""
    imap_folder: str = "INBOX"
    poll_schedule_minutes: int = Field(15, ge=1, le=1440)
    max_attachment_mb: int = Field(25, ge=1, le=500)
    allowed_filetypes: Optional[List[str]] = None


class ProjectConfigUpsert(BaseModel):
    routing_mode: str = "all"
    subject_prefix: str = ""
    allowed_senders: List[str] = []
    blocked_senders: List[str] = []
    allowed_filetypes: List[str] = []
    store_attachments: bool = True
    store_email_body: bool = False
    store_thread: bool = False
    extract_metadata: bool = True
    ai_analysis: bool = False
    notify_ingest: bool = True
    digest: str = "none"


class PermissionSet(BaseModel):
    user_id: int
    can_view_log: bool = True
    can_trigger_run: bool = False
    can_configure: bool = False
