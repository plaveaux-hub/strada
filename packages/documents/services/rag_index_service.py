"""
rag_index_service.py — RAG index fingerprints, re-index recommendations and re-indexation jobs.

Why this exists
---------------
The RAG vector stores (pgvector tables / ChromaDB collections, one per project and
index type) hold vectors produced by ONE embedding model. Vectors from different
models live in different spaces and often have different dimensions, so after the
admin switches model the existing stores are silently inconsistent: pgvector's
``vector(N)`` column rejects the new dimension and ChromaDB raises on it, and
``build_*_index`` then degrades the corpus run to keyword matching without a word.

This module makes that state visible and fixable:

    fingerprint   every successful build records which model/encoding produced the
                  index and which items it holds (AppSetting ``rag.index_meta.<pid>.<type>``)
    assessment    compares that fingerprint (and the physical store) with the active
                  or a candidate model and returns one of four levels per index:

                      mandatory     stored vectors cannot be used with the model
                      recommended   usable but stale/unverified; re-index improves results
                      optional      minor difference; refreshed anyway at the next corpus run
                      not_needed    index matches the model and the source data

    re-index      drop + rebuild the stores of selected projects in a background job,
                  verified against the physical store, optionally followed by the
                  existing RAG quality check (precision@k / recall@k / MRR)
    self-healing  ``prepare_store`` (called by ``build_*_index``) drops stores whose
                  vectors cannot coexist with the active model, so a corpus run never
                  falls back to keyword matching just because the model changed

Index data is derived: dropping a store loses nothing that a rebuild does not restore.
"""

import copy
import hashlib
import json
import logging
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Optional
from core.ai_json import JSON_INVALID, safe_json_field

logger = logging.getLogger("strada.rag.reindex")

# ── Levels ────────────────────────────────────────────────────────────────────

LEVEL_MANDATORY   = "mandatory"
LEVEL_RECOMMENDED = "recommended"
LEVEL_OPTIONAL    = "optional"
LEVEL_NOT_NEEDED  = "not_needed"

LEVEL_RANK = {
    LEVEL_NOT_NEEDED:  0,
    LEVEL_OPTIONAL:    1,
    LEVEL_RECOMMENDED: 2,
    LEVEL_MANDATORY:   3,
}

INDEX_TYPES          = ("glossary", "dc")
INDEX_SCHEMA_VERSION = 1      # bump when the indexed text/metadata layout changes
MAX_TRACKED_ITEMS    = 3000   # above this, per-item hashes are not stored

_TENANT       = "default"
_META_KEY     = "rag.index_meta.{project_id}.{index_type}"
_LAST_JOB_KEY = "rag.reindex.last_job"


def worst_level(levels) -> str:
    """Highest-severity level in ``levels`` (not_needed when empty)."""
    best = LEVEL_NOT_NEEDED
    for lv in levels:
        if LEVEL_RANK.get(lv, 0) > LEVEL_RANK[best]:
            best = lv
    return best


# ── Helpers ───────────────────────────────────────────────────────────────────

@contextmanager
def _meta_session():
    """Short-lived session so bookkeeping never commits a caller's transaction."""
    from core.database import SessionLocal
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _active_model_id() -> str:
    """Global default embedding model (the one NEW projects get pinned to)."""
    from packages.documents.services.vector_index_service import _resolve_active_model_id
    return _resolve_active_model_id()


def _model_for(project_id: int) -> str:
    """Embedding model a project really uses: its pin, else the global default."""
    from packages.documents.services.vector_index_service import _resolve_model_id_for
    return _resolve_model_id_for(project_id)


def _item_hash(document: str) -> str:
    return hashlib.sha1(document.encode("utf-8"), usedforsecurity=False).hexdigest()[:8]   # change detection only


def content_fingerprint(ids: list, documents: list) -> dict:
    """
    Compact description of what an index holds: item count, an order-independent
    content hash, and (up to MAX_TRACKED_ITEMS items) a per-item hash map used to
    tell added / changed / removed items apart.
    """
    items = {str(i): _item_hash(d) for i, d in zip(ids, documents)}
    digest = hashlib.sha256(
        "\n".join(f"{k}\x1f{v}" for k, v in sorted(items.items())).encode("utf-8")
    ).hexdigest()[:16]
    return {
        "count": len(items),
        "hash":  digest,
        "items": items if len(items) <= MAX_TRACKED_ITEMS else None,
    }


