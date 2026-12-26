"""
packages/documents/services/temporal_service.py — dating signals, undated signals, expired promises.

Rules (decided 17 November 2026):

* A signal without a date cannot be taken into account. It cannot be validated until it is dated
  (by the passage, by its document, or by the analyst), and it never enters the TIF.
* Setting an undated signal aside is final, and what was built on it (decision cases, causal
  trees, tensions, DC history) may no longer stand. So the analyst sees all of it before
  confirming, gives a reason, and the decision cases concerned are told (a note on the causal
  node, an audit entry, and a discovery drift when the case is being monitored).
* A promise is a validated "planned" signal. Once the period it speaks of is over it has expired:
  - linked to a realization that relies on a DC (DC↔RE link with a reliance) → a tension
    "expired promise" on that DC (announced vs. observed);
  - otherwise it is PROPOSED as "expired without effect"; the analyst confirms it, or re-dates
    the promise when it still runs.
"""
from __future__ import annotations
from core.timeutil import utcnow

import logging
from datetime import date
from typing import Optional

from sqlalchemy.orm import Session

from core import temporal
from core.ai_json import safe_json_field

logger = logging.getLogger("strada.temporal")

USABLE_STATUSES = ("validated", "reformulated")
PROMISE_STATES = ("expired_tension", "expired_no_effect_proposed", "expired_no_effect", "kept")
_RELIANCE_SEVERITY = {"critical_path": "high", "required": "medium", "helpful": "low"}


# ── Dating ───────────────────────────────────────────────────────────────────

def read_validity(valid_from: Optional[str], valid_to: Optional[str]) -> tuple:
    """Normalised (valid_from, valid_to) typed by the analyst. A single value is an event (both
    bounds equal). Raises ValueError when a value is not a date or nothing usable is given."""
    vf_raw, vt_raw = (valid_from or "").strip(), (valid_to or "").strip()
    vf, vt = temporal.normalize(vf_raw), temporal.normalize(vt_raw)
    if (vf_raw and not vf) or (vt_raw and not vt):
        raise ValueError("Dates are written YYYY, YYYY-QN, YYYY-HN, YYYY-MM or YYYY-MM-DD.")
    if not (vf or vt):
        raise ValueError("Give at least one date.")
    if vf and not vt_raw:
        vt = vf
    if vt and not vf_raw:
        vf = vt
    return vf, vt


def date_signal(db: Session, sig, valid_from: str, valid_to: str, *, user=None,
                reason: Optional[str] = None) -> None:
    """The analyst dates (or re-dates) a signal. On a validated signal the change is journalled as
    a revision. Raises ValueError on an unusable date."""
    vf, vt = read_validity(valid_from, valid_to)
    old = temporal.label(sig.valid_from, sig.valid_to) or None
    sig.valid_from, sig.valid_to, sig.valid_source = vf, vt, "analyst"
    if sig.promise_state in ("expired_no_effect_proposed", "expired_tension") and \
            temporal.position(vf, vt) != "past":
        sig.promise_state = None
    if sig.status in USABLE_STATUSES:
        from packages.tif.services.tif_service import record_signal_revision
        record_signal_revision(
            db, signal_id=sig.id, project_id=sig.project_id, revised_by=getattr(user, "id", None),
            revision_type="analytical_reinterpretation", field_changed="validity",
            old_value=old, new_value=temporal.label(vf, vt), revision_reason=reason)


def _source_document(db: Session, sig):
    from core.models import DocumentPassage, ProjectDocument
    if sig.source_passage_id:
        passage = db.get(DocumentPassage, sig.source_passage_id)
        if passage is not None:
            return db.get(ProjectDocument, passage.document_id)
    ids = safe_json_field(sig.source_document_ids, default=[], expect_type=list)
    return db.get(ProjectDocument, ids[0]) if ids and isinstance(ids[0], int) else None


def date_from_document(db: Session, sig) -> bool:
    """Give an undated signal its document's period (or date), when the document has one now —
    e.g. its metadata were confirmed after the analysis. True when the signal got dated."""
    if temporal.is_dated(sig):
        return False
    doc = _source_document(db, sig)
    vf, vt, src = temporal.inherited_validity(doc)
    if not src:
        return False
    sig.valid_from, sig.valid_to, sig.valid_source = vf, vt, src
    sig.stated_on = sig.stated_on or temporal.normalize(getattr(doc, "document_date", None))
    return True


