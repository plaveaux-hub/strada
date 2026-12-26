"""
task_runner.py — Resume pending BackgroundTasks after server restart.

Called once at startup from api/main.py after migrations are applied.
Each task type has a dedicated resume function that reconstructs
the background thread from the persisted payload + progress.
"""

import logging
import threading

from sqlalchemy.orm import Session

from packages.task_manager.services.thread_registry import register as _register_thread
from core.api_helpers import get_api_key

from packages.task_manager.models.task_models import (
    TASK_TYPE_CORPUS_RUN, TASK_TYPE_ANALYSIS_RUN,
    TASK_TYPE_MATRIX_BATCH, TASK_TYPE_SIGNAL_RERUN,
)
from packages.task_manager.services.task_service import (
    get_pending_for_resume, mark_failed,
)

logger = logging.getLogger("strada.task_runner")


def resume_pending(db: Session) -> int:
    """
    Resume all tasks that were pending or running at shutdown.
    Returns the number of tasks relaunched.
    """
    tasks = get_pending_for_resume(db)
    if not tasks:
        logger.info("TaskRunner: no pending tasks to resume")
        return 0

    relaunched = 0
    for task in tasks:
        try:
            _resume_task(db, task)
            relaunched += 1
        except Exception as exc:
            logger.error("TaskRunner: failed to resume task #%d (%s): %s",
                         task.id, task.task_type, exc)
            mark_failed(db, task.id, error_msg=f"Resume failed: {exc}")

    logger.info("TaskRunner: relaunched %d task(s)", relaunched)
    return relaunched


def _resume_task(db: Session, task) -> None:
    """Dispatch resume by task type."""
    payload  = task.get_payload()
    progress = task.get_progress()
    docs_done = set(progress.get("docs_done", []))

    if task.task_type == TASK_TYPE_CORPUS_RUN:
        _resume_corpus_run(db, task, payload, docs_done)
    elif task.task_type == TASK_TYPE_ANALYSIS_RUN:
        _resume_analysis_run(db, task, payload, docs_done)
    elif task.task_type == TASK_TYPE_MATRIX_BATCH:
        _resume_matrix_batch(db, task, payload)
    elif task.task_type == TASK_TYPE_SIGNAL_RERUN:
        _resume_signal_rerun(db, task, payload, docs_done)
    else:
        raise ValueError(f"Unknown task_type: {task.task_type!r}")


# ── Corpus run resume ─────────────────────────────────────────────────────────

def _resume_corpus_run(db: Session, task, payload: dict, docs_done: set) -> None:

    run_id   = payload.get("run_id")
    proj_id  = payload.get("project_id")
    api_key  = get_api_key(db)

    if not run_id or not proj_id:
        raise ValueError("corpus_run payload missing run_id or project_id")

    task_id = task.id

    def _bg(rid=run_id, pid=proj_id, key=api_key, tid=task_id, done=docs_done,
            merge=payload.get("auto_merge", True),
            thresh=payload.get("confidence_threshold", 0.8)):
        from core.database import SessionLocal
        from packages.documents.services import corpus_service
        from packages.task_manager.services.task_service import mark_running, mark_completed, mark_failed

        db2 = SessionLocal()
        try:
            mark_running(db2, tid)
            corpus_service.execute_corpus_run(
                db2,
                run_id=rid,
                project_id=pid,
                api_key=key,
                auto_merge=merge,
                confidence_threshold=thresh,
                task_id=tid,
                skip_doc_ids=done,
            )
            mark_completed(db2, tid)
        except Exception as exc:
            mark_failed(db2, tid, str(exc)[:500])
            logger.error("Resume corpus_run task #%d failed: %s", tid, exc)
        finally:
            db2.close()

    t = threading.Thread(target=_bg, daemon=True, name=f"task-resume-corpus-{task.id}")
    t.start()
    _register_thread(task.id, t)
    logger.info("TaskRunner: resumed corpus_run task #%d (run_id=%s, skipping %d docs)",
                task.id, run_id, len(docs_done))


