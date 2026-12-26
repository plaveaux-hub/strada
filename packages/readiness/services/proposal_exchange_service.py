"""
proposal_exchange_service — the exchange around a proposal to the DOM model (V75-8 steps 1 and 2, decided by the author
on 24 December 2026).

A proposal belongs to a project. Its path: proposed → **shared** with every semantic engineer of the installation →
opinions, notes and messages → **submitted** to the CDO of its project → validated (or sent back with a reason) → the
author of the model decides it in an OWL release.

* ``share`` is a deliberate act: other projects see the change, the shared reason and the counts, never the internal
  reason, the evidence, the project or the proposer (``public_view``).
* ``give_opinion``: one opinion per project (confirm / contest with a reason / none), by its semantic engineers. The
  project that proposes gives none: its proposal is its opinion.
* ``add_message``: a **note** stays in the project of the person who writes it; a **message** is read by every semantic
  engineer once the proposal is shared, and carries its writer's name. It may be addressed to one engineer, who is
  then notified: it is not private.
* ``cdo_decide``: any designated CDO of the project (the project admin while none is designated). Only a validated
  proposal is exported, pooled or accepted by the author.
* ``holders`` / ``tell``: the holders of the capabilities concerned, in every project where they are active, are
  notified in STRADA, and by e-mail when an SMTP server is set and they have an address.

No threshold accepts anything: people decide at each step (AI principle P4).
"""
from __future__ import annotations

import logging
import os
from html import escape
from typing import Optional

from sqlalchemy.orm import Session

from core.models import (
    DCMapping, DCNative, DOMActivation, DOMNode, OPINIONS, Project, ProjectMember, ProjectNotification,
    ProposalMessage, ProposalOpinion, ReferenceProposal, User,
)
from core.timeutil import utcnow
from packages.readiness.services import reference_proposal_service as rps

logger = logging.getLogger("strada.proposal_exchange")


# ── who ──────────────────────────────────────────────────────────────────────

def is_engineer(db: Session, user, project_id: int) -> bool:
    from core.auth import get_project_role
    return get_project_role(db, user, project_id) == "semantic_engineer"


def engineers(db: Session) -> dict:
    """{user id: (name, a project where they are semantic engineer)} for the whole installation."""
    out: dict = {}
    for uid, disp, uname, pid in (db.query(User.id, User.display_name, User.username, ProjectMember.project_id)
                                  .join(ProjectMember, ProjectMember.user_id == User.id)
                                  .join(Project, Project.id == ProjectMember.project_id)
                                  .filter(ProjectMember.role == "semantic_engineer", User.active.is_(True))
                                  .order_by(ProjectMember.project_id).all()):
        out.setdefault(uid, (disp or uname, pid))
    return out


def may_steer(db: Session, user, p: ReferenceProposal) -> bool:
    """Share it and submit it to the CDO: the semantic engineers of its project, and the person who proposed it."""
    from core.auth import get_project_role
    if p.project_id is None or get_project_role(db, user, p.project_id) is None:
        return False
    return p.proposed_by == user.id or is_engineer(db, user, p.project_id)


def may_validate(db: Session, user, p: ReferenceProposal) -> bool:
    from packages.decisions.services.ai_policy_service import authorising_role
    return p.project_id is not None and authorising_role(db, p.project_id, user) is not None


def get_visible(db: Session, project_id: int, proposal_id: int) -> ReferenceProposal:
    """The proposal as seen from a project: its own, or one another project shared."""
    p = db.get(ReferenceProposal, proposal_id)
    if p is None or (p.project_id != project_id and p.shared_at is None):
        raise LookupError("Proposal not found.")
    return p


def _open(p: ReferenceProposal) -> None:
    if p.status not in rps.OPEN:
        raise ValueError("The author has already decided this proposal.")


def _own(p: ReferenceProposal, project_id: int) -> None:
    if p.project_id != project_id:
        raise ValueError("Only the project that made the proposal can do this.")


# ── share, opinions, submission, validation ──────────────────────────────────

