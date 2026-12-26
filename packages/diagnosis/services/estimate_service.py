"""
estimate_service — the analyst's estimates of increments: duration, build cost, reversibility (30 Nov 2026).

An increment is one capability moving up one level. Without an estimate it lasts one wave (``wave_months``) and has
no cost: the sequence still works, it is simply less precise. With estimates, the critical path is computed in
months, the possible paths are costed, and the more reversible increment goes first between comparable ones
(DOM-DL P5 — preferential reversibility).

The engine never invents a duration or an amount; every figure here was entered by a person, with a why.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Optional

from sqlalchemy.orm import Session

from core.models import DiagIncrementEstimate, DOMNode
from core.timeutil import utcnow

LEVELS = ("basic", "on_par", "leading")


def current(db: Session, project_id: int) -> dict:
    """(dc, to_level) -> {id, months, cost, currency, reversibility, why}."""
    out = {}
    for e in (db.query(DiagIncrementEstimate)
              .filter(DiagIncrementEstimate.project_id == project_id, DiagIncrementEstimate.superseded_at.is_(None))
              .order_by(DiagIncrementEstimate.id)):
        out[(e.dc_anchor_id, e.to_level)] = {"id": e.id, "months": e.months,
                                             "cost": float(e.cost) if e.cost is not None else None,
                                             "currency": e.currency, "reversibility": e.reversibility, "why": e.why}
    return out


def _int(v, lo, hi, what):
    if v in (None, ""):
        return None
    try:
        v = int(v)
    except (TypeError, ValueError):
        raise ValueError(f"{what} must be a whole number.")
    if not lo <= v <= hi:
        raise ValueError(f"{what} must be between {lo} and {hi}.")
    return v


def _money(v):
    if v in (None, ""):
        return None
    try:
        d = Decimal(str(v).replace(" ", "").replace(",", "."))
    except InvalidOperation:
        raise ValueError("The cost must be a number.")
    if d < 0:
        raise ValueError("The cost cannot be negative.")
    return d


def save(db: Session, project_id: int, *, dc: str, to_level: str, months=None, cost=None,
         currency: Optional[str] = None, reversibility: Optional[str] = None, why: str = "", user_id=None):
    why = (why or "").strip()
    if not why:
        raise ValueError("Say where the estimate comes from.")
    if to_level not in LEVELS:
        raise ValueError("The increment goes to basic, on par or leading.")
    if db.get(DOMNode, dc) is None:
        raise ValueError("Unknown data capability.")
    months = _int(months, 1, 60, "The duration in months")
    cost = _money(cost)
    currency = (currency or "").strip().upper() or None
    if cost is not None and not (currency and len(currency) == 3 and currency.isalpha()):
        raise ValueError("Give the currency of the cost (three letters, e.g. EUR).")
    reversibility = (reversibility or "").strip() or None
    if reversibility not in (None, "easy", "hard"):
        raise ValueError("Reversibility is easy or hard.")
    if months is None and cost is None and reversibility is None:
        raise ValueError("Give at least a duration, a cost or a reversibility.")
    now = utcnow()
    for old in db.query(DiagIncrementEstimate).filter(
            DiagIncrementEstimate.project_id == project_id, DiagIncrementEstimate.dc_anchor_id == dc,
            DiagIncrementEstimate.to_level == to_level, DiagIncrementEstimate.superseded_at.is_(None)):
        old.superseded_at = now
    row = DiagIncrementEstimate(project_id=project_id, dc_anchor_id=dc, to_level=to_level, months=months, cost=cost,
                                currency=currency if cost is not None else None, reversibility=reversibility,
                                why=why[:2000], decided_by=user_id, decided_at=now)
    db.add(row)
    db.commit()
    return row


def revoke(db: Session, project_id: int, estimate_id: int) -> bool:
    row = db.query(DiagIncrementEstimate).filter(DiagIncrementEstimate.id == estimate_id,
                                                 DiagIncrementEstimate.project_id == project_id).first()
    if row is None:
        raise LookupError("Estimate not found.")
    if row.superseded_at is None:
        row.superseded_at = utcnow()
        db.commit()
    return True
