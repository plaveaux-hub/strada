from core.timeutil import utcnow
from core.ai_json import safe_json_field
"""
Signal service — cross-document merge, tension detection, analyst arbitration.

Pure functions: Session in, data out. No HTTP concerns.

Key responsibilities:
  - list_signals()         : project-scoped signal query with filters
  - get_signal()           : single signal with passage context
  - arbitrate_signal()     : Moment 1 — analyst validates/reformulates/rejects
  - merge_signals()        : link duplicate signals across documents
  - detect_tensions()      : find contradicting signals and mark them
  - get_evidence_base()    : project-level view of validated signals
"""

import json
from typing import Optional

from sqlalchemy.orm import Session, joinedload

from core.models import (
    Signal, DocumentPassage, SIGNAL_STATUSES, SIGNAL_INTENSITIES,
)

# ── Constants (also declared here for import convenience) ────────────────────

VALID_STATUSES = set(SIGNAL_STATUSES)
VALID_INTENSITIES = set(SIGNAL_INTENSITIES)

# Signals that trigger propagation (decision + risk classes only)
PROPAGATING_CLASSES = {"decision", "risk"}


# ══════════════════════════════════════════════════════════════
# QUERY
# ══════════════════════════════════════════════════════════════

def list_signals(
    db: Session,
    *,
    project_id: int,
    status: Optional[str] = None,
    signal_class: Optional[str] = None,
    ppsd_dimension: Optional[str] = None,
    dc_anchor_id: Optional[str] = None,
    temporal_status: Optional[str] = None,
    run_id: Optional[int] = None,
    include_superseded: bool = False,
) -> list:
    """
    List signals for a project with optional filters.
    By default excludes superseded (merged duplicates) signals.
    """
    q = db.query(Signal).filter(Signal.project_id == project_id)

    if not include_superseded:
        q = q.filter(Signal.temporal_status != "superseded")

    if status:
        q = q.filter(Signal.status == status)
    if signal_class:
        q = q.filter(Signal.signal_class == signal_class)
    if ppsd_dimension:
        q = q.filter(Signal.ppsd_dimension == ppsd_dimension)
    if dc_anchor_id:
        q = q.filter(Signal.dc_anchor_id == dc_anchor_id)
    if temporal_status:
        q = q.filter(Signal.temporal_status == temporal_status)
    if run_id:
        q = q.filter(Signal.analysis_run_id == run_id)

    return q.order_by(Signal.created_at.desc()).all()


def get_signal(
    db: Session,
    *,
    signal_id: int,
    project_id: int,
) -> Optional[Signal]:
    """Get a single signal with passage context, verifying project ownership."""
    sig = (
        db.query(Signal)
        .options(joinedload(Signal.passage))
        .filter(Signal.id == signal_id, Signal.project_id == project_id)
        .first()
    )
    return sig


def _compute_composite_confidence(sig) -> float:
    """
    ANA-05 — Composite confidence score [0.0–1.0].

    Combines three dimensions:
      1. ai_confidence (LLM assessment)     : 50% weight
      2. frequency (confirmation count)     : 30% weight
      3. status (validated > proposed)      : 20% weight

    Returns a float rounded to 2 decimal places.
    """
    # Dimension 1: LLM confidence
    conf_map = {"high": 1.0, "medium": 0.6, "low": 0.3}
    ai_score = conf_map.get(sig.ai_confidence or "low", 0.3)

    # Dimension 2: frequency — cap at 5 occurrences for normalisation
    freq = min(sig.frequency or 1, 5)
    freq_score = freq / 5.0

    # Dimension 3: arbitration status
    status_map = {"validated": 1.0, "proposed": 0.5, "rejected": 0.0, "amended": 0.8}
    status_score = status_map.get(sig.status or "proposed", 0.5)

    composite = (ai_score * 0.50) + (freq_score * 0.30) + (status_score * 0.20)
    return round(composite, 2)