def share(db: Session, p: ReferenceProposal, *, user_id: int, reason: str) -> None:
    _open(p)
    if p.shared_at is not None:
        raise ValueError("This proposal is already shared.")
    reason = (reason or "").strip()
    if len(reason) < rps.MIN_REASON:
        raise ValueError(f"Write a shared reason of at least {rps.MIN_REASON} characters, without names or excerpts.")
    p.pool_reason, p.shared_at, p.shared_by = reason, utcnow(), user_id


def give_opinion(db: Session, p: ReferenceProposal, *, project_id: int, user_id: int, opinion: str,
                 reason: str = "") -> ProposalOpinion:
    _open(p)
    if p.shared_at is None:
        raise ValueError("The proposal is not shared yet.")
    if p.project_id == project_id:
        raise ValueError("Your project made this proposal: it already counts for one.")
    if opinion not in OPINIONS:
        raise ValueError(f"The opinion is one of: {', '.join(OPINIONS)}.")
    reason = (reason or "").strip()
    if opinion == "contest" and len(reason) < rps.MIN_REASON:
        raise ValueError(f"Say why you contest it, in at least {rps.MIN_REASON} characters.")
    row = db.query(ProposalOpinion).filter_by(proposal_id=p.id, project_id=project_id).first()
    if row is None:
        row = ProposalOpinion(proposal_id=p.id, project_id=project_id)
        db.add(row)
    row.user_id, row.opinion, row.reason, row.updated_at = user_id, opinion, reason or None, utcnow()
    db.flush()
    return row


def submit(db: Session, p: ReferenceProposal, *, user_id: int) -> None:
    _open(p)
    if p.shared_at is None:
        raise ValueError("Share the proposal with the semantic engineers first.")
    if p.submitted_at is not None and p.cdo_decision != "returned":
        raise ValueError("The proposal is already with the CDO.")
    p.submitted_at, p.submitted_by, p.cdo_decision = utcnow(), user_id, None


def cdo_decide(db: Session, p: ReferenceProposal, *, user_id: int, decision: str, note: str = "") -> None:
    _open(p)
    if decision not in ("validated", "returned"):
        raise ValueError("The CDO validates the proposal or sends it back.")
    if p.submitted_at is None or p.cdo_decision is not None:
        raise ValueError("The proposal does not wait for the CDO.")
    note = (note or "").strip()
    if decision == "returned" and len(note) < rps.MIN_REASON:
        raise ValueError(f"Say what is missing, in at least {rps.MIN_REASON} characters.")
    p.cdo_decision, p.cdo_by, p.cdo_at, p.cdo_note = decision, user_id, utcnow(), note or None


def waiting_for_cdo(db: Session, project_id: int) -> list:
    rows = (db.query(ReferenceProposal)
            .filter(ReferenceProposal.project_id == project_id, ReferenceProposal.submitted_at.isnot(None),
                    ReferenceProposal.cdo_decision.is_(None), ReferenceProposal.status.in_(rps.OPEN))
            .order_by(ReferenceProposal.submitted_at).all())
    labels = _labels(db, rows)
    return [{"id": p.id, "change": rps.describe(p, labels), "dcs": _dcs(p, labels),
             "since": p.submitted_at.strftime("%Y-%m-%d")} for p in rows]


# ── notes and messages ───────────────────────────────────────────────────────

def add_message(db: Session, p: ReferenceProposal, *, project_id: int, user_id: int, kind: str, body: str,
                recipient_id: Optional[int] = None) -> ProposalMessage:
    body = (body or "").strip()
    if kind not in ("note", "message"):
        raise ValueError("Write a note or a message.")
    if not body:
        raise ValueError("The text is empty.")
    if len(body) > 4000:
        raise ValueError("The text is limited to 4000 characters.")
    if kind == "message" and p.shared_at is None:
        raise ValueError("Share the proposal first: a message is for the engineers of the other projects.")
    if kind == "note":
        recipient_id = None
    elif recipient_id is not None and recipient_id not in engineers(db) and recipient_id != p.proposed_by:
        raise ValueError("A message is addressed to a semantic engineer.")
    m = ProposalMessage(proposal_id=p.id, project_id=project_id, user_id=user_id, kind=kind, body=body,
                        recipient_id=recipient_id)
    db.add(m)
    db.flush()
    return m


