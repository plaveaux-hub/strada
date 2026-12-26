"""
packages/documents/services/document_version_service.py — a document replacing an earlier version.

Rules (decided 17 November 2026, see IA Markdowns/CONTEXT-temporality.md):

* The analyst links a document to the earlier version it replaces. STRADA proposes candidates
  (same title once version marks, dates and draft/final words are removed) but never links alone.
* Linking supersedes the earlier version's current signals AS OF the date the newer version was
  written (``superseded_on``): they leave the current picture (tensions, promises, ExCom) while
  their history before that date stands on the TIF timeline. Their active tensions are superseded.
* A signal of the earlier version validated later is superseded at once.
* Unlinking restores exactly the signals the link superseded.
* Each version stays in its own collection (the one it was written in).
"""
from __future__ import annotations

import difflib
import logging
import re
from datetime import date
from typing import Optional

from sqlalchemy.orm import Session

from core import temporal

logger = logging.getLogger("strada.documents.versions")

USABLE = ("validated", "reformulated")

_NOISE = re.compile(
    r"\b(v(ersion)?\s*\d+([._]\d+)*|rev(ision)?\s*\d+|draft|final|approved|working|copy|updated?|"
    r"(19|20|21)\d{2}([-_/.]?(q[1-4]|h[12]|s[12]|\d{1,2}))?([-_/.]\d{1,2})?|q[1-4]|h[12])\b",
    re.IGNORECASE)


def title_key(text: Optional[str]) -> str:
    """A title without version marks, dates or draft/final words, for matching versions."""
    t = re.sub(r"\.[a-z0-9]{2,5}$", "", (text or "").lower())
    t = _NOISE.sub(" ", t)
    t = re.sub(r"[^a-z0-9à-ÿ]+", " ", t)
    return " ".join(t.split())


_PERIOD_IN_TITLE = re.compile(
    r"\b(19|20|21)\d{2}([-_/.]?(q[1-4]|h[12]|s[12]|\d{1,2}))?([-_/.]\d{1,2})?\b|\bq[1-4]\b|\bh[12]\b|"
    r"\b(jan(uary)?|feb(ruary)?|mar(ch)?|apr(il)?|may|june?|july?|aug(ust)?|sep(tember)?|oct(ober)?|"
    r"nov(ember)?|dec(ember)?)\b", re.IGNORECASE)


def _periods_in_title(text: Optional[str]) -> set:
    return {m.group(0).lower() for m in _PERIOD_IN_TITLE.finditer(text or "")}


def is_series(a, b) -> bool:
    """Two documents of a periodic series (minutes of March and of June, annual reports 2023 and
    2024) rather than two versions of one document: their titles name different periods, or the
    periods they cover do not overlap."""
    pa, pb = _periods_in_title(a.title or a.filename), _periods_in_title(b.title or b.filename)
    if pa and pb and pa != pb:
        return True
    ia = temporal.interval(a.coverage_start, a.coverage_end)
    ib = temporal.interval(b.coverage_start, b.coverage_end)
    if ia and ib and all(ia) and all(ib):
        return ia[1] < ib[0] or ib[1] < ia[0]
    return False


def _written(doc) -> Optional[date]:
    p = temporal.period_bounds(getattr(doc, "document_date", None))
    return p[1] if p else None


def _chain_newer(db: Session, doc) -> set:
    """Ids of every later version of ``doc`` (to refuse cycles)."""
    from core.models import ProjectDocument
    out, frontier = set(), [doc.id]
    while frontier:
        nxt = [d.id for d in db.query(ProjectDocument.id)
               .filter(ProjectDocument.supersedes_document_id.in_(frontier)).all()]
        nxt = [i for i in nxt if i not in out]
        out.update(nxt)
        frontier = nxt
    return out


def newer_version_of(db: Session, doc):
    from core.models import ProjectDocument
    return (db.query(ProjectDocument)
            .filter(ProjectDocument.supersedes_document_id == doc.id).first())