def serialize_signal(sig: Signal, include_passage: bool = False) -> dict:
    """Serialize a Signal ORM object to a dict suitable for API responses."""
    d = {
        "id": sig.id,
        "analysis_run_id": sig.analysis_run_id,
        "description": sig.description,
        "signal_class": sig.signal_class,
        "temporality": sig.temporality,
        "temporal_status": sig.temporal_status,
        "ppsd_dimension": sig.ppsd_dimension,
        "motivation": sig.motivation,
        "direction": sig.direction,
        "ai_confidence": sig.ai_confidence,
        # ANA-05: composite confidence score (50% LLM + 30% frequency + 20% status)
        "composite_confidence": _compute_composite_confidence(sig),
        "dc_anchor_id": sig.dc_anchor_id,
        "dc_candidates": safe_json_field(sig.dc_candidates, default=[], expect_type=list),
        "glossary_terms_matched": safe_json_field(sig.glossary_terms_matched, default=[], expect_type=list),
        "frequency": sig.frequency or 1,
        "source_document_ids": safe_json_field(sig.source_document_ids, default=[], expect_type=list),
        "canonical_signal_id": sig.canonical_signal_id,
        "tension_with_signal_ids": safe_json_field(sig.tension_with_signal_ids, default=[], expect_type=list),
        # Structural action
        "action_type": sig.action_type,
        "target_level": sig.target_level,
        "existing_node_id": sig.existing_node_id,
        "existing_node_type": sig.existing_node_type,
        "proposed_name": sig.proposed_name,
        "proposed_desc": sig.proposed_desc,
        "parent_node_id": sig.parent_node_id,
        "raw_excerpt": sig.raw_excerpt,
        # Arbitration
        "status": sig.status,
        "intensity": sig.intensity,
        "analyst_note": sig.analyst_note,
        "final_name": sig.final_name,
        "final_desc": sig.final_desc,
        "reviewed_by": sig.reviewed_by,
        "reviewed_at": sig.reviewed_at.isoformat() if sig.reviewed_at else None,
        # Application
        "created_node_id": sig.created_node_id,
        "created_node_type": sig.created_node_type,
        "applied_at": sig.applied_at.isoformat() if sig.applied_at else None,
        "source_passage_id": sig.source_passage_id,
        "created_at": sig.created_at.isoformat() if sig.created_at else None,
    }

    if include_passage and sig.passage:
        p = sig.passage
        d["passage"] = {
            "id": p.id,
            "page_number": p.page_number,
            "section_title": p.section_title,
            "content": p.content,
            "content_type": p.content_type,
            "speaker_notes": p.speaker_notes,
            "document_id": p.document_id,
        }
        if p.document:
            d["passage"]["document"] = {
                "id": p.document.id,
                "title": p.document.title or p.document.filename,
                "document_type": p.document.document_type,
                "document_maturity": p.document.document_maturity,
            }

    return d


# ══════════════════════════════════════════════════════════════
# MOMENT 1 — ANALYST ARBITRATION
# ══════════════════════════════════════════════════════════════

def arbitrate_signal(
    db: Session,
    *,
    signal_id: int,
    project_id: int,
    reviewer: str,
    decision: str,                      # validated | reformulated | rejected | deferred
    intensity: Optional[str] = None,    # strong | moderate | weak
    analyst_note: Optional[str] = None,
    # Reformulation fields (override AI characterisation)
    final_name: Optional[str] = None,
    final_desc: Optional[str] = None,
    dc_anchor_id: Optional[str] = None,
    ppsd_dimension: Optional[str] = None,
    signal_class: Optional[str] = None,
) -> dict:
    """
    Moment 1 analyst arbitration.

    - validated    : accept AI characterisation as-is (intensity required)
    - reformulated : accept with corrections (at least one override field required)
    - rejected     : discard signal
    - deferred     : valid but not yet actionable
    """
    if decision not in VALID_STATUSES:
        return {"error": f"Invalid decision '{decision}'. Valid: {sorted(VALID_STATUSES)}"}

    if decision in ("validated", "reformulated") and intensity and intensity not in VALID_INTENSITIES:
        return {"error": f"Invalid intensity '{intensity}'. Valid: {sorted(VALID_INTENSITIES)}"}

    sig = db.query(Signal).filter(
        Signal.id == signal_id,
        Signal.project_id == project_id,
    ).first()
    if not sig:
        return {"error": "Signal not found"}

    sig.status = decision
    sig.reviewed_by = reviewer
    sig.reviewed_at = utcnow()

    if intensity:
        sig.intensity = intensity
    if analyst_note is not None:
        sig.analyst_note = analyst_note

    # Apply reformulation overrides
    if decision == "reformulated":
        if final_name:
            sig.final_name = final_name
        if final_desc:
            sig.final_desc = final_desc
        if dc_anchor_id:
            sig.dc_anchor_id = dc_anchor_id
        if ppsd_dimension:
            sig.ppsd_dimension = ppsd_dimension
        if signal_class:
            sig.signal_class = signal_class

    db.flush()

    return {"status": "ok", "signal_id": sig.id, "decision": decision}


# ══════════════════════════════════════════════════════════════
# CROSS-DOCUMENT MERGE
# ══════════════════════════════════════════════════════════════

