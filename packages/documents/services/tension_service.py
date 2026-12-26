from core.timeutil import utcnow
from core.ai_json import safe_json_field
"""
tension_service — GAP-05 Signal Tension Detection (v0.21)

Replaces the ad-hoc detect_tensions() in signal_service with a proper
service that:
  1. Writes to the canonical signal_tensions table (not just JSON field)
  2. Is callable per DC anchor (efficient, targeted)
  3. Supports tension resolution lifecycle
  4. Can be triggered post-validation without full project scan

Trigger contract:
    After every signal.status → "validated", callers MUST invoke:
        detect_tensions_for_signal(db, signal=sig, project_id=pid)
    This is enforced by the signal validation endpoints in api/routes/signal_routes.py.
"""

import json
import logging
from typing import Optional

from sqlalchemy import or_
from sqlalchemy.orm import Session

from core.models import (
    Signal, SignalTension,
)

logger = logging.getLogger("strada.tensions")


# ── Public API ────────────────────────────────────────────────────────────────

def detect_tensions_for_signal(
    db: Session,
    *,
    signal: Signal,
    project_id: int,
) -> list[dict]:
    """
    Detect and persist tensions involving a newly validated signal.

    Called immediately after signal.status is set to "validated".
    Only scans signals sharing the same dc_anchor_id — O(n) on anchor,
    not O(n²) on the full project.

    Returns list of tension dicts (newly created only):
        [{tension_id, signal_a_id, signal_b_id, dc_anchor_id, reason}]
    """
    if signal.direction not in ("reinforcement", "degradation"):
        return []   # uncertain direction can't form a tension
    if not signal.dc_anchor_id and not _unit_ctx(db, project_id).keys_of(signal):
        return []

    return _scan_anchor(db, signal=signal, project_id=project_id)


def detect_tensions_for_anchor(
    db: Session,
    *,
    dc_anchor_id: str,
    project_id: int,
) -> list[dict]:
    """
    Full tension scan for one DC anchor.

    Use this for:
      - On-demand refresh (analyst triggers from DC dashboard)
      - Batch recomputation after bulk signal import

    Returns all active tension pairs for this anchor (newly created + existing).
    """
    # Load all validated signals on this anchor, and on its natives (V75-7)
    U = _unit_ctx(db, project_id)
    anchor_signals = U.peers(db, project_id, [dc_anchor_id])

    if len(anchor_signals) < 2:
        return []

    results = []
    processed: set[tuple[int, int]] = set()

    for sig in anchor_signals:
        sub = _scan_anchor(db, signal=sig, project_id=project_id,
                           candidates=anchor_signals, units=U)
        for t in sub:
            pair = (t["signal_a_id"], t["signal_b_id"])
            if pair not in processed:
                processed.add(pair)
                results.append(t)

    return results


def resolve_tension(
    db: Session,
    *,
    tension_id: int,
    resolved_by: str,
    resolution_note: str,
) -> Optional[SignalTension]:
    """
    Mark a tension as resolved by an analyst.

    Does NOT change the underlying signals — only closes the tension record.
    The analyst documents *why* the contradiction is acceptable (e.g.
    "Signal A reflects planning intent; Signal B reflects current reality —
    both are valid at different temporality levels").
    """
    tension = db.query(SignalTension).filter(SignalTension.id == tension_id).first()
    if not tension or tension.status != "active":
        return None

    tension.status          = "resolved"
    tension.resolved_at     = utcnow()
    tension.resolved_by     = resolved_by
    tension.resolution_note = resolution_note
    db.flush()
    logger.info("Tension #%d resolved by %s", tension_id, resolved_by)
    return tension


def supersede_tensions_for_signal(
    db: Session,
    *,
    signal_id: int,
) -> int:
    """
    Mark all active tensions involving a signal as superseded.

    Called when a signal is rejected or superseded after creating tensions.
    Returns count of tensions superseded.
    """
    tensions = (
        db.query(SignalTension)
        .filter(
            or_(
                SignalTension.signal_a_id == signal_id,
                SignalTension.signal_b_id == signal_id,
            ),
            SignalTension.status == "active",
        )
        .all()
    )
    for t in tensions:
        t.status      = "superseded"
        t.resolved_at = utcnow()
    db.flush()
    return len(tensions)


