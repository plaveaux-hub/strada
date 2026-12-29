"""
matrix_batch.py — Background AI Mapping batch jobs.

Architecture:
  POST /{matrix_key}/ai-suggest/batch/start   → start a background job, return job_id
  GET  /{matrix_key}/ai-suggest/batch/{id}    → poll status + partial results
  POST /{matrix_key}/ai-suggest/batch/{id}/cancel → cancel running job

Each job runs in a daemon thread. Results accumulate in an in-memory store
(AiBatchJob) and are returned incrementally on each poll.

Every job is also recorded as a ``matrix_batch`` background task: it shows in the
task panel, can be stopped from there, and its progress (targets done, proposals)
is written after each target. After a restart the task runner calls
``launch_batch(resume_task=...)``: the job comes back under the same job_id, keeps
the proposals already produced and only scores the targets that were not finished.
A poll for a job that is no longer in memory is answered from the stored task.

The store is keyed by job_id (UUID). Jobs expire after JOB_TTL_S seconds.
Maximum MAX_JOBS concurrent jobs per server instance.
"""
from core.timeutil import utcnow

import logging
import time as _time
from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from core.database import get_db
from core.auth import get_current_user
from core.errors import internal_error_ref

logger = logging.getLogger("strada.matrix_batch")

# ── In-memory job store ───────────────────────────────────────────────────────

JOB_TTL_S = 3600
MAX_JOBS   = 20

JobStatus = Literal["pending", "running", "completed", "cancelled", "error"]

import threading as _threading
import uuid as _uuid

class AiBatchJob:
    def __init__(self, job_id: str, total: int):
        self.job_id       = job_id
        self.status: JobStatus = "pending"
        self.total        = total
        self.processed    = 0
        self.inner_scored = 0
        self.inner_total  = 0
        self._inner_total_preset = False   # True if client pre-set total_cells
        self.errors       = 0
        self.results      = []
        self.error_msg    = ""
        self.current_label = ""
        self.created_at   = _time.time()
        self.updated_at   = _time.time()
        self.task_id      = None          # id of the matching background task, when recorded
        self.cancel_event = _threading.Event()
        self._lock        = _threading.Lock()

    def set_current_label(self, label: str):
        with self._lock:
            self.current_label = label
            self.updated_at = _time.time()

    def tick(self):
        with self._lock:
            self.updated_at = _time.time()

    def tick_inner(self):
        """Increment inner_scored by 1 — called after each individual cell LLM call."""
        with self._lock:
            self.inner_scored += 1
            self.updated_at = _time.time()

    def set_inner_total(self, n: int):
        with self._lock:
            # If client pre-set inner_total, don't accumulate — total is already known
            if not self._inner_total_preset:
                self.inner_total += n
            self.updated_at = _time.time()

    def add_result(self, result: dict):
        """Push a single result immediately — visible to next poll."""
        with self._lock:
            self.results.append(result)
            self.updated_at = _time.time()

    def add_results(self, new_results: list, had_error: bool = False):
        """Update errors counter after a target completes.
        processed is incremented at the START of each target (not here).
        Results are already in self.results via add_result() calls."""
        with self._lock:
            if had_error:
                self.errors += 1
            self.updated_at = _time.time()

    def to_dict(self) -> dict:
        with self._lock:
            return {
                "ok":            True,
                "job_id":        self.job_id,
                "status":        self.status,
                "total":         self.total,
                "processed":     self.processed,
                "inner_scored":  self.inner_scored,
                "inner_total":   self.inner_total,
                "errors":        self.errors,
                "results":       list(self.results),
                "error_msg":     self.error_msg,
                "current_label": self.current_label,
            }


_JOB_STORE: dict[str, "AiBatchJob"] = {}
_STORE_LOCK = _threading.Lock()


def _register_job(job: "AiBatchJob") -> None:
    with _STORE_LOCK:
        if len(_JOB_STORE) >= MAX_JOBS:
            now = _time.time()
            expired = [k for k, v in _JOB_STORE.items()
                       if now - v.updated_at > JOB_TTL_S]
            for k in expired:
                del _JOB_STORE[k]
        _JOB_STORE[job.job_id] = job


def _get_job(job_id: str) -> "AiBatchJob | None":
    with _STORE_LOCK:
        return _JOB_STORE.get(job_id)


