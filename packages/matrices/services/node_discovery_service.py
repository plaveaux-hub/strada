"""
node_discovery_service — "Discover … from Documents" for BT / CC / BP / RE, over the whole corpus.

One LLM call reads about 12,000 characters, so a single call saw a small part of a large corpus
(37 of 626 passages) and returned at most 15 items. The discovery now runs in batches, in a
background thread, like the stakeholder discovery:

  1. every passage is scored on the cues of the level (deterministic, no AI) and the passages that
     say something about it are ordered round-robin across documents;
  2. they are cut into batches of BATCH_CHARS characters, read MAX_BATCHES at a time: after each
     round the job pauses, shows what is left, and the analyst may continue (nothing is dropped);
  3. each batch is one LLM call (through llm_call, with the exact JSON schema for local models);
     the names already in the project and those found in earlier batches are listed in the
     prompt so the model does not repeat them;
  4. near-duplicates across batches are merged (the best-supported version is kept).

The analyst follows the progress, may stop at any time and keeps what was found so far. Nothing is
written: suggestions are applied by the existing /discover/apply route (human arbitration).
"""
from __future__ import annotations
from core.errors import LLMBackendUnavailable
from core.timeutil import utcnow

import logging
import re
import threading
import uuid
from typing import Optional

logger = logging.getLogger("strada.node_discovery")

BATCH_CHARS = 12000
MAX_BATCHES = 10          # batches read per round; the analyst may continue with the next round
_JOBS: dict = {}
_LOCK = threading.Lock()
_CONF_RANK = {"high": 3, "medium": 2, "low": 1}


def get_job(job_id: str) -> Optional[dict]:
    with _LOCK:
        job = _JOBS.get(job_id)
        return dict(job) if job else None


def _update(job_id: str, **kw) -> None:
    with _LOCK:
        if job_id in _JOBS:
            _JOBS[job_id].update(kw)


def cancel(job_id: str) -> bool:
    with _LOCK:
        if job_id not in _JOBS:
            return False
        _JOBS[job_id]["cancel_requested"] = True
        return True


# ── Passages ──────────────────────────────────────────────────────────────────
#
# Relevant passages are found two ways and fused:
#   - keywords: the level's cue words (deterministic, cheap);
#   - meaning: the cosine between each passage and short descriptions of the level, with the
#     project's embedding model — catches objectives written without any cue word.
# A passage is relevant if it has a cue word, or if its similarity is in the top quarter of the
# corpus and above an absolute floor. Order = Reciprocal Rank Fusion of the two rankings, then
# round-robin across documents. Without an embedding model, keywords alone (as before).

SEMANTIC_QUANTILE = 0.75        # semantic candidates: similarity in the top 25 % of the corpus…
SEMANTIC_FLOOR = 0.25           # …and at least this cosine
_RRF_K = 60

LEVEL_QUERIES = {
    "business_target": (
        "strategic objective the organisation commits to achieve in the coming years",
        "target to increase, reduce or reach a business result by a given date",
        "ambition, priority or goal set by the board or the executive committee",
    ),
    "critical_capability": (
        "ability the organisation must have to achieve its strategic objectives",
        "what the company must be able to do well: capability, competence, know-how",
    ),
    "business_process": (
        "operational process, procedure or workflow carried out by the teams",
        "steps, activities and roles of a business process from start to end",
    ),
    "realization": (
        "IT project, programme, platform or system implemented or planned",
        "deployment of a tool, software, data platform or migration project",
    ),
}

_EMB_CACHE: dict = {}           # (model id, passage id, content hash) -> vector; lives with the process


def _passage_vectors(project_id: int, rows: list) -> tuple:
    """Embeddings of the passages with the project's model (cached). Returns (model_id, {id: vec})
    or (None, {}) when no embedding model is available."""
    try:
        from packages.documents.services.vector_index_service import _resolve_model_id_for
        from packages.settings.services.embedding_service import encode_documents
        model_id = _resolve_model_id_for(project_id)
        todo = [p for p in rows if (model_id, p.id, hash(p.content)) not in _EMB_CACHE]
        for k in range(0, len(todo), 64):
            part = todo[k:k + 64]
            vecs = encode_documents(model_id, [(p.section_title or "") + "\n" + p.content[:2000] for p in part])
            for p, v in zip(part, vecs):
                _EMB_CACHE[(model_id, p.id, hash(p.content))] = v
        return model_id, {p.id: _EMB_CACHE[(model_id, p.id, hash(p.content))] for p in rows}
    except Exception as exc:
        logger.info("Node discovery: semantic ranking unavailable (%s) — keywords only", exc)
        return None, {}


