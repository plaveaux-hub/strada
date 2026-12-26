"""
scheduler — background IMAP polling using Python threading.

Reads poll_schedule_minutes from EmailIngestionSystemConfig at each tick
so changes take effect without restart.

The scheduler is self-supervising: if the worker thread dies unexpectedly,
start_scheduler() detects it and relaunches it automatically on the next
health-check call (triggered from the startup cleanup loop or can be
called manually).

Usage (called once at startup from api/main.py):
    from packages.email_ingestion.services.scheduler import start_scheduler
    start_scheduler()
"""
import logging
import threading
import time

logger = logging.getLogger("strada.email_ingestion.scheduler")

_thread: threading.Thread | None = None
_stop_event = threading.Event()
_start_lock = threading.Lock()


def start_scheduler() -> None:
    """Start the background polling thread. Safe to call multiple times.
    If the thread has died, it will be restarted automatically."""
    global _thread
    with _start_lock:
        if _thread and _thread.is_alive():
            return
        if _thread and not _thread.is_alive():
            logger.warning("Email scheduler thread was dead — restarting")
        _stop_event.clear()
        _thread = threading.Thread(
            target=_loop,
            name="email-ingestion-scheduler",
            daemon=True,
        )
        _thread.start()
        logger.info("Email ingestion scheduler started")


def stop_scheduler() -> None:
    """Signal the background thread to stop (graceful)."""
    _stop_event.set()


def is_alive() -> bool:
    """Return True if the scheduler thread is running."""
    return _thread is not None and _thread.is_alive()


def _loop() -> None:
    """
    Main loop. Sleeps in short increments (60 s) so it reacts to stop_event
    quickly, but only triggers a full ingestion run when enough time has passed
    according to the current poll_schedule_minutes setting.

    All exceptions are caught and logged — the loop never exits on error,
    ensuring continuous operation even if individual runs fail.
    """
    TICK = 60          # check interval in seconds
    last_run = 0.0     # epoch of last ingestion run

    while not _stop_event.is_set():
        try:
            from core.database import SessionLocal
            from packages.email_ingestion.services import config_service, ingestion_service

            db = SessionLocal()
            try:
                sys_cfg = config_service.get_system_config(db)
                interval = (sys_cfg.poll_schedule_minutes or 15) * 60
                now = time.time()

                if now - last_run >= interval:
                    enabled = sys_cfg.enabled_project_ids_list
                    if enabled and sys_cfg.connector_type == "imap":
                        logger.debug(
                            "Scheduler tick — running %d project(s)", len(enabled)
                        )
                        ingestion_service.run_all_enabled_projects(db)
                        last_run = now
            finally:
                db.close()

        except Exception as exc:
            logger.error("Scheduler error (continuing): %s", exc, exc_info=True)

        _stop_event.wait(TICK)