# ── Persistence as a background task ──────────────────────────────────────────
# Best effort by design: a failure to record the task never blocks the scoring itself.

_TASK_TO_JOB_STATUS = {"failed": "error"}


def _task_session():
    from core.database import SessionLocal
    return SessionLocal()


def _create_batch_task(project_id: int, user_id, job_id: str, matrix_key: str, direction: str,
                       targets: list, skip_scored: bool, total_cells) -> "int | None":
    """Record the job as a pending ``matrix_batch`` task. The API key is never stored."""
    try:
        from packages.task_manager.services.task_service import create_task
        db = _task_session()
        try:
            task = create_task(
                db, task_type="matrix_batch", project_id=project_id, launched_by=user_id,
                payload={"job_id": job_id, "project_id": project_id, "matrix_key": matrix_key,
                         "direction": direction, "targets": targets,
                         "skip_scored": skip_scored, "total_cells": total_cells},
            )
            db.commit()
            return task.id
        finally:
            db.close()
    except Exception as exc:
        logger.warning("ai_batch: job %s could not be recorded as a task: %s", job_id, exc)
        return None


def _save_progress(task_id, job: "AiBatchJob", done_ids: list) -> None:
    if task_id is None:
        return
    try:
        import json as _json
        from sqlalchemy import text as _text
        snap = job.to_dict()
        progress = {"total": snap["total"], "processed": len(done_ids), "errors": snap["errors"],
                    "inner_scored": snap["inner_scored"], "inner_total": snap["inner_total"],
                    "results": snap["results"], "done_source_ids": list(done_ids)}
        db = _task_session()
        try:
            db.execute(_text("UPDATE background_tasks SET progress=:p, updated_at=:ts WHERE id=:id"),
                       {"p": _json.dumps(progress, default=str), "ts": utcnow(), "id": task_id})
            db.commit()
        finally:
            db.close()
    except Exception as exc:
        logger.warning("ai_batch: progress of task #%s not saved: %s", task_id, exc)


def _set_task_status(task_id, status: str, error_msg: str = "") -> None:
    if task_id is None:
        return
    try:
        from packages.task_manager.services import task_service as _ts
        db = _task_session()
        try:
            if status == "running":
                _ts.mark_running(db, task_id)
            elif status == "completed":
                _ts.mark_completed(db, task_id)
            elif status == "cancelled":
                _ts.mark_cancelled(db, task_id)
            else:
                _ts.mark_failed(db, task_id, error_msg[:500])
        finally:
            db.close()
    except Exception as exc:
        logger.warning("ai_batch: status %s of task #%s not saved: %s", status, task_id, exc)


def _task_was_stopped(task_id) -> bool:
    """True when the task was stopped from the task panel."""
    if task_id is None:
        return False
    try:
        from packages.task_manager.services.task_service import is_cancelled
        db = _task_session()
        try:
            return is_cancelled(db, task_id)
        finally:
            db.close()
    except Exception:
        return False


def _find_task_for_job(db, project_id: int, job_id: str):
    """The stored task of a job, looked up by the job_id kept in its payload."""
    if not job_id or not all(c in "0123456789abcdef" for c in job_id):
        return None
    from packages.task_manager.models.task_models import BackgroundTask
    return (
        db.query(BackgroundTask)
        .filter(BackgroundTask.task_type == "matrix_batch",
                BackgroundTask.project_id == project_id,
                BackgroundTask.payload.like(f'%"job_id": "{job_id}"%'))
        .order_by(BackgroundTask.id.desc())
        .first()
    )


def _stored_job_dict(task) -> dict:
    """Poll answer for a job that is no longer in memory, rebuilt from its task."""
    p = task.get_progress() or {}
    total = p.get("total") or len((task.get_payload() or {}).get("targets", []))
    return {
        "ok": True, "job_id": (task.get_payload() or {}).get("job_id"),
        "status": _TASK_TO_JOB_STATUS.get(task.status, task.status),
        "total": total, "processed": p.get("processed", 0),
        "inner_scored": p.get("inner_scored", 0), "inner_total": p.get("inner_total", 0),
        "errors": p.get("errors", 0), "results": p.get("results", []),
        "error_msg": task.error_msg or "", "current_label": "",
    }