def _cos(a, b) -> float:
    num = sum(x * y for x, y in zip(a, b))
    da = sum(x * x for x in a) ** 0.5
    db_ = sum(y * y for y in b) ** 0.5
    return num / (da * db_) if da and db_ else 0.0


def ranked_passages(db, project_id: int, level: str, semantic: bool = True) -> tuple:
    """Passages relevant to the level, best first, round-robin across documents.
    Returns ([{"title", "content"}], number considered, stats)."""
    from core.models import DocumentPassage, ProjectDocument
    from api.routes.nodes import _LEVEL_CUES, _SKIP_QUALITY, _SKIP_TYPES

    rows = (
        db.query(DocumentPassage)
        .join(ProjectDocument, DocumentPassage.document_id == ProjectDocument.id)
        .filter(ProjectDocument.project_id == project_id)
        .order_by(DocumentPassage.document_id, DocumentPassage.id)
        .all()
    )
    rows = [p for p in rows if (p.content or "").strip()
            and (p.content_type or "") not in _SKIP_TYPES and (p.content_quality or "") not in _SKIP_QUALITY]
    stats = {"by_keywords": 0, "by_meaning_only": 0, "semantic": False}
    if not rows:
        return [], 0, stats
    cues = _LEVEL_CUES.get(level, ())

    def kw(p) -> int:
        text, title = (p.content or "").lower(), (p.section_title or "").lower()
        return sum(1 for c in cues if c in text) + 2 * sum(1 for c in cues if c in title)

    kw_score = {p.id: kw(p) for p in rows}
    sem_score: dict = {}
    if semantic and LEVEL_QUERIES.get(level):
        model_id, vecs = _passage_vectors(project_id, rows)
        if model_id and vecs:
            try:
                from packages.settings.services.embedding_service import encode_queries
                qv = encode_queries(model_id, list(LEVEL_QUERIES[level]))
                sem_score = {pid: max(_cos(v, q) for q in qv) for pid, v in vecs.items()}
                stats["semantic"] = True
            except Exception as exc:
                logger.info("Node discovery: query embedding failed (%s) — keywords only", exc)

    relevant = {pid for pid, s in kw_score.items() if s > 0}
    stats["by_keywords"] = len(relevant)
    by_meaning: set = set()
    if sem_score:
        vals = sorted(sem_score.values())
        cut = max(SEMANTIC_FLOOR, vals[int(SEMANTIC_QUANTILE * (len(vals) - 1))])
        by_meaning = {pid for pid, s in sem_score.items() if s >= cut}
        stats["by_meaning_only"] = len(by_meaning - relevant)
        relevant |= by_meaning
    if not relevant:                              # nothing matches: read the corpus in order
        return [{"title": p.section_title or "Section", "content": p.content} for p in rows], len(rows), stats

    # Reciprocal Rank Fusion of the two rankings (a ranking a passage is absent from adds nothing)
    fused = {pid: 0.0 for pid in relevant}
    kw_rank = sorted((pid for pid in relevant if kw_score[pid] > 0), key=lambda pid: (-kw_score[pid], pid))
    for r, pid in enumerate(kw_rank, 1):
        fused[pid] += 1.0 / (_RRF_K + r)
    if by_meaning:                                # only passages that are close in meaning are ranked by it
        for r, pid in enumerate(sorted(by_meaning, key=lambda pid: (-sem_score[pid], pid)), 1):
            fused[pid] += 1.0 / (_RRF_K + r)

    by_doc: dict = {}
    for p in sorted((p for p in rows if p.id in relevant), key=lambda p: (-fused[p.id], p.id)):
        by_doc.setdefault(p.document_id, []).append(p)
    queues = sorted(by_doc.values(), key=lambda q: -fused[q[0].id])
    ordered = []
    while queues:
        nxt = []
        for q in queues:
            ordered.append(q.pop(0))
            if q:
                nxt.append(q)
        queues = nxt
    return [{"title": p.section_title or "Section", "content": p.content} for p in ordered], len(rows), stats


