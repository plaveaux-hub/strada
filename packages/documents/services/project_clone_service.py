"""
packages/documents/services/project_clone_service.py
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Start a NEW project from the source material of an existing one.

Models are pinned per project (see model_pin_service): to use other models on the same
documents, the user creates a new project and starts over. This service carries the
*inputs* across — never the results:

  copied      document files and their descriptive metadata (type, title, description,
              version label, dates, maturity, language, corpus order), and the collection
              runs (analytical periods) that group them
  NOT copied  passages, signals, evidence, arbitrations, decisions, indexes, analysis
              runs — everything the previous models produced

Copied documents land with status ``uploaded`` so they are parsed, embedded and analysed
under the new project's own models.

Scopes
------
  all          every document of the source project (and all its collection runs)
  collection   the documents of one collection run
  documents    an explicit list of document ids
  selection    any combination: whole collections (``collection_ids``, empty ones included)
               and/or individual documents (``document_ids``). A document picked on its own
               brings its collection along, holding only the documents that were picked.

Public API
----------
  list_sources(db, project_id)                      → {"collections": [...], "documents": [...]}
  clone_documents(db, source_project_id, target_project, user, scope=..., ...) → summary dict
"""
from __future__ import annotations
from core.timeutil import utcnow

import logging
import os
import shutil
from typing import Iterable, Optional

logger = logging.getLogger("strada.documents.clone")

SCOPES = ("none", "all", "collection", "documents", "selection")

# Descriptive metadata carried over verbatim.
_COPIED_FIELDS = (
    "filename", "file_type", "file_size", "file_hash",
    "document_type", "title", "description", "source_date", "version_label",
    "document_maturity", "corpus_order", "language",
    "document_date", "coverage_start", "coverage_end",
)


def _stored_path(db, project, doc) -> Optional[str]:
    """Location of a document's file inside its project's upload directory (None if absent)."""
    from core.models import get_project_upload_dir
    store_dir = get_project_upload_dir(db, project)
    safe_name = os.path.basename(doc.filename).replace("..", "").strip() or doc.filename
    prefix = (doc.file_hash or "")[:16]
    for name in (safe_name, doc.filename):
        path = os.path.join(store_dir, f"{prefix}_{name}")
        if os.path.exists(path):
            return path
    return None


def _target_path(db, project, doc) -> str:
    from core.models import get_project_upload_dir
    store_dir = get_project_upload_dir(db, project)
    safe_name = os.path.basename(doc.filename).replace("..", "").strip() or doc.filename
    return os.path.join(store_dir, f"{(doc.file_hash or '')[:16]}_{safe_name}")


# ── Listing (feeds the "new project" wizard) ──────────────────────────────────

def list_sources(db, project_id: int) -> dict:
    """Collections and documents of a project that can seed a new one."""
    from core.models import CollectionRun, Project, ProjectDocument

    project = db.query(Project).filter(Project.id == project_id).first()
    if project is None:
        raise LookupError("Project not found.")

    docs = (
        db.query(ProjectDocument)
        .filter(ProjectDocument.project_id == project_id)
        .order_by(ProjectDocument.corpus_order.is_(None), ProjectDocument.corpus_order, ProjectDocument.id)
        .all()
    )
    runs = (
        db.query(CollectionRun)
        .filter(CollectionRun.project_id == project_id)
        .order_by(CollectionRun.id)
        .all()
    )
    counts: dict = {}
    for d in docs:
        counts[d.collection_run_id] = counts.get(d.collection_run_id, 0) + 1

    return {
        "project": {"id": project.id, "name": project.name},
        "collections": [
            {"id": r.id, "label": r.period_label, "run_type": r.run_type,
             "is_baseline": bool(r.is_baseline), "baseline_run_id": r.baseline_run_id, "status": r.status,
             "document_count": counts.get(r.id, 0)}
            for r in runs
        ],
        "documents": [
            {"id": d.id, "title": d.title or d.filename, "filename": d.filename,
             "document_type": d.document_type, "collection_run_id": d.collection_run_id,
             "available": _stored_path(db, project, d) is not None}
            for d in docs
        ],
        "unassigned_count": counts.get(None, 0),
    }


