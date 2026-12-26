"""
ingestion_service — core email ingestion pipeline.

Pipeline per email:
  raw bytes → parse → filter → store body → store attachments → write log

run_all_enabled_projects()  — called by scheduler: runs every enabled project
run_project()               — runs one project
process_raw_email()         — processes one raw RFC 2822 message
"""
from core.timeutil import utcnow
import json
import logging
from dataclasses import dataclass, field
from typing import Optional

from sqlalchemy.orm import Session

from packages.email_ingestion.models import EmailIngestionLog
from packages.email_ingestion.services import config_service
from packages.email_ingestion.services.parser import email_parser
from packages.email_ingestion.services.connector import imap_connector

logger = logging.getLogger("strada.email_ingestion")

READ_INSIDE_EML = ("txt", "md", "csv", "pdf", "docx")    # attachments core/pipeline/eml_service reads as pages


@dataclass
class IngestionResult:
    project_id:     int
    emails_fetched: int  = 0
    emails_stored:  int  = 0
    emails_partial: int  = 0
    emails_skipped: int  = 0
    emails_error:   int  = 0
    log_ids:        list = field(default_factory=list)
    errors:         list = field(default_factory=list)


# ══════════════════════════════════════════════════════════════════════════════
# Scheduler entry point
# ══════════════════════════════════════════════════════════════════════════════

def run_all_enabled_projects(db: Session) -> list[IngestionResult]:
    """
    Called by the background scheduler: one fetch of the mailbox, each e-mail offered to every enabled project
    (each keeps it or not by its own routing rules). Only IMAP is polled here; webhook/OAuth are event-driven.
    """
    sys_cfg = config_service.get_system_config(db)
    if sys_cfg.connector_type != "imap":
        logger.debug("Connector '%s' is not polled — skipping scheduled run",
                     sys_cfg.connector_type)
        return []
    return list(_poll(db, sys_cfg, None).values())


# ══════════════════════════════════════════════════════════════════════════════
# Per-project entry point
# ══════════════════════════════════════════════════════════════════════════════

def run_project(
    db: Session,
    project_id: int,
    upload_dir: Optional[str] = None,
) -> IngestionResult:
    """Run the ingestion now for one project (the "run" button). The mailbox is shared by the installation and an
    e-mail is marked as read when fetched, so the fetch is dispatched to every enabled project — fetching for this
    project alone would take the e-mails of the others (15 Dec 2026). Returns this project's result. Files go to
    the project's document folder unless ``upload_dir`` is given (then ``{upload_dir}/{project_id}``)."""
    sys_cfg = config_service.get_system_config(db)
    if not sys_cfg.is_project_enabled(project_id):
        logger.debug("Project %d: not enabled in system config", project_id)
        return IngestionResult(project_id=project_id)
    return _poll(db, sys_cfg, upload_dir, wanted=project_id).get(project_id) or IngestionResult(project_id=project_id)


def _poll(db: Session, sys_cfg, upload_dir: Optional[str], wanted: Optional[int] = None) -> dict:
    """{project id: IngestionResult}: one fetch, each e-mail processed for every enabled project with a config."""
    targets = []
    for pid in sys_cfg.enabled_project_ids_list:
        proj_cfg = config_service.get_project_config(db, pid)
        if proj_cfg is None:
            logger.debug("Project %d: no project config found", pid)
        else:
            targets.append(proj_cfg)
    if wanted is not None and wanted not in [c.project_id for c in targets]:
        logger.debug("Project %d: no project config found", wanted)
        return {}
    results = {c.project_id: IngestionResult(project_id=c.project_id) for c in targets}
    if not targets:
        return results
    try:
        raw_emails = _fetch_raw(sys_cfg)
    except Exception as exc:
        logger.error("Email ingestion: connector error — %s", exc)
        for r in results.values():
            r.errors.append(str(exc))
        return results
    from core.journal import new_batch_key
    batch = new_batch_key()                    # one mailbox fetch
    for proj_cfg in targets:
        _process_for_project(db, sys_cfg, proj_cfg, raw_emails, upload_dir, batch, results[proj_cfg.project_id])
    return results


def _process_for_project(db: Session, sys_cfg, proj_cfg, raw_emails: list, upload_dir, batch, result) -> None:
    project_id = proj_cfg.project_id
    result.emails_fetched = len(raw_emails)
    for raw in raw_emails:
        try:
            entry = process_raw_email(db, sys_cfg, proj_cfg, raw, upload_dir, batch_key=batch)
            result.log_ids.append(entry.id)
            if entry.status == "stored":
                result.emails_stored  += 1
            elif entry.status == "partial":
                result.emails_partial += 1
            elif entry.status == "skipped":
                result.emails_skipped += 1
            else:
                result.emails_error   += 1
        except Exception as exc:
            db.rollback()                      # a failed flush must not poison the e-mails that follow
            logger.exception("Project %d: unhandled error processing email", project_id)
            result.emails_error += 1
            result.errors.append(str(exc))
    config_service.mark_poll_timestamp(db, project_id)


