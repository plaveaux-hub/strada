"""
packages/continuity/services/continuity_service.py
==================================================
Makes the postulate observable: the management method must stay operative across ruptures
of the operating mode, and must contend with the sediment of every past regime.

  open_epoch          starts a new operating-mode epoch and closes the previous one (a rupture)
  continuity_report   per epoch: decisions opened/validated, share carried across the rupture
  legacy_debt         sediment still alive per DC (items to keep / migrate / decommission, cost)
  record_excom_decision / has_excom_approval   Level-3 decision taken outside STRADA

Services flush; the calling route commits.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy.orm import Session

from core.models import (
    DecisionCase, ExComDecision, LegacyItem, OperatingModelEpoch,
    EXCOM_OUTCOMES, LEGACY_KINDS, LEGACY_STATUSES, OPERATING_MODES, RUPTURE_TRIGGERS,
)


class ContinuityError(ValueError):
    """Invalid input for a continuity object."""


# ── Epochs ───────────────────────────────────────────────────────────────────

def open_epoch(
    db: Session, project_id: int, user_id: int, *,
    mode_observed: str, started_on: date, mode_target: Optional[str] = None,
    rupture_trigger: Optional[str] = None, label: Optional[str] = None, notes: Optional[str] = None,
) -> OperatingModelEpoch:
    if mode_observed not in OPERATING_MODES:
        raise ContinuityError(f"mode_observed must be one of {OPERATING_MODES}")
    if mode_target is not None and mode_target not in OPERATING_MODES:
        raise ContinuityError(f"mode_target must be one of {OPERATING_MODES}")
    if rupture_trigger is not None and rupture_trigger not in RUPTURE_TRIGGERS:
        raise ContinuityError(f"rupture_trigger must be one of {RUPTURE_TRIGGERS}")
    current = (
        db.query(OperatingModelEpoch)
        .filter(OperatingModelEpoch.project_id == project_id, OperatingModelEpoch.ended_on.is_(None))
        .order_by(OperatingModelEpoch.started_on.desc()).first()
    )
    if current is not None:
        if started_on < current.started_on:
            raise ContinuityError("A new epoch cannot start before the current one")
        current.ended_on = started_on
    epoch = OperatingModelEpoch(
        project_id=project_id, mode_observed=mode_observed, mode_target=mode_target,
        started_on=started_on, rupture_trigger=rupture_trigger if current is not None else None,
        label=label, notes=notes, created_by=user_id,
    )
    db.add(epoch)
    db.flush()
    return epoch


def _epoch_for(epochs: list[OperatingModelEpoch], when: datetime) -> Optional[OperatingModelEpoch]:
    d = when.date() if isinstance(when, datetime) else when
    for e in epochs:
        if e.started_on <= d and (e.ended_on is None or d < e.ended_on):
            return e
    return None


def continuity_report(db: Session, project_id: int) -> dict[str, Any]:
    """Per epoch: decision cases born in it and how many of the cases born in EARLIER epochs
    are still alive (not abandoned) — the observable form of "usage invariant across ruptures"."""
    epochs = (
        db.query(OperatingModelEpoch)
        .filter(OperatingModelEpoch.project_id == project_id)
        .order_by(OperatingModelEpoch.started_on).all()
    )
    cases = db.query(DecisionCase).filter(DecisionCase.project_id == project_id).all()
    rows: list[dict[str, Any]] = []
    for e in epochs:
        born = [c for c in cases if c.created_at and _epoch_for([e], c.created_at)]
        validated = [c for c in born if c.status in ("validated", "executing", "monitoring", "closed")]
        earlier = [c for c in cases if c.created_at and c.created_at.date() < e.started_on]
        carried = [c for c in earlier if c.status not in ("abandoned",)]
        alive_open = [c for c in earlier if c.status in ("validated", "executing", "monitoring")]
        rows.append({
            "epoch_id": e.id, "label": e.label, "mode_observed": e.mode_observed,
            "mode_target": e.mode_target, "started_on": e.started_on.isoformat(),
            "ended_on": e.ended_on.isoformat() if e.ended_on else None,
            "rupture_trigger": e.rupture_trigger,
            "cases_opened": len(born), "cases_validated": len(validated),
            "earlier_cases": len(earlier), "earlier_cases_carried": len(carried),
            "earlier_cases_still_operative": len(alive_open),
            "invariance_ratio": round(len(carried) / len(earlier), 3) if earlier else None,
        })
    return {"project_id": project_id, "epochs": rows,
            "ruptures": sum(1 for e in epochs if e.rupture_trigger)}


# ── Legacy (sediment) ────────────────────────────────────────────────────────

def add_legacy_item(
    db: Session, project_id: int, user_id: int, *,
    kind: str, label: str, dc_anchor_id: Optional[str] = None, epoch_id: Optional[int] = None,
    status: str = "kept", annual_cost: Optional[float] = None, notes: Optional[str] = None,
) -> LegacyItem:
    if kind not in LEGACY_KINDS:
        raise ContinuityError(f"kind must be one of {LEGACY_KINDS}")
    if status not in LEGACY_STATUSES:
        raise ContinuityError(f"status must be one of {LEGACY_STATUSES}")
    if not (label or "").strip():
        raise ContinuityError("label is required")
    item = LegacyItem(
        project_id=project_id, kind=kind, label=label.strip(), dc_anchor_id=dc_anchor_id,
        epoch_id=epoch_id, status=status,
        annual_cost=Decimal(str(annual_cost)) if annual_cost is not None else None,
        notes=notes, created_by=user_id,
    )
    db.add(item)
    db.flush()
    return item


def set_legacy_status(db: Session, item: LegacyItem, status: str, decision_case_id: Optional[int] = None) -> LegacyItem:
    if status not in LEGACY_STATUSES:
        raise ContinuityError(f"status must be one of {LEGACY_STATUSES}")
    item.status = status
    item.decision_case_id = decision_case_id or item.decision_case_id
    if status in ("decommission", "decommissioned"):
        item.decided_on = item.decided_on or date.today()
    db.flush()
    return item


def legacy_debt(db: Session, project_id: int) -> dict[str, Any]:
    """Sediment still alive (anything not decommissioned), grouped by DC anchor."""
    items = (
        db.query(LegacyItem)
        .filter(LegacyItem.project_id == project_id, LegacyItem.status != "decommissioned").all()
    )
    by_dc: dict[str, dict[str, Any]] = {}
    for it in items:
        key = it.dc_anchor_id or "UNASSIGNED"
        row = by_dc.setdefault(key, {"dc_anchor_id": key, "items": 0, "annual_cost": 0.0,
                                     "to_migrate": 0, "to_decommission": 0})
        row["items"] += 1
        row["annual_cost"] += float(it.annual_cost or 0)
        row["to_migrate"] += it.status == "migrate"
        row["to_decommission"] += it.status == "decommission"
    return {
        "project_id": project_id,
        "total_items": len(items),
        "total_annual_cost": round(sum(r["annual_cost"] for r in by_dc.values()), 2),
        "by_dc": sorted(by_dc.values(), key=lambda r: -r["annual_cost"]),
    }


# ── ExCom decision (Level 3, taken outside STRADA) ───────────────────────────

def record_excom_decision(
    db: Session, project_id: int, case_id: int, user_id: int, *,
    outcome: str, decided_by: str, decided_on: date,
    rationale: Optional[str] = None, reference: Optional[str] = None,
) -> ExComDecision:
    if outcome not in EXCOM_OUTCOMES:
        raise ContinuityError(f"outcome must be one of {EXCOM_OUTCOMES}")
    if not (decided_by or "").strip():
        raise ContinuityError("decided_by is required")
    case = db.query(DecisionCase).filter(DecisionCase.id == case_id,
                                         DecisionCase.project_id == project_id).first()
    if case is None:
        raise ContinuityError(f"Decision case #{case_id} not found in this project")
    rec = ExComDecision(
        project_id=project_id, case_id=case_id, outcome=outcome, decided_by=decided_by.strip(),
        decided_on=decided_on, rationale=rationale, reference=reference, recorded_by=user_id,
    )
    db.add(rec)
    db.flush()
    return rec


def has_excom_approval(db: Session, case_id: int) -> bool:
    """True when the latest recorded ExCom decision on the case approves it."""
    last = (
        db.query(ExComDecision).filter(ExComDecision.case_id == case_id)
        .order_by(ExComDecision.decided_on.desc(), ExComDecision.id.desc()).first()
    )
    return last is not None and last.outcome in ("approved", "approved_amended")


# ── Framework registry ───────────────────────────────────────────────────────

def add_framework(db: Session, project_id: int, user_id: int, *, name: str,
                  version: Optional[str] = None, description: Optional[str] = None):
    from core.models import Framework
    name = (name or "").strip()
    if not name:
        raise ContinuityError("name is required")
    if db.query(Framework).filter(Framework.project_id == project_id, Framework.name == name).first():
        raise ContinuityError(f"Framework '{name}' already exists in this project")
    fw = Framework(project_id=project_id, name=name, version=version, description=description,
                   created_by=user_id)
    db.add(fw)
    db.flush()
    return fw


def set_framework_coverage(db: Session, framework_id: int, dc_anchor_id: str, rating: str,
                           rationale: Optional[str] = None):
    """Upsert how much a framework matters for a DC anchor."""
    from core.models import DOMNode, FrameworkCoverage, FRAMEWORK_RATINGS
    if rating not in FRAMEWORK_RATINGS:
        raise ContinuityError(f"rating must be one of {FRAMEWORK_RATINGS}")
    if db.query(DOMNode).filter(DOMNode.id == dc_anchor_id).first() is None:
        raise ContinuityError(f"Unknown DC anchor '{dc_anchor_id}'")
    cov = db.query(FrameworkCoverage).filter(
        FrameworkCoverage.framework_id == framework_id,
        FrameworkCoverage.dc_anchor_id == dc_anchor_id).first()
    if cov is None:
        cov = FrameworkCoverage(framework_id=framework_id, dc_anchor_id=dc_anchor_id,
                                rating=rating, rationale=rationale)
        db.add(cov)
    else:
        cov.rating, cov.rationale = rating, rationale
    db.flush()
    return cov
