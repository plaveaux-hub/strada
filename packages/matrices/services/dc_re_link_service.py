"""
dc_re_link_service — CRUD for DCRELink (DC→RE IDF edge metadata).

One DCRELink per (project, dc_node_id, re_node_id).
All writes are upserts — safe to call on every dialog save.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Optional
from sqlalchemy.orm import Session

from core.models import (
    DCRELink, DC_RE_RELIANCE_TYPES, DC_RE_CRITICALITY_TYPES, DC_RE_ACTION_TYPES, DC_RE_OWNERSHIP_TYPES, RE_EFFECT_LEVELS,
)

# Pre-m085 vocabulary, accepted from old API clients and read from old backups.
_LEGACY_RELIANCE = {"dependency": "required", "enabler": "helpful"}
_KEEP = object()        # budget_share not sent: keep the stored value


def budget_shares(db: Session, *, project_id: int, re_node_id: int) -> dict:
    """F-01: {dc_node_id: (fraction, source)} for the DCs a RE changes. An explicit share on the
    link wins; the DCs without one split equally what the explicit shares leave (source "equal")."""
    links = db.query(DCRELink).filter(DCRELink.project_id == project_id, DCRELink.dc_node_id.isnot(None), DCRELink.re_node_id == re_node_id,
                                      DCRELink.dc_action.isnot(None)).all()
    explicit = {l.dc_node_id: Decimal(l.budget_share) / 100 for l in links if l.budget_share is not None}
    rest = [l.dc_node_id for l in links if l.budget_share is None]
    left = max(Decimal(0), Decimal(1) - sum(explicit.values(), Decimal(0)))
    out = {dc: (f, "explicit") for dc, f in explicit.items()}
    for dc in rest:
        out[dc] = (left / len(rest), "equal")
    return out


def effective_fields(link: DCRELink) -> dict:
    """
    The four qualification fields of a link, with a fallback for rows that predate m085
    (for instance restored from an old backup): they only carry ``contribution_type``.
    """
    reliance, criticality = link.reliance, link.criticality
    dc_action, ownership = link.dc_action, link.ownership
    legacy = getattr(link, "contribution_type", None)
    if legacy and reliance is None and ownership is None and dc_action is None:
        reliance = _LEGACY_RELIANCE.get(legacy)
        ownership = "shared" if legacy == "co_owner" else None
        if reliance == "required":
            criticality = criticality if criticality in DC_RE_CRITICALITY_TYPES else "standard"
        else:
            criticality = None
    return {"reliance": reliance, "criticality": criticality, "dc_action": dc_action, "ownership": ownership}


def describe(link: DCRELink) -> str:
    """One readable phrase for narratives and notifications."""
    f = effective_fields(link)
    parts = []
    if f["reliance"] == "required":
        parts.append("requires the DC as it is" + (" (critical path)" if f["criticality"] == "critical_path" else ""))
    elif f["reliance"] == "helpful":
        parts.append("benefits from the DC as it is")
    if f["dc_action"]:
        parts.append({"creation": "creates the DC", "rescoping": "changes the DC perimeter",
                      "evolution": "raises the commitment level delivered on the DC", "decommission": "retires the DC"}[f["dc_action"]])
    if f["ownership"] == "shared":
        parts.append("DC shared with another entity")
    return "; ".join(parts) or "linked to the DC"


def get_link(
    db: Session,
    *,
    project_id: int,
    dc_node_id: str,
    re_node_id: int,
) -> Optional[DCRELink]:
    """Return the DCRELink for a cell, or None if not yet qualified."""
    return (
        db.query(DCRELink)
        .filter(
            DCRELink.project_id == project_id,
            DCRELink.dc_node_id == dc_node_id,
            DCRELink.re_node_id == re_node_id,
        )
        .first()
    )


def upsert_link(
    db: Session,
    *,
    project_id: int,
    dc_node_id: str,
    re_node_id: int,
    reliance: Optional[str] = None,
    criticality: Optional[str] = None,
    dc_action: Optional[str] = None,
    ownership: Optional[str] = None,
    notes: Optional[str] = None,
    user_id: Optional[int] = None,
    contribution_type: Optional[str] = None,        # legacy input, mapped below
    budget_share=_KEEP,
    required_level=_KEEP,
) -> DCRELink:
    """
    Create or update a DCRELink. Validates allowed values.

    A link must answer at least one of: reliance, dc_action, ownership (a creation or a retirement
    relies on nothing). criticality only makes sense for a required reliance and defaults to
    'standard' there.
    """
    if contribution_type:
        if contribution_type not in ("dependency", "enabler", "co_owner"):
            raise ValueError(f"Invalid contribution_type '{contribution_type}'.")
        if contribution_type == "co_owner":
            ownership = ownership or "shared"
        else:
            reliance = reliance or _LEGACY_RELIANCE[contribution_type]
        if reliance != "required":                   # old clients always sent a criticality
            criticality = None
    reliance, criticality = reliance or None, criticality or None
    if criticality == "nice_to_have":                # pre-m085 value: it described a non-blocking reliance
        criticality = None
        reliance = reliance or "helpful"
    dc_action, ownership = dc_action or None, ownership or None

    for value, allowed, label in ((reliance, DC_RE_RELIANCE_TYPES, "reliance"),
                                  (criticality, DC_RE_CRITICALITY_TYPES, "criticality"),
                                  (dc_action, DC_RE_ACTION_TYPES, "dc_action"),
                                  (ownership, DC_RE_OWNERSHIP_TYPES, "ownership")):
        if value is not None and value not in allowed:
            raise ValueError(f"Invalid {label} '{value}'. Allowed: {allowed} or null")
    if reliance is None and dc_action is None and ownership is None:
        raise ValueError("Qualify at least one of: reliance, DC action, ownership.")
    if reliance != "required":
        if criticality is not None:
            raise ValueError("Criticality applies only to a required reliance.")
    elif criticality is None:
        criticality = "standard"

    link = get_link(db, project_id=project_id, dc_node_id=dc_node_id, re_node_id=re_node_id)

    # m108: level needed from the DC (only for a reliance); None = basic
    need = (link.required_level if link is not None else None) if required_level is _KEEP else (required_level or None)
    if need is not None and need not in RE_EFFECT_LEVELS:
        raise ValueError(f"Invalid required level '{need}'. Allowed: {RE_EFFECT_LEVELS} or null")
    if reliance is None:
        need = None

    # F-01: share of the RE's budget counted for this DC (only when the RE changes the DC)
    share = (link.budget_share if link is not None else None) if budget_share is _KEEP else budget_share
    if share is not None and share != "":
        try:
            share = Decimal(str(share))
        except (InvalidOperation, ValueError):
            raise ValueError("The budget share is a percentage between 0 and 100.")
        if share < 0 or share > 100:
            raise ValueError("The budget share is a percentage between 0 and 100.")
        if dc_action is None:
            raise ValueError("A budget share applies only when the RE changes the DC (DC action).")
        others = sum((l.budget_share or Decimal(0)) for l in db.query(DCRELink).filter(
            DCRELink.project_id == project_id, DCRELink.dc_node_id.isnot(None), DCRELink.re_node_id == re_node_id,
            DCRELink.dc_node_id != dc_node_id, DCRELink.dc_action.isnot(None),
            DCRELink.budget_share.isnot(None)).all())
        if others + share > 100:
            raise ValueError(f"The shares of this RE would exceed 100% ({others + share}%): "
                             f"{others}% is already given to its other DCs.")
    else:
        share = None
    if dc_action is None:
        share = None

    if link is None:
        link = DCRELink(
            project_id=project_id,
            dc_node_id=dc_node_id,
            re_node_id=re_node_id,
            created_by=user_id,
        )
        db.add(link)

    link.contribution_type = None          # legacy column is no longer written
    link.reliance = reliance
    link.criticality = criticality
    link.dc_action = dc_action
    link.ownership = ownership
    link.notes = notes or None
    link.budget_share = share
    link.required_level = need

    db.commit()
    db.refresh(link)
    return link


def delete_link(
    db: Session,
    *,
    project_id: int,
    dc_node_id: str,
    re_node_id: int,
) -> bool:
    """Delete a DCRELink. Returns True if deleted, False if not found."""
    link = get_link(db, project_id=project_id, dc_node_id=dc_node_id, re_node_id=re_node_id)
    if link is None:
        return False
    db.delete(link)
    db.commit()
    return True


def serialize(link: DCRELink) -> dict:
    return {
        "id": link.id,
        "dc_node_id": link.dc_node_id,
        "re_node_id": link.re_node_id,
        **effective_fields(link),
        "budget_share": float(link.budget_share) if link.budget_share is not None else None,
        "required_level": link.required_level,
        "notes": link.notes,
        "created_by": link.created_by,
    }
