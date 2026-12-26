"""
signal_extractor.py — Ticketing entrant P3+P4

P3 — extract_signals_from_ticket(): creates Signal rows from ticket_ingestion_log entries
P4 — flag_ppsd_indicator(): flags DCStateIndicator.field_signal_pending

Mapping ticket → Signal:
  ticket_type      → ppsd_dimension, direction
  dc_anchor_id     → Signal.dc_anchor_id
  title+description → Signal.description (LLM-summarised or raw)
  volume threshold → additional Signal with intensity=strong
"""
from __future__ import annotations
from core.timeutil import utcnow

import logging
from typing import Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from core.temporal import observed_on

logger = logging.getLogger("strada.ticket_ingestion.signals")

# PPSD dimension + direction mapping from ticket type
_TICKET_TO_SIGNAL: dict[str, dict] = {
    "incident":        {"ppsd": "system", "direction": "degradation", "intensity": "strong"},
    "bug":             {"ppsd": "system", "direction": "degradation", "intensity": "moderate"},
    "outage":          {"ppsd": "system", "direction": "degradation", "intensity": "strong"},
    "performance":     {"ppsd": "system", "direction": "degradation", "intensity": "moderate"},
    "data_quality":    {"ppsd": "data",   "direction": "degradation", "intensity": "moderate"},
    "data_issue":      {"ppsd": "data",   "direction": "degradation", "intensity": "moderate"},
    "data_loss":       {"ppsd": "data",   "direction": "degradation", "intensity": "strong"},
    "training":        {"ppsd": "people", "direction": "reinforcement","intensity": "moderate"},
    "staffing":        {"ppsd": "people", "direction": "degradation",  "intensity": "moderate"},
    "onboarding":      {"ppsd": "people", "direction": "reinforcement","intensity": "weak"},
    "process_change":  {"ppsd": "process","direction": "uncertain",    "intensity": "moderate"},
    "cr":              {"ppsd": "process","direction": "uncertain",     "intensity": "moderate"},
    "change_request":  {"ppsd": "process","direction": "uncertain",     "intensity": "moderate"},
    "governance":      {"ppsd": "process","direction": "reinforcement", "intensity": "weak"},
}

_DEFAULT_SIGNAL = {"ppsd": "system", "direction": "uncertain", "intensity": "weak"}


def _get_or_create_sentinel_run(db: Session, project_id: int) -> int:
    """The technical run that holds the ticket signals of the project; 0 when it cannot be created."""
    from packages.documents.services.analysis_service import sentinel_run
    run = sentinel_run(db, project_id, "Tickets", "Technical run: signals derived from tickets.")
    return run.id if run is not None else 0


def extract_signals_from_ticket(
    db: Session,
    *,
    log_id: int,
    project_id: int,
) -> Optional[int]:
    """
    P3 — Create a Signal from a ticket_ingestion_log entry.

    Returns Signal.id if created, None if skipped
    (no DC anchor, already processed, or missing corpus run).
    """
    from core.models.signals import Signal

    # Read log entry
    row = db.execute(text("""
        SELECT ticket_id, ticket_system, title, description,
               dc_anchor_id, ppsd_dimension, status
        FROM ticket_ingestion_log
        WHERE id=:lid AND project_id=:pid
    """), {"lid": log_id, "pid": project_id}).fetchone()

    if not row:
        return None

    ticket_id, ticket_system, title, description, dc_anchor_id, ppsd, status = row

    if status != "received":
        return None  # already processed
    if not dc_anchor_id:
        # Mark as ignored — no DC match
        db.execute(text("""
            UPDATE ticket_ingestion_log SET status='ignored' WHERE id=:lid
        """), {"lid": log_id})
        db.flush()
        return None

    # Get mapping
    ppsd_dim  = ppsd  # already mapped in ticket_service
    ticket_type_key = (title or "").lower().replace(" ", "_")[:30]
    mapping = _TICKET_TO_SIGNAL.get(ticket_type_key, _DEFAULT_SIGNAL)

    if not ppsd_dim:
        ppsd_dim = mapping["ppsd"]

    direction = mapping["direction"]
    intensity = mapping["intensity"]

    # Build description
    signal_description = (
        f"[{ticket_system.upper()} {ticket_id}] {title}. "
        + ((description or "")[:300] + ("…" if len(description or "") > 300 else ""))
    )

    # Get sentinel run
    run_id = _get_or_create_sentinel_run(db, project_id)
    if not run_id:
        logger.debug("signal_extractor: no analysis run for project %d — skipping", project_id)
        return None

    try:
        signal = Signal(
            analysis_run_id = run_id,
            project_id      = project_id,
            description     = signal_description[:1000],
            signal_class    = "ppsd_field_signal",
            temporality     = "present",
            **observed_on(),                  # the day the ticket is processed: an undated signal cannot be validated
            direction       = direction,
            ai_confidence   = "medium",   # field signal — medium confidence by default
            ppsd_dimension  = ppsd_dim,
            dc_anchor_id    = dc_anchor_id,
            intensity       = intensity,
            status          = "proposed",
            temporal_status = "active",
            created_at      = utcnow(),
        )
        db.add(signal)
        db.flush()

        # Update log entry
        db.execute(text("""
            UPDATE ticket_ingestion_log
            SET status='processed', signal_id=:sid, processed_at=:now
            WHERE id=:lid
        """), {"sid": signal.id, "lid": log_id, "now": utcnow()})
        db.flush()

        logger.info(
            "signal_extractor: created signal %d from ticket %s/%s "
            "(DC=%s PPSD=%s direction=%s)",
            signal.id, ticket_system, ticket_id, dc_anchor_id, ppsd_dim, direction,
        )
        return signal.id

    except Exception as e:
        logger.warning("signal_extractor: signal creation failed: %s", e)
        return None