def date_document_signals(db: Session, doc) -> int:
    """After a document's dates change: its undated signals take them; stated_on follows its date."""
    from core.models import DocumentPassage, Signal
    passage_ids = [pid for (pid,) in db.query(DocumentPassage.id).filter(DocumentPassage.document_id == doc.id)]
    if not passage_ids:
        return 0
    n = 0
    stated = temporal.normalize(getattr(doc, "document_date", None))
    for sig in db.query(Signal).filter(Signal.source_passage_id.in_(passage_ids)).all():
        if stated and not sig.stated_on:
            sig.stated_on = stated
        if not temporal.is_dated(sig):
            vf, vt, src = temporal.inherited_validity(doc)
            if src:
                sig.valid_from, sig.valid_to, sig.valid_source = vf, vt, src
                n += 1
    return n


# ── Undated signals ──────────────────────────────────────────────────────────

def undated_signals(db: Session, project_id: int) -> list:
    """Validated signals without a date (older analyses), oldest first. They are out of the TIF
    until the analyst dates them or sets them aside."""
    from core.models import Signal
    rows = (db.query(Signal)
            .filter(Signal.project_id == project_id, Signal.status.in_(USABLE_STATUSES),
                    Signal.valid_from.is_(None), Signal.valid_to.is_(None))
            .order_by(Signal.id.asc()).all())
    return rows


def set_aside_impact(db: Session, sig) -> dict:
    """Everything that rests on a signal, shown to the analyst before setting it aside."""
    from core.models import (CausalNode, CausalTree, DCStateHistory, DecisionCase, SignalTension)
    from sqlalchemy import or_

    tensions = (db.query(SignalTension)
                .filter(or_(SignalTension.signal_a_id == sig.id, SignalTension.signal_b_id == sig.id),
                        SignalTension.status == "active").all())
    tension_ids = [t.id for t in tensions]

    cases: dict = {}

    def _case(c, via):
        if c is None or c.status in ("closed", "abandoned"):
            return
        entry = cases.setdefault(c.id, {"id": c.id, "title": c.title, "status": c.status, "via": []})
        if via not in entry["via"]:
            entry["via"].append(via)

    for c in db.query(DecisionCase).filter(DecisionCase.signal_id == sig.id).all():
        _case(c, "trigger")
    if tension_ids:
        for c in db.query(DecisionCase).filter(DecisionCase.tension_id.in_(tension_ids)).all():
            _case(c, "tension")

    nodes = (db.query(CausalNode, CausalTree)
             .join(CausalTree, CausalTree.id == CausalNode.tree_id)
             .filter(CausalTree.is_current.is_(True),
                     or_(CausalNode.ref_signal_id == sig.id,
                         CausalNode.ref_tension_id.in_(tension_ids or [-1])))
             .all())
    causal_nodes = []
    for node, tree in nodes:
        causal_nodes.append({"node_id": node.id, "label": node.label, "tree_id": tree.id,
                             "case_id": tree.case_id, "is_root_cause": bool(node.is_root_cause)})
        _case(db.get(DecisionCase, tree.case_id), "causal_tree")

    history = 0
    if sig.dc_anchor_id:
        for h in (db.query(DCStateHistory)
                  .filter(DCStateHistory.project_id == sig.project_id,
                          DCStateHistory.dc_anchor_id == sig.dc_anchor_id,
                          DCStateHistory.signal_ids.isnot(None)).all()):
            if sig.id in safe_json_field(h.signal_ids, default=[], expect_type=list):
                history += 1

    return {
        "signal_id": sig.id,
        "cases": sorted(cases.values(), key=lambda c: c["id"]),
        "causal_nodes": causal_nodes,
        "tensions": [{"id": t.id, "dc_anchor_id": t.dc_anchor_id, "severity": t.severity} for t in tensions],
        "dc_history_entries": history,
        "nothing_depends_on_it": not (cases or causal_nodes or tensions or history),
    }


