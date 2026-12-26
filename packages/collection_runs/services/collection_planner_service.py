"""
packages/collection_runs/services/collection_planner_service.py — coherent collections of documents.

Decided with Pascal on 17 November 2026 (see IA Markdowns/CONTEXT-temporality.md):

* A collection is a reading of the organisation at a moment: what was WRITTEN during its period.
  A document goes to the collection in which it was written (its document_date). The period it
  covers does not decide the collection: it dates the document's signals, and the TIF places them.
* A document belongs to ONE collection only — a document is never re-read in another one.
* Undated documents cannot be planned: they are listed apart, to be dated first.

The planner proposes collections by year, half-year or quarter of writing (the first one, or
everything up to a chosen year, being the baseline); the analyst adjusts and confirms. The launch
checks (``check_selection``) enforce the same rules on the Corpus Run page.
"""
from __future__ import annotations

import logging
from datetime import date
from typing import Optional

from sqlalchemy.orm import Session

from core import temporal

logger = logging.getLogger("strada.collections")

GRANULARITIES = ("year", "half", "quarter")


# ── Documents on the timeline ────────────────────────────────────────────────

def written_day(doc) -> Optional[date]:
    """The day by which a document was written: the end of its document_date (a document dated
    "2023" was written by 31 Dec 2023). None when it carries no usable date."""
    p = temporal.period_bounds(getattr(doc, "document_date", None))
    return p[1] if p else None


def document_row(doc, runs_by_id: dict) -> dict:
    """What the planner and the Corpus Run page need to know about a document."""
    w = temporal.period_bounds(doc.document_date)
    cov = temporal.interval(doc.coverage_start, doc.coverage_end)
    cr = runs_by_id.get(doc.collection_run_id) if doc.collection_run_id else None
    return {
        "id": doc.id,
        "title": doc.title or doc.filename,
        "file_type": doc.file_type,
        "parsed": doc.status == "parsed",
        "status": doc.status,
        "passages": doc.passage_count or 0,
        "written": temporal.normalize(doc.document_date),
        "written_precision": w[2] if w else None,
        "written_from": w[0].isoformat() if w else None,
        "written_to": w[1].isoformat() if w else None,
        "covers": temporal.label(doc.coverage_start, doc.coverage_end) or None,
        "covers_from": cov[0].isoformat() if cov and cov[0] else None,
        "covers_to": cov[1].isoformat() if cov and cov[1] else None,
        "collection_id": cr.id if cr else None,
        "collection_label": cr.period_label if cr else None,
    }


def project_documents(db: Session, project_id: int) -> list:
    """All documents of the project as planner rows, oldest writing first, undated last."""
    from core.models import CollectionRun, ProjectDocument
    runs = {r.id: r for r in db.query(CollectionRun).filter(CollectionRun.project_id == project_id).all()}
    docs = db.query(ProjectDocument).filter(ProjectDocument.project_id == project_id).all()
    rows = [document_row(d, runs) for d in docs]
    rows.sort(key=lambda r: (r["written_to"] is None, r["written_to"] or "", r["title"].lower()))
    return rows


# ── Proposal ─────────────────────────────────────────────────────────────────

def _bucket(day: date, granularity: str) -> str:
    if granularity == "quarter":
        return f"{day.year}-Q{(day.month - 1) // 3 + 1}"
    if granularity == "half":
        return f"{day.year}-H{1 if day.month <= 6 else 2}"
    return str(day.year)


def _bucket_coarser_than(precision: Optional[str], granularity: str) -> bool:
    order = {"day": 0, "month": 1, "quarter": 2, "half": 3, "year": 4}
    gran = {"quarter": 2, "half": 3, "year": 4}[granularity]
    return precision is not None and order.get(precision, 4) > gran


def propose(rows: list, granularity: str = "year", baseline_until: Optional[str] = None,
            has_baseline: bool = False) -> dict:
    """Group the documents not yet in a collection by period of writing.

    granularity     year | half | quarter
    baseline_until  a year ("2023"): every document written up to the end of that year goes to the
                    baseline. Default: the first period is the baseline. Ignored when the project
                    already has a baseline (the proposed collections are then incremental).

    Returns {"collections": [...], "undated": [...], "assigned": [...]} where each collection is
    {key, label, period_start, period_end, is_baseline, docs: [rows], imprecise: [doc ids]}.
    A document dated more coarsely than the granularity (a year in quarter mode) goes to the last
    period its date allows — it was written by then — and is flagged as imprecise.
    """
    if granularity not in GRANULARITIES:
        granularity = "year"
    assigned = [r for r in rows if r["collection_id"]]
    free = [r for r in rows if not r["collection_id"]]
    undated = [r for r in free if not r["written_to"]]
    dated = [r for r in free if r["written_to"]]

    cut = None
    if baseline_until and not has_baseline:
        b = temporal.period_bounds(baseline_until)
        cut = b[1] if b else None

    groups: dict = {}
    for r in dated:
        day = date.fromisoformat(r["written_to"])
        key = "baseline" if cut and day <= cut else _bucket(day, granularity)
        g = groups.setdefault(key, {"key": key, "docs": [], "imprecise": []})
        g["docs"].append(r)
        if key != "baseline" and _bucket_coarser_than(r["written_precision"], granularity):
            g["imprecise"].append(r["id"])

    def _order(k):
        return ("" if k == "baseline" else k)

    collections = []
    for i, key in enumerate(sorted(groups, key=_order)):
        g = groups[key]
        g["docs"].sort(key=lambda r: (r["written_to"], r["title"].lower()))
        firsts = [temporal.period_bounds(r["written"])[0] for r in g["docs"]]
        if key == "baseline":
            start, end = temporal.normalize(min(firsts).isoformat()[:4]), temporal.normalize(baseline_until)
            label = f"Baseline (written up to {end})"
        else:
            start = end = key
            label = f"Baseline {key}" if (i == 0 and not has_baseline and not cut) else key
        g.update({
            "label": label,
            "period_start": start,
            "period_end": end,
            "is_baseline": not has_baseline and i == 0,
        })
        collections.append(g)
    return {"collections": collections, "undated": undated, "assigned": assigned,
            "granularity": granularity, "baseline_until": baseline_until if cut else None}