def launch_batch(*, project_id: int, matrix_key: str, direction: str, targets: list, api_key: str,
                 skip_scored: bool = True, total_cells=None, user_id=None,
                 resume_task=None) -> "AiBatchJob":
    """
    Start (or, with ``resume_task``, restart) a batch job in a daemon thread and return it.

    Shared by the batch route, the single-source route and the task runner, so every
    job is recorded, stoppable from the task panel and resumable after a restart.
    """
    done_ids: list = []
    if resume_task is not None:
        prior    = resume_task.get_progress() or {}
        job_id   = (resume_task.get_payload() or {}).get("job_id") or _uuid.uuid4().hex
        task_id  = resume_task.id
        done_ids = [str(x) for x in prior.get("done_source_ids", [])]
    else:
        prior, job_id = {}, _uuid.uuid4().hex
        task_id = _create_batch_task(project_id, user_id, job_id, matrix_key, direction,
                                     targets, skip_scored, total_cells)

    job = AiBatchJob(job_id=job_id, total=len(targets))
    job.project_id = project_id
    job.task_id = task_id
    if prior:
        job.results      = list(prior.get("results", []))
        job.errors       = int(prior.get("errors", 0))
        job.inner_scored = int(prior.get("inner_scored", 0))
        job.processed    = len(done_ids)
    if total_cells and isinstance(total_cells, int) and total_cells > 0:
        # Pre-set by the client: avoids accumulation drift during the run.
        job.inner_total = total_cells
        job._inner_total_preset = True
    _register_job(job)

    def _tick_inner():
        job.tick_inner()
        if _task_was_stopped(task_id):
            job.cancel_event.set()

    def _run():
        job.status = "running"
        _set_task_status(task_id, "running")
        for t in targets:
            sid = str(t.get("source_id", ""))
            if sid in done_ids:
                continue
            if job.cancel_event.is_set() or _task_was_stopped(task_id):
                job.cancel_event.set()
                break
            # Increment processed immediately — UI shows "X / total" while row is running
            with job._lock:
                job.processed += 1
                job.updated_at = _time.time()
            try:
                results = _run_single_target(
                    project_id  = project_id,
                    matrix_key  = matrix_key,
                    direction   = direction,
                    source_id   = sid,
                    source_type = t.get("source_type", "project_node"),
                    label       = t.get("label", ""),
                    api_key     = api_key,
                    skip_scored          = skip_scored,
                    cancel_event         = job.cancel_event,
                    tick_fn              = job.tick,
                    tick_inner_fn        = _tick_inner,
                    set_inner_total_fn   = job.set_inner_total,
                    set_current_label_fn = job.set_current_label,
                    emit_result_fn       = job.add_result,
                )
                job.add_results(results, had_error=False)
            except Exception as _e:
                logger.warning("ai_batch target %s error: %s", sid, _e)
                job.add_results([], had_error=True)
            if not job.cancel_event.is_set():
                # A target stopped half-way is not "done": it is scored again on resume.
                done_ids.append(sid)
            _save_progress(task_id, job, done_ids)
        job.status = "cancelled" if job.cancel_event.is_set() else "completed"
        _set_task_status(task_id, job.status)

    _threading.Thread(target=_run, daemon=True, name=f"ai-batch-{job_id}").start()
    logger.info("ai_batch: job %s %s — %d targets (%d already done), matrix=%s dir=%s task=%s",
                job_id, "resumed" if resume_task is not None else "started",
                len(targets), len(done_ids), matrix_key, direction, task_id)
    return job


# ── Router ────────────────────────────────────────────────────────────────────

router = APIRouter(
    prefix="/projects/{project_id}/matrix",
    tags=["matrix"],
)


