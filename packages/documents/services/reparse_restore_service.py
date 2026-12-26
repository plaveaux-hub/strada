"""
packages/documents/services/reparse_restore_service.py
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Selective re-implantation of signals from a re-parse archive.

A re-parse creates NEW passages, so the archived signals (which pointed at the old passages) cannot
simply be re-inserted. For every archived signal this service:

  * finds the new passage that holds the same text (exact match on normalised text, then a
    similarity match, then the signal's own excerpt found inside a passage);
  * re-creates the signal, with its analyst work (status, intensity, note, reformulation, review,
    structural application), against that passage — or with no passage when nothing matches and the
    analyst explicitly accepts that;
  * re-creates the signal's revision history and the tensions between restored signals;
  * moves the annotations that were parked on the document back onto the restored signal.

Nothing is restored implicitly: the analyst picks the signals. Restoring twice is a no-op (a signal
already present with the same text on the same passage is reported, not duplicated). Old ids are
never reused — SQLite may hand them to new rows — so every link is remapped or dropped.
"""
from __future__ import annotations
from core.timeutil import utcnow

import difflib
import json
import logging
import re
import zipfile
from datetime import datetime

logger = logging.getLogger("strada.documents.reparse_restore")

SIMILARITY_MIN = 0.80
_WORK_FIELDS = ("status", "intensity", "analyst_note", "final_name", "final_desc", "reviewed_by", "created_node_id")


def _norm(text) -> str:
    return re.sub(r"\s+", " ", (text or "").strip()).lower()


def load_archive(path: str) -> dict:
    with zipfile.ZipFile(path) as zf:
        payload = json.loads(zf.read("data.json").decode("utf-8"))
    if not str(payload.get("format", "")).startswith("strada-reparse-archive/"):
        raise ValueError("Not a STRADA re-parse archive.")
    return payload


def _has_human_work(row: dict) -> bool:
    return (row.get("status") not in (None, "", "proposed")) or bool(
        row.get("intensity") or row.get("analyst_note") or row.get("final_name") or row.get("final_desc")
        or row.get("applied_at") or row.get("created_node_id"))


def _match_passage(old_text: str, excerpt: str, new_passages: list) -> tuple:
    """Return (passage_id, method, score) for the best new passage, or (None, 'none', 0.0)."""
    target = _norm(old_text)
    if target:
        for pid, text in new_passages:
            if text == target:
                return pid, "same text", 1.0
        best, best_pid = 0.0, None
        for pid, text in new_passages:
            sm = difflib.SequenceMatcher(None, target, text, autojunk=False)
            if sm.real_quick_ratio() < SIMILARITY_MIN or sm.quick_ratio() < SIMILARITY_MIN:
                continue
            ratio = sm.ratio()
            if ratio > best:
                best, best_pid = ratio, pid
        if best_pid is not None and best >= SIMILARITY_MIN:
            return best_pid, "similar text", round(best, 2)
    needle = _norm(excerpt)
    if len(needle) >= 20:
        for pid, text in new_passages:
            if needle in text:
                return pid, "excerpt found", 0.7
    return None, "none", 0.0


def _new_passages(db, doc_id: int) -> list:
    from core.models import DocumentPassage
    return [(p.id, _norm(p.content)) for p in db.query(DocumentPassage).filter(DocumentPassage.document_id == doc_id)]


def plan_restore(db, payload: dict, doc_id: int) -> dict:
    """What could be restored, with the passage each signal would be attached to."""
    from core.models import AnalysisRun, Signal

    sig_rows = payload.get("tables", {}).get("signals", {}).get("rows", [])
    old_passages = {r["id"]: r for r in payload.get("tables", {}).get("document_passages", {}).get("rows", [])}
    revisions = payload.get("tables", {}).get("signal_revisions", {}).get("rows", [])
    rev_count: dict = {}
    for r in revisions:
        rev_count[r.get("signal_id")] = rev_count.get(r.get("signal_id"), 0) + 1
    notes: dict = {}
    for m in payload.get("annotation_moves", []):
        if m.get("from_type") == "signal":
            notes[str(m.get("from_id"))] = notes.get(str(m.get("from_id")), 0) + 1

    passages = _new_passages(db, doc_id)
    run_ids = {r.id for r in db.query(AnalysisRun.id).filter(AnalysisRun.id.in_({s["analysis_run_id"] for s in sig_rows} or {0}))}
    out = []
    for s in sig_rows:
        old = old_passages.get(s.get("source_passage_id"), {})
        pid, method, score = _match_passage(old.get("content", ""), s.get("raw_excerpt", ""), passages)
        existing = None
        if pid is not None:
            existing = db.query(Signal.id).filter(Signal.source_passage_id == pid, Signal.description == s.get("description"),
                                                  Signal.project_id == s.get("project_id")).first()
        out.append({
            "old_id": s["id"], "description": s.get("description") or "", "status": s.get("status"),
            "intensity": s.get("intensity"), "signal_class": s.get("signal_class"), "dc_anchor_id": s.get("dc_anchor_id"),
            "analyst_note": s.get("analyst_note"), "reviewed_by": s.get("reviewed_by"),
            "human_work": _has_human_work(s), "revisions": rev_count.get(s["id"], 0),
            "annotations": notes.get(str(s["id"]), 0),
            "old_passage_text": old.get("content", ""), "old_page": old.get("page_number"),
            "passage_id": pid, "match": method, "score": score,
            "run_exists": s.get("analysis_run_id") in run_ids,
            "already_present": existing[0] if existing else None,
        })
    return {"signals": out, "new_passages": len(passages)}