# ── Creating the collections ─────────────────────────────────────────────────

def create_collections(db: Session, project_id: int, plan: list, *, user_id: Optional[int] = None) -> list:
    """Create the confirmed collections and assign their documents.

    plan: [{"label", "period_start", "period_end", "doc_ids": [...]}, ...] in chronological order.
    The first collection becomes the baseline when the project has none (create_run decides).
    Collections are created as drafts: a collection becomes active when its corpus run is launched.
    Raises ValueError when a document is undated, unknown, already in a collection or in two groups.
    """
    from core.models import ProjectDocument
    from packages.collection_runs.services.collection_run_service import create_run

    seen: set = set()
    for g in plan:
        if not (g.get("label") or "").strip():
            raise ValueError("Every collection needs a label.")
        for doc_id in g.get("doc_ids") or []:
            if doc_id in seen:
                raise ValueError(f"Document #{doc_id} is in two collections: a document belongs to one only.")
            seen.add(doc_id)
    docs = {d.id: d for d in db.query(ProjectDocument)
            .filter(ProjectDocument.project_id == project_id, ProjectDocument.id.in_(seen or {-1})).all()}
    for doc_id in seen:
        d = docs.get(doc_id)
        if d is None:
            raise ValueError(f"Document #{doc_id} not found.")
        if d.collection_run_id:
            raise ValueError(f"'{d.title or d.filename}' is already in a collection.")
        if not written_day(d):
            raise ValueError(f"'{d.title or d.filename}' has no date: date it before planning it.")

    created = []
    for g in plan:
        ids = [i for i in (g.get("doc_ids") or [])]
        if not ids:
            continue
        run = create_run(db, project_id=project_id, period_label=g["label"][:100],
                         period_start=temporal.normalize(g.get("period_start")) or g.get("period_start"),
                         period_end=temporal.normalize(g.get("period_end")) or g.get("period_end"),
                         created_by=user_id,
                         description=f"Planned from the writing dates of {len(ids)} document(s).")
        run.status = "draft"
        for doc_id in ids:
            docs[doc_id].collection_run_id = run.id
            docs[doc_id].period_label = run.period_label
        created.append(run)
    db.flush()
    logger.info("Collections planned for project %s: %s", project_id,
                ", ".join(f"{r.period_label} ({r.id})" for r in created))
    return created


# ── Checks before a corpus run ───────────────────────────────────────────────

def check_selection(db: Session, project_id: int, collection, doc_ids: list) -> dict:
    """Rules for launching a corpus run on ``collection`` (None = a new one) with ``doc_ids``.

    errors   (block): an undated document; a document that belongs to another collection.
    warnings        : a document written after the collection's period; a document without
                      passages (it will produce no signal).
    """
    from core.models import ProjectDocument
    errors, warnings = [], []
    end = None
    if collection is not None and collection.period_end:
        b = temporal.period_bounds(collection.period_end)
        end = b[1] if b else None
    docs = {d.id: d for d in db.query(ProjectDocument)
            .filter(ProjectDocument.project_id == project_id, ProjectDocument.id.in_(doc_ids or [-1])).all()}
    for doc_id in doc_ids:
        d = docs.get(doc_id)
        if d is None:
            continue
        name = d.title or d.filename
        if not written_day(d):
            errors.append(f"'{name}' has no date: date it in the library first.")
        if d.collection_run_id and (collection is None or d.collection_run_id != collection.id):
            errors.append(f"'{name}' belongs to another collection: a document is read in one collection only.")
        if end and written_day(d) and written_day(d) > end:
            warnings.append(f"'{name}' was written after the end of the collection ({collection.period_end}).")
        if not (d.passage_count or 0):
            warnings.append(f"'{name}' has no passage: it will produce no signal.")
    return {"errors": errors, "warnings": warnings}


def assign_to_collection(db: Session, project_id: int, collection, doc_ids: list) -> int:
    """Documents of a launched corpus run join its collection (they are read there, once)."""
    from core.models import ProjectDocument
    n = 0
    for d in db.query(ProjectDocument).filter(ProjectDocument.project_id == project_id,
                                              ProjectDocument.id.in_(doc_ids or [-1])).all():
        if not d.collection_run_id:
            d.collection_run_id = collection.id
            d.period_label = collection.period_label
            n += 1
    return n
