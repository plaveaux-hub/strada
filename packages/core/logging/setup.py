"""
STRADA logging configuration.

Sets up structured logging with:
- Console handler: human-readable format for development
- Rotating file handler: JSON-like format for production, auto-rotates at 10 MB
- Log directory read from app settings (paths.log_dir) or STRADA_LOG_DIR env var
- Suppresses noisy third-party loggers (uvicorn access, SQLAlchemy echo)

Usage (called once at startup in api/main.py):
    from packages.core.logging.setup import configure_logging
    configure_logging()
"""

import logging
import logging.handlers
import os
import sys


# ── Log levels ────────────────────────────────────────────────────────────────
CONSOLE_LEVEL = logging.INFO
FILE_LEVEL    = logging.DEBUG   # capture more detail to file


# ── Formatters ────────────────────────────────────────────────────────────────

class _ConsoleFormatter(logging.Formatter):
    """Human-readable coloured-ish output for the console."""

    LEVEL_COLOURS = {
        logging.DEBUG:    "\033[36m",   # cyan
        logging.INFO:     "\033[32m",   # green
        logging.WARNING:  "\033[33m",   # yellow
        logging.ERROR:    "\033[31m",   # red
        logging.CRITICAL: "\033[35m",   # magenta
    }
    RESET = "\033[0m"

    def format(self, record: logging.LogRecord) -> str:
        colour = self.LEVEL_COLOURS.get(record.levelno, "")
        reset  = self.RESET if colour else ""
        level  = f"{colour}{record.levelname:<8}{reset}"
        return f"{level} [{record.name}] {record.getMessage()}"


class _FileFormatter(logging.Formatter):
    """
    Tab-separated structured format — easy to parse, compatible with log
    analysis tools. One line per record:

        2026-03-17T10:00:00 INFO [strada.inference] Message text
    """

    def format(self, record: logging.LogRecord) -> str:
        ts = self.formatTime(record, "%Y-%m-%dT%H:%M:%S")
        msg = record.getMessage()
        # Append exception info if present
        if record.exc_info:
            msg += "\n" + self.formatException(record.exc_info)
        return f"{ts}\t{record.levelname}\t[{record.name}]\t{msg}"


# ── Public API ────────────────────────────────────────────────────────────────

def configure_logging(log_dir: str | None = None) -> None:
    """
    Configure the root logger for STRADA.

    Args:
        log_dir: Directory for log files. Falls back to STRADA_LOG_DIR
                 env var, then to a 'logs/' subdirectory next to the DB.
    """
    # ── Resolve log directory ──
    if not log_dir:
        log_dir = os.environ.get("STRADA_LOG_DIR", "")
    if not log_dir:
        # Try to read from app settings (may not be initialised yet at startup)
        try:
            from core.database import SessionLocal
            from core.models import get_setting
            db = SessionLocal()
            try:
                log_dir = get_setting(db, "paths.log_dir", "") or ""
            finally:
                db.close()
        except Exception as _exc:
            # Justified silent: this runs during logging bootstrap, before any
            # logger/handler exists — there is nowhere to log. Falls through to
            # the default log_dir below.
            logging.getLogger(__name__).debug("ignored: %s", _exc)
    if not log_dir:
        # Final fallback: logs/ next to the project root
        from packages.core.config.settings import get_config
        log_dir = os.path.join(get_config().base_dir, "logs")

    os.makedirs(log_dir, exist_ok=True)
    log_file = os.path.join(log_dir, "strada.log")

    # ── Root logger ──
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)

    # Clear any handlers already attached (e.g. from uvicorn's basicConfig)
    if root.handlers:
        root.handlers.clear()

    # ── Console handler ──
    console = logging.StreamHandler(sys.stdout)
    console.setLevel(CONSOLE_LEVEL)
    # Only colour if stdout is a real terminal
    if sys.stdout.isatty():
        console.setFormatter(_ConsoleFormatter())
    else:
        console.setFormatter(logging.Formatter(
            "%(levelname)-8s [%(name)s] %(message)s"
        ))
    root.addHandler(console)

    # ── Rotating file handler ──
    try:
        file_handler = logging.handlers.RotatingFileHandler(
            log_file,
            maxBytes=10 * 1024 * 1024,   # 10 MB per file
            backupCount=5,                # keep 5 rotated files
            encoding="utf-8",
        )
        file_handler.setLevel(FILE_LEVEL)
        file_handler.setFormatter(_FileFormatter())
        root.addHandler(file_handler)
        logging.getLogger("strada").info(
            "Logging initialised — file: %s (10 MB rotating, 5 backups)", log_file
        )
    except OSError as exc:
        logging.getLogger("strada").warning(
            "Cannot write log file %s: %s — file logging disabled", log_file, exc
        )

    # ── Suppress noisy third-party loggers ──
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    logging.getLogger("uvicorn.error").setLevel(logging.WARNING)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("multipart").setLevel(logging.WARNING)