def remove_message(db: Session, p: ReferenceProposal, *, message_id: int, user_id: int) -> None:
    """Its writer takes the text back; the line stays, empty, so the thread keeps its order."""
    m = db.query(ProposalMessage).filter_by(id=message_id, proposal_id=p.id, user_id=user_id).first()
    if m is None:
        raise ValueError("Only its writer can remove a message.")
    m.body, m.removed = "", True


def thread(db: Session, p: ReferenceProposal, *, project_id: int, user_id: int) -> dict:
    """{"notes": [...], "messages": [...]} as this project may read them."""
    rows = db.query(ProposalMessage).filter_by(proposal_id=p.id).order_by(ProposalMessage.id).all()
    names = _names(db, {x for m in rows for x in (m.user_id, m.recipient_id)})
    out: dict = {"notes": [], "messages": []}
    for m in rows:
        if m.kind == "note" and m.project_id != project_id:
            continue
        out["notes" if m.kind == "note" else "messages"].append(
            {"id": m.id, "who": names.get(m.user_id, "—"), "to": names.get(m.recipient_id), "body": m.body,
             "removed": bool(m.removed), "mine": m.user_id == user_id,
             "at": m.created_at.strftime("%Y-%m-%d %H:%M") if m.created_at else ""})
    return out


# ── views ────────────────────────────────────────────────────────────────────

def _names(db: Session, ids) -> dict:
    ids = [i for i in ids if i]
    return {u.id: u.display_name or u.username for u in db.query(User).filter(User.id.in_(ids)).all()} if ids else {}


def _labels(db: Session, rows) -> dict:
    ids = {x for p in rows for x in (p.source_dc_id, p.target_dc_id) if x}
    return dict(db.query(DOMNode.id, DOMNode.label_en).filter(DOMNode.id.in_(ids)).all()) if ids else {}


def _dcs(p: ReferenceProposal, labels: dict) -> str:
    src = labels.get(p.source_dc_id, p.source_dc_id)
    return f"{src} → {labels.get(p.target_dc_id, p.target_dc_id)}" if p.target_dc_id else src


def stage(p: ReferenceProposal) -> str:
    if p.status in ("accepted", "declined"):
        return p.status
    if p.cdo_decision == "validated":
        return "with_author"
    if p.cdo_decision == "returned":
        return "returned"
    if p.submitted_at is not None:
        return "with_cdo"
    return "shared" if p.shared_at is not None else "private"


def opinion_counts(db: Session, ids) -> dict:
    """{proposal id: {"confirm": n, "contest": n, "contests": [reasons]}}"""
    out: dict = {}
    if ids:
        for o in db.query(ProposalOpinion).filter(ProposalOpinion.proposal_id.in_(list(ids))).all():
            e = out.setdefault(o.proposal_id, {"confirm": 0, "contest": 0, "contests": []})
            if o.opinion in ("confirm", "contest"):
                e[o.opinion] += 1
            if o.opinion == "contest" and o.reason:
                e["contests"].append(o.reason)
    return out


def public_view(p: ReferenceProposal, labels: dict, counts: dict, mine: Optional[str] = None) -> dict:
    """What the engineers of other projects see. No project, no proposer, no internal reason, no evidence, no CDO note."""
    c = counts.get(p.id, {"confirm": 0, "contest": 0, "contests": []})
    return {"id": p.id, "change": rps.describe(p, labels), "dcs": _dcs(p, labels), "reason": p.pool_reason,
            "stage": stage(p), "confirm": c["confirm"], "contest": c["contest"], "contests": c["contests"],
            "shared_at": p.shared_at.strftime("%Y-%m-%d") if p.shared_at else "", "mine": mine,
            "decision_note": p.decision_note if p.status in ("accepted", "declined") else None,
            "owl": p.owl_version_closed}


