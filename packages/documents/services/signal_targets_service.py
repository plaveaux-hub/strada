"""
signal_targets_service — the DCs a signal is attached to (V75-2, SPEC-native-dc-review §2, §4, §5).

R1  A signal is attached to one or more anchors OR to one or more native DCs — never both.
R2  A native-attached signal counts for the native's anchors, derived at computation time from its mappings,
    weighted by the coverage share (25 % per covered component; a mapping whose components are not recorded
    counts 1.0 when full, 0.5 when partial).
R3  A native receives signals only once it is mapped to at least one anchor.
R4  The analyst decides: nothing here is called by the pipeline.

A signal with no `signal_dc_targets` row is attached to `signals.dc_anchor_id` alone (every signal written before
V75-2, and every signal the pipeline writes).
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy.orm import Session

LEGACY_WEIGHT = {"full": 1.0, "partial": 0.5}


def targets(db: Session, sig) -> list:
    """[(target_type, target_id)] — the stored rows, or the signal's own anchor when there is none."""
    from core.models import SignalDCTarget
    rows = (db.query(SignalDCTarget.target_type, SignalDCTarget.target_id)
            .filter(SignalDCTarget.signal_id == sig.id).order_by(SignalDCTarget.id).all())
    if rows:
        return [(t, i) for t, i in rows]
    return [("anchor", sig.dc_anchor_id)] if sig.dc_anchor_id else []


def native_ids(db: Session, sig) -> list:
    return [int(i) for t, i in targets(db, sig) if t == "native"]


def _mapping_weight(m) -> float:
    from packages.dc_dashboard.services.native_service import coverage_share
    share = coverage_share(m)
    return share if share is not None else LEGACY_WEIGHT.get(m.coverage or "partial", 0.5)


def signal_anchor_weights(db: Session, sig) -> dict:
    """{anchor_id: weight} — the single entry point for aggregations keyed to anchors (R2)."""
    from core.models import DCMapping
    out: dict = {}
    for t, i in targets(db, sig):
        if t == "anchor":
            out[i] = 1.0
            continue
        for m in db.query(DCMapping).filter(DCMapping.native_id == int(i), DCMapping.status != "rejected").all():
            out[m.dom_dc_id] = max(out.get(m.dom_dc_id, 0.0), _mapping_weight(m))
    return out


def _replace(db: Session, sig, kind: str, ids: list) -> None:
    from core.models import SignalDCTarget
    db.query(SignalDCTarget).filter(SignalDCTarget.signal_id == sig.id).delete(synchronize_session=False)
    for i in ids:
        db.add(SignalDCTarget(signal_id=sig.id, target_type=kind, target_id=str(i)))


def attach_to_anchors(db: Session, sig, anchor_ids: list) -> Optional[str]:
    """Attach a signal to one or more anchors (replaces a native attachment, R1). Returns an error, or None."""
    from core.models import DOMNode
    from core.pipeline.score_service import DC_LEVELS
    ids = list(dict.fromkeys(a.strip() for a in anchor_ids if a and a.strip()))
    if not ids:
        return "Choose at least one DC anchor."
    known = {n.id for n in db.query(DOMNode).filter(DOMNode.id.in_(ids), DOMNode.level.in_(DC_LEVELS)).all()}
    if set(ids) - known:
        return "Choose Data Capabilities of the DOM taxonomy."
    _replace(db, sig, "anchor", ids)
    sig.dc_anchor_id = ids[0]
    sig.existing_node_id, sig.existing_node_type = ids[0], "dom_node"
    return None


def attach_to_natives(db: Session, sig, native_ids_: list) -> Optional[str]:
    """Attach a signal to one or more native DCs (replaces an anchor attachment, R1). Each native must already be
    mapped to an anchor (R3). Returns an error, or None."""
    from core.models import DCMapping, DCNative
    ids = list(dict.fromkeys(int(i) for i in native_ids_ if str(i).isdigit()))
    if not ids:
        return "Choose at least one native capability."
    natives = db.query(DCNative).filter(DCNative.id.in_(ids), DCNative.project_id == sig.project_id).all()
    if len(natives) != len(ids):
        return "Unknown native capability."
    mapped = {m.native_id for m in db.query(DCMapping).filter(DCMapping.native_id.in_(ids),
                                                              DCMapping.status != "rejected").all()}
    unmapped = [n.name for n in natives if n.id not in mapped]
    if unmapped:
        return f"Map {', '.join(unmapped)} to at least one DC anchor first: a native exists in the capability " \
               f"model only through its anchors."
    _replace(db, sig, "native", ids)
    sig.dc_anchor_id = None
    sig.existing_node_id, sig.existing_node_type = None, None
    return None