def current_fingerprint(model_id: str) -> dict:
    """Encoding fingerprint of ``model_id`` as it would be written into an index today."""
    from packages.settings.services.embedding_service import (
        encoding_signature, get_model_dim, get_model_spec,
    )
    spec = get_model_spec(model_id) or {}
    return {
        "model_id":       model_id,
        "dim":            get_model_dim(model_id),
        "encoding_sig":   encoding_signature(model_id),
        "max_seq_length": spec.get("max_seq_length"),
        "schema":         INDEX_SCHEMA_VERSION,
    }


# ── Fingerprint store (AppSetting) ────────────────────────────────────────────

def _meta_key(project_id: int, index_type: str) -> str:
    return _META_KEY.format(project_id=int(project_id), index_type=index_type)


def load_meta(db, project_id: int, index_type: str) -> Optional[dict]:
    """Stored fingerprint of an index, or None (never built / built before tracking)."""
    from packages.settings.services.settings_service import get_setting
    raw = get_setting(db, tenant_id=_TENANT, key=_meta_key(project_id, index_type), default="")
    if not raw:
        return None
    meta = safe_json_field(raw, default=JSON_INVALID)
    return meta if isinstance(meta, dict) else None


def save_meta(db, project_id: int, index_type: str, meta: dict) -> None:
    from packages.settings.services.settings_service import set_setting
    set_setting(
        db,
        tenant_id=_TENANT,
        key=_meta_key(project_id, index_type),
        value=json.dumps(meta, separators=(",", ":")),
        category="integration",
        description="RAG index fingerprint (model, dimension, content) — used for re-index recommendations.",
    )


def delete_meta(db, project_id: int, index_type: str) -> None:
    from packages.settings.services.settings_service import delete_setting
    delete_setting(db, tenant_id=_TENANT, key=_meta_key(project_id, index_type))


def record_build(project_id: int, index_type: str, ids: list, documents: list, *, backend_name: str) -> None:
    """Called after a successful persistent build: remember what produced the index."""
    model_id = _model_for(project_id)
    meta = {
        "v":           1,
        "fingerprint": current_fingerprint(model_id),   # dim is the runtime value: the model is loaded by now
        "backend":     backend_name,
        "built_at":    _now_iso(),
        **content_fingerprint(ids, documents),
    }
    with _meta_session() as db:
        save_meta(db, project_id, index_type, meta)
        db.commit()


# ── Self-healing hook used by build_*_index ───────────────────────────────────

def decide_prepare(meta: Optional[dict], physical: dict, target_fp: dict, source_count: int) -> Optional[str]:
    """
    Pure decision for ``prepare_store``: why the persistent store must be dropped
    before a build, or None to leave it alone.

    Returns one of: "source_empty", "encoding_changed", "dimension_mismatch", "stale_meta"
    ("stale_meta" = nothing to drop physically, only the orphaned fingerprint).
    """
    if not physical.get("exists"):
        return "stale_meta" if meta else None
    if source_count == 0:
        return "source_empty"
    if meta and (meta.get("fingerprint") or {}).get("encoding_sig") != target_fp["encoding_sig"]:
        return "encoding_changed"
    stored_dim = physical.get("dim")
    if stored_dim and stored_dim != target_fp["dim"]:
        return "dimension_mismatch"
    return None


def prepare_store(project_id: int, index_type: str, *, source_count: int) -> Optional[str]:
    """
    Drop a persistent store whose vectors cannot coexist with the active model.

    Without this, ``backend.add`` fails on a dimension change and the corpus run
    silently falls back to keyword matching. Returns the reason when something was
    dropped, else None. A no-op for in-memory backends.
    """
    from packages.documents.services.vector_index_service import drop_store, inspect_store

    physical = inspect_store(project_id, index_type)
    if physical["backend"] is None:
        return None

    target_fp = current_fingerprint(_model_for(project_id))
    with _meta_session() as db:
        meta = load_meta(db, project_id, index_type)
        reason = decide_prepare(meta, physical, target_fp, source_count)
        if reason is None:
            return None
        if reason != "stale_meta":
            drop_store(project_id, index_type)
        delete_meta(db, project_id, index_type)
        db.commit()
    logger.info(
        "RAG index %s/project %s: store reset before build (%s)", index_type, project_id, reason,
    )
    return reason