def merge_signals(
    db: Session,
    *,
    project_id: int,
    canonical_id: int,
    duplicate_ids: list,
    merged_by: str,
) -> dict:
    """
    Merge duplicate signals detected across documents into a canonical signal.

    The canonical signal accumulates:
      - frequency  : total count of documents confirming it
      - source_document_ids : union of all confirming document IDs

    Duplicate signals are marked temporal_status = "superseded" and
    canonical_signal_id is set to point to the canonical.

    Business rule: the canonical is chosen by the analyst — it should be
    the richest / most complete version of the signal.
    """
    canonical = db.query(Signal).filter(
        Signal.id == canonical_id,
        Signal.project_id == project_id,
    ).first()
    if not canonical:
        return {"error": "Canonical signal not found"}

    duplicates = db.query(Signal).filter(
        Signal.id.in_(duplicate_ids),
        Signal.project_id == project_id,
    ).all()

    if not duplicates:
        return {"error": "No duplicate signals found"}

    # Accumulate source document IDs
    canonical_doc_ids = set(safe_json_field(canonical.source_document_ids, default=[], expect_type=list))

    merged_count = 0
    for dup in duplicates:
        if dup.id == canonical_id:
            continue  # never supersede the canonical itself

        # Collect doc IDs from duplicate
        dup_doc_ids = set(safe_json_field(dup.source_document_ids, default=[], expect_type=list))
        # Also extract from passage
        if dup.source_passage_id:
            passage = db.get(DocumentPassage, dup.source_passage_id)
            if passage:
                dup_doc_ids.add(passage.document_id)

        canonical_doc_ids.update(dup_doc_ids)

        # Mark as superseded
        dup.temporal_status = "superseded"
        dup.canonical_signal_id = canonical_id
        merged_count += 1

    # Update canonical
    canonical.frequency = (canonical.frequency or 1) + merged_count
    canonical.source_document_ids = json.dumps(sorted(canonical_doc_ids))
    canonical.analyst_note = (
        (canonical.analyst_note or "")
        + f"\n[Merged {merged_count} duplicate(s) by {merged_by} on "
          f"{utcnow().strftime('%Y-%m-%d')}]"
    ).strip()

    db.flush()

    return {
        "status": "ok",
        "canonical_id": canonical_id,
        "merged": merged_count,
        "frequency": canonical.frequency,
        "source_document_count": len(canonical_doc_ids),
    }


# ══════════════════════════════════════════════════════════════
# TENSION DETECTION
# ══════════════════════════════════════════════════════════════

def detect_tensions(
    db: Session,
    *,
    project_id: int,
    target_signal_id: Optional[int] = None,
) -> list:
    """
    Detect contradicting signals within a project's validated evidence base.

    A tension exists when two validated signals share the same DC anchor but
    carry opposing directions (reinforcement vs degradation).

    Rules:
      - Only looks at validated / reformulated signals (not proposed/rejected)
      - Contextual signals can form tensions with decision signals
      - Both signals are updated: temporal_status = "tension",
        tension_with_signal_ids updated on both sides

    Returns list of tension pairs: [{signal_a_id, signal_b_id, dc_anchor_id, reason}]
    """
    # Load the candidate signals
    base_q = db.query(Signal).filter(
        Signal.project_id == project_id,
        Signal.status.in_(["validated", "reformulated"]),
        Signal.temporal_status != "superseded",
        Signal.dc_anchor_id.isnot(None),
    )

    if target_signal_id:
        # Only look for tensions involving the specific signal
        target = base_q.filter(Signal.id == target_signal_id).first()
        if not target:
            return []
        candidates = base_q.filter(
            Signal.id != target_signal_id,
            Signal.dc_anchor_id == target.dc_anchor_id,
        ).all()
        signals_to_check = [target]
        peer_signals = candidates
    else:
        all_signals = base_q.all()
        signals_to_check = all_signals
        peer_signals = None  # will use all_signals

    tensions_found = []
    processed_pairs = set()

    for sig_a in signals_to_check:
        peers = peer_signals if peer_signals is not None else [
            s for s in signals_to_check if s.id != sig_a.id
        ]

        for sig_b in peers:
            # Avoid processing the same pair twice
            pair_key = tuple(sorted([sig_a.id, sig_b.id]))
            if pair_key in processed_pairs:
                continue
            processed_pairs.add(pair_key)

            # Must share DC anchor
            if sig_a.dc_anchor_id != sig_b.dc_anchor_id:
                continue

            # Tension: opposing directions (reinforcement vs degradation)
            directions = {sig_a.direction, sig_b.direction}
            if directions != {"reinforcement", "degradation"}:
                continue

            # Mark both signals as "tension"
            _add_tension_link(sig_a, sig_b.id)
            _add_tension_link(sig_b, sig_a.id)
            sig_a.temporal_status = "tension"
            sig_b.temporal_status = "tension"

            tensions_found.append({
                "signal_a_id": sig_a.id,
                "signal_b_id": sig_b.id,
                "dc_anchor_id": sig_a.dc_anchor_id,
                "reason": (
                    f"Signal {sig_a.id} ({sig_a.direction}, {sig_a.signal_class}) "
                    f"contradicts Signal {sig_b.id} ({sig_b.direction}, {sig_b.signal_class}) "
                    f"on DC {sig_a.dc_anchor_id}"
                ),
            })

    db.flush()
    return tensions_found


