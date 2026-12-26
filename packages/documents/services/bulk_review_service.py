"""
bulk_review_service — accept the AI's proposals of a corpus run in bulk (30 Nov 2026).

Scope: every signal the corpus run detected that is still waiting for review (proposed or deferred). By default
all of them are selected; the analyst may narrow the selection (AI confidence, PPSD dimensions, number of
documents, structural proposals, strong signals), sees the list, unticks what they disagree with, and confirms.
Bulk acceptance is a human decision taken on a list (DOM-DL P1): nothing is accepted without that confirmation.

Only two kinds of waiting signals are never accepted in bulk (counted with their reason, never silently dropped):
- a superseded signal: merged into another one as its duplicate, or replaced by a newer version of its document;
- an undated signal whose document gives no date either (an undated signal is never validated).
Strong signals are validated without changing any PPSD level: that update stays an individual decision.

Bulk acceptances are traced (`application_action = "validated_bulk"`, one audit entry with the criteria) and are
not fed to the calibration log, which learns from individual reviews only.
"""
from __future__ import annotations

from collections import Counter
from typing import Iterable, Optional

from sqlalchemy.orm import Session

from core import temporal
from core.models import Signal

CONFIDENCE_RANK = {"low": 1, "medium": 2, "high": 3}
DIMENSIONS = ("people", "process", "system", "data", "budget", "roadmap")
REASONS = {
    "reviewed": "already reviewed",
    "merged": "superseded (merged into another signal, or replaced by a newer version of its document)",
    "confidence": "AI confidence below the minimum",
    "dimension": "dimension not selected",
    "structural": "changes the structure (create or enrich a node, activate a capability)",
    "strong": "strong signal (its PPSD level is an individual decision)",
    "frequency": "seen in fewer documents than required",
    "undated": "no date, and its document gives none",
}


def criteria(raw) -> dict:
    """Normalise the criteria from a query string or a form. With no criteria sent, everything is selected."""
    get = raw.get
    narrowed = (get("criteria") or "") == "1"
    min_conf = (get("min_conf") or "low").strip()
    if min_conf not in CONFIDENCE_RANK:
        min_conf = "low"
    dims = raw.getlist("dims") if hasattr(raw, "getlist") else (get("dims") or [])
    dims = [d for d in dims if d in DIMENSIONS] or list(DIMENSIONS)
    try:
        min_docs = max(1, min(10, int(get("min_docs") or 1)))
    except (TypeError, ValueError):
        min_docs = 1
    flag = lambda k: (get(k) or "") in ("1", "on", "true")  # noqa: E731
    return {"min_conf": min_conf, "dims": dims, "min_docs": min_docs,
            "structural": flag("structural") if narrowed else True,
            "strong": flag("strong") if narrowed else True}


def _is_structural(sig) -> bool:
    return bool(sig.action_type in ("create", "enrich"))


def _datable(db: Session, sig) -> bool:
    if temporal.is_dated(sig):
        return True
    from packages.documents.services.temporal_service import _source_document
    doc = _source_document(db, sig)
    return bool(temporal.inherited_validity(doc)[2]) if doc is not None else False


def exclusion(db: Session, sig, c: dict) -> Optional[str]:
    if sig.status not in ("proposed", "deferred"):
        return "reviewed"
    if sig.temporal_status == "superseded" or sig.canonical_signal_id:
        return "merged"
    if CONFIDENCE_RANK.get(sig.ai_confidence or "low", 1) < CONFIDENCE_RANK[c["min_conf"]]:
        return "confidence"
    if (sig.ppsd_dimension or "") not in c["dims"]:
        return "dimension"
    if _is_structural(sig) and not c["structural"]:
        return "structural"
    if sig.is_strong and not c["strong"]:
        return "strong"
    if (sig.frequency or 1) < c["min_docs"]:
        return "frequency"
    if not _datable(db, sig):
        return "undated"
    return None


def candidates(db: Session, project_id: int, run_id: int, c: dict) -> dict:
    """The signals the criteria select, and the others counted by reason."""
    rows = (db.query(Signal).filter(Signal.project_id == project_id, Signal.analysis_run_id == run_id)
            .order_by(Signal.ppsd_dimension, Signal.id).all())
    selected, excluded = [], Counter()
    for sig in rows:
        why = exclusion(db, sig, c)
        if why is None:
            selected.append(sig)
        else:
            excluded[why] += 1
    pending = sum(1 for s in rows if s.status in ("proposed", "deferred"))
    return {"selected": selected, "excluded": dict(excluded), "pending": pending, "total": len(rows),
            "by_dimension": dict(Counter(s.ppsd_dimension or "—" for s in selected))}


def selection(db: Session, project_id: int, run_id: int, ids: Iterable, c: dict) -> tuple:
    """The ticked signals that still pass the criteria at confirmation time (the run may have moved since the
    preview), and the count of those that no longer do."""
    wanted = set()
    for x in ids:
        try:
            wanted.add(int(x))
        except (TypeError, ValueError):
            continue
    if not wanted:
        return [], Counter()
    rows = db.query(Signal).filter(Signal.project_id == project_id, Signal.analysis_run_id == run_id,
                                   Signal.id.in_(wanted)).order_by(Signal.id).all()
    keep, dropped = [], Counter()
    for sig in rows:
        why = exclusion(db, sig, c)
        if why is None:
            keep.append(sig)
        else:
            dropped[why] += 1
    return keep, dropped
