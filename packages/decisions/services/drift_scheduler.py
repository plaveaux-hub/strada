"""
packages/decisions/services/drift_scheduler.py
===============================================

DOM-DL P1 — Periodic drift monitoring scheduler.

Problem solved: drift detection was only triggered on Signal validation
(Type 2 — contextual drift). Type 1 (execution) and Type 3 (discovery)
could go undetected indefinitely if no signals were validated on the
affected DC.

This scheduler runs a periodic sweep across all active
ConsequenceProjections and calls check_drift() with auto-read
DCStateIndicator observations (capability_maturity omitted → read live
from __future__ import annotations
from DB). Only projections whose monitoring_frequency has elapsed since
last_checked_at are processed.

Pattern: identical to packages/email_ingestion/services/scheduler.py
— self-supervising daemon thread, configurable tick, never exits on error.

Usage (called once at startup from api/main.py):
    from packages.decisions.services.drift_scheduler import start_scheduler
    start_scheduler()

Configuration:
    Default sweep interval: DRIFT_SCHEDULER_INTERVAL_HOURS env var,
    fallback to 24h.
    Per-projection frequency: ConsequenceProjection.monitoring_frequency
    (days). A projection is checked only when
    now - last_checked_at >= monitoring_frequency * 86400 seconds.
"""
from core.timeutil import utcnow

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # annotations only
    from core.models import ConsequenceProjection

import logging
import os
import threading
import time
from datetime import datetime, timedelta
from typing import Optional

logger = logging.getLogger("strada.decisions.drift_scheduler")

_thread: Optional[threading.Thread] = None
_stop_event = threading.Event()
_start_lock = threading.Lock()

# Default sweep: every 24 hours (configurable via env)
_DEFAULT_INTERVAL_HOURS = int(os.environ.get("DRIFT_SCHEDULER_INTERVAL_HOURS", "24"))
# Short sleep tick so the thread reacts to stop_event quickly
_TICK_SECONDS = 60


def start_scheduler() -> None:
    """
    Start the background drift monitoring thread.

    Safe to call multiple times — if the thread is already alive, this
    is a no-op. If the thread has died, it is restarted automatically.
    """
    global _thread
    with _start_lock:
        if _thread and _thread.is_alive():
            return
        if _thread and not _thread.is_alive():
            logger.warning("Drift scheduler thread was dead — restarting")
        _stop_event.clear()
        _thread = threading.Thread(
            target=_loop,
            name="drift-monitoring-scheduler",
            daemon=True,
        )
        _thread.start()
        logger.info(
            "Drift monitoring scheduler started (interval=%dh)", _DEFAULT_INTERVAL_HOURS
        )


def stop_scheduler() -> None:
    """Signal the background thread to stop gracefully."""
    _stop_event.set()


def is_alive() -> bool:
    """Return True if the scheduler thread is running."""
    return _thread is not None and _thread.is_alive()


# ══════════════════════════════════════════════════════════════════════════════
# Main loop
# ══════════════════════════════════════════════════════════════════════════════

def _loop() -> None:
    """
    Main scheduler loop.

    Sleeps in TICK_SECONDS increments so it reacts to stop_event quickly,
    but only triggers a full sweep when the configured interval has elapsed.

    All exceptions are caught and logged — the loop never exits on error,
    ensuring continuous drift monitoring even if individual sweeps fail.
    """
    interval_seconds = _DEFAULT_INTERVAL_HOURS * 3600
    last_run = 0.0

    while not _stop_event.is_set():
        try:
            now = time.time()
            if now - last_run >= interval_seconds:
                _run_sweep()
                last_run = now
        except Exception as exc:
            logger.error(
                "Drift scheduler sweep error (continuing): %s", exc, exc_info=True
            )

        _stop_event.wait(_TICK_SECONDS)