def get_tensions_for_project(
    db: Session,
    *,
    project_id: int,
    dc_anchor_id: Optional[str] = None,
    status: str = "active",
    limit: int = 100,
    native_id: Optional[int] = None,
    native_anchor_ids: Optional[list] = None,
) -> list[dict]:
    """
    Return tensions for a project, optionally filtered by DC anchor, or by a native DC (V75-7b: the native's own
    tensions and those still on one of its anchors, ``native_anchor_ids``, not attached to a native).
    Used by the EXCOM dashboard and DC detail view.
    """
    q = (
        db.query(SignalTension)
        .filter(
            SignalTension.project_id == project_id,
            SignalTension.status     == status,
        )
        .order_by(SignalTension.detected_at.desc())
    )
    if native_id is not None:
        from sqlalchemy import and_, or_
        conds = [SignalTension.native_id == native_id]
        if native_anchor_ids:
            conds.append(and_(SignalTension.native_id.is_(None), SignalTension.dc_anchor_id.in_(native_anchor_ids)))
        q = q.filter(or_(*conds))
    elif dc_anchor_id:
        q = q.filter(SignalTension.dc_anchor_id == dc_anchor_id)

    tensions = q.limit(limit).all()
    out = [_tension_to_dict(t) for t in tensions]
    re_ids = {d["re_node_id"] for d in out if d["re_node_id"]}
    if re_ids:
        from core.models import ProjectNode
        names = dict(db.query(ProjectNode.id, ProjectNode.name).filter(ProjectNode.id.in_(re_ids)).all())
        for d in out:
            d["re_node_name"] = names.get(d["re_node_id"])
    return out


def get_tension_summary(
    db: Session,
    *,
    project_id: int,
) -> dict:
    """
    Compact tension summary for dashboards and sidebar badges.

    Returns:
        {total_active, by_anchor: {dc_id: count}, most_tensioned_dc: str|None}
    """
    active = (
        db.query(SignalTension)
        .filter(
            SignalTension.project_id == project_id,
            SignalTension.status     == "active",
        )
        .all()
    )
    by_anchor: dict[str, int] = {}
    for t in active:
        by_anchor[t.dc_anchor_id] = by_anchor.get(t.dc_anchor_id, 0) + 1

    most_tensioned = max(by_anchor, key=by_anchor.get) if by_anchor else None

    return {
        "total_active":    len(active),
        "by_anchor":       by_anchor,
        "most_tensioned_dc": most_tensioned,
    }


# ── Private helpers ───────────────────────────────────────────────────────────

class _Units:
    """The analysis units of a project's signals (V75-7, unit_service): two signals contradict each other only
    when they count for the same unit — signals on two natives of one anchor (two perimeters) never do; a signal
    still on the anchor, not attached to a native, counts for each of its natives."""

    def __init__(self, db: Session, project_id: int):
        from packages.dc_dashboard.services import unit_service as us
        self.us = us
        self.nba = us.natives_by_anchor(db, project_id)
        self.anchor_of = {us.native_key(n.id): a for a, lst in self.nba.items() for n in lst}
        self.db = db
        self._stored: dict = {}

    def load(self, signals: list) -> None:
        ids = [s.id for s in signals if s.id not in self._stored]
        stored = self.us.signal_targets_bulk(self.db, ids)
        for i in ids:
            self._stored[i] = stored.get(i)

    def keys_of(self, sig) -> list:
        if sig.id not in self._stored:
            self.load([sig])
        return self.us.signal_unit_keys(sig, self._stored.get(sig.id), self.nba)

    def anchors_of(self, keys: list) -> list:
        return sorted({self.anchor_of.get(k, k) for k in keys})

    def peers(self, db: Session, project_id: int, anchors: list, exclude_id: Optional[int] = None) -> list:
        """Validated, current signals on these anchors or attached to one of their natives."""
        from core.models import SignalDCTarget
        nat = [str(n.id) for a in anchors for n in self.nba.get(a, [])]
        cond = Signal.dc_anchor_id.in_(anchors)
        if nat:
            sub = (db.query(SignalDCTarget.signal_id)
                   .filter(SignalDCTarget.target_type == "native", SignalDCTarget.target_id.in_(nat)))
            cond = or_(cond, Signal.id.in_(sub))
        q = db.query(Signal).filter(Signal.project_id == project_id, cond,
                                    Signal.status.in_(["validated", "reformulated"]),
                                    Signal.temporal_status != "superseded")
        if exclude_id is not None:
            q = q.filter(Signal.id != exclude_id)
        out = q.all()
        self.load(out)
        return out

    def unit_target(self, key: str) -> tuple:
        """(dc_anchor_id, native_id) recorded on a tension for a shared unit."""
        nid = self.us.native_id_of(key)
        return (self.anchor_of.get(key, key), nid)