# ── Cloning ───────────────────────────────────────────────────────────────────

def _owned_collection_ids(db, source_project_id: int, collection_ids) -> list:
    """Collection ids that really belong to the source project (anything else is a bad request)."""
    from core.models import CollectionRun

    ids = [int(i) for i in dict.fromkeys(collection_ids or [])]
    if not ids:
        return []
    found = {r for (r,) in db.query(CollectionRun.id).filter(
        CollectionRun.project_id == source_project_id, CollectionRun.id.in_(ids))}
    if found != set(ids):
        raise ValueError("A selected collection does not belong to the source project.")
    return ids


def _select_documents(db, source_project_id: int, scope: str, collection_id, document_ids,
                      collection_ids=None) -> list:
    from core.models import ProjectDocument

    query = db.query(ProjectDocument).filter(ProjectDocument.project_id == source_project_id)
    if scope == "selection":
        from sqlalchemy import or_
        cols = _owned_collection_ids(db, source_project_id, collection_ids)
        ids = [int(i) for i in dict.fromkeys(document_ids or [])]
        if not cols and not ids:
            raise ValueError("Select at least one collection or document.")
        clauses = []
        if cols:
            clauses.append(ProjectDocument.collection_run_id.in_(cols))
        if ids:
            clauses.append(ProjectDocument.id.in_(ids))
        query = query.filter(or_(*clauses))
        docs = query.order_by(ProjectDocument.corpus_order.is_(None), ProjectDocument.corpus_order,
                              ProjectDocument.id).all()
        if ids and len({d.id for d in docs} & set(ids)) != len(ids):
            raise ValueError("A selected document does not belong to the source project.")
        return docs
    if scope == "collection":
        if not collection_id:
            raise ValueError("Choose a collection.")
        query = query.filter(ProjectDocument.collection_run_id == int(collection_id))
    elif scope == "documents":
        ids = [int(i) for i in (document_ids or [])]
        if not ids:
            raise ValueError("Select at least one document.")
        query = query.filter(ProjectDocument.id.in_(ids))
    elif scope != "all":
        raise ValueError(f"Unknown scope: {scope!r}")
    return query.order_by(ProjectDocument.corpus_order.is_(None), ProjectDocument.corpus_order,
                          ProjectDocument.id).all()


def _clone_collections(db, source_project_id: int, target_project_id: int, run_ids: Iterable[int], user) -> dict:
    """
    Recreate collection runs in the target project and return {old_id: new_id}.

    A copied run whose baseline is not part of the copy becomes a baseline itself:
    the new project has no earlier cycle to compare with.
    """
    from core.models import CollectionRun

    wanted = set(run_ids)
    if not wanted:
        return {}
    runs = (
        db.query(CollectionRun)
        .filter(CollectionRun.project_id == source_project_id, CollectionRun.id.in_(wanted))
        .order_by(CollectionRun.id)
        .all()
    )
    mapping: dict = {}
    for run in runs:
        baseline_kept = run.baseline_run_id in wanted and run.baseline_run_id in mapping
        new_run = CollectionRun(
            project_id=target_project_id,
            period_label=run.period_label,
            run_type=run.run_type if baseline_kept or run.is_baseline else "baseline",
            is_baseline=bool(run.is_baseline) or not baseline_kept,
            description=run.description,
            period_start=run.period_start,
            period_end=run.period_end,
            baseline_run_id=mapping.get(run.baseline_run_id) if baseline_kept else None,
            status="active",
            created_by=getattr(user, "id", None),
        )
        db.add(new_run)
        db.flush()
        mapping[run.id] = new_run.id
    return mapping