# ── Assessment ────────────────────────────────────────────────────────────────

def assess_index(
    *,
    meta: Optional[dict],
    physical: dict,
    source: dict,
    target_fp: dict,
    backend_kind: Optional[str],
) -> dict:
    """
    Recommendation for ONE index. Pure function (no I/O) so the rules are testable.

    ``meta``      stored fingerprint or None
    ``physical``  {exists, count, dim} of the persistent store
    ``source``    content_fingerprint() of what a build would index right now
    ``target_fp`` current_fingerprint() of the model being assessed
    Returns {"level", "reason", "params"}; ``reason`` is a stable code the UI translates.
    """
    def out(level: str, reason: str, **params) -> dict:
        return {"level": level, "reason": reason, "params": params}

    if backend_kind is None:
        return out(LEVEL_NOT_NEEDED, "in_memory_backend")

    src_n   = source["count"]
    stored  = int(physical.get("count") or 0)
    exists  = bool(physical.get("exists")) and stored > 0

    if src_n == 0 and not exists:
        return out(LEVEL_NOT_NEEDED, "no_source_items")

    if not exists:
        # Nothing stored: the next corpus run builds it from scratch with the active model.
        return out(LEVEL_OPTIONAL, "never_built" if meta is None else "store_missing")

    if src_n == 0:
        return out(LEVEL_RECOMMENDED, "stale_entries", n=stored)

    stored_dim = physical.get("dim")

    if meta is None:
        # Built before fingerprints existed: the producing model is unknown.
        if stored_dim and stored_dim != target_fp["dim"]:
            return out(LEVEL_MANDATORY, "legacy_dimension_mismatch",
                       stored=stored_dim, target=target_fp["dim"])
        return out(LEVEL_RECOMMENDED, "legacy_unverified")

    fp = meta.get("fingerprint") or {}
    if fp.get("encoding_sig") != target_fp["encoding_sig"]:
        if fp.get("model_id") != target_fp["model_id"]:
            return out(LEVEL_MANDATORY, "model_changed", old=fp.get("model_id") or "?")
        return out(LEVEL_MANDATORY, "encoding_changed")

    if stored_dim and stored_dim != target_fp["dim"]:
        return out(LEVEL_MANDATORY, "dimension_mismatch", stored=stored_dim, target=target_fp["dim"])

    if fp.get("schema") != target_fp["schema"]:
        return out(LEVEL_RECOMMENDED, "schema_changed")

    # Same vector space: look at the data.
    extra = max(0, stored - src_n)            # vectors that no longer correspond to any item
    if meta.get("hash") == source["hash"] and meta.get("count") == src_n:
        if extra:
            return out(LEVEL_RECOMMENDED, "stale_entries", n=extra)
        if fp.get("max_seq_length") != target_fp["max_seq_length"]:
            return out(LEVEL_OPTIONAL, "seq_length_changed")
        return out(LEVEL_NOT_NEEDED, "up_to_date")

    old_items, new_items = meta.get("items"), source.get("items")
    if isinstance(old_items, dict) and isinstance(new_items, dict):
        removed = len(set(old_items) - set(new_items))
        added   = len(set(new_items) - set(old_items))
        changed = sum(1 for k in set(old_items) & set(new_items) if old_items[k] != new_items[k])
        touched = added + changed
    else:
        removed = max(0, int(meta.get("count") or 0) - src_n)
        touched = abs(src_n - int(meta.get("count") or 0)) or 1
    stale = max(removed, extra)
    if stale:
        # Removed items stay in the store: upserts never delete them.
        return out(LEVEL_RECOMMENDED, "stale_entries", n=stale)
    return out(LEVEL_OPTIONAL, "content_changed", n=touched)


def _safe_inspect(project_id: int, index_type: str) -> dict:
    from packages.documents.services.vector_index_service import inspect_store
    try:
        return inspect_store(project_id, index_type)
    except Exception as exc:
        logger.warning("inspect_store failed (project=%s, %s): %s", project_id, index_type, exc)
        return {"backend": None, "exists": False, "count": 0, "dim": None, "error": str(exc)[:200]}


