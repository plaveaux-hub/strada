"""
ticket_ingestion/services/scheduler.py

Self-supervising daemon thread — polls all configured ticket systems
every TICKET_POLL_INTERVAL_HOURS (default: 1h).

Pattern identical to email_ingestion/services/scheduler.py.
"""
import logging
import threading
import time

logger = logging.getLogger("strada.ticket_ingestion.scheduler")

_thread:     threading.Thread | None = None
_stop_event: threading.Event         = threading.Event()
_start_lock: threading.Lock          = threading.Lock()

_DEFAULT_INTERVAL_HOURS = 1


def start_scheduler() -> None:
    global _thread
    with _start_lock:
        if _thread and _thread.is_alive():
            return
        if _thread and not _thread.is_alive():
            logger.warning("ticket scheduler was dead — restarting")
        _stop_event.clear()
        _thread = threading.Thread(
            target=_loop,
            name="ticket-ingestion-scheduler",
            daemon=True,
        )
        _thread.start()
        logger.info("ticket ingestion scheduler started")


def stop_scheduler() -> None:
    _stop_event.set()


def _loop() -> None:
    import os
    interval_h = float(os.environ.get("TICKET_POLL_INTERVAL_HOURS",
                                       str(_DEFAULT_INTERVAL_HOURS)))
    interval_s = interval_h * 3600
    last_run   = 0.0

    while not _stop_event.is_set():
        try:
            now = time.time()
            if now - last_run >= interval_s:
                last_run = now
                from core.database import SessionLocal
                db = SessionLocal()
                try:
                    from packages.ticket_ingestion.services.connectors import (
                        poll_all_projects,
                    )
                    stats = poll_all_projects(db)
                    if stats["projects"] > 0:
                        logger.info("ticket poll complete: %s", stats)

                    # P3+P4: extract signals from newly ingested tickets
                    if stats.get("jira", 0) + stats.get("servicenow", 0) + stats.get("ado", 0) > 0:
                        from core.models import Project
                        from packages.ticket_ingestion.services.signal_extractor import (
                            process_pending_tickets,
                        )
                        projects = db.query(Project).filter(
                            Project.archived == False   # noqa: E712
                        ).all()
                        for project in projects:
                            sig_stats = process_pending_tickets(db, project.id)
                            if sig_stats["signals_created"] > 0:
                                logger.info(
                                    "ticket signals: project %d → %s",
                                    project.id, sig_stats,
                                )
                except Exception as _e:
                    logger.error("ticket poll run failed: %s", _e)
                finally:
                    db.close()
        except Exception as outer:
            logger.error("ticket scheduler loop error: %s", outer)

        _stop_event.wait(60)