def _unit_ctx(db: Session, project_id: int) -> _Units:
    return _Units(db, project_id)


def _scan_anchor(
    db: Session,
    *,
    signal: Signal,
    project_id: int,
    candidates: Optional[list] = None,
    units: Optional[_Units] = None,
) -> list[dict]:
    """
    Find and persist tensions between `signal` and its peers — the signals that count for one of the same
    analysis units (V75-7: an anchor without natives, or a native).

    If `candidates` is provided (pre-loaded list), no DB query is made for them.
    """
    U = units or _unit_ctx(db, project_id)
    keys = U.keys_of(signal)
    if not keys:
        return []
    if candidates is None:
        candidates = U.peers(db, project_id, U.anchors_of(keys), exclude_id=signal.id)
    else:
        U.load(candidates)

    tensions_created = []
    for peer in candidates:
        if peer.id == signal.id:
            continue

        # Tension = opposing directions on a shared unit
        directions = {signal.direction, peer.direction}
        if directions != {"reinforcement", "degradation"}:
            continue
        shared = [k for k in keys if k in U.keys_of(peer)]
        if not shared:
            continue          # e.g. two natives of one anchor: two perimeters, no contradiction

        # Canonical ordering: lower id = signal_a
        sig_a, sig_b = (
            (signal, peer) if signal.id < peer.id else (peer, signal)
        )

        tension = _upsert_tension(db, sig_a=sig_a, sig_b=sig_b,
                                  project_id=project_id, target=U.unit_target(shared[0]))
        if tension:
            tensions_created.append(_tension_to_dict(tension))
            # Keep JSON field in sync for rapid lookup
            _update_json_field(sig_a, sig_b.id)
            _update_json_field(sig_b, sig_a.id)
            # Mark both signals as "tension"
            sig_a.temporal_status = "tension"
            sig_b.temporal_status = "tension"

    if tensions_created:
        db.flush()

    return tensions_created


def _upsert_tension(
    db: Session,
    *,
    sig_a: Signal,
    sig_b: Signal,
    project_id: int,
    target: Optional[tuple] = None,
) -> Optional[SignalTension]:
    """
    Insert a new tension row, or return None if it already exists (idempotent).
    """
    existing = (
        db.query(SignalTension)
        .filter(
            SignalTension.project_id  == project_id,
            SignalTension.signal_a_id == sig_a.id,
            SignalTension.signal_b_id == sig_b.id,
        )
        .first()
    )
    if existing:
        # Reactivate if it was superseded
        if existing.status == "superseded":
            existing.status      = "active"
            existing.resolved_at = None
            db.flush()
        return None   # already exists (active or resolved)

    reason = (
        f"Signal #{sig_a.id} ({sig_a.direction}, {sig_a.signal_class or '?'}) "
        f"contradicts Signal #{sig_b.id} ({sig_b.direction}, {sig_b.signal_class or '?'}) "
        f"on DC {(target or (sig_a.dc_anchor_id,))[0]}"
    )
    dc_anchor_id, native_id = target or (sig_a.dc_anchor_id, None)

    tension = SignalTension(
        project_id  = project_id,
        signal_a_id = sig_a.id,
        signal_b_id = sig_b.id,
        dc_anchor_id= dc_anchor_id,
        native_id   = native_id,
        dimension_a = sig_a.ppsd_dimension,
        dimension_b = sig_b.ppsd_dimension,
        direction_a = sig_a.direction,
        direction_b = sig_b.direction,
        class_a     = sig_a.signal_class,
        class_b     = sig_b.signal_class,
        reason      = reason,
        status      = "active",
    )
    db.add(tension)
    db.flush()  # assign id before returning
    logger.info(
        "Tension created: #%d ↔ #%d on %s",
        sig_a.id, sig_b.id, dc_anchor_id,
    )
    return tension


