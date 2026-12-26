"""
native_service — native DCs as first-class targets (V75-2, SPEC-native-dc-review §2b, option (b), m121).

A native DC (the organisation's own capability) carries its own state (DC state rows with ``native_id``, written
by dc_dashboard.state_service) and its own realization links (DC→RE links with ``native_id``). Its mappings to
DC anchors record which of the four components it covers on each anchor (coverage share = 25 % per covered
component) and on which perimeter (free text, not a weight).

An anchor with natives has no level of its own (decision of 14 December 2026): its picture is the list of its
natives with their levels — ``anchor_picture``. An anchor without natives keeps its own state rows.
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy.orm import Session

PPSD = ("people", "process", "system", "data")
COVERS = {"people": "covers_people", "process": "covers_process", "system": "covers_system", "data": "covers_data"}


# ── coverage ─────────────────────────────────────────────────────────────────────────────────────────────

def covered_components(mapping) -> Optional[list]:
    """The components a mapping covers, or None when they are not known (a pre-m121 partial mapping)."""
    flags = {d: getattr(mapping, col, None) for d, col in COVERS.items()}
    if all(v is None for v in flags.values()):
        return None
    return [d for d, v in flags.items() if v]


def coverage_share(mapping) -> Optional[float]:
    """25 % per covered component; None when the components are not known."""
    comps = covered_components(mapping)
    return None if comps is None else round(0.25 * len(comps), 2)


def set_coverage(mapping, components, perimeter: Optional[str] = None) -> None:
    """Record the covered components (an iterable of PPSD names) and the perimeter; ``coverage`` is derived."""
    chosen = {c for c in (components or []) if c in PPSD}
    if not chosen:
        raise ValueError("A native covers at least one component of the anchor (People, Process, System or Data).")
    for d, col in COVERS.items():
        setattr(mapping, col, d in chosen)
    mapping.coverage = "full" if len(chosen) == 4 else "partial"
    mapping.perimeter = (perimeter or "").strip() or None


# ── realization links ────────────────────────────────────────────────────────────────────────────────────

def native_links(db: Session, project_id: int, native_ids) -> dict:
    """{native_id: [DCRELink]} — the realizations that rely on or change each native."""
    from core.models import DCRELink
    ids = [i for i in (native_ids or []) if i is not None]
    out: dict = {}
    if not ids:
        return out
    for lk in (db.query(DCRELink).filter(DCRELink.project_id == project_id, DCRELink.native_id.in_(ids))
               .order_by(DCRELink.id).all()):
        out.setdefault(lk.native_id, []).append(lk)
    return out


def _validated(reliance, criticality, dc_action, required_level) -> tuple:
    from core.models import DC_RE_ACTION_TYPES, DC_RE_CRITICALITY_TYPES, DC_RE_RELIANCE_TYPES, RE_EFFECT_LEVELS
    reliance, criticality = reliance or None, criticality or None
    dc_action, required_level = dc_action or None, required_level or None
    for value, allowed, label in ((reliance, DC_RE_RELIANCE_TYPES, "reliance"),
                                  (criticality, DC_RE_CRITICALITY_TYPES, "criticality"),
                                  (dc_action, DC_RE_ACTION_TYPES, "DC action"),
                                  (required_level, RE_EFFECT_LEVELS, "required level")):
        if value is not None and value not in allowed:
            raise ValueError(f"Invalid {label} '{value}'.")
    if reliance is None and dc_action is None:
        raise ValueError("Say whether the realization relies on the native, changes it, or both.")
    if reliance != "required":
        criticality = None
    elif criticality is None:
        criticality = "standard"
    if reliance is None:
        required_level = None
    return reliance, criticality, dc_action, required_level


def upsert_native_link(db: Session, *, project_id: int, native_id: int, re_node_id: int,
                       reliance: Optional[str] = None, criticality: Optional[str] = None,
                       dc_action: Optional[str] = None, required_level: Optional[str] = None,
                       notes: Optional[str] = None, user_id: Optional[int] = None):
    """Create or update the link between a native and a realization of the project (no commit)."""
    from core.models import DCNative, DCRELink, ProjectNode
    native = db.query(DCNative).filter(DCNative.id == native_id, DCNative.project_id == project_id).first()
    re_ = db.query(ProjectNode).filter(ProjectNode.id == re_node_id, ProjectNode.project_id == project_id).first()
    if native is None or re_ is None or re_.level != "realization":
        raise ValueError("Unknown native capability or realization.")
    reliance, criticality, dc_action, required_level = _validated(reliance, criticality, dc_action, required_level)
    link = (db.query(DCRELink).filter(DCRELink.project_id == project_id, DCRELink.native_id == native_id,
                                      DCRELink.re_node_id == re_node_id).first())
    if link is None:
        link = DCRELink(project_id=project_id, dc_node_id=None, native_id=native_id, re_node_id=re_node_id,
                        created_by=user_id)
        db.add(link)
    link.reliance, link.criticality, link.dc_action = reliance, criticality, dc_action
    link.required_level, link.notes = required_level, (notes or "").strip() or None
    db.flush()
    return link


def delete_native_link(db: Session, *, project_id: int, native_id: int, re_node_id: int) -> bool:
    from core.models import DCRELink
    n = (db.query(DCRELink).filter(DCRELink.project_id == project_id, DCRELink.native_id == native_id,
                                   DCRELink.re_node_id == re_node_id).delete(synchronize_session=False))
    return bool(n)


# ── the picture of an anchor ─────────────────────────────────────────────────────────────────────────────

def anchor_natives(db: Session, project_id: int, dc_anchor_id: str) -> list:
    """The natives mapped to an anchor, each with its mapping (components, share, perimeter), its levels and
    the number of realizations linked to it."""
    from core.models import DCMapping, DCNative
    from packages.dc_dashboard.services.state_service import get_native_levels
    rows = (db.query(DCMapping, DCNative).join(DCNative, DCMapping.native_id == DCNative.id)
            .filter(DCMapping.project_id == project_id, DCMapping.dom_dc_id == dc_anchor_id,
                    DCMapping.status != "rejected").order_by(DCNative.name).all())
    if not rows:
        return []
    ids = [n.id for _m, n in rows]
    levels, links = get_native_levels(db, ids), native_links(db, project_id, ids)
    from core.models import commitment_status_for

    def status(lv):
        return {d: commitment_status_for(x.current_level, x.target_level) for d, x in lv.items()}
    return [{"native": n, "mapping": m, "components": covered_components(m), "share": coverage_share(m),
             "perimeter": m.perimeter, "levels": levels.get(n.id, {}), "status": status(levels.get(n.id, {})),
             "links": links.get(n.id, [])}
            for m, n in rows]


def anchor_picture(db: Session, project_id: int, dc_anchor_id: str) -> dict:
    """{"mode": "natives" | "own", "natives": [...]} — an anchor with natives is read through them and has no
    level of its own; an anchor without natives keeps its own state (mode "own")."""
    natives = anchor_natives(db, project_id, dc_anchor_id)
    return {"mode": "natives" if natives else "own", "natives": natives}