def flag_ppsd_indicator(
    db: Session,
    *,
    project_id: int,
    dc_anchor_id: str,
    ppsd_dimension: str,
    signal_id: Optional[int] = None,
) -> bool:
    """
    P4 — Flag DCStateIndicator.field_signal_pending for the affected DC/dimension.
    Notify the DC Owner.
    """
    try:
        # Flag the indicator
        result = db.execute(text("""
            UPDATE dc_state_indicators
            SET field_signal_pending=1, field_signal_since=:now
            WHERE project_id=:pid
              AND dc_anchor_id=:dc
              AND ppsd_sub=:dim
        """), {
            "pid": project_id,
            "dc":  dc_anchor_id,
            "dim": ppsd_dimension,
            "now": utcnow(),
        })
        db.flush()

        flagged = result.rowcount > 0

        # Notify DC Owner
        if flagged:
            _notify_dc_owner(db, project_id=project_id,
                             dc_anchor_id=dc_anchor_id,
                             ppsd_dimension=ppsd_dimension)

        return flagged
    except Exception as e:
        logger.warning("flag_ppsd_indicator failed: %s", e)
        return False


def _notify_dc_owner(
    db: Session,
    *,
    project_id: int,
    dc_anchor_id: str,
    ppsd_dimension: str,
) -> None:
    """Notify DC Owner/Responsible that a field signal has been received."""
    try:
        from core.models.citizenship import DCAccountability
        from core.models.citizenship.collaboration import ProjectNotification
        from core.models import DOMNode

        node = db.query(DOMNode).filter(DOMNode.id == dc_anchor_id).first()
        dc_label = node.label_en if node else dc_anchor_id

        owners = db.query(DCAccountability).filter(
            DCAccountability.project_id  == project_id,
            DCAccountability.dc_anchor_id== dc_anchor_id,
            DCAccountability.party_type  == "user",
            DCAccountability.role.in_(["responsible", "accountable"]),
        ).all()

        for owner in owners:
            if not owner.user_id:
                continue
            db.add(ProjectNotification(
                project_id   = project_id,
                recipient_id = owner.user_id,
                type         = "ppsd_field_signal",
                message      = (
                    f"📡 A field signal has been detected on DC \"{dc_label}\" "
                    f"(dimension: {ppsd_dimension.upper()}). "
                    f"A ticket from your operational systems indicates a real-world "
                    f"deviation. Please revalidate your PPSD indicator."
                ),
                object_type  = "dom_node",
                object_id    = dc_anchor_id,
            ))
        db.flush()
    except Exception as e:
        logger.debug("_notify_dc_owner failed: %s", e)


def process_pending_tickets(db: Session, project_id: int) -> dict:
    """
    Batch-process all 'received' ticket_ingestion_log entries for a project.
    Creates signals and flags PPSD indicators.
    Called by the ticket scheduler after each poll.
    """
    stats = {"processed": 0, "signals_created": 0, "ppsd_flagged": 0, "ignored": 0}

    try:
        rows = db.execute(text("""
            SELECT id, dc_anchor_id, ppsd_dimension
            FROM ticket_ingestion_log
            WHERE project_id=:pid AND status='received'
            ORDER BY received_at
            LIMIT 100
        """), {"pid": project_id}).fetchall()

        for log_id, dc_anchor_id, ppsd_dim in rows:
            signal_id = extract_signals_from_ticket(
                db, log_id=log_id, project_id=project_id
            )
            stats["processed"] += 1

            if signal_id:
                stats["signals_created"] += 1
                if dc_anchor_id and ppsd_dim:
                    flagged = flag_ppsd_indicator(
                        db,
                        project_id     = project_id,
                        dc_anchor_id   = dc_anchor_id,
                        ppsd_dimension = ppsd_dim,
                        signal_id      = signal_id,
                    )
                    if flagged:
                        stats["ppsd_flagged"] += 1
            else:
                stats["ignored"] += 1

        if stats["processed"] > 0:
            db.commit()

    except Exception as e:
        logger.error("process_pending_tickets failed for project %d: %s", project_id, e)

    return stats