# ── Analysis run resume ───────────────────────────────────────────────────────

def _resume_analysis_run(db: Session, task, payload: dict, docs_done: set) -> None:

    run_id  = payload.get("run_id")
    proj_id = payload.get("project_id")
    api_key = get_api_key(db)

    if not run_id or not proj_id:
        raise ValueError("analysis_run payload missing run_id or project_id")

    task_id = task.id

    def _bg(rid=run_id, pid=proj_id, key=api_key, tid=task_id, done=docs_done):
        from core.database import SessionLocal
        from core.pipeline.score_service import execute_analysis_run
        from packages.task_manager.services.task_service import mark_running, mark_completed, mark_failed

        db2 = SessionLocal()
        try:
            mark_running(db2, tid)
            from core.models import AnalysisRun
            run = db2.query(AnalysisRun).filter(AnalysisRun.id == rid, AnalysisRun.project_id == pid).first()
            if run is None:
                raise ValueError(f"AnalysisRun #{rid} not found")
            # This engine writes its signals at the end only: nothing was kept, it starts again from the first document
            execute_analysis_run(db2, run=run, api_key=key)
            mark_completed(db2, tid)
        except Exception as exc:
            mark_failed(db2, tid, str(exc)[:500])
        finally:
            db2.close()

    t = threading.Thread(target=_bg, daemon=True, name=f"task-resume-analysis-{task.id}")
    t.start()
    _register_thread(task.id, t)
    logger.info("TaskRunner: resumed analysis_run task #%d", task.id)


# ── Matrix batch resume ───────────────────────────────────────────────────────

def _resume_matrix_batch(db: Session, task, payload: dict) -> None:
    """
    Restart an interrupted matrix batch under its original job_id.

    The launcher keeps the proposals already stored in the task progress and only
    scores the targets that were not finished, so no LLM call is paid twice for a
    completed target and an open matrix screen picks the job up again on its next poll.
    """
    if not all([payload.get("matrix_key"), payload.get("project_id"),
                payload.get("direction"), payload.get("targets")]):
        raise ValueError("matrix_batch payload incomplete")

    from api.routes.matrix_batch import launch_batch
    launch_batch(
        project_id  = payload["project_id"],
        matrix_key  = payload["matrix_key"],
        direction   = payload["direction"],
        targets     = payload["targets"],
        api_key     = get_api_key(db) or "",
        skip_scored = bool(payload.get("skip_scored", True)),
        total_cells = payload.get("total_cells"),
        resume_task = task,
    )
    logger.info("TaskRunner: resumed matrix_batch task #%d", task.id)


# ── Signal rerun resume ───────────────────────────────────────────────────────

def _resume_signal_rerun(db: Session, task, payload: dict, docs_done: set) -> None:

    run_id  = payload.get("run_id")
    proj_id = payload.get("project_id")
    api_key = get_api_key(db)
    task_id = task.id

    def _bg(rid=run_id, pid=proj_id, key=api_key, tid=task_id, done=docs_done):
        from core.database import SessionLocal
        from packages.documents.services import corpus_service
        from packages.task_manager.services.task_service import mark_running, mark_completed, mark_failed

        db2 = SessionLocal()
        try:
            mark_running(db2, tid)
            corpus_service.execute_corpus_run(
                db2, run_id=rid, project_id=pid, api_key=key,
                task_id=tid, skip_doc_ids=done,
            )
            mark_completed(db2, tid)
        except Exception as exc:
            mark_failed(db2, tid, str(exc)[:500])
        finally:
            db2.close()

    t = threading.Thread(target=_bg, daemon=True, name=f"task-resume-rerun-{task.id}")
    t.start()
    _register_thread(task.id, t)
    logger.info("TaskRunner: resumed signal_rerun task #%d", task.id)