def _ingestion_user_id(db: Session, project_id: int) -> Optional[int]:
    """The user a received e-mail is recorded as uploaded by: a project admin, else a STRADA admin, else any active
    user. ``uploaded_by`` is a required link to a user; the former value 0 (no such user) failed every e-mail."""
    from core.models import ProjectMember, User
    row = (db.query(ProjectMember.user_id).join(User, User.id == ProjectMember.user_id)
           .filter(ProjectMember.project_id == project_id, ProjectMember.role == "admin", User.active == True)  # noqa: E712
           .order_by(ProjectMember.user_id).first())
    if row is None:
        row = (db.query(User.id).filter(User.role == "admin", User.active == True)  # noqa: E712
               .order_by(User.id).first())
    if row is None:
        row = db.query(User.id).filter(User.active == True).order_by(User.id).first()  # noqa: E712
    return row[0] if row else None


# ══════════════════════════════════════════════════════════════════════════════
# Per-email pipeline
# ══════════════════════════════════════════════════════════════════════════════

def process_raw_email(
    db:         Session,
    sys_cfg,
    proj_cfg,
    raw_bytes:  bytes,
    upload_dir: Optional[str] = None,
    batch_key:  Optional[str] = None,
) -> EmailIngestionLog:
    """
    Full pipeline for one raw email.
    sys_cfg  = EmailIngestionSystemConfig  (global limits)
    proj_cfg = EmailIngestionProjectConfig (routing, storage prefs)
    """
    from packages.documents.services import document_service

    # 1. Parse
    try:
        parsed = email_parser.parse(raw_bytes)
    except Exception as exc:
        return _write_log(db, proj_cfg.project_id, None,
                          status="error", status_detail=f"Parse error: {exc}")

    # 2. Routing filter (uses project-level routing config)
    allowed, reason = email_parser.is_allowed(parsed, proj_cfg)
    if not allowed:
        logger.info("Project %d: skipped <%s> — %s",
                    proj_cfg.project_id, parsed.message_id, reason)
        return _write_log(db, proj_cfg.project_id, parsed,
                          status="skipped", status_detail=reason)

    document_ids: list = []
    errors:       list = []
    uploader = _ingestion_user_id(db, proj_cfg.project_id)
    from core import journal
    channel = f"email_{(getattr(sys_cfg, 'connector_type', None) or 'imap').lower()}"
    written = journal.mail_written_at(parsed.date_str)

    def _journal(doc, ref):
        journal.record(db, proj_cfg.project_id, "received", document_id=doc.id, channel=channel, source_ref=ref,
                       content_hash=doc.file_hash, written_at=written, batch_key=batch_key)

    # 3. The message itself, stored as an .eml and queued like a dropped file (15 Dec 2026): the .eml path reads
    #    the headers (dating, thread, automatic messages, quoted history) and the attachments it can read (text,
    #    PDF, Word) as pages of the same document. It used to be a bare .txt body never parsed.
    import hashlib
    from core.models import ProjectDocument
    from packages.documents.services import ingestion_queue
    queued: list = []

    def _store(filename: str, content: bytes, title: str, document_type: str, description: str, ref: str):
        digest = hashlib.sha256(content).hexdigest()
        if db.query(ProjectDocument.id).filter(ProjectDocument.project_id == proj_cfg.project_id,
                                               ProjectDocument.file_hash == digest).first():
            return None                                   # already in the project (polled again, or dropped)
        doc, path, _dup = document_service.create_document(
            db, project_id=proj_cfg.project_id, uploaded_by=uploader, filename=filename, content=content,
            title=title, document_type=document_type, description=description, upload_dir=upload_dir)
        ingestion_queue.enqueue(db, doc, path)
        document_ids.append(doc.id)
        queued.append(doc)
        _journal(doc, ref)
        return doc

    if proj_cfg.store_email_body:
        try:
            _store(_safe_filename(parsed.subject or "email") + ".eml", raw_bytes, parsed.subject or "(no subject)",
                   "other", f"[Email] From: {parsed.sender} | Date: {parsed.date_str} | Message-ID: {parsed.message_id}",
                   parsed.message_id)
        except Exception as exc:
            db.rollback()
            logger.warning("Project %d: failed to store email — %s", proj_cfg.project_id, exc)
            errors.append(f"email: {exc}")

    # 4. Attachments the .eml does not read (spreadsheets, slides…) become documents of their own
    if proj_cfg.store_attachments and parsed.attachments:
        effective_types = proj_cfg.effective_filetypes(sys_cfg)
        max_bytes       = proj_cfg.effective_max_mb(sys_cfg) * 1024 * 1024

        for att in parsed.attachments:
            if effective_types and att.extension not in effective_types:
                continue
            if proj_cfg.store_email_body and att.extension in READ_INSIDE_EML:
                continue                                  # already a page of the .eml
            if att.size_bytes > max_bytes:
                errors.append(f"attachment '{att.filename}' exceeds size limit")
                continue
            try:
                _store(att.filename, att.content, att.filename, _guess_doc_type(att.extension),
                       f"[Email attachment] From: {parsed.sender} | Subject: {parsed.subject} | Date: {parsed.date_str}",
                       f"{parsed.message_id or ''}#{att.filename}")
            except Exception as exc:
                db.rollback()
                logger.warning("Project %d: failed to store attachment '%s' — %s",
                               proj_cfg.project_id, att.filename, exc)
                errors.append(f"attachment '{att.filename}': {exc}")

    # 5. Final status
    if errors and document_ids:
        status, detail = "partial", "; ".join(errors)
    elif errors:
        status, detail = "error",   "; ".join(errors)
    elif not document_ids and (proj_cfg.store_email_body or parsed.attachments):
        status, detail = "skipped", "already in the project"
    else:
        status, detail = "stored",  None

    entry = _write_log(
        db, proj_cfg.project_id, parsed,
        status=status, status_detail=detail,
        document_ids=document_ids,
        attachment_count=len(parsed.attachments),
    )                                                     # commits: the queued documents now exist
    if queued:
        ingestion_queue.start(db, [(d.id, d.ingest_key) for d in queued])
    return entry