def _run_sweep() -> None:
    """
    Load all active ConsequenceProjections and run drift checks on those
    that are due according to their monitoring_frequency.

    Each projection is processed in its own try/except so that one
    failing check does not block the others.
    """
    from core.database import SessionLocal
    from core.models import ConsequenceProjection
    from packages.decisions.services.consequence_service import check_drift

    db = SessionLocal()
    try:
        now = utcnow()

        projections = (
            db.query(ConsequenceProjection)
            .filter(ConsequenceProjection.is_active.is_(True))
            .all()
        )

        logger.debug(
            "Drift sweep: %d active projection(s) to evaluate", len(projections)
        )

        checked = 0
        events_total = 0

        for proj in projections:
            try:
                if not _is_due(proj, now):
                    continue

                events = check_drift(
                    db,
                    projection_id=proj.id,
                    user_id=None,       # system-initiated check
                    observations={},    # empty → auto-read from DCStateIndicator
                )
                checked += 1
                events_total += len(events)

                db.commit()         # the date of the check too, or every sweep would start over
                if events:
                    logger.info(
                        "Drift sweep: %d new event(s) on projection #%d (case #%d)",
                        len(events), proj.id, proj.case_id,
                    )
                    # G-12: notify case owner asynchronously
                    _notify_drift(db, proj, events)
                    db.commit()

            except Exception as exc:
                db.rollback()
                logger.error(
                    "Drift check failed for projection #%d: %s", proj.id, exc,
                    exc_info=True,
                )

        logger.info(
            "Drift sweep complete: %d/%d projection(s) checked, %d event(s) raised",
            checked, len(projections), events_total,
        )

        # Promises whose period is over (decided 17 Nov 2026): tension when the realization relies
        # on a DC, otherwise proposed as "expired without effect" — the clock moves even when
        # nobody opens the TIF dashboard.
        try:
            from packages.decisions.services.contingency_service import sweep
            lost = sweep(db)
            if lost:
                logger.info("Drift sweep: %d critical resource(s) lost", lost)
        except Exception as exc:
            db.rollback()
            logger.error("Critical-resource sweep failed: %s", exc, exc_info=True)

        try:
            from packages.documents.services.temporal_service import scan_all_projects
            n = scan_all_projects(db)
            if n:
                logger.info("Drift sweep: %d expired promise(s) handled", n)
        except Exception as exc:  # noqa: BLE001 — never stop the sweep
            logger.error("Expired-promise sweep failed: %s", exc, exc_info=True)

    finally:
        db.close()


def _is_due(proj: "ConsequenceProjection", now: datetime) -> bool:
    """
    Return True if the projection is due for a drift check.

    A projection is due when:
      - it has never been checked (last_checked_at is None), OR
      - now - last_checked_at >= monitoring_frequency days.
    """
    if proj.last_checked_at is None:
        return True
    frequency_days = proj.monitoring_frequency or 30
    due_at = proj.last_checked_at + timedelta(days=frequency_days)
    return now >= due_at


def _notify_drift(db, proj: "ConsequenceProjection", events: list) -> None:
    """
    G-12: Send an in-app notification to the case owner when drift events
    are detected during a scheduled sweep.

    Told: the case owner, the person who opened the case and the designated CDOs.

    Gracefully no-ops if case or project cannot be resolved — drift
    detection must never be blocked by a notification failure.
    """
    try:
        from core.models.decisions import DecisionCase
        from core.auth import notify_project

        case = db.query(DecisionCase).filter(DecisionCase.id == proj.case_id).first()
        if not case:
            return

        drift_types = sorted({e.drift_type for e in events if hasattr(e, "drift_type")})
        type_labels = {
            "execution": "Execution drift",
            "contextual": "Contextual drift",
            "discovery": "Discovery drift",
        }
        label_parts = [type_labels.get(t, t) for t in drift_types] or ["Drift"]
        label = " · ".join(label_parts)

        message = (
            f"{label} detected on Decision Case #{case.id} "
            f"({len(events)} event{'s' if len(events) != 1 else ''}) — "
            "please review the consequence projection."
        )

        from core.models import ProjectMember
        cdos = [u for (u,) in db.query(ProjectMember.user_id).filter(
            ProjectMember.project_id == case.project_id, ProjectMember.is_cdo.is_(True)).all()]
        notify_project(
            db,
            project_id=case.project_id,
            recipient_ids=sorted({u for u in [case.owner_id, case.created_by, *cdos] if u}),
            type="drift_detected",
            message=message,
            sender_id=None,           # system-initiated
            object_id=case.id,
        )
        logger.info(
            "Drift notification sent for case #%d project #%d (%d event(s))",
            case.id, case.project_id, len(events),
        )
    except Exception as exc:
        # Never let a notification failure propagate — log and continue
        logger.warning("Drift notification failed for projection #%d: %s", proj.id, exc)