def shared_elsewhere(db: Session, project_id: int) -> list:
    """The proposals the other projects shared, those without an opinion of this project first."""
    rows = (db.query(ReferenceProposal).filter(ReferenceProposal.shared_at.isnot(None))
            .order_by(ReferenceProposal.shared_at.desc()).all())
    rows = [p for p in rows if p.project_id != project_id]
    labels, counts = _labels(db, rows), opinion_counts(db, [p.id for p in rows])
    mine = dict(db.query(ProposalOpinion.proposal_id, ProposalOpinion.opinion)
                .filter(ProposalOpinion.project_id == project_id).all())
    out = [public_view(p, labels, counts, mine.get(p.id)) for p in rows]
    return sorted(out, key=lambda r: (r["stage"] in ("accepted", "declined"), r["mine"] is not None))


def own_view(db: Session, p: ReferenceProposal) -> dict:
    labels = _labels(db, [p])
    names = _names(db, {p.proposed_by, p.cdo_by})
    return {**public_view(p, labels, opinion_counts(db, [p.id])), "internal_reason": p.reason,
            "evidence": rps.safe_json_field(p.evidence, default=None), "proposer": names.get(p.proposed_by),
            "cdo": names.get(p.cdo_by), "cdo_note": p.cdo_note, "cdo_at": p.cdo_at.strftime("%Y-%m-%d") if p.cdo_at else ""}


def detail(db: Session, p: ReferenceProposal, project_id: int) -> dict:
    if p.project_id == project_id:
        return {**own_view(db, p), "own": True}
    row = db.query(ProposalOpinion).filter_by(proposal_id=p.id, project_id=project_id).first()
    return {**public_view(p, _labels(db, [p]), opinion_counts(db, [p.id]), row.opinion if row else None),
            "my_reason": row.reason if row else None, "own": False}


# ── who is told ──────────────────────────────────────────────────────────────

def holders(db: Session, p: ReferenceProposal) -> dict:
    """{user id: a project where they hold one of the capabilities}: holders of the anchors, and own holders of the
    natives mapped onto them, among the active members."""
    dcs = [x for x in (p.source_dc_id, p.target_dc_id) if x]
    rows = (db.query(DOMActivation.assigned_to, DOMActivation.project_id)
            .filter(DOMActivation.dom_node_id.in_(dcs), DOMActivation.active.is_(True),
                    DOMActivation.assigned_to.isnot(None)).all())
    rows += (db.query(DCNative.assigned_to, DCNative.project_id)
             .join(DCMapping, DCMapping.native_id == DCNative.id)
             .filter(DCMapping.dom_dc_id.in_(dcs), DCNative.assigned_to.isnot(None)).all())
    members = {(u, pr) for u, pr in db.query(ProjectMember.user_id, ProjectMember.project_id)
               .join(User, User.id == ProjectMember.user_id).filter(User.active.is_(True)).all()}
    out: dict = {}
    for uid, pid in sorted(set(rows), key=lambda r: (r[1] != p.project_id, r[1])):
        if (uid, pid) in members:
            out.setdefault(uid, pid)
    return out


def tell(db: Session, p: ReferenceProposal, people: dict, message: str, *, sender_id: Optional[int]) -> int:
    """One in-app notification per person, in a project they belong to. ``sender_id`` is only used to leave the sender
    out: the notification does not name them, since the proposer stays unknown to the other projects."""
    n = 0
    for uid, pid in people.items():
        if uid == sender_id:
            continue
        db.add(ProjectNotification(project_id=pid, recipient_id=uid, sender_id=None, type="reference_proposal",
                                   object_type="reference_proposal", object_id=str(p.id), message=message[:1000],
                                   created_at=utcnow()))
        n += 1
    return n


