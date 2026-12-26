"""
core.journal — the arrival journal (V75-1, SPEC-arrival-journal-and-replay §4).

One write helper, ``record``: it adds an ``ingestion_events`` row inside the caller's transaction, so the event
exists if and only if the action it describes is committed. It never blocks ingestion: a failure to write is
logged and the caller carries on. The journal is append-only — this module offers no update and no delete.
"""
import json
import logging
import uuid
from email.utils import parsedate_to_datetime
from typing import Optional

logger = logging.getLogger("strada.journal")

EVENTS = ("received", "parsed", "set_aside", "reparsed", "superseded", "deleted")
CHANNELS = (
    "upload", "zip", "excel_import", "api", "archive", "clone",
    "email_imap", "email_webhook", "email_gmail", "email_outlook",
    "ticket_jira", "ticket_servicenow", "ticket_ado", "ticket_azure", "ticket_generic",
    "unknown", "email_unknown",
)


def new_batch_key() -> str:
    """A key grouping the events of one import (one zip, one upload request, one mailbox fetch)."""
    return uuid.uuid4().hex[:16]


def mail_written_at(date_header: str) -> Optional[str]:
    """'YYYY-MM-DD HH:MM' (UTC offset dropped, local time of the sender) from an RFC 2822 Date header."""
    try:
        return parsedate_to_datetime(date_header).strftime("%Y-%m-%d %H:%M") if date_header else None
    except (TypeError, ValueError, IndexError):
        return None


def record(db, project_id: int, event: str, *, document_id: Optional[int] = None, channel: Optional[str] = None,
           source_ref: Optional[str] = None, content_hash: Optional[str] = None, written_at: Optional[str] = None,
           batch_key: Optional[str] = None, actor_id: Optional[int] = None, detail: Optional[dict] = None) -> bool:
    """Add one journal event in the caller's transaction. Returns False (and logs) when it could not be written."""
    if event not in EVENTS:
        logger.warning("journal: unknown event %r ignored", event)
        return False
    if channel is not None and channel not in CHANNELS:
        logger.warning("journal: unknown channel %r recorded as 'unknown'", channel)
        channel = "unknown"
    from core.models import IngestionEvent
    row = IngestionEvent(
        project_id=project_id, document_id=document_id, event=event, channel=channel,
        source_ref=(source_ref or None) and str(source_ref)[:300], content_hash=content_hash,
        written_at=(written_at or None) and str(written_at)[:20], batch_key=batch_key,
        actor_id=actor_id or None, detail=json.dumps(detail, default=str) if detail else None,
    )
    try:
        with db.begin_nested():            # a failed insert rolls back to here, not the caller's work
            db.add(row)
    except Exception as exc:               # never in the way of an ingestion
        logger.warning("journal: %s event for project %s, document %s not written: %s",
                       event, project_id, document_id, exc)
        return False
    return True
