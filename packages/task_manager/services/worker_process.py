"""
worker_process.py — Universal worker entrypoint for all LLM background tasks.

Each task runs in a dedicated child process (multiprocessing.Process).
The parent can kill it instantly with proc.kill() (SIGKILL) at any time,
even when the child is blocked waiting for an LLM response.

The child:
1. Opens its own DB connection (never shares with parent)
2. Writes worker_pid to background_tasks immediately
3. Marks task running
4. Executes the task handler for its task_type
5. Writes results to background_tasks.progress (JSON)
6. Marks completed / failed on exit

All state is in the DB. No shared memory. No flags to poll.
Kill = OS kills the process = instant resource release.
"""
from core.timeutil import utcnow

import json
import logging
import os
import sys
import traceback
from core.api_helpers import get_api_key

# ── Child process logging ────────────────────────────────────────────────────
# On Windows spawn, the child does NOT inherit the parent's log handlers.
# We configure logging here so worker logs go to the same rotating file as the parent.

def _setup_worker_logging():
    import os, logging.handlers
    fmt = logging.Formatter(
        "%(asctime)s\t%(levelname)s\t[%(name)s/worker-%(process)d]\t%(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )
    root = logging.getLogger()
    root.setLevel(logging.INFO)

    # stderr handler (always)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    root.addHandler(sh)

    # File handler — same log file as parent (WAL mode makes concurrent writes safe)
    try:
        log_dir = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(
                os.path.dirname(os.path.abspath(__file__))
            ))),
            "logs"
        )
        os.makedirs(log_dir, exist_ok=True)
        log_path = os.path.join(log_dir, "strada.log")
        fh = logging.handlers.RotatingFileHandler(
            log_path, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8"
        )
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except Exception as e:
        print(f"[worker] Could not open log file: {e}")

_setup_worker_logging()
logger = logging.getLogger("strada.worker")


# ── Entrypoint (called by multiprocessing.Process) ────────────────────────────

def worker_entrypoint(task_id: int, task_type: str, payload: dict) -> None:
    """
    Child process main function.

    This is the only function that runs in the child process.
    All imports happen here (required for Windows 'spawn' mode).
    """
    logger.info("worker: starting task #%d type=%s pid=%d", task_id, task_type, os.getpid())
    # Write PID to DB immediately so Kill can target this process
    _write_pid(task_id)

    try:
        _run_task(task_id, task_type, payload)
    except SystemExit:
        # Graceful exit (e.g. from SIGTERM)
        _mark_status(task_id, "cancelled")
        sys.exit(0)
    except Exception as exc:
        logger.error("Worker task #%d crashed: %s\n%s", task_id, exc, traceback.format_exc())
        _mark_status(task_id, "failed", error_msg=str(exc)[:1000])
        sys.exit(1)


# ── Task dispatcher ───────────────────────────────────────────────────────────

def _run_task(task_id: int, task_type: str, payload: dict) -> None:
    from packages.task_manager.models.task_models import (
        TASK_TYPE_CORPUS_RUN, TASK_TYPE_ANALYSIS_RUN,
        TASK_TYPE_MATRIX_BATCH, TASK_TYPE_SIGNAL_RERUN,
    )

    _mark_status(task_id, "running")

    if task_type == TASK_TYPE_MATRIX_BATCH:
        _handle_matrix_batch(task_id, payload)
    elif task_type == TASK_TYPE_CORPUS_RUN:
        _handle_corpus_run(task_id, payload)
    elif task_type == TASK_TYPE_ANALYSIS_RUN:
        _handle_analysis_run(task_id, payload)
    elif task_type == TASK_TYPE_SIGNAL_RERUN:
        _handle_signal_rerun(task_id, payload)
    elif task_type == "llm_call":
        _handle_llm_call(task_id, payload)
    else:
        raise ValueError(f"Unknown task_type: {task_type!r}")


# ── Matrix batch ──────────────────────────────────────────────────────────────

