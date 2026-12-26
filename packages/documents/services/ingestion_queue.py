"""
ingestion_queue — background triage of uploaded documents with a pool of workers (1 Dec 2026).

Uploading thousands of files used to triage each one inside its own upload request, one after the other: text
extraction, segmentation and AI classification in series. Now an upload only stores the file and queues it; a pool
of workers triages the queue in the background, each with its own database session, so extraction and
segmentation of one file overlap the AI calls of the others.

- Pool size: STRADA_INGEST_WORKERS, else the setting `ingestion.workers`, else by AI backend — 2 for a local Ollama
  (a 4 GB GPU answers one request at a time; the second worker keeps the CPU busy meanwhile), 6 for the cloud API,
  4 for the mock backend — never more than the processor cores minus two.
- Order: e-mails by sending date (an original is triaged before its replies, so their quoted history is set aside
  at no AI cost), other files in upload order.
- Metadata in shared batches: the DOM metadata of passages is classified ten passages per AI call across documents,
  instead of one call per document (an e-mail has one or two passages: one call each before).
- Restart-safe: what was queued or running when the server stopped is queued again at startup, and passages still
  waiting for their metadata are classified again.
- Progress: `progress(project_id)`.
"""
from __future__ import annotations

import heapq
import logging
import os
import threading
import time
from typing import Optional

logger = logging.getLogger("strada.ingestion")

QUEUED, RUNNING, DONE, FAILED = "queued", "running", "done", "failed"
IDLE_EXIT_SECONDS = 30


def pool_size(db=None) -> int:
    env = os.environ.get("STRADA_INGEST_WORKERS", "").strip()
    n = None
    if env.isdigit():
        n = int(env)
    elif db is not None:
        try:
            from core.models import get_setting
            raw = (get_setting(db, "ingestion.workers", "") or "").strip()
            n = int(raw) if raw.isdigit() else None
        except Exception:
            n = None
    if not n:
        try:
            from core.pipeline._anthropic import _get_backend_config
            backend = _get_backend_config(db)["backend"]
        except Exception:
            backend = "anthropic"
        n = {"ollama": 2, "mock": 4}.get(backend, 6)
    cap = max(1, (os.cpu_count() or 4) - 2)
    return max(1, min(n, cap, 16))


def order_key(path: str, file_type: str, fallback: str) -> str:
    """E-mails by sending date, then the rest in upload order."""
    if (file_type or "").lower() in ("msg", "eml"):
        try:
            from packages.documents.services.metadata_hints_service import _mail_date
            d = _mail_date(path)
            if d:
                return "0" + d
        except Exception as exc:
            logger.debug("order_key: %s unreadable: %s", path, exc)
    return "1" + fallback


class _Queue:
    def __init__(self):
        self._heap: list = []
        self._known: set = set()
        self._cv = threading.Condition()
        self._workers = 0
        self._busy = 0

    def put(self, doc_id: int, key: str):
        with self._cv:
            if doc_id in self._known:
                return
            self._known.add(doc_id)
            heapq.heappush(self._heap, (key or "", doc_id))
            self._cv.notify()

    def get(self, timeout: float) -> Optional[int]:
        with self._cv:
            end = time.monotonic() + timeout
            while not self._heap:
                left = end - time.monotonic()
                if left <= 0:
                    return None
                self._cv.wait(left)
            _, doc_id = heapq.heappop(self._heap)
            self._known.discard(doc_id)
            self._busy += 1
            return doc_id

    def done(self):
        with self._cv:
            self._busy -= 1

    def size(self) -> int:
        with self._cv:
            return len(self._heap)

    def start_workers(self, n: int):
        with self._cv:
            missing = n - self._workers
            self._workers += max(0, missing)
        for i in range(max(0, missing)):
            threading.Thread(target=_worker_loop, name=f"strada-ingest-{i}", daemon=True).start()

    def worker_exit(self):
        with self._cv:
            self._workers -= 1

    def idle(self) -> bool:
        with self._cv:
            return not self._heap and self._busy == 0


QUEUE = _Queue()
METADATA_BATCH = 10
_pending: list = []                     # passage ids waiting for their DOM metadata
_pending_lock = threading.Lock()


def enqueue(db, doc, path: str) -> None:
    """Mark a stored document as queued (caller commits) and hand it to the pool after the commit."""
    doc.ingest_state = QUEUED
    doc.ingest_key = order_key(path, doc.file_type, f"{doc.id:012d}" if doc.id else "")