@router.post("/{matrix_key}/ai-suggest/batch/start", response_class=JSONResponse)
async def start_batch_job(
    request: Request,
    project_id: int,
    matrix_key: str,
    db: Session = Depends(get_db),
):
    """
    Start a background AI mapping batch job.

    Body:
        {
            "direction": "row" | "column",
            "targets": [{"source_id": str, "source_type": str, "label": str}, ...]
        }

    Returns:
        { "ok": true, "job_id": "...", "total": N }
    """
    if matrix_key not in ("bt_cc", "cc_bp", "bp_dc"):
        return JSONResponse({"error": "AI suggest only for bt_cc / cc_bp / bp_dc"}, status_code=400)

    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    body        = await request.json()
    direction   = body.get("direction", "row")
    from core.api_helpers import body_rows
    targets     = body_rows(body.get("targets"))
    skip_scored = bool(body.get("skip_scored", True))   # default: skip manually-scored cells

    # Filter out placeholder targets (empty or non-numeric source_id)
    targets = [
        t for t in targets
        if str(t.get("source_id", "")).strip()
        and str(t.get("source_id", "")).strip().lstrip("-").isdigit()
    ]
    if not targets:
        return JSONResponse({"error": "No valid targets provided"}, status_code=400)
    if direction not in ("row", "column"):
        return JSONResponse({"error": "direction must be 'row' or 'column'"}, status_code=400)

    # Resolve API key once
    from api.routes.matrix import _get_api_key_static
    api_key = _get_api_key_static(db)
    from core.pipeline._anthropic import unavailable_reason
    reason = unavailable_reason(db, api_key)          # a local engine needs no key
    if reason:
        return JSONResponse({"error": reason}, status_code=400)

    job = launch_batch(
        project_id=project_id, matrix_key=matrix_key, direction=direction, targets=targets,
        api_key=api_key, skip_scored=skip_scored, total_cells=body.get("total_cells"),
        user_id=user.id,
    )
    job_id = job.job_id

    return JSONResponse({"ok": True, "job_id": job_id, "task_id": job_id, "total": len(targets)}, status_code=202)


@router.get("/{matrix_key}/ai-suggest/batch/{job_id}", response_class=JSONResponse)
def poll_batch_job(
    request: Request,
    project_id: int,
    matrix_key: str,
    job_id: str,
    db: Session = Depends(get_db),
):
    """Poll a running batch job for status and partial results."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    job = _get_job(job_id)
    if job is not None and getattr(job, "project_id", project_id) != project_id:
        job = None   # a job of another project is not visible from this one
    if not job:
        # Not in memory (restart, or expired from the store): answer from the stored task.
        task = _find_task_for_job(db, project_id, job_id)
        if not task:
            return JSONResponse({"ok": False, "error": "Job not found"}, status_code=404)
        return JSONResponse(_stored_job_dict(task))

    return JSONResponse(job.to_dict())


@router.post("/{matrix_key}/ai-suggest/batch/{job_id}/cancel", response_class=JSONResponse)
def cancel_batch_job(
    request: Request,
    project_id: int,
    matrix_key: str,
    job_id: str,
    db: Session = Depends(get_db),
):
    """Cancel a running batch job."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    job = _get_job(job_id)
    if job is not None and getattr(job, "project_id", project_id) != project_id:
        job = None   # a job of another project is not visible from this one
    if not job:
        # Not in memory: stop the stored task so that it is not resumed at the next start.
        task = _find_task_for_job(db, project_id, job_id)
        if not task:
            return JSONResponse({"ok": False, "error": "Job not found"}, status_code=404)
        from packages.task_manager.services.task_service import request_kill
        request_kill(db, task.id)
        return JSONResponse({"ok": True, "job_id": job_id})

    job.cancel_event.set()
    job.status = "cancelled"
    _set_task_status(getattr(job, "task_id", None), "cancelled")
    return JSONResponse({"ok": True, "job_id": job_id})



def _resolve_source_entity(db, project_id: int, matrix_key: str,
                           direction: str, source_id: str) -> tuple:
    """
    Resolve the source entity (name + description) for a matrix AI suggest call.
    Returns (source_name, source_desc) or raises ValueError if not found.
    """
    from core.models import ProjectNode, DOMNode
    if direction == "row":
        src = db.query(ProjectNode).filter(
            ProjectNode.id == int(source_id),
            ProjectNode.project_id == project_id,
        ).first()
        if not src:
            raise ValueError(f"Source ProjectNode {source_id} not found")
        return src.name, (src.description or "")[:600]
    elif matrix_key == "bp_dc":
        src = db.query(DOMNode).filter(DOMNode.id == source_id).first()
        if not src:
            raise ValueError(f"Source DOMNode {source_id} not found")
        return (src.label_en or src.id), (src.definition_en or "")[:600]
    else:
        src = db.query(ProjectNode).filter(
            ProjectNode.id == int(source_id),
            ProjectNode.project_id == project_id,
        ).first()
        if not src:
            raise ValueError(f"Source ProjectNode {source_id} not found")
        return src.name, (src.description or "")[:600]