def _resolve_api_key(payload: dict) -> str:
    """Resolve API key from DB settings — never stored in payload."""
    # First check if caller explicitly passed it (legacy — will be phased out)
    if payload.get("api_key") and not payload["api_key"].startswith("REDACTED"):
        return payload["api_key"]
    # Resolve from DB settings
    from core.database import SessionLocal
    db = SessionLocal()
    try:
        return (
            get_api_key(db)
        )
    finally:
        db.close()


def _handle_matrix_batch(task_id: int, payload: dict) -> None:
    """
    Score a list of matrix (source, target) pairs via LLM.
    Results written to progress.results as they accumulate.
    """
    project_id  = payload["project_id"]
    matrix_key  = payload["matrix_key"]
    direction   = payload["direction"]
    targets     = payload["targets"]
    api_key     = _resolve_api_key(payload)

    total = len(targets)
    results = []
    errors  = 0

    _update_progress(task_id, {
        "total": total, "processed": 0, "errors": 0,
        "results": [], "inner_scored": 0, "inner_total": 0,
    })

    for i, tgt in enumerate(targets):
        source_id   = str(tgt["source_id"])
        source_type = tgt.get("source_type", "project_node")
        label       = tgt.get("label", "")

        logger.info("worker: task #%d — scoring target %d/%d source=%s",
                    task_id, i+1, total, source_id)
        try:
            from api.routes.matrix_batch import _run_single_target
            tgt_results = _run_single_target(
                project_id  = project_id,
                matrix_key  = matrix_key,
                direction   = direction,
                source_id   = source_id,
                source_type = source_type,
                label       = label,
                api_key     = api_key,
            )
            if tgt_results:
                results.extend(tgt_results)
        except Exception as exc:
            logger.warning("matrix_batch task #%d target %s failed: %s", task_id, source_id, exc)
            errors += 1

        _update_progress(task_id, {
            "total": total, "processed": i + 1, "errors": errors,
            "results": results,
        })

    _mark_status(task_id, "completed")
    logger.info("matrix_batch task #%d done — %d results, %d errors", task_id, len(results), errors)


# ── Corpus run ────────────────────────────────────────────────────────────────

def _handle_corpus_run(task_id: int, payload: dict) -> None:
    from core.database import SessionLocal
    from packages.documents.services import corpus_service

    run_id   = payload["run_id"]
    proj_id  = payload["project_id"]
    api_key  = payload.get("api_key", "")
    skip_ids = set(payload.get("skip_doc_ids", []))

    db = SessionLocal()
    try:
        corpus_service.execute_corpus_run(
            db,
            run_id               = run_id,
            project_id           = proj_id,
            api_key              = api_key,
            auto_merge           = payload.get("auto_merge", True),
            confidence_threshold = payload.get("confidence_threshold", 0.8),
            task_id              = task_id,
            skip_doc_ids         = skip_ids,
        )
        _mark_status(task_id, "completed")
    finally:
        db.close()


# ── Analysis run ──────────────────────────────────────────────────────────────

def _handle_analysis_run(task_id: int, payload: dict) -> None:
    from core.database import SessionLocal
    from core.inference import execute_analysis_run
    from core.models import AnalysisRun

    run_id   = payload["run_id"]
    api_key  = payload.get("api_key", "")

    db = SessionLocal()
    try:
        run = db.query(AnalysisRun).filter(AnalysisRun.id == run_id).first()
        if not run:
            raise ValueError(f"AnalysisRun #{run_id} not found")
        # This engine writes its signals at the end only: a resumed run starts again from the first document
        execute_analysis_run(db=db, run=run, api_key=api_key)
        _mark_status(task_id, "completed")
    finally:
        db.close()


# ── Signal rerun ──────────────────────────────────────────────────────────────