def _add_tension_link(signal: Signal, other_id: int) -> None:
    """Add other_id to signal.tension_with_signal_ids (idempotent)."""
    existing = set(safe_json_field(signal.tension_with_signal_ids, default=[], expect_type=list))
    existing.add(other_id)
    signal.tension_with_signal_ids = json.dumps(sorted(existing))


# ══════════════════════════════════════════════════════════════
# EVIDENCE BASE VIEW
# ══════════════════════════════════════════════════════════════

def get_evidence_base(
    db: Session,
    *,
    project_id: int,
    dc_anchor_id: Optional[str] = None,
    signal_class: Optional[str] = None,
    ppsd_dimension: Optional[str] = None,
) -> dict:
    """
    Project-level evidence base: all validated/reformulated signals,
    grouped by DC anchor with tension flags.

    Used by the evidence base view and the propagation service.
    """
    signals = list_signals(
        db,
        project_id=project_id,
        status=None,           # both validated + reformulated
        signal_class=signal_class,
        ppsd_dimension=ppsd_dimension,
        dc_anchor_id=dc_anchor_id,
        include_superseded=False,
    )

    # Filter to only actionable signals (validated or reformulated)
    active = [s for s in signals if s.status in ("validated", "reformulated")]

    # Group by DC anchor
    by_dc: dict = {}
    for sig in active:
        anchor = sig.dc_anchor_id or "_unanchored"
        by_dc.setdefault(anchor, []).append(sig)

    # Stats
    total = len(active)
    tensions = [s for s in active if s.temporal_status == "tension"]
    by_class = {}
    for s in active:
        by_class[s.signal_class or "unknown"] = by_class.get(s.signal_class or "unknown", 0) + 1

    return {
        "project_id": project_id,
        "total_signals": total,
        "tension_count": len(tensions),
        "by_class": by_class,
        "by_dc": {
            anchor: [serialize_signal(s) for s in sigs]
            for anchor, sigs in sorted(by_dc.items())
        },
    }


# ── DC proposal → signal on an existing DC anchor (13 Dec 2026) ───────────────
# A model sometimes proposes a "new DC" for something that is not a capability: a risk, a role, a staffing
# issue ("Senior Data Engineer Retention"). The analyst turns such a proposal into a plain signal on an
# existing DOM capability, on the right PPSD dimension. Nothing is validated here: the signal stays
# "proposed" and goes through the usual validation.

def convert_dc_proposal_to_anchor(db: Session, sig: Signal, anchor_id: str, dimension: str,
                                  note: str = "", analyst: str = "") -> Optional[str]:
    """Re-target an unanchored DC proposal onto an existing DC anchor. Returns an error message, or None."""
    from core.models import DOMNode, DC_PPSD_DIMENSIONS
    from core.pipeline.score_service import DC_LEVELS

    if sig.status != "proposed":
        return "Only a proposed signal can be converted."
    if sig.target_level != "DC" or sig.action_type != "create" or sig.dc_anchor_id:
        return "Only a proposal of a new DC outside the taxonomy can be converted."
    anchor_id = (anchor_id or "").strip()
    node = db.query(DOMNode).filter(DOMNode.id == anchor_id, DOMNode.level.in_(DC_LEVELS)).first()
    if node is None:
        return "Choose a Data Capability of the DOM taxonomy."
    if dimension not in DC_PPSD_DIMENSIONS:
        return "Choose a PPSD dimension."

    proposed = (sig.proposed_name or "").strip()
    sig.action_type = "enrich"
    sig.existing_node_id = node.id
    sig.existing_node_type = "dom_node"
    sig.dc_anchor_id = node.id
    sig.ppsd_dimension = dimension
    sig.proposed_name = None
    trace = f"Converted by {analyst or 'the analyst'} from a proposed new DC \"{proposed}\" " \
            f"to a {dimension} signal on {node.id} {node.label_en}."
    sig.analyst_note = "\n".join(x for x in (sig.analyst_note, trace, (note or "").strip()) if x)
    return None
