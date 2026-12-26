"""
packages/decisions/services/execution_drift_service.py
=======================================================

DOM-DL P3 — Execution task → drift loop.

Problem solved: when an ExecutionTask transitions to `done` or `blocked`,
STRADA was not closing the monitoring loop. A blocked task already
auto-created a DriftEvent Type 1 inline in the route, but:

  1. The `done` transition did not re-run check_drift() to verify that
     the completed action has improved the projected state.
  2. The `blocked` path duplicated drift logic in the route instead of
     delegating to the consequence service.
  3. There was no single callable the route could invoke for all
     meaningful status transitions.

This service is the single hook for task status changes. The decision
route calls on_task_status_changed() after persisting the new status;
this service decides whether a drift check is warranted and runs it.

Public API
----------
  on_task_status_changed(db, case_id, task_id, new_status, user_id,
                         blockage_reason=None)
      → list[DriftEvent]   (newly created drift events, may be empty)

Triggering rules
----------------
  done      → run check_drift() so projection accuracy can be updated
  blocked   → run check_drift() with observations flagging the blockage
              (Type 1 drift); also sets projection.last_checked_at
  cancelled → run check_drift() (resource freed, may affect timeline)
  pending / in_progress → no-op (not a terminal or risk state)

Integration
-----------
  Call from api/routes/decisions/tasks.py after db.commit() on task update:

      from packages.decisions.services.execution_drift_service import (
          on_task_status_changed,
      )
      on_task_status_changed(db, case_id=case_id, task_id=task_id,
                             new_status=new_status, user_id=user.id,
                             blockage_reason=body.get("blockage_reason"))
"""

from __future__ import annotations

import logging
from typing import Optional

from sqlalchemy.orm import Session

logger = logging.getLogger("strada.decisions.execution_drift")

# Statuses that warrant a drift check after transition
_DRIFT_TRIGGER_STATUSES = {"done", "blocked", "cancelled"}


def on_task_status_changed(
    db: Session,
    case_id: int,
    task_id: int,
    new_status: str,
    user_id: Optional[int],
    blockage_reason: Optional[str] = None,
    title: Optional[str] = None,
) -> list:
    """
    React to an ExecutionTask status change by running a drift check
    on the case's active ConsequenceProjection when appropriate.

    Parameters
    ----------
    db              : active SQLAlchemy session (already committed)
    case_id         : DecisionCase.id owning the task
    task_id         : ExecutionTask.id that changed status
    new_status      : the new task status after transition
    user_id         : user who triggered the change (None = system)
    blockage_reason : optional human reason for 'blocked' status

    Returns
    -------
    List of DriftEvent rows created during this check (may be empty).
    """
    if new_status not in _DRIFT_TRIGGER_STATUSES:
        logger.debug(
            "Task #%d → status '%s': no drift check needed", task_id, new_status
        )
        return []

    from core.models import ConsequenceProjection
    from packages.decisions.services.consequence_service import check_drift

    proj = (
        db.query(ConsequenceProjection)
        .filter(
            ConsequenceProjection.case_id == case_id,
            ConsequenceProjection.is_active.is_(True),
        )
        .first()
    )

    if proj is None:
        logger.debug(
            "Task #%d case #%d: no active projection — skipping drift check",
            task_id, case_id,
        )
        return []

    # Build observations hint for the drift engine
    observations: dict = {}

    if new_status == "blocked":
        # Signal a timeline drift observation: task was expected to be done
        reason = blockage_reason or f"ExecutionTask #{task_id} blocked"
        observations["execution_blockage"] = {
            "task_id": task_id,
            "title": title, "reason": reason,
        }
        logger.info(
            "Task #%d blocked on case #%d — running drift check (Type 1 candidate)",
            task_id, case_id,
        )
    elif new_status == "done":
        logger.info(
            "Task #%d completed on case #%d — running drift check to update projection",
            task_id, case_id,
        )
    elif new_status == "cancelled":
        logger.info(
            "Task #%d cancelled on case #%d — running drift check (resource freed)",
            task_id, case_id,
        )

    try:
        events = check_drift(
            db,
            projection_id=proj.id,
            user_id=user_id,
            observations=observations,
        )
        if events:
            logger.info(
                "Execution drift check: %d new event(s) on projection #%d",
                len(events), proj.id,
            )
        return events

    except Exception as exc:
        logger.error(
            "Execution drift check failed for projection #%d: %s",
            proj.id, exc, exc_info=True,
        )
        return []
