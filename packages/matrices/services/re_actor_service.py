"""
re_actor_service — who carries a Realization (project manager, architect, business owner, sponsor).

A person is a Stakeholder (the project's registry of named individuals; no STRADA account needed) or
a STRADA user. Several people may hold a role; one of them is the primary holder. Creating a person
on the fly creates a Stakeholder, so they can be reused. Services flush; routes commit.
"""
from __future__ import annotations

import re
from typing import Optional

from sqlalchemy.orm import Session

from core.models import (
    ProjectMember, ProjectNode, RealizationActor, Stakeholder, User, RE_ACTOR_ROLES,
)


class ActorError(ValueError):
    pass


# A team, a department or a bare job title is not a person.
_NOT_A_PERSON = re.compile(
    r"^(the|a|an|la|le|les|l'|un|une)\b|\b(team|department|committee|board|group|office|division|management|"
    r"équipe|direction|comité|service|département)\b", re.I)
_JOB_TITLE = re.compile(
    r"\b(head of|director|manager|officer|chief|lead|vice[- ]president|vp|ceo|coo|cfo|cio|cto|cdo|"
    r"directeur|directrice|responsable|chef)\b", re.I)


def looks_like_person_name(name: str) -> bool:
    """True for a plausible full name: 1 to 6 words, starts with a capital letter, no digit, and not
    a team, a department or a job title."""
    name = (name or "").strip()
    if len(name) < 3 or len(name.split()) > 6 or not name[0].isupper() or any(c.isdigit() for c in name):
        return False
    return not (_NOT_A_PERSON.search(name) or _JOB_TITLE.search(name))


def _norm(t: str) -> str:
    return re.sub(r"\s+", " ", (t or "").strip()).lower()


def _node(db: Session, project_id: int, re_node_id: int) -> ProjectNode:
    n = db.get(ProjectNode, re_node_id)
    if n is None or n.project_id != project_id or n.level != "realization":
        raise ActorError("Realization not found in this project.")
    return n


# ── people ───────────────────────────────────────────────────────────────────

def candidates(db: Session, project_id: int) -> dict:
    """People that can be picked: active stakeholders and project members (STRADA users)."""
    sk = (db.query(Stakeholder).filter(Stakeholder.project_id == project_id, Stakeholder.status == "active")
          .order_by(Stakeholder.full_name).all())
    users = (db.query(User).join(ProjectMember, User.id == ProjectMember.user_id)
             .filter(ProjectMember.project_id == project_id).order_by(User.display_name, User.username).all())
    return {
        "stakeholders": [{"id": s.id, "name": s.full_name, "job_title": s.job_title, "department": s.department,
                          "email": s.email} for s in sk],
        "users": [{"id": u.id, "name": u.display_name or u.username, "email": getattr(u, "email", None)} for u in users],
    }


def match_stakeholder(db: Session, project_id: int, full_name: str) -> Optional[Stakeholder]:
    """Exact (case/space-insensitive) match first, then 'all tokens of the shorter name appear in the longer'."""
    target = _norm(full_name)
    if not target:
        return None
    rows = db.query(Stakeholder).filter(Stakeholder.project_id == project_id, Stakeholder.status == "active").all()
    for s in rows:
        if _norm(s.full_name) == target:
            return s
    t = set(target.replace(",", " ").split())
    if len(t) < 2:
        return None
    hits = []
    for s in rows:
        o = set(_norm(s.full_name).replace(",", " ").split())
        if len(o) >= 2 and (t <= o or o <= t):
            hits.append(s)
    return hits[0] if len(hits) == 1 else None


def create_stakeholder(db: Session, project_id: int, *, full_name: str, email: Optional[str] = None,
                       job_title: Optional[str] = None, department: Optional[str] = None,
                       source: str = "manual", confidence: float = 1.0, user_id: Optional[int] = None) -> Stakeholder:
    full_name = (full_name or "").strip()
    if len(full_name) < 2:
        raise ActorError("A name is required.")
    sk = Stakeholder(project_id=project_id, full_name=full_name, email=(email or "").strip() or None,
                     job_title=(job_title or "").strip() or None, department=(department or "").strip() or None,
                     data_role="Other", source=source, confidence=confidence, status="active", created_by=user_id)
    db.add(sk)
    db.flush()
    return sk


# ── actors ───────────────────────────────────────────────────────────────────

