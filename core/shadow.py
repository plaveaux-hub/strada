"""
core/shadow.py — shadow signals stay out of every analysis (V75-1 step 3, SPEC-arrival-journal-and-replay §6.3).

A replay is a shadow run: its signals carry the status ``shadow``. Every ORM SELECT on ``Signal`` (direct, joined,
or through a relationship) gets the criterion "status is not shadow", so the review queue, the SDRI, the matrices,
the DC state, the tensions, the TIF and every count leave them out without each query having to know.

Code that must see them — the replay run loop, the comparison report, the replay page, the promotion — opts in,
for one statement with ``.execution_options(include_shadow=True)`` or for a whole session with
``shadow_visible(db)``. Raw ``text()`` queries are not filtered (they never read signal rows for analysis).
"""
from __future__ import annotations

from contextlib import contextmanager

from sqlalchemy import event, or_
from sqlalchemy.orm import Session, with_loader_criteria

SHADOW = "shadow"
_INSTALLED = False


def _exclude_shadow(state) -> None:
    if not state.is_select:
        return
    if state.execution_options.get("include_shadow") or state.session.info.get("include_shadow"):
        return
    from core.models import Signal
    state.statement = state.statement.options(
        with_loader_criteria(Signal, lambda cls: or_(cls.status.is_(None), cls.status != "shadow"),
                             include_aliases=True))


def install() -> None:
    """Register the filter once, on every session."""
    global _INSTALLED
    if not _INSTALLED:
        event.listen(Session, "do_orm_execute", _exclude_shadow)
        _INSTALLED = True


@contextmanager
def shadow_visible(db: Session):
    """Within the block, the session sees shadow signals."""
    prev = db.info.get("include_shadow")
    db.info["include_shadow"] = True
    try:
        yield db
    finally:
        if prev is None:
            db.info.pop("include_shadow", None)
        else:
            db.info["include_shadow"] = prev
