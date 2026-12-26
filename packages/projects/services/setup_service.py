"""
setup_service — what the project admin sets up and watches (REVIEW-project-admin-journey-2026-12-19):

* ``checklist`` (PA-R3): what remains to set, each line with the screen where it is set;
* ``intake_health`` (PA-R8): the continuous intake at a glance — last flux run, documents waiting, silent channels;
* ``holder_proposals`` (PA-R2): for a capability without a holder, the STRADA user whose name is that of its
  Accountable stakeholder in the RACI. A proposal: the project admin assigns, or not;
* ``assign_many`` (PA-R1): holders for many capabilities at once, one notification per person, and what each line
  was before, so the screen can undo.
"""
from __future__ import annotations

import logging
import re
import unicodedata
from typing import Optional

from sqlalchemy.orm import Session

from core.timeutil import utcnow

logger = logging.getLogger("strada.setup")


def cdo_names(db: Session, project_id: int) -> list:
    """Display names of the project's designated CDOs (several are possible, decided 24 December 2026)."""
    from core.models import ProjectMember, User
    return [n or u for n, u in db.query(User.display_name, User.username)
            .join(ProjectMember, ProjectMember.user_id == User.id)
            .filter(ProjectMember.project_id == project_id, ProjectMember.is_cdo.is_(True))
            .order_by(User.display_name).all()]


def _mailbox_on(db: Session, project_id: int) -> bool:
    try:
        from packages.email_ingestion.services.config_service import get_project_config, get_system_config
        return get_project_config(db, project_id) is not None and get_system_config(db).is_project_enabled(project_id)
    except Exception as exc:  # noqa: BLE001 — a missing module only leaves the line unticked
        logger.debug("mailbox state unknown: %s", exc)
        return False


def checklist(db: Session, project_id: int) -> list:
    """[{"key", "done", "value", "url"}] in the order a project is set up. Labels are in the template."""
    from core.models import CollectionRun, DOMActivation, ProjectMember, ReadinessProfile
    from packages.documents.services import flux_service
    from packages.settings.services.model_pin_service import get_pin
    p = f"/projects/{project_id}"
    dcs = db.query(DOMActivation.assigned_to).filter(DOMActivation.project_id == project_id,
                                                     DOMActivation.active.is_(True)).all()
    held = sum(1 for (u,) in dcs if u)
    roles = [r for (r,) in db.query(ProjectMember.role).filter(ProjectMember.project_id == project_id).all()]
    cdos = cdo_names(db, project_id)
    baseline = db.query(CollectionRun.id).filter(CollectionRun.project_id == project_id,
                                                 CollectionRun.run_type == "baseline").count()
    profiles = db.query(ReadinessProfile.id).filter(ReadinessProfile.project_id == project_id).count()
    pin = get_pin(db, project_id)
    return [
        {"key": "scope", "done": bool(dcs), "value": str(len(dcs)), "url": f"{p}/capabilities"},
        {"key": "analyst", "done": "analyst" in roles, "value": str(roles.count("analyst")),
         "url": f"{p}/settings?tab=members"},
        {"key": "semantic", "done": "semantic_engineer" in roles, "value": str(roles.count("semantic_engineer")),
         "url": f"{p}/settings?tab=members"},
        {"key": "cdo", "done": bool(cdos), "value": ", ".join(cdos), "url": f"{p}/settings?tab=members"},
        {"key": "holders", "done": bool(dcs) and held == len(dcs), "value": f"{held} / {len(dcs)}",
         "url": f"{p}/admin-workspace#aw-bulk"},
        {"key": "baseline", "done": baseline > 0, "value": str(baseline), "url": f"{p}/settings?tab=periods"},
        {"key": "model", "done": pin is not None, "value": "", "url": f"{p}/settings?tab=ai"},
        {"key": "profiles", "done": profiles > 0, "value": str(profiles), "url": f"{p}/readiness"},
        {"key": "mailbox", "done": _mailbox_on(db, project_id), "value": "", "url": f"{p}/settings?tab=email"},
        {"key": "intake", "done": flux_service.is_enabled(db, project_id), "value": "",
         "url": f"{p}/settings?tab=email"},
    ]


def intake_health(db: Session, project_id: int) -> dict:
    from packages.documents.services import flux_service
    from packages.documents.services.arrival_service import silent_channels
    return {**flux_service.state(db, project_id), "silent": silent_channels(db, project_id)}


# ── holders ──────────────────────────────────────────────────────────────────

def _norm(name: Optional[str]) -> frozenset:
    """A name as a set of words, without accents or case: "Laveaux, Annie" is "Annie LAVEAUX"."""
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    return frozenset(re.findall(r"[a-z]+", s))