def convert_dc_proposal_to_native(db: Session, sig, *, native_id: Optional[int], name: str, anchors: list,
                                  dimension: str, owner_ou_id: Optional[int] = None, perimeter: str = "",
                                  note: str = "", analyst: str = "", user_id: Optional[int] = None) -> Optional[str]:
    """A proposed DC outside the taxonomy that the organisation runs as its own capability becomes a native DC
    (created, or an existing one chosen), mapped to the anchors the analyst picked — each with the components it
    covers — and the signal is attached to it. The signal stays proposed. Returns an error, or None.

    ``anchors`` is a list of (dom_id, components).
    """
    from core.models import DC_PPSD_DIMENSIONS, DCNative
    from packages.whatif.services import scenario_service as svc
    if sig.status != "proposed":
        return "Only a proposed signal can be converted."
    if sig.target_level != "DC" or sig.action_type != "create" or sig.dc_anchor_id:
        return "Only a proposal of a new DC outside the taxonomy can be converted."
    if dimension not in DC_PPSD_DIMENSIONS:
        return "Choose a PPSD dimension."
    if native_id:
        native = db.query(DCNative).filter(DCNative.id == native_id, DCNative.project_id == sig.project_id).first()
        if native is None:
            return "Unknown native capability."
    else:
        if not anchors:
            return "A native capability needs at least one DC anchor."
        try:
            native = svc.save_native(db, sig.project_id, native_id=None, name=name or sig.proposed_name,
                                     description=sig.proposed_desc, owner_ou_id=owner_ou_id, user_id=user_id)
        except ValueError as e:
            return str(e)
    try:
        for dom_id, comps in anchors:
            svc.map_native(db, sig.project_id, native, dc_id=dom_id, components=comps, perimeter=perimeter)
    except ValueError as e:
        return str(e)
    db.flush()
    error = attach_to_natives(db, sig, [native.id])
    if error:
        return error
    proposed = (sig.proposed_name or "").strip()
    sig.action_type, sig.ppsd_dimension = "enrich", dimension
    trace = f"Attached by {analyst or 'the analyst'} to the native capability \"{native.name}\" " \
            f"(proposed as a new DC \"{proposed}\")."
    sig.analyst_note = "\n".join(x for x in (sig.analyst_note, trace, (note or "").strip()) if x)
    return None


def re_anchor(db: Session, sig, *, anchor_ids: Optional[list] = None, native_ids_: Optional[list] = None
              ) -> Optional[str]:
    """Put a signal on the right DC anchor(s) or native(s) without arbitrating it (S1 of the semantic-engineer
    review): its status is kept; a "new DC outside the taxonomy" proposal becomes a signal that enriches the chosen
    capability. A kept signal is scanned again for contradictions on its new units. Returns an error, or None."""
    if sig.status not in ("proposed", "validated", "reformulated", "deferred"):
        return "Only a proposed, validated or deferred signal can be re-anchored."
    if anchor_ids and native_ids_:
        return "Choose DC anchors or native capabilities, not both."
    if native_ids_:
        error = attach_to_natives(db, sig, native_ids_)
    else:
        error = attach_to_anchors(db, sig, anchor_ids or [])
    if error:
        return error
    if sig.target_level == "DC" and sig.action_type == "create":
        sig.action_type = "enrich"
    from packages.documents.services.anchor_check_service import resolve
    resolve(db, sig.id, "re_anchored", None)
    db.flush()
    if sig.status in ("validated", "reformulated") and sig.direction in ("reinforcement", "degradation"):
        from packages.documents.services.tension_service import detect_tensions_for_signal
        detect_tensions_for_signal(db, signal=sig, project_id=sig.project_id)
    return None