def _resolve_targets_and_prompt(db, project_id: int, matrix_key: str,
                                 direction: str, matrix_def: dict) -> tuple:
    """
    Resolve target entities and select the appropriate prompt template.
    Returns (targets: list[dict], prompt_template: str).
    """
    from core.models import ProjectNode, DOMNode, DOMActivation
    from api.routes.matrix import (
        _SUGGEST_PROMPT_ROW, _SUGGEST_PROMPT_COLUMN, _SUGGEST_PROMPT_COLUMN_CC_BP,
        _SUGGEST_PROMPT_BT_CC,
    )

    if direction == "row":
        if matrix_def["target_level"] == "dom_node":
            acts = db.query(DOMActivation).filter(
                DOMActivation.project_id == project_id,
                DOMActivation.active == True,
            ).all()
            act_map = {a.dom_node_id: a for a in acts}
            dom_nodes = db.query(DOMNode).filter(
                DOMNode.id.in_(list(act_map.keys()))
            ).all()
            targets = []
            for dn in dom_nodes:
                act = act_map.get(dn.id)
                if act and act.drill_down:
                    l3s = db.query(DOMNode).filter(
                        DOMNode.parent_id == dn.id,
                        DOMNode.level == "l3_sub_capability"
                    ).all()
                    for l3 in l3s:
                        targets.append({
                            "id": l3.id, "type": "dom_node",
                            "name": l3.label_en or l3.id,
                            "desc": (l3.definition_en or "")[:400],
                            "parent_label": dn.label_en,
                        })
                else:
                    targets.append({
                        "id": dn.id, "type": "dom_node",
                        "name": dn.label_en or dn.id,
                        "desc": (dn.definition_en or "")[:400],
                    })
            return targets, _SUGGEST_PROMPT_ROW
        else:
            nodes = db.query(ProjectNode).filter(
                ProjectNode.project_id == project_id,
                ProjectNode.level == matrix_def["target_level"],
                ProjectNode.status == "validated",
            ).all()
            targets = [{"id": str(n.id), "type": "project_node",
                        "name": n.name, "desc": (n.description or "")[:400]}
                       for n in nodes]
            tmpl = _SUGGEST_PROMPT_BT_CC if matrix_key == "bt_cc" else _SUGGEST_PROMPT_ROW
            return targets, tmpl
    else:
        if matrix_key == "cc_bp":
            nodes = db.query(ProjectNode).filter(
                ProjectNode.project_id == project_id,
                ProjectNode.level == matrix_def["source_level"],
                ProjectNode.status == "validated",
            ).all()
            return ([{"id": str(n.id), "type": "project_node",
                      "name": n.name, "desc": (n.description or "")[:400]}
                     for n in nodes], _SUGGEST_PROMPT_COLUMN_CC_BP)
        else:
            nodes = db.query(ProjectNode).filter(
                ProjectNode.project_id == project_id,
                ProjectNode.level == matrix_def["source_level"],
                ProjectNode.status == "validated",
            ).all()
            return ([{"id": str(n.id), "type": "project_node",
                      "name": n.name, "desc": (n.description or "")[:400]}
                     for n in nodes], _SUGGEST_PROMPT_COLUMN)


def _build_edge_map(db, project_id: int, matrix_key: str, direction: str,
                    matrix_def: dict, source_id: str, source_type: str) -> dict:
    """Build a lookup map of existing ProjectEdges for the source entity."""
    from core.models import ProjectEdge
    if direction == "row":
        edges = db.query(ProjectEdge).filter(
            ProjectEdge.project_id  == project_id,
            ProjectEdge.matrix_type == matrix_def["matrix_type"],
            ProjectEdge.source_type == source_type,
            ProjectEdge.source_id   == source_id,
        ).all()
        return {f"{e.target_type}:{e.target_id}": e for e in edges}, edges
    elif matrix_key == "cc_bp":
        edges = db.query(ProjectEdge).filter(
            ProjectEdge.project_id  == project_id,
            ProjectEdge.matrix_type == matrix_def["matrix_type"],
            ProjectEdge.target_type == "project_node",
            ProjectEdge.target_id   == source_id,
        ).all()
        return {f"project_node:{e.source_id}": e for e in edges}, edges
    else:
        edges = db.query(ProjectEdge).filter(
            ProjectEdge.project_id  == project_id,
            ProjectEdge.matrix_type == matrix_def["matrix_type"],
            ProjectEdge.target_type == "dom_node",
            ProjectEdge.target_id   == source_id,
        ).all()
        return {f"project_node:{e.source_id}": e for e in edges}, edges