def _handle_signal_rerun(task_id: int, payload: dict) -> None:
    from core.database import SessionLocal
    from packages.documents.services import corpus_service

    run_id   = payload["run_id"]
    proj_id  = payload["project_id"]
    api_key  = payload.get("api_key", "")
    skip_ids = set(payload.get("skip_doc_ids", []))

    db = SessionLocal()
    try:
        corpus_service.execute_corpus_run(
            db,
            run_id=run_id, project_id=proj_id, api_key=api_key,
            task_id=task_id, skip_doc_ids=skip_ids,
        )
        _mark_status(task_id, "completed")
    finally:
        db.close()


# ── Generic LLM call (single-shot) ───────────────────────────────────────────

def _handle_llm_call(task_id: int, payload: dict) -> None:
    """
    Single LLM call for UI-initiated point actions.
    call_type selects the handler.
    Results are stored in progress.results.
    """
    call_type = payload.get("call_type")

    handlers = {
        "matrix_suggest":     _llm_matrix_suggest,
        "citizenship_init":   _llm_citizenship_init,
        "roadmap_discover":   _llm_roadmap_discover,
        "nodes_discover":     _llm_nodes_discover,
        "dc_edges_extract":   _llm_dc_edges_extract,
        "org_discover":       _llm_org_discover,
        "brief_generate":     _llm_brief_generate,
        "narrative_generate": _llm_narrative_generate,
    }

    handler = handlers.get(call_type)
    if not handler:
        raise ValueError(f"Unknown llm_call call_type: {call_type!r}")

    _update_progress(task_id, {"status_detail": f"Running {call_type}…"})
    results = handler(payload)
    _update_progress(task_id, {"results": results, "status_detail": "done"})
    _mark_status(task_id, "completed")


def _llm_matrix_suggest(payload: dict) -> list:
    from core.database import SessionLocal
    from api.routes.matrix_batch import _run_single_target
    db = SessionLocal()
    try:
        results = _run_single_target(
            project_id  = payload["project_id"],
            matrix_key  = payload["matrix_key"],
            direction   = payload["direction"],
            source_id   = payload["source_id"],
            source_type = payload.get("source_type", "project_node"),
            label       = payload.get("label", ""),
            api_key     = payload.get("api_key", ""),
        )
        return results or []
    finally:
        db.close()


def _llm_citizenship_init(payload: dict) -> list:
    from core.pipeline._anthropic import llm_call
    from core.ai_json import safe_parse_ai_json

    api_key = payload["api_key"]
    prompt  = payload["prompt"]

    _payload = {
                "max_tokens": 6000,
        "messages":   [{"role": "user", "content": prompt}],
    }
    resp = llm_call(_payload, api_key=api_key, timeout=90.0)
    raw  = resp.get("content", [{}])[0].get("text", "")
    return safe_parse_ai_json(raw, expect_type=list) or []


def _llm_roadmap_discover(payload: dict) -> list:
    from core.pipeline._anthropic import llm_call
    from core.ai_json import safe_parse_ai_json

    api_key = payload["api_key"]
    prompt  = payload["prompt"]

    _payload = {
                "max_tokens": 4000,
        "messages":   [{"role": "user", "content": prompt}],
    }
    resp = llm_call(_payload, api_key=api_key, timeout=90.0)
    raw  = resp.get("content", [{}])[0].get("text", "").strip()
    return safe_parse_ai_json(raw, expect_type=list) or []


def _llm_nodes_discover(payload: dict) -> list:
    from core.pipeline._anthropic import llm_call
    from core.ai_json import safe_parse_ai_json

    api_key = payload["api_key"]
    prompt  = payload["prompt"]

    _payload = {
                "max_tokens": 2000,
        "messages":   [{"role": "user", "content": prompt}],
    }
    resp = llm_call(_payload, api_key=api_key, timeout=60.0)
    raw  = resp.get("content", [{}])[0].get("text", "").strip()
    return safe_parse_ai_json(raw, expect_type=list) or []