def set_aside(db: Session, sig, *, reason: str, user) -> dict:
    """Set an undated signal aside for good. Returns the impact that was shown. Raises ValueError
    when the signal is dated (date it differently instead) or no reason is given."""
    if temporal.is_dated(sig):
        raise ValueError("Only an undated signal can be set aside.")
    reason = (reason or "").strip()
    if not reason:
        raise ValueError("Say why the signal is set aside.")
    impact = set_aside_impact(db, sig)
    who = (getattr(user, "display_name", None) or getattr(user, "username", None) or "analyst")[:200]
    now = utcnow()
    old_status = sig.status
    sig.status = "set_aside"
    sig.set_aside_reason, sig.set_aside_at, sig.set_aside_by = reason, now, who

    from packages.documents.services.tension_service import supersede_tensions_for_signal
    supersede_tensions_for_signal(db, signal_id=sig.id)

    if old_status in USABLE_STATUSES:
        from packages.tif.services.tif_service import record_signal_revision
        record_signal_revision(
            db, signal_id=sig.id, project_id=sig.project_id, revised_by=getattr(user, "id", None),
            revision_type="analytical_reinterpretation", field_changed="status",
            old_value=old_status, new_value="set_aside", revision_reason=f"Undated — {reason}")
    _warn_cases(db, sig, impact, reason=reason, who=who, user=user)
    return impact


def _warn_cases(db: Session, sig, impact: dict, *, reason: str, who: str, user) -> None:
    """Tell every open decision case resting on the signal: a note on its causal nodes, an audit
    entry, and a discovery drift when the case is being monitored."""
    from core.models import CausalNode, ConsequenceProjection, DriftEvent

    stamp = (f"[{date.today().isoformat()}] Evidence withdrawn: signal #{sig.id} was set aside by "
             f"{who} (undated). Reason: {reason}")
    for n in impact["causal_nodes"]:
        node = db.get(CausalNode, n["node_id"])
        if node:
            node.analyst_note = ((node.analyst_note or "").rstrip() + "\n" + stamp).strip()
    for c in impact["cases"]:
        if user is not None and getattr(user, "id", None):
            from core.auth import log_action
            log_action(db, user, "updated",
                       f"Signal #{sig.id} set aside (undated); decision case #{c['id']} rested on it "
                       f"({', '.join(c['via'])}). Reason: {reason}",
                       entity_type="decision_case", entity_id=str(c["id"]), project_id=sig.project_id)
        proj = (db.query(ConsequenceProjection)
                .filter(ConsequenceProjection.case_id == c["id"], ConsequenceProjection.is_active.is_(True))
                .first())
        if proj:
            db.add(DriftEvent(
                projection_id=proj.id, case_id=c["id"], drift_type="discovery",
                severity="high" if any(n["is_root_cause"] for n in impact["causal_nodes"]
                                       if n["case_id"] == c["id"]) else "medium",
                affected_dimension="evidence", affected_entity_id=str(sig.id),
                affected_entity_label=f"Signal #{sig.id}"[:300],
                description=stamp))


# ── Expired promises ─────────────────────────────────────────────────────────

def _realization_of(db: Session, sig):
    """The realization a signal speaks of, when it is linked to one."""
    from core.models import ProjectNode
    if sig.target_level != "RE":
        return None
    raw = None
    if sig.created_node_type == "project_node" and sig.created_node_id:
        raw = sig.created_node_id
    elif sig.existing_node_type == "project_node" and sig.existing_node_id:
        raw = sig.existing_node_id
    try:
        node_id = int(str(raw).removeprefix("sig_")) if raw else None
    except ValueError:
        return None
    node = db.get(ProjectNode, node_id) if node_id else None
    return node if node is not None and node.level == "realization" and node.project_id == sig.project_id else None


def _dc_reliances(db: Session, project_id: int, re_node_id: int) -> list:
    from core.models import DCRELink
    return (db.query(DCRELink)
            .filter(DCRELink.project_id == project_id, DCRELink.dc_node_id.isnot(None), DCRELink.re_node_id == re_node_id,
                    DCRELink.reliance.in_(("required", "helpful"))).all())


def is_expired_promise(sig, today: Optional[date] = None) -> bool:
    return (sig.status in USABLE_STATUSES and sig.temporality == "planned"
            and sig.temporal_status not in ("superseded", "expired")
            and temporal.position(sig.valid_from, sig.valid_to, today) == "past")