def tell_cdos(db: Session, p: ReferenceProposal, message: str, *, sender_id: Optional[int]) -> int:
    rows = db.query(ProjectMember.user_id, ProjectMember.role, ProjectMember.is_cdo).filter(
        ProjectMember.project_id == p.project_id).all()
    who = [u for u, _r, c in rows if c] or [u for u, r, _c in rows if r == "admin"]
    return tell(db, p, {u: p.project_id for u in who}, message, sender_id=sender_id)


def thread_people(db: Session, p: ReferenceProposal, recipient_id: Optional[int]) -> dict:
    """Who a new message is told to: its addressee; without one, the proposer and those who already wrote."""
    eng = engineers(db)
    wrote = {u for (u,) in db.query(ProposalMessage.user_id).filter_by(proposal_id=p.id, kind="message").all()}
    ids = {recipient_id} if recipient_id else wrote | {p.proposed_by}
    out = {}
    for uid in ids:
        if uid is None:
            continue
        pid = p.project_id if uid == p.proposed_by else eng.get(uid, (None, None))[1]
        if pid:
            out[uid] = pid
    return out


EVENTS = {
    "shared": ("STRADA — a proposal concerns a data capability you hold",
               "The semantic engineers are discussing a change of the DOM model that concerns a capability you hold."),
    "accepted": ("STRADA — a change of the DOM model was accepted",
                 "The author of the DOM model accepted a change that concerns a capability you hold. It takes effect "
                 "when the OWL release that carries it is loaded."),
    "declined": ("STRADA — a proposal on the DOM model was declined",
                 "The author of the DOM model declined a proposal that concerned a capability you hold."),
}


def holder_mails(db: Session, p: ReferenceProposal, event: str, *, base_url: Optional[str] = None,
                 sender_id: Optional[int] = None) -> list:
    """[{"to", "subject", "plain", "html"}] for the holders with an address. Only what every project may read goes
    in: the change, the capabilities, the shared reason and the author's note."""
    from core.models import get_setting
    base = (base_url or get_setting(db, "digest_base_url", "") or os.environ.get("STRADA_BASE_URL", "")
            or "http://localhost:8000").rstrip("/")
    subject, intro = EVENTS[event]
    v = public_view(p, _labels(db, [p]), {})
    lines = [f"Change: {v['change']}", f"Capabilities: {v['dcs']}", f"Reason: {v['reason'] or '—'}"]
    if event != "shared" and v["decision_note"]:
        lines.append(f"Author's note: {v['decision_note']}")
    who = holders(db, p)
    users = db.query(User).filter(User.id.in_(list(who)), User.email.isnot(None)).all() if who else []
    out = []
    for u in users:
        if not (u.email or "").strip() or u.id == sender_id:
            continue
        link = f"{base}/projects/{who[u.id]}/reference-proposals/{p.id}"
        plain = "\n".join([f"Hello {u.display_name or u.username},", "", intro, "", *lines, "", link])
        html = "<p>" + "</p><p>".join([escape(f"Hello {u.display_name or u.username},"), escape(intro),
                                       "<br>".join(escape(x) for x in lines),
                                       f'<a href="{escape(link, quote=True)}">{escape(link)}</a>']) + "</p>"
        out.append({"to": u.email.strip(), "subject": subject, "plain": plain, "html": html})
    return out


def smtp_ready(db: Session) -> bool:
    from packages.notifications.services.email_digest_service import _get_smtp_config
    return _get_smtp_config(db) is not None


def send_mails(mails: list) -> dict:
    """Send in the background, with a session of its own: a slow server must not hold the page."""
    from core.database import SessionLocal
    from packages.notifications.services.email_digest_service import _get_smtp_config, _send_smtp
    db = SessionLocal()
    try:
        cfg = _get_smtp_config(db)
    finally:
        db.close()
    if not cfg:
        return {"sent": 0, "failed": 0}
    ok = sum(1 for m in mails if _send_smtp(cfg, m["to"], m["subject"], m["html"], m["plain"]))
    if ok < len(mails):
        logger.warning("proposal e-mails: %d of %d not sent", len(mails) - ok, len(mails))
    return {"sent": ok, "failed": len(mails) - ok}
