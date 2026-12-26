"""
case_journey_service — where a decision case stands, what is to be done next, and whose turn it is.

One reading of the DOM-DL life cycle (§4), used by the case pages, the list, "My work", the CDO's queue and the
notifications, so that they never say different things. Nothing here changes a case.

Phases: frame → compare → prepare → sign → execute → follow.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Optional

from sqlalchemy.orm import Session

from core.models.decisions import ConsequenceProjection, DecisionCase, ValidationRecord
from core.timeutil import utcnow

PHASES = ("frame", "compare", "prepare", "sign", "execute", "follow")
_SENT_BACK = ("reject", "request_rework")
_SIGNER = {"level_1": "analyst", "level_2": "cdo", "level_3": "excom"}


def next_step(db: Session, case: DecisionCase) -> dict:
    """{code, phase, actor, page, option_id, blockers, since}. ``actor``: analyst | cdo | excom | None (nothing to do).
    ``page``: case | evaluation | commitment."""
    status, out = case.status, {"option_id": None, "blockers": [], "since": case.status_changed_at or case.created_at}
    if status in ("closed", "abandoned"):
        return {**out, "code": status, "phase": None, "actor": None, "page": "case"}
    if status == "draft":
        return {**out, "code": "qualify", "phase": "frame", "actor": "analyst", "page": "case"}
    if status == "qualified":
        return {**out, "code": "compare", "phase": "compare", "actor": "analyst", "page": "evaluation"}
    if status == "options_ready":
        return {**out, **_before_signature(db, case)}
    if status == "validated":
        return {**out, "code": "start", "phase": "execute", "actor": "analyst", "page": "case"}
    if status == "executing":
        return {**out, "code": "follow", "phase": "execute", "actor": "analyst", "page": "case"}
    return {**out, **_follow_up(db, case)}


def _before_signature(db: Session, case: DecisionCase) -> dict:
    from packages.decisions.services.selection_service import selected_option, signature_blockers
    option = selected_option(db, case.id)
    if option is None:
        if case.no_option_detected:
            return {"code": "no_option", "phase": "compare", "actor": "analyst", "page": "evaluation"}
        return {"code": "choose", "phase": "compare", "actor": "analyst", "page": "evaluation"}
    blockers = signature_blockers(db, case, option)
    if blockers:
        first = blockers[0]["code"]
        return {"code": "complete", "phase": "prepare", "actor": "analyst", "option_id": option.id,
                "blockers": blockers, "page": "commitment" if first == "no_projection" else "evaluation"}
    actor = signer(case)
    return {"code": "record" if actor == "excom" and not _excom_said_yes(db, case) else "sign", "phase": "sign",
            "actor": actor, "option_id": option.id, "page": "case"}


def _follow_up(db: Session, case: DecisionCase) -> dict:
    """Monitoring: an observation when the check is due, the closure once the horizon is behind, else nothing."""
    base = {"phase": "follow", "page": "commitment"}
    proj = db.query(ConsequenceProjection).filter_by(case_id=case.id).first()
    now = utcnow()
    if proj is not None and proj.horizon_date and _naive(proj.horizon_date) <= now:
        return {**base, "code": "close", "actor": "analyst", "page": "case"}
    last = (proj and (proj.last_checked_at or proj.approved_at)) or case.status_changed_at
    due = _naive(last) + timedelta(days=(proj.monitoring_frequency if proj else None) or 30) if last else None
    if due is None or due <= now:
        return {**base, "code": "observe", "actor": "analyst"}
    return {**base, "code": "wait", "actor": None, "due": due}


def _naive(moment):
    from datetime import datetime
    if not isinstance(moment, datetime):
        moment = datetime(moment.year, moment.month, moment.day)
    return moment.replace(tzinfo=None)


def _excom_said_yes(db: Session, case: DecisionCase) -> bool:
    from packages.continuity.services.continuity_service import has_excom_approval
    return has_excom_approval(db, case.id)


def signer(case: DecisionCase) -> str:
    return _SIGNER.get(case.impact_triage.authority_level if case.impact_triage else "", "analyst")


def is_my_turn(db: Session, case: DecisionCase, step: dict, user) -> bool:
    """Can this user do the next step, by the rules that will be applied when they do it?"""
    from core.auth import get_project_role
    if step["actor"] is None or user is None:
        return False
    if step["phase"] != "sign":
        return get_project_role(db, user, case.project_id) in ("admin", "analyst")
    from packages.decisions.services.validation_service import _is_project_cdo, _project_has_cdo, signing_rights
    if step["actor"] not in signing_rights(db, case.project_id, user):
        return False
    return (step["actor"] != "cdo" or getattr(user, "role", None) == "admin"
            or not _project_has_cdo(db, case.project_id) or _is_project_cdo(db, case.project_id, user.id))


def people(db: Session, case: DecisionCase, step: dict) -> list:
    """The users whose turn it is: the owner (or the author) of the case for the analyst's steps; the designated CDO,
    else the project admins, for a signature above level 1."""
    from core.models import ProjectMember, User
    if step["actor"] is None:
        return []
    if step["actor"] == "analyst":
        ids = [case.owner_id or case.created_by]
    else:
        members = db.query(ProjectMember).filter(ProjectMember.project_id == case.project_id).all()
        cdos = [m.user_id for m in members if m.is_cdo]
        admins = [m.user_id for m in members if m.role == "admin"]
        ids = (cdos if step["actor"] == "cdo" else admins) or admins
    return db.query(User).filter(User.id.in_([i for i in ids if i]), User.active.is_(True)).order_by(User.id).all()


def sent_back(db: Session, case: DecisionCase) -> Optional[dict]:
    """Who sent the case back and why, while it has not been proposed for signature again."""
    if case.status not in ("qualified", "options_ready"):
        return None
    last = (db.query(ValidationRecord).filter(ValidationRecord.case_id == case.id)
            .order_by(ValidationRecord.id.desc()).first())
    if last is None or last.action not in _SENT_BACK:
        return None
    return {"by": last.validator_name, "reason": last.reason, "on": last.snapshot_at}


def view(db: Session, case: DecisionCase, user) -> dict:
    """What the "next step" banner shows on the pages of a case."""
    step = next_step(db, case)
    done = PHASES.index(step["phase"]) if step["phase"] else (len(PHASES) if case.status == "closed" else 0)
    back = sent_back(db, case) if step["phase"] in ("compare", "prepare") else None
    return {**step, "phases": PHASES, "done": done, "mine": is_my_turn(db, case, step, user),
            "people": [p.display_name or p.username for p in people(db, case, step)], "sent_back": back}


def my_cases(db: Session, project_id: int, user) -> list:
    """The open cases where the next step can be done by this user, theirs first, the oldest wait first."""
    rows = []
    for c in db.query(DecisionCase).filter(DecisionCase.project_id == project_id,
                                           DecisionCase.status.notin_(["closed", "abandoned"])).all():
        step = next_step(db, c)
        if not is_my_turn(db, c, step, user):
            continue
        rows.append({"id": c.id, "title": c.title, "severity": c.severity, "code": step["code"], "page": step["page"],
                     "option_id": step["option_id"], "since": step["since"], "sent_back": sent_back(db, c),
                     "own": user.id in (c.owner_id, c.created_by)})
    rows.sort(key=lambda r: (not r["own"], r["since"] or utcnow()))
    return rows


# ── The hand-over: the next person is told ──────────────────────────────────────────────────────────────────

_TEXT = {
    "sign": "Decision case #{id} '{title}' waits for your signature.",
    "record": "Decision case #{id} '{title}' goes to the Executive Committee: record its decision, then sign.",
}


def hand_over(db: Session, case: DecisionCase, sender_id: Optional[int]) -> int:
    """After a change made by ``sender_id``: when the case has become ready to sign, tell the people who sign. They
    are told once per round (since the last change of status). The caller commits."""
    db.flush()
    step = next_step(db, case)
    if step["code"] not in _TEXT:
        return 0
    message = _TEXT[step["code"]].format(id=case.id, title=case.title)
    return tell(db, case, [p.id for p in people(db, case, step)], sender_id, message, once_since=case.status_changed_at)


def tell(db: Session, case: DecisionCase, user_ids: list, sender_id: Optional[int], message: str,
         once_since=None) -> int:
    """A notification that opens the case. Nobody is told of what they did themselves."""
    from core.models import ProjectNotification
    n = 0
    for uid in dict.fromkeys(u for u in user_ids if u and u != sender_id):
        if once_since is not None and db.query(ProjectNotification.id).filter(
                ProjectNotification.recipient_id == uid, ProjectNotification.object_type == "decision_case",
                ProjectNotification.object_id == str(case.id), ProjectNotification.message == message,
                ProjectNotification.created_at >= once_since).first():
            continue
        db.add(ProjectNotification(project_id=case.project_id, recipient_id=uid, sender_id=sender_id,
                                   type="decision_case", object_type="decision_case", object_id=str(case.id),
                                   message=message, created_at=utcnow()))
        n += 1
    return n