def _update_json_field(signal: Signal, other_id: int) -> None:
    """Keep Signal.tension_with_signal_ids in sync (backward compat)."""
    existing = set(safe_json_field(signal.tension_with_signal_ids, default=[], expect_type=list))
    existing.add(other_id)
    signal.tension_with_signal_ids = json.dumps(sorted(existing))


def _tension_to_dict(t: SignalTension, db=None) -> dict:
    """
    Serialize a SignalTension to dict.
    If db is provided, enriches with source document titles and passage excerpts
    for the DC piloting view signal side-by-side comparison.
    """
    base = {
        "tension_id":       t.id,
        "project_id":       t.project_id,
        # contradiction (two signals) | expired_promise (a promise and its realization, no signal_b)
        "kind":             getattr(t, "kind", None) or "contradiction",
        "re_node_id":       getattr(t, "re_node_id", None),
        # rupture / rupture_exposure / recovery / enablement (V75-3)
        "native_id":        getattr(t, "native_id", None),
        "parent_tension_id": getattr(t, "parent_tension_id", None),
        "level_before":     getattr(t, "level_before", None),
        "level_after":      getattr(t, "level_after", None),
        "effective_before": getattr(t, "effective_before", None),
        "effective_after":  getattr(t, "effective_after", None),
        "occurred_on":      getattr(t, "occurred_on", None),
        "expected_recovery_on": getattr(t, "expected_recovery_on", None),
        "re_node_name":     None,
        "signal_a_id":      t.signal_a_id,
        "signal_b_id":      t.signal_b_id,
        "dc_anchor_id":     t.dc_anchor_id,
        "direction_a":      t.direction_a,
        "direction_b":      t.direction_b,
        "dimension_a":      t.dimension_a,
        "dimension_b":      t.dimension_b,
        "class_a":          t.class_a,
        "class_b":          t.class_b,
        "reason":           t.reason,
        "status":           t.status,
        "severity":         getattr(t, "severity", "medium") or "medium",
        "detected_at":      t.detected_at.isoformat() if t.detected_at else None,
        "resolved_at":      t.resolved_at.isoformat() if t.resolved_at else None,
        "resolved_by":      t.resolved_by,
        "resolution_note":  t.resolution_note,
        "acknowledged_at":  t.acknowledged_at.isoformat() if getattr(t, "acknowledged_at", None) else None,
        "acknowledged_by":  getattr(t, "acknowledged_by", None),
        "escalated_at":     t.escalated_at.isoformat() if getattr(t, "escalated_at", None) else None,
        "escalated_by":     getattr(t, "escalated_by", None),
        "analyst_note":     getattr(t, "analyst_note", None),
        # Drill-down placeholders — populated below if db provided
        "signal_a_doc":     None,
        "signal_b_doc":     None,
        "signal_a_excerpt": None,
        "signal_b_excerpt": None,
        "signal_a_date":    None,
        "signal_b_date":    None,
    }

    if db is not None:
        from core.models import Signal, ProjectDocument, DocumentPassage, ProjectNode
        from core.temporal import label as _period_label
        if base["re_node_id"]:
            _re = db.get(ProjectNode, base["re_node_id"])
            base["re_node_name"] = _re.name if _re else None
        for sig_key, sig_id, doc_key, excerpt_key, date_key in [
            ("signal_a_doc", t.signal_a_id, "signal_a_doc", "signal_a_excerpt", "signal_a_date"),
            ("signal_b_doc", t.signal_b_id, "signal_b_doc", "signal_b_excerpt", "signal_b_date"),
        ]:
            sig = db.get(Signal, sig_id) if sig_id else None
            if sig:
                # Source document title
                if sig.source_document_ids:
                    doc_ids = safe_json_field(sig.source_document_ids, default=[], expect_type=list)
                    if doc_ids:
                        doc = db.query(ProjectDocument).filter(
                            ProjectDocument.id == doc_ids[0]
                        ).first()
                        base[doc_key] = doc.title if doc else None
                # Passage excerpt
                if sig.source_passage_id:
                    passage = db.query(DocumentPassage).filter(
                        DocumentPassage.id == sig.source_passage_id
                    ).first()
                    if passage and passage.content:
                        base[excerpt_key] = passage.content[:300]
                # What the signal is about (its event or period), not when it was loaded
                base[date_key] = _period_label(sig.valid_from, sig.valid_to) or None

    return base