def assess_project(db, project_id: int, *, target_model_id: str, backend_kind: Optional[str]) -> dict:
    """Assess both indexes of a project against ``target_model_id``."""
    from packages.documents.services.vector_index_service import (
        collect_dc_documents, collect_glossary_documents,
    )
    target_fp = current_fingerprint(target_model_id)
    collectors = {
        "glossary": lambda: collect_glossary_documents(db, project_id=project_id),
        "dc":       lambda: collect_dc_documents(db, project_id=project_id),
    }
    indexes: dict[str, dict] = {}
    for index_type in INDEX_TYPES:
        ids, docs, _ = collectors[index_type]()
        source = content_fingerprint(ids, docs)
        meta = load_meta(db, project_id, index_type)
        physical = _safe_inspect(project_id, index_type) if backend_kind else \
            {"backend": None, "exists": False, "count": 0, "dim": None}
        if physical.get("error"):
            result = {"level": LEVEL_RECOMMENDED, "reason": "inspect_failed",
                      "params": {"error": physical["error"]}}
        else:
            result = assess_index(
                meta=meta, physical=physical, source=source,
                target_fp=target_fp, backend_kind=backend_kind,
            )
        fp = (meta or {}).get("fingerprint") or {}
        indexes[index_type] = {
            **result,
            "source_count":  source["count"],
            "indexed_count": int(physical.get("count") or 0),
            "indexed_model": fp.get("model_id"),
            "built_at":      (meta or {}).get("built_at"),
        }
    return {
        "level":   worst_level(i["level"] for i in indexes.values()),
        "indexes": indexes,
    }


def assess_all(db, target_model_id: Optional[str] = None) -> dict:
    """
    Assess every non-archived project against ``target_model_id`` (default: the active
    model). Passing another catalogue model answers "what would switching cost?".

    Raises ValueError for a model id that is not in the catalogue.
    """
    from core.models import Project
    from packages.documents.services.vector_index_service import active_persistent_backend
    from packages.settings.services.embedding_service import get_active_model_id, get_model_spec

    active_id = get_active_model_id(db)
    target_id = target_model_id or active_id
    spec = get_model_spec(target_id)
    if spec is None:
        raise ValueError(f"Unknown embedding model: {target_id!r}")

    backend_kind = active_persistent_backend()
    projects = (
        db.query(Project).filter(Project.archived == False).order_by(Project.name).all()  # noqa: E712
    )
    from packages.settings.services import model_pin_service as pins

    rows = []
    for p in projects:
        pin = pins.get_pin(db, p.id)
        locked = pin is not None and not pins.is_pristine(db, p.id)
        # A project that holds data keeps the model it was processed with, whatever
        # candidate is being previewed: switching the default never touches it.
        project_target = pin["embedding_model"] if locked else target_id
        a = assess_project(db, p.id, target_model_id=project_target, backend_kind=backend_kind)
        rows.append({
            "project_id": p.id, "name": p.name, **a,
            "locked": locked,
            "pinned_model_id": pin["embedding_model"] if pin else None,
        })

    counts = {lv: 0 for lv in LEVEL_RANK}
    for r in rows:
        counts[r["level"]] += 1

    return {
        "active_model_id": active_id,
        "target_model_id": target_id,
        "target_label":    spec["label"],
        "target_dim":      spec["dim"],
        "is_candidate":    target_id != active_id,
        "backend":         backend_kind,
        "projects":        rows,
        "summary": {
            "level":          worst_level(r["level"] for r in rows),
            "counts":         counts,
            "projects_total": len(rows),
            "projects_locked": sum(1 for r in rows if r["locked"]),
        },
        "job": get_job_state(),
    }


def select_projects(assessment: dict, scope: str, project_ids: Optional[list] = None) -> list[int]:
    """
    Project ids to re-index for a UI scope:
      required     level == mandatory
      recommended  level in (mandatory, recommended)
      all          every project
      ids          the explicit ``project_ids`` (restricted to known projects)
    """
    rows = assessment["projects"]
    if scope == "required":
        return [r["project_id"] for r in rows if r["level"] == LEVEL_MANDATORY]
    if scope == "recommended":
        return [r["project_id"] for r in rows
                if LEVEL_RANK[r["level"]] >= LEVEL_RANK[LEVEL_RECOMMENDED]]
    if scope == "all":
        return [r["project_id"] for r in rows]
    if scope == "ids":
        wanted = {int(i) for i in (project_ids or [])}
        return [r["project_id"] for r in rows if r["project_id"] in wanted]
    raise ValueError(f"Unknown re-index scope: {scope!r}")