def _serialize(a: RealizationActor) -> dict:
    if a.party_type == "user" and a.user is not None:
        name, extra = a.user.display_name or a.user.username, {"email": getattr(a.user, "email", None)}
    elif a.stakeholder is not None:
        s = a.stakeholder
        name, extra = s.full_name, {"email": s.email, "job_title": s.job_title, "department": s.department}
    else:
        name, extra = "?", {}
    return {"id": a.id, "role": a.role, "party_type": a.party_type, "stakeholder_id": a.stakeholder_id,
            "user_id": a.user_id, "name": name, "is_primary": bool(a.is_primary), "source": a.source, **extra}


def list_actors(db: Session, project_id: int, re_node_id: int) -> list:
    rows = (db.query(RealizationActor).filter(RealizationActor.project_id == project_id,
                                              RealizationActor.re_node_id == re_node_id)
            .order_by(RealizationActor.role, RealizationActor.id).all())
    return [_serialize(a) for a in rows]


def add_actor(db: Session, project_id: int, re_node_id: int, role: str, *, stakeholder_id: Optional[int] = None,
              user_id: Optional[int] = None, new_person: Optional[dict] = None, is_primary: Optional[bool] = None,
              source: str = "manual", created_by: Optional[int] = None) -> RealizationActor:
    """Give a person a role on a Realization. Exactly one of stakeholder_id, user_id, new_person."""
    _node(db, project_id, re_node_id)
    if role not in RE_ACTOR_ROLES:
        raise ActorError(f"Unknown role '{role}'. Allowed: {', '.join(RE_ACTOR_ROLES)}")
    if sum(x is not None for x in (stakeholder_id, user_id, new_person)) != 1:
        raise ActorError("Give exactly one of: a stakeholder, a user, or a new person.")
    if new_person is not None:
        sk = create_stakeholder(db, project_id, full_name=new_person.get("full_name"), email=new_person.get("email"),
                                job_title=new_person.get("job_title"), department=new_person.get("department"),
                                user_id=created_by)
        stakeholder_id = sk.id
    if stakeholder_id is not None:
        sk = db.get(Stakeholder, stakeholder_id)
        if sk is None or sk.project_id != project_id:
            raise ActorError("Stakeholder not found in this project.")
        party, q = "stakeholder", {"stakeholder_id": stakeholder_id}
    else:
        member = (db.query(ProjectMember).filter(ProjectMember.project_id == project_id,
                                                 ProjectMember.user_id == user_id).first())
        if member is None:
            raise ActorError("User is not a member of this project.")
        party, q = "user", {"user_id": user_id}
    dup = db.query(RealizationActor).filter(RealizationActor.re_node_id == re_node_id,
                                            RealizationActor.role == role).filter_by(**q).first()
    if dup is not None:
        raise ActorError("This person already holds this role on the Realization.")
    holders = db.query(RealizationActor).filter(RealizationActor.re_node_id == re_node_id,
                                                RealizationActor.role == role).count()
    primary = (holders == 0) if is_primary is None else bool(is_primary)
    if primary and holders:
        db.query(RealizationActor).filter(RealizationActor.re_node_id == re_node_id,
                                          RealizationActor.role == role).update({"is_primary": False})
    a = RealizationActor(project_id=project_id, re_node_id=re_node_id, role=role, party_type=party,
                         is_primary=primary, source=source, created_by=created_by, **q)
    db.add(a)
    db.flush()
    return a


def _get(db: Session, project_id: int, re_node_id: int, actor_id: int) -> RealizationActor:
    a = db.get(RealizationActor, actor_id)
    if a is None or a.project_id != project_id or a.re_node_id != re_node_id:
        raise ActorError("Actor not found.")
    return a


def set_primary(db: Session, project_id: int, re_node_id: int, actor_id: int) -> RealizationActor:
    a = _get(db, project_id, re_node_id, actor_id)
    db.query(RealizationActor).filter(RealizationActor.re_node_id == re_node_id,
                                      RealizationActor.role == a.role).update({"is_primary": False})
    a.is_primary = True
    db.flush()
    return a


def remove_actor(db: Session, project_id: int, re_node_id: int, actor_id: int) -> None:
    a = _get(db, project_id, re_node_id, actor_id)
    role, was_primary = a.role, a.is_primary
    db.delete(a)
    db.flush()
    if was_primary:
        nxt = (db.query(RealizationActor).filter(RealizationActor.re_node_id == re_node_id,
                                                 RealizationActor.role == role)
               .order_by(RealizationActor.id).first())
        if nxt is not None:
            nxt.is_primary = True
            db.flush()