def start(db, doc_ids_and_keys) -> None:
    for doc_id, key in doc_ids_and_keys:
        QUEUE.put(doc_id, key)
    if os.environ.get("STRADA_INGEST_SYNC", "").lower() in ("1", "true"):     # tests: run inline, deterministic
        while True:
            doc_id = QUEUE.get(0)
            if doc_id is None:
                break
            try:
                process(doc_id)
            finally:
                QUEUE.done()
        flush_metadata(force=True)
        return
    QUEUE.start_workers(pool_size(db))


def _worker_loop():
    try:
        while True:
            doc_id = QUEUE.get(5)
            if doc_id is None:
                flush_metadata(force=True)                  # queue drained: classify the remainder
                doc_id = QUEUE.get(IDLE_EXIT_SECONDS)
                if doc_id is None:
                    return
            try:
                process(doc_id)
            except Exception as exc:                       # a worker never dies on one bad file
                logger.warning("ingestion: document #%s failed: %s", doc_id, exc)
            finally:
                QUEUE.done()
    finally:
        QUEUE.worker_exit()


LOCK_RETRIES = 4          # SQLite "database is locked": another writer held the base longer than busy_timeout


def _is_lock_error(exc: Exception) -> bool:
    text_ = str(exc).lower()
    return "database is locked" in text_ or "database is busy" in text_


def process(doc_id: int) -> str:
    """Triage one queued document; a busy database is waited for, never turned into a failed document."""
    for attempt in range(1, LOCK_RETRIES + 1):
        try:
            return _process_once(doc_id)
        except Exception as exc:
            if not _is_lock_error(exc):
                raise
            logger.info("ingestion: #%s waits for the database (attempt %d/%d)", doc_id, attempt, LOCK_RETRIES)
            time.sleep(3 * attempt)
    _requeue_later(doc_id)
    return QUEUED


def _requeue_later(doc_id: int) -> None:
    """Still locked after the retries: back to the queue, so the next start triages it."""
    from core.database import SessionLocal
    from core.models import ProjectDocument
    db = SessionLocal()
    try:
        doc = db.query(ProjectDocument).filter(ProjectDocument.id == doc_id).first()
        if doc is not None:
            doc.ingest_state = QUEUED
            db.commit()
        logger.warning("ingestion: #%s left queued — the database stayed locked", doc_id)
    except Exception as exc:
        db.rollback()
        logger.warning("ingestion: #%s could not be re-queued: %s", doc_id, exc)
    finally:
        db.close()


def _process_once(doc_id: int) -> str:
    """Triage one queued document in its own session. Returns the final state."""
    from core.database import SessionLocal
    from core.models import Project, ProjectDocument, get_project_upload_dir
    from core.ai_json import get_api_key
    db = SessionLocal()
    try:
        doc = db.query(ProjectDocument).filter(ProjectDocument.id == doc_id).first()
        if doc is None or doc.ingest_state not in (QUEUED, RUNNING):
            return "skipped"
        doc.ingest_state = RUNNING
        db.commit()
        project = db.query(Project).filter(Project.id == doc.project_id).first()
        path = os.path.join(get_project_upload_dir(db, project), f"{doc.file_hash[:16]}_{doc.filename}")
        from api.routes.documents_crud import _triage_single
        try:
            info = _triage_single(db, doc, path, get_api_key(db), doc.document_type or "other", defer_metadata=True)
            if _is_lock_error(Exception(doc.parse_error or "")):
                raise RuntimeError(doc.parse_error)     # caught below: rolled back, then retried
            doc.ingest_state = FAILED if doc.status == "error" else DONE
        except Exception as exc:
            db.rollback()
            if _is_lock_error(exc):
                raise                                   # transient: process() waits and tries again
            doc = db.query(ProjectDocument).filter(ProjectDocument.id == doc_id).first()
            doc.ingest_state, doc.status = FAILED, "error"
            doc.parse_error = f"Background triage failed: {exc}"[:500]
            info = doc.parse_error
        db.commit()
        if doc.ingest_state == DONE:
            _queue_metadata(db, doc)
        logger.info("ingestion: #%s %s — %s", doc_id, doc.ingest_state, info)
        state = doc.ingest_state
    finally:
        db.close()
    flush_metadata()
    return state