# ── Re-indexation ─────────────────────────────────────────────────────────────

def reindex_project(db, project_id: int, *, run_quality_check: bool = False) -> dict:
    """
    Drop and rebuild both RAG indexes of one project with the active model.

    The model is loaded BEFORE anything is dropped, so a failed download leaves the
    existing indexes untouched. After the build the physical store is inspected and
    compared with what was indexed; a mismatch (e.g. the build silently fell back to
    keyword matching) is reported as an error instead of success.
    """
    from packages.documents.services.vector_index_service import (
        active_persistent_backend, build_dc_index, build_glossary_index,
        drop_store, inspect_store,
    )
    from packages.settings.services.embedding_service import get_encoder

    started = time.time()
    result: dict = {"project_id": project_id, "ok": True, "error": None, "indexes": {}}

    if active_persistent_backend() is None:
        result["skipped"] = "in_memory_backend"
        return result

    model_id = _model_for(project_id)
    try:
        get_encoder(model_id)
    except Exception as exc:
        result.update(ok=False, error=f"Embedding model {model_id!r} could not be loaded: {str(exc)[:200]}")
        return result

    try:
        with _meta_session() as mdb:
            for index_type in INDEX_TYPES:
                drop_store(project_id, index_type)
                delete_meta(mdb, project_id, index_type)
            mdb.commit()
        built = {
            "glossary": build_glossary_index(db, project_id=project_id),
            "dc":       build_dc_index(db, project_id=project_id),
        }
    except Exception as exc:
        logger.exception("reindex_project failed (project=%s)", project_id)
        result.update(ok=False, error=str(exc)[:300])
        return result

    for index_type, idx in built.items():
        phys = inspect_store(project_id, index_type)
        expected = idx.item_count
        ok = phys["count"] == expected
        result["indexes"][index_type] = {
            "items":   expected,
            "stored":  phys["count"],
            "dim":     phys["dim"],
            "backend": idx.backend_name,
            "ok":      ok,
        }
        if not ok and result["ok"]:
            result.update(
                ok=False,
                error=(f"{index_type} index: expected {expected} vectors but the store holds "
                       f"{phys['count']} (backend used: {idx.backend_name}). See the server log."),
            )

    if run_quality_check and result["ok"]:
        try:
            from packages.decisions.services.rag_quality_service import run_rag_quality_check
            q = run_rag_quality_check(db, project_id)
            result["quality"] = {
                k: q.get(k)
                for k in ("ok", "queries_run", "precision_at_k", "recall_at_k", "mrr", "alerts", "error")
            }
        except Exception as exc:
            result["quality"] = {"ok": False, "error": str(exc)[:200]}

    result["seconds"] = round(time.time() - started, 1)
    return result


# ── Background job ────────────────────────────────────────────────────────────

class ReindexBusy(RuntimeError):
    """Raised when a re-index job is already running."""


_job_lock = threading.Lock()
_current_job: Optional[dict] = None
_job_thread: "threading.Thread | None" = None   # the running job, joined by the test hook


def _snapshot(job: Optional[dict]) -> Optional[dict]:
    return copy.deepcopy(job) if job else None


def get_job_state() -> Optional[dict]:
    """State of the running or most recent job (in-memory first, then the persisted summary)."""
    with _job_lock:
        if _current_job is not None:
            return _snapshot(_current_job)
    try:
        from packages.settings.services.settings_service import get_setting
        with _meta_session() as db:
            raw = get_setting(db, tenant_id=_TENANT, key=_LAST_JOB_KEY, default="")
        job = safe_json_field(raw, default=JSON_INVALID)
        if isinstance(job, dict):
            job["persisted"] = True
            return job
    except Exception as exc:
        logger.debug("get_job_state: %s", exc)
    return None