def _inject_analyst_notes(prompt: str, edges: list, direction: str,
                           impact_labels: dict) -> str:
    """Append analyst notes from existing scored edges to the prompt."""
    try:
        import re as _re

        def _strip(html):
            return _re.sub(r'<[^>]+>', '', html or '').strip()

        note_lines = []
        for e in edges:
            notes = [
                ("Impact",        _strip(e.impact_note)),
                ("Current level", _strip(e.current_note)),
                ("Target level",  _strip(e.target_note)),
                ("Fulfillment",   _strip(e.fulfillment_note)),
            ]
            filled = [(lbl, txt) for lbl, txt in notes if txt]
            if not filled or not e.impact:
                continue
            edge_label = e.target_id if direction == "row" else e.source_id
            impact_lbl = impact_labels.get(e.impact, e.impact or "—")
            note_parts = "; ".join(f"{lbl}: {txt[:120]}" for lbl, txt in filled)
            note_lines.append(f"- [{edge_label}] scored {impact_lbl} — {note_parts}")

        if note_lines:
            prompt += (
                "\n\nANALYST NOTES ON EXISTING SCORED RELATIONSHIPS:\n"
                + "\n".join(note_lines[:8])
                + "\n\nUse these notes to ensure consistency with the analyst's "
                  "established scoring rationale when evaluating the target above."
            )
    except Exception as e:
        logger.debug("matrix_batch: note injection failed — %s", e)
    return prompt


def _build_result_dict(direction: str, matrix_key: str, source_id: str,
                        source_type: str, source_name: str, tgt: dict,
                        current_impact, current_score, edge, ai: dict,
                        score_to_impact: dict, impact_to_score: dict,
                        impact_labels: dict) -> dict:
    """Build the result dict for a single scored cell."""
    proposed_score  = ai.get("proposed_score")
    proposed_impact = score_to_impact.get(proposed_score) if proposed_score is not None else None

    if direction == "row":
        rs_id, rs_type, rs_name = source_id, source_type, source_name
        rt_id, rt_type, rt_name = tgt["id"], tgt["type"], tgt["name"]
    elif matrix_key == "cc_bp":
        rs_id, rs_type, rs_name = tgt["id"], tgt["type"], tgt["name"]
        rt_id, rt_type, rt_name = source_id, "project_node", source_name
    else:
        rs_id, rs_type, rs_name = tgt["id"], tgt["type"], tgt["name"]
        rt_id, rt_type, rt_name = source_id, "dom_node", source_name

    return {
        "source_id":   rs_id, "source_type": rs_type, "source_name": rs_name,
        "target_id":   rt_id, "target_type": rt_type, "target_name": rt_name,
        "current_impact":        current_impact,
        "current_impact_label":  impact_labels.get(current_impact, "—"),
        "current_score":         current_score,
        "has_existing":          edge is not None and edge.impact is not None,
        "proposed_score":        proposed_score,
        "proposed_impact":       proposed_impact,
        "proposed_impact_label": impact_labels.get(proposed_impact, "—"),
        "confidence":            ai.get("confidence", "low"),
        "reasoning":             ai.get("reasoning", ""),
        "is_change":             current_impact != proposed_impact,
        "direction":             direction,
    }


