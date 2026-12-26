"""
packages/decisions/services/annotation_reindex_scheduler.py
============================================================

WP-D — Scheduled reindexation of annotation llm_weight values.

Problem solved: llm_weight decays over time (exponential decay function).
Without periodic recomputation, weights stored in the DB become stale and
the injection pipeline uses outdated relevance scores.

This scheduler runs a periodic sweep across all STRADA projects and
calls reindex_project_annotations() for each, refreshing llm_weight
for all opt-in annotations.

Pattern: identical to packages/decisions/services/drift_scheduler.py
— self-supervising daemon thread, configurable interval, never exits on error.

Usage (called once at startup from api/main.py):
    from packages.decisions.services.annotation_reindex_scheduler import (
        start_scheduler as start_annotation_reindex_scheduler,
    )
    start_annotation_reindex_scheduler()

Configuration:
    ANN_REINDEX_INTERVAL_HOURS env var — default 24h.
    Lower values mean fresher weights; higher values reduce DB load.
    Minimum enforced: 1h (to prevent runaway loops in misconfigured envs).
"""
from __future__ import annotations

import logging
import os
import threading
import time
from typing import Optional

logger = logging.getLogger("strada.annotation_reindex_scheduler")

# ── Configuration ──────────────────────────────────────────────────────────────

_DEFAULT_INTERVAL_HOURS = max(
    1,
    int(os.environ.get("ANN_REINDEX_INTERVAL_HOURS", "24")),
)
_TICK_SECONDS = 60   # wake-up granularity for stop_event responsiveness

# F-06: consecutive failure counter per project_id.
# After _FAIL_THRESHOLD consecutive failures, emit logger.error() instead of warning.
_fail_counts: dict[int, int] = {}
_FAIL_THRESHOLD = 3

# ── Thread state ───────────────────────────────────────────────────────────────

_thread:     Optional[threading.Thread] = None
_stop_event  = threading.Event()
_start_lock  = threading.Lock()


# ── Public API ─────────────────────────────────────────────────────────────────

def start_scheduler() -> None:
    """
    Start the background annotation reindexation thread.

    Safe to call multiple times — if the thread is already alive, this
    is a no-op. If the thread has died (uncaught exception), it is
    restarted automatically.
    """
    global _thread
    with _start_lock:
        if _thread and _thread.is_alive():
            return
        if _thread and not _thread.is_alive():
            logger.warning("Annotation reindex scheduler thread was dead — restarting")
        _stop_event.clear()
        _thread = threading.Thread(
            target=_loop,
            name="annotation-reindex-scheduler",
            daemon=True,
        )
        _thread.start()
        logger.info(
            "Annotation reindex scheduler started (interval=%dh)",
            _DEFAULT_INTERVAL_HOURS,
        )


def stop_scheduler() -> None:
    """Signal the background thread to stop gracefully."""
    _stop_event.set()


def is_alive() -> bool:
    """Return True if the scheduler thread is running."""
    return _thread is not None and _thread.is_alive()


# ── Main loop ──────────────────────────────────────────────────────────────────

def _loop() -> None:
    """
    Main scheduler loop.

    Sleeps in _TICK_SECONDS increments so it reacts to stop_event quickly,
    but only triggers a full sweep when the configured interval has elapsed.

    All exceptions are caught and logged — the loop never exits on error.
    """
    interval_seconds = _DEFAULT_INTERVAL_HOURS * 3600
    last_run = 0.0   # run immediately on first iteration

    while not _stop_event.is_set():
        try:
            now = time.time()
            if now - last_run >= interval_seconds:
                _run_sweep()
                last_run = now
        except Exception as exc:
            logger.error(
                "Annotation reindex sweep error (continuing): %s", exc, exc_info=True
            )

        _stop_event.wait(_TICK_SECONDS)


# ── Sweep ──────────────────────────────────────────────────────────────────────

def _run_sweep() -> None:
    """
    Recompute llm_weight for all opt-in annotations across all active projects.

    Each project is processed in its own try/except so that one failure
    does not block the others.

    Commits after each project to limit transaction size.

    F-02 fix: projects are loaded in batches of 50 to avoid loading
    all projects into memory simultaneously on large installations.
    """
    from core.database import SessionLocal
    from core.models import Project
    from packages.documents.services.annotation_service import (
        reindex_project_annotations,
        LLM_WEIGHT_THRESHOLD_DEFAULT,
    )

    _BATCH_SIZE = 50
    db = SessionLocal()
    try:
        total_projects = db.query(Project).filter(Project.archived == False).count()  # noqa: E712
        logger.info(
            "Annotation reindex sweep: %d active project(s)", total_projects
        )
        total_eligible = 0
        total_expired  = 0
        offset         = 0

        while True:
            projects = (
                db.query(Project)
                .filter(Project.archived == False)   # noqa: E712
                .order_by(Project.id)
                .offset(offset)
                .limit(_BATCH_SIZE)
                .all()
            )
            if not projects:
                break
            offset += _BATCH_SIZE

            for proj in projects:
                try:
                    stats = reindex_project_annotations(
                        project_id = proj.id,
                        db         = db,
                        threshold  = LLM_WEIGHT_THRESHOLD_DEFAULT,
                    )
                    db.commit()
                    _fail_counts.pop(proj.id, None)  # F-06: reset on success
                    total_eligible += stats.get("eligible", 0)
                    total_expired  += stats.get("expired",  0)
                    logger.debug(
                        "Project #%d reindexed: eligible=%d expired=%d",
                        proj.id, stats.get("eligible", 0), stats.get("expired", 0),
                    )
                except Exception as proj_exc:
                    db.rollback()
                    # F-06: track consecutive failures per project
                    _fail_counts[proj.id] = _fail_counts.get(proj.id, 0) + 1
                    _log = logger.error if _fail_counts[proj.id] >= _FAIL_THRESHOLD else logger.warning
                    _log(
                        "Annotation reindex failed for project #%d "
                        "(consecutive failures: %d): %s",
                        proj.id, _fail_counts[proj.id], proj_exc,
                    )

        logger.info(
            "Annotation reindex sweep complete: "
            "eligible=%d expired=%d across %d project(s)",
            total_eligible, total_expired, total_projects,
        )
    finally:
        db.close()