def make_batches(passages: list, budget: int = BATCH_CHARS, max_batches: Optional[int] = None) -> list:
    """Cut the ordered passages into batches of at most ``budget`` characters (all of them unless
    ``max_batches`` is given). Each batch: {"text": ..., "passages": n}."""
    batches, cur, size, n = [], [], 0, 0
    for p in passages:
        block = f"[{p['title']}]\n{p['content'][:budget]}\n\n"
        if cur and size + len(block) > budget:
            batches.append({"text": "".join(cur), "passages": n})
            cur, size, n = [], 0, 0
            if max_batches and len(batches) >= max_batches:
                return batches
        cur.append(block)
        size += len(block)
        n += 1
    if cur and not (max_batches and len(batches) >= max_batches):
        batches.append({"text": "".join(cur), "passages": n})
    return batches


# ── Merging ───────────────────────────────────────────────────────────────────

_STOP = {"the", "a", "an", "of", "and", "to", "in", "for", "by", "on", "with", "de", "la", "le", "les",
         "des", "du", "et", "en", "pour", "el", "los", "las", "y", "del"}


def _tokens(name: str) -> set:
    return {t for t in re.findall(r"[a-z0-9%]+", (name or "").lower()) if t not in _STOP}


def same_item(a: str, b: str) -> bool:
    """Near-duplicate names: equal once normalised, one inside the other, or 60 % shared words."""
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return False
    if ta == tb or ta <= tb or tb <= ta:
        return True
    return len(ta & tb) / len(ta | tb) >= 0.6


def merge(found: list, new: list) -> list:
    """Add ``new`` suggestions to ``found``; a near-duplicate keeps the more confident version and
    counts how many batches supported it."""
    for s in new:
        twin = next((f for f in found if same_item(f["name"], s["name"])), None)
        if twin is None:
            s["_batches"] = 1
            found.append(s)
            continue
        twin["_batches"] = twin.get("_batches", 1) + 1
        if _CONF_RANK.get(s.get("confidence"), 0) > _CONF_RANK.get(twin.get("confidence"), 0):
            keep = twin["_batches"]
            twin.clear()
            twin.update(s, _batches=keep)
    return found


# ── Job ───────────────────────────────────────────────────────────────────────

_PRIVATE: dict = {}      # job_id -> {"batches", "found", "existing", "api_key", "user_id"} (never sent to the browser)


def start(project_id: int, level: str, api_key: str, user_id: Optional[int]) -> dict:
    """Create the job and return at once; the passages are ranked (embedding them can take a
    minute on CPU the first time) and read in a background thread."""
    from core.database import SessionLocal
    from core.models import ProjectNode

    db = SessionLocal()
    try:
        existing = {r[0].lower().strip() for r in db.query(ProjectNode.name).filter(
            ProjectNode.project_id == project_id, ProjectNode.level == level).all() if r[0]}
    finally:
        db.close()

    job_id = uuid.uuid4().hex
    with _LOCK:
        _PRIVATE[job_id] = {"batches": [], "found": [], "existing": existing,
                            "api_key": api_key, "user_id": user_id}
        _JOBS[job_id] = {
            "job_id": job_id, "project_id": project_id, "level": level, "status": "running",
            "phase": "ranking", "done": 0, "total": 0, "window_end": 0,
            "passages_scanned": 0, "passages_relevant": 0, "passages_read": 0,
            "relevant_by_keywords": 0, "relevant_by_meaning_only": 0, "semantic": False,
            "suggestions": [], "failed_batches": 0, "cancel_requested": False,
            "started_at": utcnow().isoformat(), "error": None,
        }
    threading.Thread(target=_rank_then_run, args=(job_id,), daemon=True,
                     name=f"node-discovery-{level}-{project_id}").start()
    return get_job(job_id)