def _score_targets(
    db, project_id, matrix_key, direction, matrix_def,
    source_id, source_type, source_name, source_desc,
    targets, prompt_template, edge_map, edges,
    skip_scored, api_key, cancel_event, tick_fn, tick_inner_fn,
    set_current_label_fn, emit_result_fn,
) -> tuple:
    """
    Score each target against the source using the LLM.
    Returns (results: list, skipped_count: int).
    """
    from api.routes.matrix import _SCORE_TO_IMPACT, _IMPACT_TO_SCORE, _IMPACT_LABELS
    from core.ai_json import safe_parse_ai_json
    from core.pipeline._anthropic import llm_call

    results = []
    skipped_count = 0

    for tgt in targets:
        edge = edge_map.get(
            f"{tgt['type']}:{tgt['id']}" if direction == "row"
            else f"project_node:{tgt['id']}"
        )
        current_impact = edge.impact if edge else None
        current_score  = _IMPACT_TO_SCORE.get(current_impact)

        if skip_scored and edge is not None and edge.impact is not None:
            skipped_count += 1
            if tick_inner_fn:
                tick_inner_fn()
            continue

        target_name = tgt["name"]
        if tgt.get("parent_label"):
            target_name = f"{tgt['parent_label']} > {tgt['name']}"

        prompt = prompt_template.format(
            matrix_label  = matrix_def["label"],
            source_name   = source_name,
            source_desc   = source_desc,
            target_name   = target_name,
            target_desc   = tgt.get("desc") or "No description available.",
            current_score = (
                f"{current_score} ({_IMPACT_LABELS.get(current_impact, '—')})"
                if current_score is not None else "Not scored"
            ),
        )

        prompt = _inject_analyst_notes(prompt, edges, direction, _IMPACT_LABELS)

        try:
            from core.pipeline.annotation_prompt_injector import (
                get_annotation_injection, inject_into_prompt,
            )
            _ann = get_annotation_injection(
                project_id, "node", str(source_id), db, max_tokens=400,
            )
            if not _ann.is_empty:
                prompt = inject_into_prompt(prompt, _ann)
        except Exception as _ann_e:
            logger.debug("_score_targets: annotation injection failed — %s", _ann_e)

        if cancel_event and cancel_event.is_set():
            break

        if set_current_label_fn:
            set_current_label_fn(tgt.get("name", str(tgt.get("id", ""))))

        try:
            resp = llm_call(
                {"max_tokens": 300, "messages": [{"role": "user", "content": prompt}]},
                api_key=api_key, timeout=30.0,
            )
            raw = resp.get("content", [{}])[0].get("text", "").strip()
            ai  = safe_parse_ai_json(raw, expect_type=dict) or {
                "proposed_score": None, "confidence": "low",
                "reasoning": "Invalid AI response",
            }
        except Exception as e:
            ai = {"proposed_score": None, "confidence": "low",
                  "reasoning": f"AI error: {internal_error_ref(e)}"}

        if tick_fn:
            tick_fn()
        if tick_inner_fn:
            tick_inner_fn()

        _res = _build_result_dict(
            direction, matrix_key, source_id, source_type, source_name,
            tgt, current_impact, current_score, edge, ai,
            _SCORE_TO_IMPACT, _IMPACT_TO_SCORE, _IMPACT_LABELS,
        )
        results.append(_res)
        if emit_result_fn:
            emit_result_fn(_res)

    return results, skipped_count


def _run_single_target(
    project_id: int,
    matrix_key: str,
    direction: str,
    source_id: str,
    source_type: str,
    label: str,
    api_key: str,
    skip_scored: bool = True,
    cancel_event=None,
    tick_fn=None,
    tick_inner_fn=None,
    set_inner_total_fn=None,
    set_current_label_fn=None,
    emit_result_fn=None,
) -> list:
    """
    Run AI suggest for a single source entity.
    Opens its own DB session (thread-safe). Returns list of result dicts.
    """
    from core.database import SessionLocal
    from api.routes.matrix import MATRICES

    db = SessionLocal()
    try:
        matrix_def = MATRICES[matrix_key]

        try:
            source_name, source_desc = _resolve_source_entity(
                db, project_id, matrix_key, direction, source_id
            )
        except ValueError:
            return []

        targets, prompt_template = _resolve_targets_and_prompt(
            db, project_id, matrix_key, direction, matrix_def
        )
        if not targets:
            return []

        if set_inner_total_fn:
            set_inner_total_fn(len(targets))

        edge_map, edges = _build_edge_map(
            db, project_id, matrix_key, direction, matrix_def, source_id, source_type
        )

        results, skipped_count = _score_targets(
            db=db, project_id=project_id, matrix_key=matrix_key,
            direction=direction, matrix_def=matrix_def,
            source_id=source_id, source_type=source_type,
            source_name=source_name, source_desc=source_desc,
            targets=targets, prompt_template=prompt_template,
            edge_map=edge_map, edges=edges,
            skip_scored=skip_scored, api_key=api_key,
            cancel_event=cancel_event, tick_fn=tick_fn,
            tick_inner_fn=tick_inner_fn, set_current_label_fn=set_current_label_fn,
            emit_result_fn=emit_result_fn,
        )

        if skipped_count:
            logger.debug(
                "_run_single_target: skipped %d already-scored cell(s) for source %s",
                skipped_count, source_id,
            )
        return results

    finally:
        db.close()