# ── AI-04: Tension index for corpus run injection ─────────────────────────────

def build_tensions_index(db: Session, *, project_id: int) -> dict:
    """
    Build an in-memory index of active tensions for a corpus run.

    Called once per corpus run (like build_ou_index).
    Returns: {dc_anchor_id: [tension_dict, ...]}

    Only includes active tensions — resolved/superseded tensions are excluded.
    Safe — never raises, returns empty dict on error.
    """
    index: dict = {}
    try:
        tensions = (
            db.query(SignalTension)
            .filter(
                SignalTension.project_id == project_id,
                SignalTension.status     == "active",
            )
            .all()
        )
        for t in tensions:
            entry = {
                "tension_id":    t.id,
                "dc_anchor_id":  t.dc_anchor_id,
                "dimension_a":   t.dimension_a,
                "direction_a":   t.direction_a,
                "dimension_b":   t.dimension_b,
                "direction_b":   t.direction_b,
                "class_a":       t.class_a,
                "class_b":       t.class_b,
                "severity":      getattr(t, "severity", "medium") or "medium",
                "reason":        t.reason or "",
            }
            index.setdefault(t.dc_anchor_id, []).append(entry)
        import logging as _log
        _log.getLogger("strada.inference").debug(
            "build_tensions_index: project=%d — %d active tensions on %d DCs",
            project_id, sum(len(v) for v in index.values()), len(index),
        )
    except Exception as e:
        import logging as _log
        _log.getLogger("strada.inference").warning(
            "build_tensions_index failed for project %d: %s", project_id, e
        )
    return index


# ── ANA-08: Inter-period reversal detection ───────────────────────────────────

def _dominant(sigs: list) -> tuple:
    """(dominant direction by majority vote, its representative: the signal with the best composite score)."""
    from collections import Counter
    dominant_dir = Counter(s.direction for s in sigs).most_common(1)[0][0]
    best = max(
        [s for s in sigs if s.direction == dominant_dir],
        key=lambda s: (
            {"high": 3, "medium": 2, "low": 1}.get(s.ai_confidence or "low", 1)
            + min(s.frequency or 1, 3)
        ),
    )
    return dominant_dir, best


