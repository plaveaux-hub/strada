"""
email_digest_scheduler.py — Option D P1

Self-supervising daemon thread that fires send_digests() once per day
at the configured hour (default: 07:00 UTC).

Pattern identical to packages/email_ingestion/services/scheduler.py.

Usage (called once at startup from api/main.py):
    from packages.notifications.services.email_digest_scheduler import start_scheduler
    start_scheduler()

Configuration (app_settings keys):
    digest_send_hour    : UTC hour to fire (0-23, default 7)
    digest_base_url     : STRADA public URL for email links (default http://localhost:8000)
"""
from core.timeutil import utcnow
import logging
import os
import threading

logger = logging.getLogger("strada.email_digest.scheduler")

_thread:     threading.Thread | None = None
_stop_event: threading.Event         = threading.Event()
_start_lock: threading.Lock          = threading.Lock()

_DEFAULT_HOUR = 7    # 07:00 UTC


def start_scheduler() -> None:
    """Start the digest scheduler thread. Safe to call multiple times."""
    global _thread
    with _start_lock:
        if _thread and _thread.is_alive():
            return
        if _thread and not _thread.is_alive():
            logger.warning("email_digest scheduler was dead — restarting")
        _stop_event.clear()
        _thread = threading.Thread(
            target=_loop,
            name="email-digest-scheduler",
            daemon=True,
        )
        _thread.start()
        logger.info("email_digest scheduler started")


def stop_scheduler() -> None:
    _stop_event.set()


def _loop() -> None:
    _last_fired_date: str = ""

    while not _stop_event.is_set():
        try:
            from core.database import SessionLocal
            from core.models import get_setting

            db = SessionLocal()
            try:
                send_hour = int(get_setting(db, "digest_send_hour",
                                            str(_DEFAULT_HOUR)))
                base_url  = get_setting(db, "digest_base_url",
                                        os.environ.get("STRADA_BASE_URL",
                                                       "http://localhost:8000"))
            finally:
                db.close()

            now       = utcnow()
            today_str = now.strftime("%Y-%m-%d")

            if now.hour == send_hour and today_str != _last_fired_date:
                logger.info("email_digest: firing daily digest run")
                db2 = SessionLocal()
                try:
                    from packages.notifications.services.email_digest_service import (
                        send_digests,
                    )
                    stats = send_digests(db2, base_url=base_url)
                    logger.info("email_digest: run complete — %s", stats)
                    _last_fired_date = today_str
                except Exception as _e:
                    logger.error("email_digest: run failed: %s", _e)
                finally:
                    db2.close()

        except Exception as outer:
            logger.error("email_digest scheduler loop error: %s", outer)

        # Check every 60 seconds — fine-grained enough for hourly precision
        _stop_event.wait(60)