def _llm_dc_edges_extract(payload: dict) -> list:
    from core.pipeline._anthropic import llm_call
    from core.ai_json import safe_parse_ai_json

    api_key  = payload["api_key"]
    prompts  = payload["prompts"]   # list of {dc_id, prompt}
    results  = []

    for item in prompts:
        _payload = {
                        "max_tokens": 1000,
            "messages":   [{"role": "user", "content": item["prompt"]}],
        }
        try:
            resp = llm_call(_payload, api_key=api_key, timeout=45.0)
            raw  = resp.get("content", [{}])[0].get("text", "").strip()
            proposals = safe_parse_ai_json(raw, expect_type=list) or []
            results.append({"dc_id": item["dc_id"], "proposals": proposals})
        except Exception as e:
            results.append({"dc_id": item["dc_id"], "proposals": [], "error": str(e)})

    return results


def _llm_org_discover(payload: dict) -> list:
    from core.pipeline._anthropic import llm_call
    from core.ai_json import safe_parse_ai_json

    api_key = payload["api_key"]
    prompt  = payload["prompt"]

    _payload = {
                "max_tokens": 4000,
        "messages":   [{"role": "user", "content": prompt}],
    }
    resp = llm_call(_payload, api_key=api_key, timeout=90.0)
    raw  = resp.get("content", [{}])[0].get("text", "").strip()
    return safe_parse_ai_json(raw, expect_type=list) or []


def _llm_brief_generate(payload: dict) -> dict:
    from core.database import SessionLocal
    from packages.decisions.services.llm_narrative_service import generate_brief_with_llm

    db = SessionLocal()
    try:
        brief = generate_brief_with_llm(db, payload["case_id"], payload["user_id"])
        return {"brief": brief}
    finally:
        db.close()


def _llm_narrative_generate(payload: dict) -> dict:
    from core.database import SessionLocal
    from packages.decisions.services.llm_narrative_service import generate_excom_narrative

    db = SessionLocal()
    try:
        narrative = generate_excom_narrative(db, payload["review_id"], payload["user_id"])
        return {"narrative": narrative}
    finally:
        db.close()


# ── DB helpers (child uses its own session) ───────────────────────────────────

def _write_pid(task_id: int) -> None:
    try:
        from core.database import SessionLocal
        from sqlalchemy import text
        db = SessionLocal()
        try:
            db.execute(
                text("UPDATE background_tasks SET worker_pid=:pid WHERE id=:id"),
                {"pid": os.getpid(), "id": task_id},
            )
            db.commit()
        finally:
            db.close()
    except Exception as e:
        logger.warning("worker: could not write PID for task #%d: %s", task_id, e)


def _mark_status(task_id: int, status: str, error_msg: str = "") -> None:
    try:
        from core.database import SessionLocal
        from sqlalchemy import text
        db = SessionLocal()
        try:
            now = utcnow()
            if status in ("completed", "failed", "cancelled"):
                db.execute(
                    text("""UPDATE background_tasks
                            SET status=:s, updated_at=:ts, completed_at=:ts,
                                error_msg=:err, worker_pid=NULL
                            WHERE id=:id"""),
                    {"s": status, "ts": now, "err": error_msg[:1000], "id": task_id},
                )
            else:
                db.execute(
                    text("UPDATE background_tasks SET status=:s, updated_at=:ts WHERE id=:id"),
                    {"s": status, "ts": now, "id": task_id},
                )
            db.commit()
        finally:
            db.close()
    except Exception as e:
        logger.error("worker: could not set status=%s for task #%d: %s", status, task_id, e)


def _update_progress(task_id: int, progress: dict) -> None:
    try:
        from core.database import SessionLocal
        from sqlalchemy import text
        db = SessionLocal()
        try:
            db.execute(
                text("""UPDATE background_tasks
                        SET progress=:p, updated_at=:ts
                        WHERE id=:id"""),
                {"p": json.dumps(progress, default=str), "ts": utcnow(), "id": task_id},
            )
            db.commit()
        finally:
            db.close()
    except Exception as e:
        logger.warning("worker: could not update progress for task #%d: %s", task_id, e)