def holder_proposals(db: Session, project_id: int) -> list:
    """[{"dc", "dc_label", "user_id", "user", "stakeholder"}] for the active capabilities without a holder whose
    Accountable stakeholder bears the full name of exactly one project member."""
    from core.models import CitizenshipRaci, DOMActivation, DOMNode, ProjectMember, Stakeholder, User
    members: dict = {}
    for uid, name in (db.query(User.id, User.display_name).join(ProjectMember, ProjectMember.user_id == User.id)
                      .filter(ProjectMember.project_id == project_id, User.active.is_(True)).all()):
        key = _norm(name)
        if len(key) > 1:                       # a single word ("Annie") names nobody for sure
            members.setdefault(key, []).append((uid, name))
    rows = (db.query(CitizenshipRaci.dc_node_id, Stakeholder.full_name, DOMNode.label_en)
            .join(Stakeholder, Stakeholder.id == CitizenshipRaci.stakeholder_id)
            .join(DOMActivation, DOMActivation.dom_node_id == CitizenshipRaci.dc_node_id)
            .join(DOMNode, DOMNode.id == CitizenshipRaci.dc_node_id)
            .filter(Stakeholder.project_id == project_id, CitizenshipRaci.raci_value == "A",
                    DOMActivation.project_id == project_id, DOMActivation.active.is_(True),
                    DOMActivation.assigned_to.is_(None)).order_by(DOMNode.label_en).all())
    found: dict = {}
    for dc, stakeholder, label in rows:
        hit = members.get(_norm(stakeholder), [])
        if len(hit) == 1:
            found.setdefault(dc, []).append({"dc": dc, "dc_label": label, "user_id": hit[0][0], "user": hit[0][1],
                                             "stakeholder": stakeholder})
    return [v[0] for v in found.values() if len({x["user_id"] for x in v}) == 1]


def assign_many(db: Session, project_id: int, assignments: dict, by_user_id: int) -> dict:
    """{dc id: user id or None} applied together. Returns {"changed": n, "previous": {dc: user id or None}}: sent
    back as ``assignments``, ``previous`` undoes it. Refused as a whole when a user is not a member or a capability is
    not active in the project. The caller commits."""
    from core.auth import notify_project
    from core.models import DOMActivation, ProjectMember
    if not isinstance(assignments, dict) or not assignments:
        raise ValueError("Nothing to assign.")
    wanted = {}
    for dc, uid in assignments.items():
        if uid is not None and not (isinstance(uid, int) and not isinstance(uid, bool)):
            raise ValueError("A holder is a user id, or null to leave the capability without a holder.")
        wanted[str(dc)] = uid
    users = {u for u in wanted.values() if u is not None}
    members = {u for (u,) in db.query(ProjectMember.user_id).filter(ProjectMember.project_id == project_id).all()}
    if users - members:
        raise ValueError("A holder must be a member of the project: add them in Project Settings → Members first.")
    rows = {a.dom_node_id: a for a in db.query(DOMActivation).filter(DOMActivation.project_id == project_id,
                                                                     DOMActivation.active.is_(True)).all()}
    unknown = [d for d in wanted if d not in rows]
    if unknown:
        raise ValueError(f"Not an active capability of this project: {', '.join(unknown[:5])}")
    previous, per_user = {}, {}
    for dc, uid in wanted.items():
        act = rows[dc]
        if act.assigned_to == uid:
            continue
        previous[dc] = act.assigned_to
        act.assigned_to, act.assigned_by, act.assigned_at, act.updated_by = uid, by_user_id, utcnow(), by_user_id
        if uid is not None:
            per_user[uid] = per_user.get(uid, 0) + 1
    for uid, n in per_user.items():
        notify_project(db, project_id, by_user_id, [uid], "dc_assigned", object_type="project",
                       object_id=str(project_id),
                       message=f"You now hold {n} data capabilit{'y' if n == 1 else 'ies'}: their signals and alerts "
                               "come to you.")
    return {"changed": len(previous), "previous": previous}


# ── holder of a unit (PA-R7) ─────────────────────────────────────────────────

def signal_holders(db: Session, project_id: int, signal_ids: list) -> dict:
    """{signal id: set of holder ids}, empty when nobody holds it. A signal attached to a native goes to the native's
    own holder when it has one, else to the holder of its anchors; a signal on an anchor goes to the anchor's."""
    from core.models import DCMapping, DCNative, DOMActivation, Signal, SignalDCTarget
    if not signal_ids:
        return {}
    owners = {a: u for a, u in db.query(DOMActivation.dom_node_id, DOMActivation.assigned_to)
              .filter(DOMActivation.project_id == project_id, DOMActivation.active.is_(True)).all() if u}
    native_owner = dict(db.query(DCNative.id, DCNative.assigned_to)
                        .filter(DCNative.project_id == project_id, DCNative.assigned_to.isnot(None)).all())
    anchors_of: dict = {}
    for nid, dc in db.query(DCMapping.native_id, DCMapping.dom_dc_id).filter(
            DCMapping.project_id == project_id, DCMapping.native_id.isnot(None)).all():
        anchors_of.setdefault(nid, set()).add(dc)
    out: dict = {}
    for i in range(0, len(signal_ids), 500):
        chunk = signal_ids[i:i + 500]
        for sid, dc in db.query(Signal.id, Signal.dc_anchor_id).filter(Signal.id.in_(chunk)).all():
            out[sid] = {owners[dc]} if dc in owners else set()
        for sid, target in db.query(SignalDCTarget.signal_id, SignalDCTarget.target_id).filter(
                SignalDCTarget.signal_id.in_(chunk), SignalDCTarget.target_type == "native").all():
            nid = int(target)
            who = {native_owner[nid]} if nid in native_owner else {owners[a] for a in anchors_of.get(nid, ())
                                                                   if a in owners}
            out.setdefault(sid, set()).update(who)
    return out
