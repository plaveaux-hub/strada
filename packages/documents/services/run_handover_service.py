"""
run_handover_service — a corpus run passes from one person to the next, and the next one is told.

Run completed → the semantic engineers when anchors are to be settled, else the analysts; last anchor settled → the
analysts. The analysts told are the holders of the capabilities the signals bear on; when nobody holds them, every
analyst of the project. One message per run and per turn.
"""
from __future__ import annotations

import logging
from typing import Optional

from sqlalchemy.orm import Session

from core.timeutil import utcnow

logger = logging.getLogger("strada.documents")

_ALIGN = "{run}: {n} signal(s) to put on the right capability before the arbitration."
_ARBITRATE = "{run}: {n} signal(s) ready to arbitrate."


def hand_over(db: Session, project_id: int, run_id: Optional[int], sender_id: Optional[int] = None) -> int:
    """Tell the next person where the run stands. Nothing when no signal waits. The caller commits."""
    from core.models import AnalysisRun, ProjectMember
    from packages.documents.services.anchor_check_service import alignment_by_run
    if not run_id:
        return 0
    db.flush()
    state = alignment_by_run(db, project_id, [run_id]).get(run_id)
    run = db.get(AnalysisRun, run_id)
    if state is None or run is None:
        return 0
    roles = {}
    for m in db.query(ProjectMember).filter(ProjectMember.project_id == project_id).all():
        roles.setdefault(m.role, set()).add(m.user_id)
    name = run.label or f"Run #{run.run_number}"
    engineers = roles.get("semantic_engineer", set())
    if state["state"] == "to_align" and engineers:
        return _tell(db, project_id, run_id, engineers, sender_id, _ALIGN.format(run=name, n=state["left"]), "run_to_align")
    people = _holders(db, project_id, run_id) or roles.get("analyst", set())
    return _tell(db, project_id, run_id, people, sender_id, _ARBITRATE.format(run=name, n=state["waiting"]), "run_to_arbitrate")


def hand_over_safely(db: Session, project_id: int, run_id: Optional[int], sender_id: Optional[int] = None) -> int:
    """For the end of a pipeline run: commits, never raises."""
    try:
        n = hand_over(db, project_id, run_id, sender_id)
        db.commit()
        return n
    except Exception as exc:
        db.rollback()
        logger.warning("hand-over of run #%s failed: %s", run_id, exc)
        return 0


def _holders(db: Session, project_id: int, run_id: int) -> set:
    from core.models import Signal
    from packages.projects.services.setup_service import signal_holders
    ids = [i for (i,) in db.query(Signal.id).filter(Signal.project_id == project_id, Signal.analysis_run_id == run_id,
                                                    Signal.status == "proposed").all()]
    return {u for users in signal_holders(db, project_id, ids).values() for u in users}


def _tell(db: Session, project_id: int, run_id: int, users: set, sender_id, message: str, kind: str) -> int:
    from core.models import ProjectNotification
    told = {u for (u,) in db.query(ProjectNotification.recipient_id).filter(
        ProjectNotification.project_id == project_id, ProjectNotification.type == kind,
        ProjectNotification.object_id == str(run_id)).all()}
    to = sorted(u for u in users if u and u not in told and u != sender_id)
    for uid in to:
        db.add(ProjectNotification(project_id=project_id, recipient_id=uid, sender_id=sender_id, type=kind,
                                   object_type="analysis_run", object_id=str(run_id), message=message, created_at=utcnow()))
    return len(to)