def _waiting_passages(db, doc_ids) -> list:
    from core.models import DocumentPassage
    rows = (db.query(DocumentPassage.id, DocumentPassage.chunk_metadata)
            .filter(DocumentPassage.document_id.in_(list(doc_ids)))
            .filter((DocumentPassage.metadata_skipped == False) | (DocumentPassage.metadata_skipped == None))  # noqa: E712
            .all())
    return [pid for pid, meta in rows if not meta or '"maturity_relevance"' not in meta]


def _queue_metadata(db, doc) -> None:
    ids = _waiting_passages(db, [doc.id])
    if not ids:
        doc.metadata_ready = True
        db.commit()
        return
    with _pending_lock:
        _pending.extend(ids)


def flush_metadata(force: bool = False) -> int:
    """Classify waiting passages ten per call. Without `force`, only full batches."""
    done = 0
    while True:
        with _pending_lock:
            if not _pending or (len(_pending) < METADATA_BATCH and not force):
                return done
            batch, _pending[:METADATA_BATCH] = _pending[:METADATA_BATCH], []
        done += _classify_batch(batch)


def _classify_batch(ids: list) -> int:
    from core.ai_json import get_api_key
    from core.database import SessionLocal
    from core.models import DocumentPassage, ProjectDocument
    from core.pipeline.classify_service import apply_chunk_metadata
    from core.pipeline.signal_service import classify_chunk_metadata
    db = SessionLocal()
    try:
        api_key = get_api_key(db)
        passages = db.query(DocumentPassage).filter(DocumentPassage.id.in_(ids)).all()
        if not passages:
            return 0
        doc_ids = {p.document_id for p in passages}
        if api_key:
            results = classify_chunk_metadata(passages, api_key=api_key, batch_size=METADATA_BATCH)
            apply_chunk_metadata(passages, results)
            db.commit()
        for d in db.query(ProjectDocument).filter(ProjectDocument.id.in_(list(doc_ids))).all():
            if not _waiting_passages(db, [d.id]) or not api_key:
                d.metadata_ready = True
        db.commit()
        return len(passages)
    except Exception as exc:
        db.rollback()
        logger.warning("ingestion: metadata batch failed (%d passages): %s", len(ids), exc)
        return 0
    finally:
        db.close()


def resume_at_startup() -> int:
    """Queue again what was queued or running when the server stopped."""
    from core.database import SessionLocal
    from core.models import ProjectDocument
    db = SessionLocal()
    try:
        rows = db.query(ProjectDocument).filter(ProjectDocument.ingest_state.in_((QUEUED, RUNNING))).all()
        # An upload interrupted before its triage ended (any version): stored, never parsed
        stranded = (db.query(ProjectDocument)
                    .filter(ProjectDocument.ingest_state.is_(None), ProjectDocument.status.in_(("uploaded", "parsing")))
                    .all())
        for d in stranded:
            d.ingest_key = d.ingest_key or f"1{d.id:012d}"
        rows += stranded
        for d in rows:
            d.ingest_state = QUEUED
        db.commit()
        waiting = [d.id for d in db.query(ProjectDocument.id).filter(ProjectDocument.ingest_state == DONE,
                                                                     ProjectDocument.metadata_ready == False)]  # noqa: E712
        if waiting:
            with _pending_lock:
                _pending.extend(_waiting_passages(db, waiting))
        if rows or waiting:
            start(db, [(d.id, d.ingest_key or "") for d in rows])
        return len(rows)
    finally:
        db.close()


def progress(db, project_id: int) -> dict:
    from sqlalchemy import func
    from core.models import ProjectDocument
    rows = (db.query(ProjectDocument.ingest_state, func.count(ProjectDocument.id))
            .filter(ProjectDocument.project_id == project_id, ProjectDocument.ingest_state.isnot(None))
            .group_by(ProjectDocument.ingest_state).all())
    counts = {s: n for s, n in rows}
    total = sum(counts.values())
    with _pending_lock:
        waiting = len(_pending)
    return {"queued": counts.get(QUEUED, 0), "running": counts.get(RUNNING, 0), "done": counts.get(DONE, 0),
            "failed": counts.get(FAILED, 0), "total": total, "workers": pool_size(db), "metadata_waiting": waiting,
            "active": counts.get(QUEUED, 0) + counts.get(RUNNING, 0) + waiting > 0}