def start_reindex_job(
    db,
    project_ids: list[int],
    *,
    run_quality_check: bool = False,
    requested_by: Optional[int] = None,
) -> dict:
    """
    Start a background re-index of ``project_ids`` (processed one after the other).

    Raises ReindexBusy if a job is already running, ValueError if nothing was selected.
    Returns the initial job state.
    """
    from core.models import Project

    global _current_job
    ids = [int(i) for i in dict.fromkeys(project_ids)]
    if not ids:
        raise ValueError("No project selected for re-indexing.")

    names = {p.id: p.name for p in db.query(Project).filter(Project.id.in_(ids)).all()}
    model_id = _active_model_id()

    with _job_lock:
        if _current_job is not None and _current_job["state"] == "running":
            raise ReindexBusy("A re-indexing job is already running.")
        job = {
            "id":                uuid.uuid4().hex[:12],
            "state":             "running",
            "model_id":          model_id,
            "run_quality_check": bool(run_quality_check),
            "requested_by":      requested_by,
            "started_at":        _now_iso(),
            "finished_at":       None,
            "total":             len(ids),
            "done":              0,
            "errors":            0,
            "projects": [
                {"project_id": i, "name": names.get(i, f"#{i}"), "status": "queued"}
                for i in ids
            ],
        }
        _current_job = job

    global _job_thread
    _job_thread = threading.Thread(
        target=_run_job, args=(job["id"],), daemon=True, name=f"rag-reindex-{job['id']}",
    )
    _job_thread.start()
    return _snapshot(job)


def _update_project(job_id: str, project_id: int, **fields) -> None:
    with _job_lock:
        if _current_job is None or _current_job["id"] != job_id:
            return
        for row in _current_job["projects"]:
            if row["project_id"] == project_id:
                row.update(fields)
                break


def _run_job(job_id: str) -> None:
    from core.database import SessionLocal

    with _job_lock:
        job = _current_job
        if job is None or job["id"] != job_id:
            return
        order = [r["project_id"] for r in job["projects"]]
        quality = job["run_quality_check"]

    for pid in order:
        _update_project(job_id, pid, status="running")
        db = SessionLocal()
        try:
            res = reindex_project(db, pid, run_quality_check=quality)
        except Exception as exc:                      # reindex_project handles its own errors; belt and braces
            logger.exception("reindex job %s crashed on project %s", job_id, pid)
            res = {"ok": False, "error": str(exc)[:300]}
        finally:
            db.close()

        with _job_lock:
            if _current_job is not None and _current_job["id"] == job_id:
                _current_job["done"] += 1
                if not res.get("ok"):
                    _current_job["errors"] += 1
        _update_project(
            job_id, pid,
            status="done" if res.get("ok") else "error",
            result={k: v for k, v in res.items() if k != "project_id"},
        )

    with _job_lock:
        if _current_job is None or _current_job["id"] != job_id:
            return
        _current_job["state"] = "done"
        _current_job["finished_at"] = _now_iso()
        summary = copy.deepcopy(_current_job)
    _persist_job_summary(summary)


def _persist_job_summary(job: dict) -> None:
    """Keep a compact record of the last job so it is still visible after a restart."""
    try:
        from packages.settings.services.settings_service import set_setting
        compact = {k: v for k, v in job.items() if k != "projects"}
        compact["projects"] = [
            {
                "project_id": p["project_id"],
                "name":       p["name"],
                "status":     p["status"],
                "error":      (p.get("result") or {}).get("error"),
                "quality":    (p.get("result") or {}).get("quality"),
            }
            for p in job["projects"]
        ]
        with _meta_session() as db:
            set_setting(
                db, tenant_id=_TENANT, key=_LAST_JOB_KEY,
                value=json.dumps(compact, separators=(",", ":")),
                category="integration",
                description="Summary of the last RAG re-index job.",
                updated_by=job.get("requested_by"),
            )
            db.commit()
    except Exception as exc:
        logger.warning("Could not persist re-index job summary: %s", exc)


def reset_job_state_for_tests() -> None:
    """Test hook: wait for the job thread, then forget the in-memory job.

    The job reports "done" just before it writes its summary to the settings table; a test that
    disposed the database right after seeing "done" raced that write (it crashed the interpreter
    once under SQLite). Joining the thread first removes the race."""
    global _current_job, _job_thread
    if _job_thread is not None:
        _job_thread.join(timeout=30)
        _job_thread = None
    with _job_lock:
        _current_job = None