def candidates(db: Session, doc, limit: int = 3) -> list:
    """Earlier documents that look like previous versions of ``doc``: same title once version
    marks and dates are removed (or very close), written before it, not already replaced."""
    from core.models import ProjectDocument
    key = title_key(doc.title or doc.filename)
    if not key:
        return []
    mine = _written(doc)
    taken = {i for (i,) in db.query(ProjectDocument.supersedes_document_id)
             .filter(ProjectDocument.project_id == doc.project_id,
                     ProjectDocument.supersedes_document_id.isnot(None)).all()}
    later = _chain_newer(db, doc)
    out = []
    for other in db.query(ProjectDocument).filter(ProjectDocument.project_id == doc.project_id,
                                                  ProjectDocument.id != doc.id).all():
        if other.id in taken or other.id in later:
            continue
        theirs = _written(other)
        if mine and theirs and theirs >= mine:
            continue                                  # not earlier
        if is_series(doc, other):
            continue                                  # another issue of a series, not a version
        okey = title_key(other.title or other.filename)
        score = 1.0 if okey == key else difflib.SequenceMatcher(None, key, okey).ratio()
        if okey and score >= 0.85:
            out.append({"id": other.id, "title": other.title or other.filename,
                        "written": temporal.normalize(other.document_date), "score": round(score, 2),
                        "version_label": other.version_label})
    out.sort(key=lambda c: c["written"] or "", reverse=True)     # the latest earlier version first
    out.sort(key=lambda c: -c["score"])
    return out[:limit]


MAIL_TYPES = ("msg", "eml")


def _is_mail(d) -> bool:
    return (d.file_type or "").lower() in MAIL_TYPES


class _VersionIndex:
    """The project's documents read once: title keys, links and groups for the version search."""

    def __init__(self, pool: list):
        self.taken = {d.supersedes_document_id for d in pool if d.supersedes_document_id}
        self.newer_of: dict = {}
        for d in pool:
            if d.supersedes_document_id:
                self.newer_of.setdefault(d.supersedes_document_id, []).append(d.id)
        self.by_key: dict = {}
        self.by_first: dict = {}
        for d in pool:
            k = "" if _is_mail(d) else title_key(d.title or d.filename)
            if k:
                self.by_key.setdefault(k, []).append(d)
                self.by_first.setdefault(k.split()[0], []).append((d, k))

    def chain_newer(self, doc_id) -> set:
        out, frontier = set(), [doc_id]
        while frontier:
            nxt = [i for f in frontier for i in self.newer_of.get(f, []) if i not in out]
            out.update(nxt)
            frontier = nxt
        return out

    def similar(self, key: str) -> dict:
        """{id: (document, score)} — same key, or close key among titles sharing the first word."""
        found = {d.id: (d, 1.0) for d in self.by_key.get(key, [])}
        group = self.by_first.get(key.split()[0], [])
        if len(group) > 400:                                      # a huge group: exact titles only
            return found
        for other, okey in group:
            if other.id in found or not (0.85 * len(key) <= len(okey) <= len(key) / 0.85):
                continue
            sm = difflib.SequenceMatcher(None, key, okey)
            if sm.real_quick_ratio() >= 0.85 and sm.quick_ratio() >= 0.85 and sm.ratio() >= 0.85:
                found[other.id] = (other, sm.ratio())
        return found


def _candidate_rows(idx: "_VersionIndex", doc, limit: int) -> list:
    key = title_key(doc.title or doc.filename)
    if _is_mail(doc) or not key:
        return []
    mine, later = _written(doc), idx.chain_newer(doc.id)
    rows = []
    for other, score in idx.similar(key).values():
        if other.id == doc.id or other.id in idx.taken or other.id in later:
            continue
        theirs = _written(other)
        if (mine and theirs and theirs >= mine) or is_series(doc, other):
            continue
        rows.append({"id": other.id, "title": other.title or other.filename,
                     "written": temporal.normalize(other.document_date), "score": round(score, 2),
                     "version_label": other.version_label})
    rows.sort(key=lambda c: c["written"] or "", reverse=True)
    rows.sort(key=lambda c: -c["score"])
    return rows[:limit]


def candidates_for(db: Session, targets: list, pool: list, limit: int = 3) -> dict:
    """``candidates`` for many documents at once, without comparing every pair (1 Dec 2026).

    The pool is read once; exact title keys are matched through a dictionary; the fuzzy comparison only runs
    between titles that share their first word and have a similar length, after cheap upper-bound checks.
    E-mails are never versions of one another (a reply is not a new version of the message it answers).
    """
    idx = _VersionIndex(pool)
    return {doc.id: _candidate_rows(idx, doc, limit) for doc in targets}


def _current_signals(db: Session, doc) -> list:
    from core.models import DocumentPassage, Signal
    passage_ids = [i for (i,) in db.query(DocumentPassage.id).filter(DocumentPassage.document_id == doc.id)]
    if not passage_ids:
        return []
    return (db.query(Signal)
            .filter(Signal.source_passage_id.in_(passage_ids), Signal.status.in_(USABLE),
                    Signal.temporal_status.notin_(("superseded", "expired")))
            .all())


