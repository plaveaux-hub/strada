"""
packages/documents/services/strong_signal_service.py

Strong signal workflow — v0.39.

Provides two public functions:

  suggest_ppsd_update(signal)
    — Pure inference: given a strong signal's attributes, derive the
      suggested current level and rationale for the UI pre-fill.
      No DB access. Safe to call before any DB write.

  apply_strong_signal(db, *, signal, project_id, dc_anchor_id,
                      ppsd_level, analyst_note, user_id, username)
    — Writes DCStateIndicator via update_dc_state().
      Advances DO Cycle to impact_assessed if it was at not_started.
      Called only when analyst chooses ppsd_update_mode='now'.

Neither function touches Signal.status — that is handled by validate_signal()
in the signal validation route (api/routes/signal_routes.py) after calling apply_strong_signal().
"""

from __future__ import annotations

import logging
from typing import Optional

from sqlalchemy.orm import Session

from core.models import (
    Signal,
    DC_COMMITMENT_LEVELS,
    DC_PPSD_DIMENSIONS,
)

logger = logging.getLogger(__name__)


# ── Current level suggestion matrix ─────────────────────────────────────────
# Maps (direction, signal_class) → suggested current level (where the organisation stands today on that dimension).
# The level is relative guidance — the analyst always chooses the final value.

_SUGGESTION_MATRIX: dict[tuple[str, str], str] = {
    # Reinforcement signals
    ("reinforcement", "decision"):    "leading",
    ("reinforcement", "contextual"):  "on_par",
    ("reinforcement", "operational"): "on_par",
    ("reinforcement", "risk"):        "on_par",   # risk resolved → on_par default
    # Degradation signals
    ("degradation",   "decision"):    "absent",
    ("degradation",   "contextual"):  "basic",
    ("degradation",   "operational"): "basic",
    ("degradation",   "risk"):        "basic",
}

_DEFAULT_BY_DIRECTION = {
    "reinforcement": "on_par",
    "degradation":   "basic",
    "uncertain":     "unknown",
}


def suggest_ppsd_update(signal: Signal) -> dict:
    """
    Pure inference — no DB access.

    Given a strong signal's attributes, return a suggestion dict for the UI:
    {
      ppsd_sub        : str,   # signal.ppsd_dimension
      suggested_level : str,   # leading | on_par | basic | absent | unknown
      rationale       : str,   # short human-readable explanation
      temporality     : str,   # from signal.temporality
    }

    Called by GET /signals/{sig_id}/ppsd-suggestion.
    Safe to call even if signal is not strong (caller guards with is_strong).
    """
    dim       = signal.ppsd_dimension or "data"
    direction = signal.direction or "uncertain"
    cls       = signal.signal_class or "operational"
    temp      = signal.temporality or "uncertain"

    suggested = (
        _SUGGESTION_MATRIX.get((direction, cls))
        or _DEFAULT_BY_DIRECTION.get(direction, "unknown")
    )

    # Build a short human rationale
    direction_label = {
        "reinforcement": "reinforcement",
        "degradation":   "degradation",
        "uncertain":     "uncertain direction",
    }.get(direction, direction)

    class_label = {
        "decision":    "formal decision",
        "contextual":  "organisational context",
        "operational": "operational signal",
        "risk":        "risk signal",
    }.get(cls, cls)

    rationale = (
        f"{class_label.capitalize()} ({direction_label}) on {dim} dimension. "
        f"Suggested level based on signal strength and direction."
    )

    return {
        "ppsd_sub":        dim,
        "suggested_level": suggested,
        "rationale":       rationale,
        "temporality":     temp,
    }


def apply_strong_signal(
    db: Session,
    *,
    signal: Signal,
    project_id: int,
    dc_anchor_id: str,
    ppsd_level: str,
    analyst_note: Optional[str],
    user_id: int,
    username: str,
) -> dict:
    """
    Write the DCStateIndicator update for a confirmed strong signal.

    Steps:
      1. Validate ppsd_level is a known level (leading / on_par / basic / absent).
      2. Call update_dc_state() for dimension='ppsd', ppsd_sub=signal.ppsd_dimension.
      3. If DO Cycle is at 'not_started', advance it to 'impact_assessed'.
      4. Return the result dict from update_dc_state().

    Raises ValueError for invalid ppsd_level or missing ppsd_dimension.
    Never raises on DO Cycle advance failure (logged as warning only).
    """
    from packages.dc_dashboard.services.state_service import (
        update_dc_state,
        get_dc_state,
    )

    ppsd_sub = signal.ppsd_dimension
    if not ppsd_sub or ppsd_sub not in DC_PPSD_DIMENSIONS:
        raise ValueError(
            f"Signal #{signal.id} has no valid ppsd_dimension: {ppsd_sub!r}"
        )

    if ppsd_level not in DC_COMMITMENT_LEVELS:
        raise ValueError(
            f"Invalid ppsd_level {ppsd_level!r}. "
            f"Must be one of {DC_COMMITMENT_LEVELS}"
        )

    # Write DCStateIndicator
    result = update_dc_state(
        db,
        project_id   = project_id,
        dc_anchor_id = dc_anchor_id,
        dimension    = "ppsd",
        ppsd_sub     = ppsd_sub,
        new_value    = ppsd_level,
        analyst_note = analyst_note,
        signal_ids   = [signal.id],
        changed_by   = username,
        user_id      = user_id,
    )

    logger.info(
        "apply_strong_signal: DC %s ppsd/%s → %s (signal #%d user %d)",
        dc_anchor_id, ppsd_sub, ppsd_level, signal.id, user_id,
    )

    # Advance DO Cycle if still at not_started
    try:
        state = get_dc_state(db, project_id=project_id, dc_anchor_id=dc_anchor_id)
        if state.get("do_cycle", {}).get("state") == "not_started":
            update_dc_state(
                db,
                project_id   = project_id,
                dc_anchor_id = dc_anchor_id,
                dimension    = "do_cycle",
                new_value    = "impact_assessed",
                analyst_note = f"Auto-advanced by strong signal #{signal.id} validation.",
                changed_by   = username,
                user_id      = user_id,
            )
            logger.info(
                "apply_strong_signal: DO Cycle for %s advanced to impact_assessed",
                dc_anchor_id,
            )
    except Exception as exc:
        # DO Cycle advance is best-effort — never block the main write
        logger.warning(
            "apply_strong_signal: DO Cycle advance failed for %s: %s",
            dc_anchor_id, exc,
        )

    return result