def clone_documents(
    db,
    *,
    source_project_id: int,
    target_project,
    user,
    scope: str = "all",
    collection_id: Optional[int] = None,
    document_ids: Optional[Iterable[int]] = None,
    collection_ids: Optional[Iterable[int]] = None,
) -> dict:
    """
    Copy source documents (files + descriptive metadata) and their collection runs into
    ``target_project``. Nothing the previous models produced is copied.

    Returns {"copied", "skipped_duplicates", "missing_files", "collections", "document_ids",
    "document_map", "collection_map"} — the last two map source ids to new ids, so the
    other carry-over components (annotations, nodes) can follow the documents.
    The caller owns the transaction (no commit here); files already copied stay on disk
    if the caller rolls back, which is harmless (they are content-addressed by hash).
    """
    from core.models import Project, ProjectDocument, CollectionRun

    if scope == "none":
        return {"copied": 0, "skipped_duplicates": 0, "missing_files": [], "collections": 0, "document_ids": [],
                "document_map": {}, "collection_map": {}}
    if target_project.id == source_project_id:
        raise ValueError("The source and the new project must be different.")

    source = db.query(Project).filter(Project.id == source_project_id).first()
    if source is None:
        raise LookupError("Source project not found.")

    selected = _select_documents(db, source_project_id, scope, collection_id, document_ids, collection_ids)

    # Collections: all of them for a full copy, otherwise the ones the copied documents belong to.
    if scope == "all":
        run_ids = [r.id for r in db.query(CollectionRun.id).filter(CollectionRun.project_id == source_project_id)]
    else:
        run_ids = [d.collection_run_id for d in selected if d.collection_run_id]
        if scope == "selection":                  # explicitly chosen collections, even empty ones
            run_ids += _owned_collection_ids(db, source_project_id, collection_ids)
    run_map = _clone_collections(db, source_project_id, target_project.id, run_ids, user)
    labels = {rid: lbl for rid, lbl in
              db.query(CollectionRun.id, CollectionRun.period_label).filter(CollectionRun.id.in_(list(run_map.values())))} \
        if run_map else {}      # keyed by the NEW run id

    existing_hashes = {
        h for (h,) in db.query(ProjectDocument.file_hash).filter(ProjectDocument.project_id == target_project.id)
    }
    summary = {"copied": 0, "skipped_duplicates": 0, "missing_files": [], "collections": len(run_map), "document_ids": [],
               "document_map": {}, "collection_map": dict(run_map)}

    for doc in selected:
        if doc.file_hash and doc.file_hash in existing_hashes:
            summary["skipped_duplicates"] += 1
            twin = (db.query(ProjectDocument.id)
                    .filter(ProjectDocument.project_id == target_project.id,
                            ProjectDocument.file_hash == doc.file_hash).first())
            if twin:
                summary["document_map"][doc.id] = twin[0]
            continue
        src_path = _stored_path(db, source, doc)
        if src_path is None:
            summary["missing_files"].append(doc.filename)
            continue

        dst_path = _target_path(db, target_project, doc)
        if not os.path.exists(dst_path):
            shutil.copy2(src_path, dst_path)

        new_run_id = run_map.get(doc.collection_run_id)
        new_doc = ProjectDocument(
            project_id=target_project.id,
            uploaded_by=getattr(user, "id", doc.uploaded_by),
            collection_run_id=new_run_id,
            period_label=labels.get(new_run_id) if new_run_id else None,
            # Reset: the new project parses and classifies from scratch with its own models.
            status="uploaded",
            metadata_status="confirmed",
            passage_count=0,
            metadata_ready=False,
            uploaded_at=utcnow(),
            **{f: getattr(doc, f) for f in _COPIED_FIELDS},
        )
        db.add(new_doc)
        db.flush()
        from core import journal
        journal.record(db, target_project.id, "received", document_id=new_doc.id, channel="clone",
                       content_hash=doc.file_hash, actor_id=getattr(user, "id", None),
                       detail={"cloned_from_document_id": doc.id, "cloned_from_project_id": doc.project_id})
        existing_hashes.add(doc.file_hash)
        summary["copied"] += 1
        summary["document_ids"].append(new_doc.id)
        summary["document_map"][doc.id] = new_doc.id

    logger.info(
        "clone_documents: project %s → %s (%s): %d copied, %d duplicate, %d missing, %d collection(s)",
        source_project_id, target_project.id, scope, summary["copied"],
        summary["skipped_duplicates"], len(summary["missing_files"]), summary["collections"],
    )
    return summary