def _check(db: Session, newer, older) -> list:
    """Reasons the link cannot be made (empty when it can)."""
    errors = []
    if older is None or newer is None or older.project_id != newer.project_id:
        errors.append("Earlier version not found in this project.")
        return errors
    if older.id == newer.id:
        errors.append("A document cannot replace itself.")
    if older.id in _chain_newer(db, newer):
        errors.append("That document is already a later version of this one.")
    other = newer_version_of(db, older)
    if other is not None and other.id != newer.id:
        errors.append(f"'{older.title}' is already replaced by '{other.title}'.")
    return errors


def preview(db: Session, newer, older) -> dict:
    """What linking would do, shown before the analyst confirms."""
    errors = _check(db, newer, older)
    warnings = []
    if not errors:
        wn, wo = _written(newer), _written(older)
        if not wn:
            warnings.append("The newer version has no date: its signals will be superseded as of today.")
        elif wo and wo >= wn:
            warnings.append("The 'earlier' version was written on or after this one.")
    sigs = _current_signals(db, older) if not errors else []
    return {"ok": not errors, "errors": errors, "warnings": warnings,
            "older": {"id": older.id, "title": older.title} if older else None,
            "signals_superseded": len(sigs),
            "as_of": temporal.normalize(getattr(newer, "document_date", None)) or date.today().isoformat()}


def _supersede(db: Session, sig, newer, as_of: str, user=None) -> None:
    from packages.documents.services.tension_service import supersede_tensions_for_signal
    from packages.tif.services.tif_service import record_signal_revision
    old = sig.temporal_status
    sig.temporal_status = "superseded"
    sig.superseded_on, sig.superseded_by_document_id = as_of, newer.id
    supersede_tensions_for_signal(db, signal_id=sig.id)
    record_signal_revision(
        db, signal_id=sig.id, project_id=sig.project_id, revised_by=getattr(user, "id", None),
        revision_type="late_arrival_fact", field_changed="temporal_status", old_value=old,
        new_value="superseded", revision_reason=f"Replaced by a newer version: '{newer.title}' ({as_of})")


def link(db: Session, newer, older, *, user=None) -> dict:
    """Record that ``newer`` replaces ``older`` and supersede older's current signals."""
    p = preview(db, newer, older)
    if not p["ok"]:
        raise ValueError(" ".join(p["errors"]))
    if newer.supersedes_document_id and newer.supersedes_document_id != older.id:
        unlink(db, newer, user=user)
    newer.supersedes_document_id = older.id
    from core import journal
    journal.record(db, older.project_id, "superseded", document_id=older.id, actor_id=getattr(user, "id", None),
                   detail={"by_document_id": newer.id, "as_of": p.get("as_of")})
    for sig in _current_signals(db, older):
        _supersede(db, sig, newer, p["as_of"], user)
    logger.info("Document #%s replaces #%s: %d signal(s) superseded as of %s",
                newer.id, older.id, p["signals_superseded"], p["as_of"])
    return p


def unlink(db: Session, newer, *, user=None) -> int:
    """Undo a link: the signals it superseded become current again."""
    from core.models import Signal
    from packages.tif.services.tif_service import record_signal_revision
    restored = 0
    for sig in db.query(Signal).filter(Signal.superseded_by_document_id == newer.id).all():
        sig.temporal_status = "active"
        sig.superseded_on = sig.superseded_by_document_id = None
        record_signal_revision(
            db, signal_id=sig.id, project_id=sig.project_id, revised_by=getattr(user, "id", None),
            revision_type="analytical_reinterpretation", field_changed="temporal_status",
            old_value="superseded", new_value="active",
            revision_reason=f"Version link removed: '{newer.title}' no longer replaces its document")
        restored += 1
    newer.supersedes_document_id = None
    return restored


def apply_to_validated_signal(db: Session, sig, user=None) -> bool:
    """A signal of a document that a newer version already replaces is superseded when validated."""
    from core.models import DocumentPassage, ProjectDocument
    if not sig.source_passage_id:
        return False
    passage = db.get(DocumentPassage, sig.source_passage_id)
    doc = db.get(ProjectDocument, passage.document_id) if passage else None
    newer = newer_version_of(db, doc) if doc else None
    if newer is None or sig.temporal_status == "superseded":
        return False
    as_of = temporal.normalize(newer.document_date) or date.today().isoformat()
    _supersede(db, sig, newer, as_of, user)
    return True