# ══════════════════════════════════════════════════════════════════════════════
# Internal helpers
# ══════════════════════════════════════════════════════════════════════════════

def _fetch_raw(sys_cfg) -> list:
    ct = sys_cfg.connector_type or "imap"
    if ct == "imap":
        return imap_connector.fetch_unseen(sys_cfg)
    logger.debug("Connector '%s' is event-driven — nothing to poll", ct)
    return []


def _write_log(
    db: Session,
    project_id: int,
    parsed: Optional[object],
    *,
    status:           str,
    status_detail:    Optional[str] = None,
    document_ids:     list = None,
    attachment_count: int  = 0,
) -> EmailIngestionLog:
    entry = EmailIngestionLog(
        project_id       = project_id,
        message_id       = getattr(parsed, "message_id",    None),
        thread_id        = getattr(parsed, "in_reply_to",   None),
        received_at      = utcnow(),
        subject          = getattr(parsed, "subject",       None),
        sender           = getattr(parsed, "sender",        None),
        sender_name      = getattr(parsed, "sender_name",   None),
        recipients_to    = json.dumps(getattr(parsed, "recipients_to", [])),
        recipients_cc    = json.dumps(getattr(parsed, "recipients_cc", [])),
        body_text        = getattr(parsed, "body_text",     None),
        body_html        = None,
        status           = status,
        status_detail    = status_detail,
        attachment_count = attachment_count,
        document_ids     = json.dumps(document_ids or []),
    )
    db.add(entry)
    db.commit()
    db.refresh(entry)
    return entry


def _safe_filename(subject: str) -> str:
    return ("".join(c if c.isalnum() or c in " -_" else "_"
                    for c in subject).strip()[:60] or "email")


def _build_body_content(parsed, *, include_thread: bool = False) -> bytes:
    lines = [
        f"From: {parsed.sender}",
        f"To: {', '.join(parsed.recipients_to)}",
    ]
    if parsed.recipients_cc:
        lines.append(f"Cc: {', '.join(parsed.recipients_cc)}")
    lines += [
        f"Date: {parsed.date_str}",
        f"Subject: {parsed.subject}",
        "",
        "─" * 60,
        "",
        parsed.body_text or "(no plain-text body)",
    ]
    return "\n".join(lines).encode("utf-8")


def _guess_doc_type(extension: str) -> str:
    return {
        "pdf": "report", "docx": "report", "doc": "report",
        "xlsx": "data",  "xls": "data",    "csv": "data",
        "pptx": "presentation", "ppt": "presentation",
    }.get(extension.lower(), "other")