def detect_inter_period_reversals(
    db: Session,
    *,
    project_id: int,
    newer_run_id: int,
) -> list[dict]:
    """
    ANA-08 — Detect cross-period reversals after a new analysis run completes.

    A reversal is detected when:
      - A DC anchor has a dominant direction in an older run (baseline signal)
      - The newer run produces signals in the opposing direction on the same anchor

    Algorithm:
      1. For each DC anchor, find the dominant direction in all runs BEFORE newer_run_id
         (majority vote on validated signals)
      2. Compare against the dominant direction in newer_run_id
      3. If they oppose (reinforcement vs degradation), create a SignalTension
         flagged with a cross_period reason and severity = "high"

    Returns list of newly created tension dicts.
    """
    from core.models import AnalysisRun, Signal, SignalTension

    # Load newer run to get collection context
    newer_run = db.query(AnalysisRun).filter(
        AnalysisRun.id         == newer_run_id,
        AnalysisRun.project_id == project_id,
    ).first()
    if not newer_run:
        return []

    # Signals from the newer run
    newer_signals = (
        db.query(Signal)
        .filter(
            Signal.analysis_run_id == newer_run_id,
            Signal.project_id      == project_id,
            Signal.status.in_(["validated", "reformulated"]),
            Signal.temporal_status != "superseded",
            Signal.direction.in_(["reinforcement", "degradation"]),
        )
        .all()
    )
    if not newer_signals:
        return []

    # Group newer signals by analysis unit (V75-7) → dominant direction (majority vote)
    U = _unit_ctx(db, project_id)
    U.load(newer_signals)
    newer_by_dc: dict[str, list] = {}
    for sig in newer_signals:
        for key in U.keys_of(sig):
            newer_by_dc.setdefault(key, []).append(sig)

    newer_dominant = {dc: _dominant(sigs) for dc, sigs in newer_by_dc.items()}  # dc → (direction, best_sig)

    # Signals from all PREVIOUS runs (same project, older analysis_run_id)
    prior_signals = [
        s_ for s_ in U.peers(db, project_id, U.anchors_of(list(newer_dominant)))
        if s_.analysis_run_id is not None and s_.analysis_run_id < newer_run_id
        and s_.direction in ("reinforcement", "degradation")
    ]

    prior_by_dc: dict[str, list] = {}
    for sig in prior_signals:
        for key in U.keys_of(sig):
            if key in newer_dominant:
                prior_by_dc.setdefault(key, []).append(sig)

    prior_dominant = {dc: _dominant(sigs) for dc, sigs in prior_by_dc.items()}

    # Detect reversals
    created = []
    for dc, (new_dir, new_sig) in newer_dominant.items():
        if dc not in prior_dominant:
            continue
        prior_dir, prior_sig = prior_dominant[dc]
        if {new_dir, prior_dir} != {"reinforcement", "degradation"}:
            continue  # same direction — no reversal

        # Canonical ordering
        sig_a, sig_b = (
            (prior_sig, new_sig) if prior_sig.id < new_sig.id else (new_sig, prior_sig)
        )

        # Skip if tension already exists
        existing = db.query(SignalTension).filter(
            SignalTension.project_id  == project_id,
            SignalTension.signal_a_id == sig_a.id,
            SignalTension.signal_b_id == sig_b.id,
        ).first()
        if existing:
            if existing.status == "superseded":
                existing.status = "active"
                db.flush()
            continue

        reason = (
            f"[ANA-08 Inter-period reversal] "
            f"DC {dc}: prior period shows {prior_dir} "
            f"(signal #{prior_sig.id}), "
            f"new run #{newer_run_id} shows {new_dir} "
            f"(signal #{new_sig.id}) — direction reversed across periods."
        )
        anchor_id, native_id = U.unit_target(dc)
        tension = SignalTension(
            project_id   = project_id,
            signal_a_id  = sig_a.id,
            signal_b_id  = sig_b.id,
            dc_anchor_id = anchor_id,
            native_id    = native_id,
            dimension_a  = sig_a.ppsd_dimension,
            dimension_b  = sig_b.ppsd_dimension,
            direction_a  = sig_a.direction,
            direction_b  = sig_b.direction,
            class_a      = sig_a.signal_class,
            class_b      = sig_b.signal_class,
            reason       = reason,
            status       = "active",
            severity     = "high",   # reversals are always high severity
        )
        db.add(tension)
        db.flush()

        _update_json_field(sig_a, sig_b.id)
        _update_json_field(sig_b, sig_a.id)
        sig_a.temporal_status = "tension"
        sig_b.temporal_status = "tension"

        created.append(_tension_to_dict(tension))
        logger.info(
            "ANA-08 inter-period reversal: #%d ↔ #%d on %s (prior=%s → new=%s)",
            sig_a.id, sig_b.id, dc, prior_dir, new_dir,
        )

    if created:
        db.flush()

    return created