def scan_expired_promises(db: Session, project_id: int, today: Optional[date] = None) -> dict:
    """Open a tension for every expired promise whose realization relies on a DC, and propose the
    others as "expired without effect". Idempotent: a promise already handled is left alone."""
    from core.models import Signal, SignalTension
    today = today or date.today()
    out = {"tensions": [], "proposed_no_effect": []}
    candidates = (db.query(Signal)
                  .filter(Signal.project_id == project_id, Signal.status.in_(USABLE_STATUSES),
                          Signal.temporality == "planned", Signal.promise_state.is_(None),
                          Signal.valid_to.isnot(None))
                  .all())
    for sig in candidates:
        if not is_expired_promise(sig, today):
            continue
        re_node = _realization_of(db, sig)
        links = _dc_reliances(db, project_id, re_node.id) if re_node else []
        if not links:
            sig.promise_state = "expired_no_effect_proposed"
            out["proposed_no_effect"].append(sig.id)
            continue
        due = temporal.label(sig.valid_from, sig.valid_to)
        for link in links:
            exists = (db.query(SignalTension.id)
                      .filter(SignalTension.project_id == project_id, SignalTension.kind == "expired_promise",
                              SignalTension.signal_a_id == sig.id, SignalTension.re_node_id == re_node.id,
                              SignalTension.dc_anchor_id == link.dc_node_id).first())
            if exists:
                continue
            level = link.criticality if link.criticality == "critical_path" else link.reliance
            t = SignalTension(
                project_id=project_id, kind="expired_promise", signal_a_id=sig.id, signal_b_id=None,
                re_node_id=re_node.id, dc_anchor_id=link.dc_node_id,
                dimension_a=sig.ppsd_dimension, direction_a=sig.direction, class_a=sig.signal_class,
                severity=_RELIANCE_SEVERITY.get(level, "medium"), status="active",
                reason=(f"Expired promise: signal #{sig.id} announced, for {due}, an outcome of the "
                        f"realization '{re_node.name}', which relies on this DC ({link.reliance}"
                        f"{', critical path' if link.criticality == 'critical_path' else ''}). "
                        f"The period is over: check what was actually delivered."))
            db.add(t)
            db.flush()
            out["tensions"].append(t.id)
        sig.promise_state = "expired_tension"
        sig.temporal_status = "tension"
    if out["tensions"] or out["proposed_no_effect"]:
        db.flush()
        logger.info("Expired promises (project %s): %d tension(s), %d proposed without effect",
                    project_id, len(out["tensions"]), len(out["proposed_no_effect"]))
    return out


def proposed_no_effect(db: Session, project_id: int) -> list:
    from core.models import Signal
    return (db.query(Signal)
            .filter(Signal.project_id == project_id, Signal.promise_state == "expired_no_effect_proposed",
                    Signal.status.in_(USABLE_STATUSES))
            .order_by(Signal.id.asc()).all())


def confirm_no_effect(db: Session, sig, *, user, note: Optional[str] = None) -> None:
    """The analyst confirms a proposed "expired without effect": the promise leaves the analysis."""
    if sig.promise_state != "expired_no_effect_proposed":
        raise ValueError("This promise is not proposed as expired without effect.")
    sig.promise_state = "expired_no_effect"
    sig.temporal_status = "expired"
    from packages.tif.services.tif_service import record_signal_revision
    record_signal_revision(
        db, signal_id=sig.id, project_id=sig.project_id, revised_by=getattr(user, "id", None),
        revision_type="analytical_reinterpretation", field_changed="temporal_status",
        old_value="active", new_value="expired",
        revision_reason=("Expired without effect" + (f" — {note.strip()}" if note and note.strip() else "")))


def scan_all_projects(db: Session, today: Optional[date] = None) -> int:
    """Daily sweep (drift scheduler): expired promises of every project."""
    from core.models import Project
    n = 0
    for (pid,) in db.query(Project.id).all():
        try:
            r = scan_expired_promises(db, pid, today)
            db.commit()
            n += len(r["tensions"]) + len(r["proposed_no_effect"])
        except Exception as exc:  # noqa: BLE001 — one project never blocks the others
            db.rollback()
            logger.error("Expired-promise scan failed for project %s: %s", pid, exc)
    return n
