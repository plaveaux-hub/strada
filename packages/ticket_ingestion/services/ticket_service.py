"""
ticket_service.py — Ticketing entrant P1+P2

Normalises incoming tickets from Jira, ServiceNow, Azure DevOps, or
generic webhook payloads into the ticket_ingestion_log table.

PPSD dimension mapping:
  incident / bug              → system
  data_quality / data_issue   → data
  training / staffing         → people
  process_change / cr         → process

DC matching:
  1. Explicit dc_reference field in payload (tag, custom field)
  2. Keyword search against dom_nodes.label_en via embedding similarity
  3. Pattern match on ticket title (DC code regex)
"""
from __future__ import annotations
from core.timeutil import utcnow

import logging
import re
from typing import Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger("strada.ticket_ingestion")

# ── PPSD dimension mapping ────────────────────────────────────────────────────
_TYPE_TO_PPSD: dict[str, str] = {
    "incident":        "system",
    "bug":             "system",
    "outage":          "system",
    "performance":     "system",
    "data_quality":    "data",
    "data_issue":      "data",
    "data_loss":       "data",
    "training":        "people",
    "staffing":        "people",
    "onboarding":      "people",
    "process_change":  "process",
    "cr":              "process",
    "change_request":  "process",
    "governance":      "process",
}

# DC code patterns in ticket titles (e.g. "[DC-042]" or "DC042")
_DC_CODE_RE = re.compile(r"\bDC[-_]?(\d{2,4})\b", re.IGNORECASE)

# Volume threshold: N tickets on one DC in <30 days → auto-signal
_VOLUME_THRESHOLD = 5


def ingest_ticket(
    db: Session,
    *,
    project_id: int,
    ticket_id: str,
    ticket_system: str,       # jira | servicenow | ado | generic
    title: str,
    description: str = "",
    ticket_type: str = "",    # incident | bug | cr | data_quality | etc.
    dc_reference: str = "",   # explicit DC anchor ID from ticket payload
    priority: str = "",
    status: str = "",
) -> Optional[int]:
    """
    Normalise and store one ticket. Returns ticket_ingestion_log.id or None.

    Idempotent: duplicate (project_id, ticket_system, ticket_id) is silently ignored.
    """
    # Dedup check
    existing = db.execute(text("""
        SELECT id FROM ticket_ingestion_log
        WHERE project_id=:pid AND ticket_system=:sys AND ticket_id=:tid
    """), {"pid": project_id, "sys": ticket_system, "tid": ticket_id}).fetchone()
    if existing:
        return existing[0]

    # Resolve PPSD dimension
    ppsd = _TYPE_TO_PPSD.get(ticket_type.lower().replace(" ", "_"), None)

    # Resolve DC anchor
    dc_anchor_id = dc_reference.strip() or _extract_dc_from_title(title)
    if not dc_anchor_id:
        dc_anchor_id = _match_dc_by_keyword(db, project_id, title + " " + description[:300])

    try:
        result = db.execute(text("""
            INSERT INTO ticket_ingestion_log
            (project_id, ticket_id, ticket_system, title, description,
             dc_anchor_id, ppsd_dimension, status, received_at)
            VALUES (:pid, :tid, :sys, :title, :desc,
                    :dc, :ppsd, 'received', :now)
        """), {
            "pid":   project_id,
            "tid":   ticket_id,
            "sys":   ticket_system,
            "title": title[:500],
            "desc":  description[:2000],
            "dc":    dc_anchor_id or None,
            "ppsd":  ppsd,
            "now":   utcnow(),
        })
        db.flush()
        log_id = result.lastrowid
        doc = _ticket_document(db, project_id, ticket_system, ticket_id, title, description,
                               ticket_type=ticket_type, priority=priority, status=status)
        from core import journal
        journal.record(db, project_id, "received", channel=f"ticket_{(ticket_system or 'generic').lower()}",
                       document_id=doc.id if doc else None, source_ref=ticket_id, detail={"ticket_log_id": log_id})

        logger.info(
            "ticket_ingestion: [%s] %s ingested → DC=%s PPSD=%s",
            ticket_system, ticket_id, dc_anchor_id, ppsd,
        )

        # Check volume threshold for auto-signal
        if dc_anchor_id:
            _check_volume_threshold(db, project_id=project_id,
                                    dc_anchor_id=dc_anchor_id, log_id=log_id)

        return log_id

    except Exception as e:
        logger.warning("ticket_ingestion: ingest failed for %s/%s: %s",
                       ticket_system, ticket_id, e)
        return None