def _coerce(table, row: dict, drop: tuple = ()) -> dict:
    """Keep only the columns that still exist and turn ISO strings back into datetimes."""
    from sqlalchemy import DateTime
    out = {}
    for col in table.columns:
        if col.name in row and col.name not in drop and not col.primary_key:
            val = row[col.name]
            if isinstance(col.type, DateTime) and isinstance(val, str):
                try:
                    val = datetime.fromisoformat(val)
                except ValueError:
                    val = None
            out[col.name] = val
    return out


def restore_signals(db, *, payload: dict, archive_name: str, doc, user, signal_ids: list, allow_unmatched: bool = False) -> dict:
    """Re-create the chosen archived signals against the document's current passages."""
    from sqlalchemy import select
    from core.models import Signal, WorkAnnotation
    from core.models.signals import SignalRevision, SignalTension

    wanted = {int(i) for i in signal_ids}
    plan = {p["old_id"]: p for p in plan_restore(db, payload, doc.id)["signals"]}
    sig_rows = {r["id"]: r for r in payload["tables"].get("signals", {}).get("rows", [])}
    archived_ids = set(sig_rows)
    stamp = f"[Restored from re-parse archive {archive_name} on {utcnow():%Y-%m-%d}]"

    result = {"restored": [], "skipped": [], "revisions": 0, "tensions": 0, "annotations": 0}
    id_map: dict = {}
    for old_id in sorted(wanted):
        p, row = plan.get(old_id), sig_rows.get(old_id)
        if not p or not row:
            result["skipped"].append({"old_id": old_id, "reason": "not in this archive"})
            continue
        if p["already_present"]:
            result["skipped"].append({"old_id": old_id, "reason": "already present", "signal_id": p["already_present"]})
            continue
        if not p["run_exists"]:
            result["skipped"].append({"old_id": old_id, "reason": "its analysis run no longer exists"})
            continue
        if p["passage_id"] is None and not allow_unmatched:
            result["skipped"].append({"old_id": old_id, "reason": "no matching passage in the new parse"})
            continue

        values = _coerce(Signal.__table__, row, drop=("source_passage_id", "canonical_signal_id", "supersedes_signal_id",
                                                      "tension_with_signal_ids"))
        values["source_passage_id"] = p["passage_id"]
        values["analyst_note"] = ((values.get("analyst_note") or "").rstrip() + "\n" + stamp).strip()
        sig = Signal(**values)
        db.add(sig)
        db.flush()
        id_map[old_id] = sig.id
        result["restored"].append({"old_id": old_id, "signal_id": sig.id, "passage_id": p["passage_id"], "match": p["match"]})

    # Links between signals: keep a target only when it is a restored signal or a live signal that
    # was not part of the archive (an old id could now belong to an unrelated new row).
    def live(old):
        if old in id_map:
            return id_map[old]
        if old and old not in archived_ids and db.get(Signal, old) is not None:
            return old
        return None

    for old_id, new_id in id_map.items():
        sig = db.get(Signal, new_id)
        sig.canonical_signal_id = live(sig_rows[old_id].get("canonical_signal_id"))
        sig.supersedes_signal_id = live(sig_rows[old_id].get("supersedes_signal_id"))

    if id_map:
        for r in payload["tables"].get("signal_revisions", {}).get("rows", []):
            if r.get("signal_id") in id_map:
                db.add(SignalRevision(**_coerce(SignalRevision.__table__, r, drop=("signal_id",)), signal_id=id_map[r["signal_id"]]))
                result["revisions"] += 1
        for r in payload["tables"].get("signal_tensions", {}).get("rows", []):
            a, b = live(r.get("signal_a_id")), live(r.get("signal_b_id"))
            single = r.get("kind") == "expired_promise"     # a promise and its realization: no second signal
            if a and (b or single) and (r.get("signal_a_id") in id_map or r.get("signal_b_id") in id_map):
                dup = db.execute(select(SignalTension.id).where(
                    SignalTension.signal_a_id == a,
                    SignalTension.signal_b_id.is_(None) if single else SignalTension.signal_b_id == b,
                    *( [SignalTension.re_node_id == r.get("re_node_id"), SignalTension.dc_anchor_id == r.get("dc_anchor_id")]
                       if single else []))).first()
                if not dup:
                    db.add(SignalTension(**_coerce(SignalTension.__table__, r, drop=("signal_a_id", "signal_b_id")),
                                         signal_a_id=a, signal_b_id=b))
                    result["tensions"] += 1

        # Annotations parked on the document go back to the restored signal (their replies follow the root).
        for m in payload.get("annotation_moves", []):
            if m.get("from_type") == "signal" and int(m["from_id"]) in id_map:
                ann = db.get(WorkAnnotation, m["annotation_id"])
                if ann is not None and ann.object_type == "document" and ann.object_id == str(doc.id):
                    ann.object_type, ann.object_id = "signal", str(id_map[int(m["from_id"])])
                    ann.object_label = m.get("from_label") or ann.object_label
                    ann.stale, ann.stale_since = False, None
                    result["annotations"] += 1
    db.flush()
    return result