def _rank_then_run(job_id: str) -> None:
    from core.database import SessionLocal
    job = get_job(job_id)
    try:
        db = SessionLocal()
        try:
            passages, considered, stats = ranked_passages(db, job["project_id"], job["level"])
        finally:
            db.close()
        if not passages:
            _update(job_id, status="failed", error="No passages found — upload and parse documents first")
            return
        batches = make_batches(passages)
        with _LOCK:
            _PRIVATE[job_id]["batches"] = batches
        _update(job_id, phase="reading", total=len(batches), window_end=min(len(batches), MAX_BATCHES),
                passages_scanned=considered, passages_relevant=len(passages),
                relevant_by_keywords=stats["by_keywords"], relevant_by_meaning_only=stats["by_meaning_only"],
                semantic=stats["semantic"])
    except Exception as exc:
        logger.exception("Node discovery ranking failed")
        _update(job_id, status="failed", error=f"Discovery failed: {exc}")
        return
    _run(job_id)


def resume(job_id: str) -> Optional[dict]:
    """Read the next MAX_BATCHES batches of a paused (or stopped) discovery, keeping what was found."""
    with _LOCK:
        job = _JOBS.get(job_id)
        if not job or job["status"] not in ("paused", "stopped") or job["done"] >= job["total"]:
            return dict(job) if job else None
        job.update(status="running", cancel_requested=False,
                   window_end=min(job["total"], job["done"] + MAX_BATCHES))
    _launch(job_id)
    return get_job(job_id)


def _launch(job_id: str) -> None:
    job = get_job(job_id)
    threading.Thread(target=_run, args=(job_id,), daemon=True,
                     name=f"node-discovery-{job['level']}-{job['project_id']}").start()


def _run(job_id: str) -> None:
    from api.routes.nodes import _clean_suggestions, discovery_payload
    from core.ai_json import safe_json_field
    from core.pipeline._anthropic import llm_call

    job = get_job(job_id)
    priv = _PRIVATE[job_id]
    level, batches, found, existing = job["level"], priv["batches"], priv["found"], priv["existing"]
    failed, read = job["failed_batches"], job["passages_read"]
    try:
        i = job["done"]
        while i < job["window_end"]:
            if (get_job(job_id) or {}).get("cancel_requested"):
                _update(job_id, status="stopped")
                break
            batch = batches[i]
            names = sorted(existing | {f["name"].lower() for f in found})
            try:
                data = llm_call(discovery_payload(level, names, batch["text"]), api_key=priv["api_key"], timeout=240.0)
                raw = (data.get("content") or [{}])[0].get("text", "[]")
                items = _clean_suggestions(safe_json_field(raw, default=[], expect_type=list) or [])
                merge(found, [s for s in items if s["name"].lower().strip() not in existing])
            except LLMBackendUnavailable:         # the next batches would be refused too: stop and say why
                raise
            except Exception as exc:              # one bad batch never stops the discovery
                failed += 1
                logger.warning("Node discovery %s: batch %d/%d failed: %s", level, i + 1, len(batches), exc)
            i += 1
            read += batch["passages"]
            for s in found:
                s["_already_exists"] = any(same_item(s["name"], e) for e in existing)
            _update(job_id, done=i, failed_batches=failed, passages_read=read,
                    suggestions=[dict(s) for s in found])
        else:
            if i < len(batches):
                _update(job_id, status="paused")      # more to read: the analyst decides to continue
            else:
                ok = failed < len(batches)
                _update(job_id, status="done" if ok else "failed",
                        error=None if ok else "Every LLM call failed — check the model settings.")
        _log(job["project_id"], level, priv["user_id"], len(found), i, job["passages_scanned"])
    except Exception as exc:
        logger.exception("Node discovery %s failed for project %d", level, job["project_id"])
        _update(job_id, status="failed", error=f"Discovery failed: {exc}")


def _log(project_id: int, level: str, user_id: Optional[int], n: int, batches: int, considered: int) -> None:
    try:
        from core.database import SessionLocal
        from core.models import User
        from core.auth import log_action
    except Exception:
        return
    db = SessionLocal()
    try:
        user = db.get(User, user_id) if user_id else None
        if user:
            log_action(db, user, "read", f"AI node discovery ({level}): {n} suggestions, "
                       f"{batches} batch(es) over {considered} passages",
                       entity_type="node", project_id=project_id)
            db.commit()
    except Exception as exc:
        logger.debug("node discovery audit log skipped: %s", exc)
    finally:
        db.close()