def _extract_dc_from_title(title: str) -> Optional[str]:
    """Extract DC code from title like '[DC-042]' or 'DC042'."""
    m = _DC_CODE_RE.search(title)
    if m:
        return f"dc_{m.group(1).zfill(3)}"
    return None


def _match_dc_by_keyword(
    db: Session, project_id: int, text_content: str
) -> Optional[str]:
    """
    Simple keyword match against dom_nodes.label_en for DCs activated in this project.
    Returns dom_node.id if a strong match is found, else None.
    Falls back gracefully if embeddings are unavailable.
    """
    try:
        from core.models import DOMActivation, DOMNode
        activations = db.query(DOMActivation).filter(
            DOMActivation.project_id == project_id,
            DOMActivation.active     == True,   # noqa: E712
        ).all()
        if not activations:
            return None

        dc_ids = [a.dom_node_id for a in activations]
        nodes  = db.query(DOMNode).filter(DOMNode.id.in_(dc_ids)).all()

        text_lower = text_content.lower()
        best_id    = None
        best_score = 0
        for n in nodes:
            label = (n.label_en or "").lower()
            if not label:
                continue
            # Count word overlaps
            words = [w for w in label.split() if len(w) > 3]
            score = sum(1 for w in words if w in text_lower)
            if score > best_score:
                best_score = score
                best_id    = n.id

        return best_id if best_score >= 2 else None
    except Exception:
        return None


def _check_volume_threshold(
    db: Session, *, project_id: int, dc_anchor_id: str, log_id: int,
) -> None:
    """
    If volume of tickets on this DC in the last 30 days exceeds threshold,
    flag the DC state indicator and create a PPSD field signal.
    """
    try:
        count_row = db.execute(text("""
            SELECT COUNT(*) FROM ticket_ingestion_log
            WHERE project_id=:pid AND dc_anchor_id=:dc
              AND received_at >= datetime('now', '-30 days')
        """), {"pid": project_id, "dc": dc_anchor_id}).fetchone()
        count = count_row[0] if count_row else 0

        if count < _VOLUME_THRESHOLD:
            return

        logger.info(
            "ticket_ingestion: volume threshold reached for DC %s "
            "(%d tickets in 30d) — flagging PPSD system indicator",
            dc_anchor_id, count,
        )
        # Flag DCStateIndicator if exists
        db.execute(text("""
            UPDATE dc_state_indicators
            SET field_signal_pending=1, field_signal_since=:now
            WHERE project_id=:pid AND dc_anchor_id=:dc
        """), {"pid": project_id, "dc": dc_anchor_id, "now": utcnow()})
        db.flush()
    except Exception as e:
        logger.debug("ticket_ingestion: volume check failed: %s", e)



def _ticket_document(db: Session, project_id: int, system: str, ticket_id: str, title: str, description: str,
                     **fields):
    """V75-9: the ticket also becomes a small text document of the project, queued in the background triage like
    any arrival, so the flux run reads it for signals (the ticket log alone fed only the volume threshold). Never
    fails the ingestion: returns None when the document cannot be stored."""
    try:
        from packages.documents.services import document_service, ingestion_queue
        from packages.email_ingestion.services.ingestion_service import _ingestion_user_id
        uploader = _ingestion_user_id(db, project_id)
        if uploader is None:
            return None
        lines = [f"Ticket {ticket_id} ({system})", title or ""]
        lines += [f"{k.replace('_', ' ').capitalize()}: {v}" for k, v in fields.items() if v]
        lines += ["", description or ""]
        name = re.sub(r"[^A-Za-z0-9._-]+", "_", f"{system}_{ticket_id}")[:80] + ".txt"
        doc, path, _dup = document_service.create_document(
            db, project_id=project_id, uploaded_by=uploader, filename=name,
            content="\n".join(lines).encode("utf-8"), title=f"{ticket_id} — {title}"[:300],
            description=f"[Ticket] {system} {ticket_id}")
        ingestion_queue.enqueue(db, doc, path)
        db.commit()
        ingestion_queue.start(db, [(doc.id, doc.ingest_key)])
        return doc
    except Exception as exc:
        db.rollback()
        logger.warning("ticket_ingestion: document for %s/%s not stored — %s", system, ticket_id, exc)
        return None
