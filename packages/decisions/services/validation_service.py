"""
packages/decisions/services/validation_service.py
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

DOM-DL WP9 — HITL Validation Workflow
=======================================
Implements §3 (HITL principle) of the DOM-DL paper:
"No decision becomes operative without explicit human validation."

Authority routing
-----------------
The required authority level is determined by ImpactTriage.authority_level:
  level_1  → analyst can validate alone       (role: analyst or admin)
  level_2  → CDO sign-off required            (the project's designated CDO if any, else admin)
  level_3  → ExCom decision recorded first    (ExComDecision), then validated by an admin

Role → authority mapping (project roles, through get_project_role):
  STRADA admin, project admin → can act at any level (analyst / cdo / excom)
  analyst                     → can act at level_1 only
  designated CDO (is_cdo)     → level_1 and level_2, whatever the project role

Validation chain
----------------
  approve          → case moves to 'validated'; brief is frozen; NotificationRecord created
  reject           → case moves to 'options_ready'; analyst must re-select
  request_rework   → case moves to 'qualified'; analyst must re-generate options
  escalate         → creates a pending record at the next authority level
  accept_no_option → validates the no-option path; case moves to 'validated'

Public API
----------
  validate_case(db, case_id, user_id, action, reason, authority_level,
                selected_option_id, sla_deadline)  → ValidationResult
  get_validation_history(db, case_id)              → list[dict]
  get_pending_validations(db, project_id, user_id) → list[dict]
  can_validate(db, case, user, action)             → tuple[bool, str]
"""

from __future__ import annotations
from core.timeutil import utcnow

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional

from sqlalchemy.orm import Session

from core.ai_json import safe_json_field

from ..models import (
    DecisionCase,
    DecisionOption,
)
from core.models import (
    ValidationRecord,
    ProjectNotification,
    ProjectMember,
    User,
    VALIDATION_ACTIONS,
    VALIDATION_AUTHORITY_LEVELS,
)

logger = logging.getLogger("strada.decisions.validation")


# ── Constants ──────────────────────────────────────────────────────────────────

# Maps ImpactTriage authority_level → minimum Strada role required
AUTHORITY_ROLE_MAP: dict[str, str] = {
    "level_1": "analyst",
    "level_2": "admin",
    "level_3": "admin",
}

# Maps authority_level → display label
AUTHORITY_LABELS: dict[str, str] = {
    "analyst": "Analyst",
    "cdo":     "CDO",
    "excom":   "Executive Committee",
}

# Escalation chain
LEVEL_TO_ACTOR: dict[str, str] = {"level_1": "analyst", "level_2": "cdo", "level_3": "excom"}
ESCALATION_CHAIN: list[str] = ["analyst", "cdo", "excom"]

# Case state transitions per action
ACTION_STATE_MAP: dict[str, str] = {
    "approve":          "validated",
    "accept_no_option": "validated",
    "reject":           "options_ready",
    "request_rework":   "qualified",
    "escalate":         "options_ready",  # stays options_ready — pending at next level
}


# ── Result dataclass ──────────────────────────────────────────────────────────

@dataclass
class ValidationResult:
    case_id:          int
    action:           str
    authority_level:  str
    record_id:        int
    new_case_status:  str
    brief_frozen:     bool = False
    escalated_to:     Optional[str] = None
    notifications:    list[int] = field(default_factory=list)
    notes:            list[str] = field(default_factory=list)


# ── Permission check ──────────────────────────────────────────────────────────

def can_validate(
    db: Session,
    case: DecisionCase,
    user: User,
    action: str,
    target_authority: Optional[str] = None,
) -> tuple[bool, str]:
    """
    Check whether a user can perform a validation action on a case.

    Returns (allowed: bool, reason: str).
    reason is empty string when allowed=True.

    Rules:
    1. Case must be in 'options_ready' state (or 'validated' for escalation chain)
    2. Action must be in VALIDATION_ACTIONS
    3. User role must meet the minimum for the required authority level
    4. No-option actions require no_option_detected=True on the case
    """
    if action not in VALIDATION_ACTIONS:
        return False, f"Unknown action '{action}'"

    if case.status not in ("options_ready", "validated"):
        return False, (
            f"Case is in '{case.status}' status. "
            "Validation requires 'options_ready' status."
        )

    if action in ("approve", "accept_no_option") and case.status != "options_ready":
        return False, "This case is already validated. Send it back first to decide again."

    # Determine required authority level
    required_level: str = "level_1"
    if case.impact_triage and case.impact_triage.authority_level:
        required_level = case.impact_triage.authority_level

    # Map impact level → authority actor
    impact_to_actor = {
        "level_1": "analyst",
        "level_2": "cdo",
        "level_3": "excom",
    }
    required_actor = impact_to_actor.get(required_level, "analyst")
    # Signing at a higher level than required is fine; at a lower one it never is
    if target_authority in ESCALATION_CHAIN \
            and ESCALATION_CHAIN.index(target_authority) > ESCALATION_CHAIN.index(required_actor):
        required_actor = target_authority

    # Who may sign what on this project (journey review RC1, 19 Dec 2026): the project role and the CDO
    # designation decide, not the STRADA role alone — a designated CDO who is not a STRADA admin signs level 2.
    rights = signing_rights(db, case.project_id, user)
    if not rights:
        return False, "Your role on this project cannot perform validation actions."
    if required_actor not in rights:
        return False, (
            f"This case requires {AUTHORITY_LABELS.get(required_actor, required_actor)} "
            "sign-off. Your role on this project is not sufficient."
        )

    # CDO sign-off: once a project designates its CDO, only that person (or a STRADA
    # administrator) carries Level-2 validations.
    is_strada_admin = getattr(user, "role", None) == "admin"
    if required_actor == "cdo" and not is_strada_admin and _project_has_cdo(db, case.project_id):
        if not _is_project_cdo(db, case.project_id, getattr(user, "id", None)):
            return False, "This case requires the sign-off of the project's designated CDO."

    # Level 3: the decision is taken by the Executive Committee outside STRADA and must be
    # recorded on the case before the case can be validated.
    if required_actor == "excom" and action in ("approve", "accept_no_option"):
        from packages.continuity.services.continuity_service import has_excom_approval
        if not has_excom_approval(db, case.id):
            return False, (
                "Level-3 case: record the Executive Committee decision (approved) "
                "on the case before validating it."
            )

    # No-option guard
    if action == "accept_no_option" and not case.no_option_detected:
        return False, "accept_no_option requires no_option_detected=True on the case."

    if action == "approve":
        # Must have a selected option
        selected = _get_selected_option(db, case.id)
        if not selected:
            return False, "No option is selected. Select an option before approving."

    return True, ""


# ── Helpers ───────────────────────────────────────────────────────────────────

def signing_rights(db: Session, project_id: int, user) -> set:
    """The authority levels a user may sign on a project: a STRADA admin all; a project admin the analyst, CDO
    and ExCom levels; an analyst the analyst level; the designated CDO the analyst and CDO levels, whatever their
    role. Read through get_project_role (invariant 3)."""
    if getattr(user, "role", None) == "admin":
        return {"analyst", "cdo", "excom"}
    from core.auth import get_project_role
    role = get_project_role(db, user, project_id)
    rights = set()
    if role in ("admin", "analyst"):
        rights.add("analyst")
    if role == "admin":
        rights |= {"cdo", "excom"}
    if _is_project_cdo(db, project_id, getattr(user, "id", None)):
        rights |= {"analyst", "cdo"}
    return rights


def _project_has_cdo(db: Session, project_id: int) -> bool:
    return db.query(ProjectMember).filter(
        ProjectMember.project_id == project_id, ProjectMember.is_cdo.is_(True)
    ).first() is not None


def _is_project_cdo(db: Session, project_id: int, user_id: Optional[int]) -> bool:
    if user_id is None:
        return False
    return db.query(ProjectMember).filter(
        ProjectMember.project_id == project_id, ProjectMember.user_id == user_id,
        ProjectMember.is_cdo.is_(True),
    ).first() is not None


def _get_selected_option(db: Session, case_id: int) -> Optional[DecisionOption]:
    return (
        db.query(DecisionOption)
        .filter(
            DecisionOption.case_id == case_id,
            DecisionOption.status == "selected",
        )
        .first()
    )


def _next_authority_level(current: str) -> Optional[str]:
    """Return the next level in the escalation chain, or None if already at top."""
    try:
        idx = ESCALATION_CHAIN.index(current)
        return ESCALATION_CHAIN[idx + 1] if idx + 1 < len(ESCALATION_CHAIN) else None
    except ValueError:
        return None


def _freeze_brief(db: Session, case: DecisionCase, user_id: int) -> bool:
    """Freeze the brief if it exists and is not already frozen."""
    if not case.brief:
        return False
    if case.brief.status == "frozen":
        return True
    case.brief.status      = "frozen"
    case.brief.snapshot_at = utcnow()
    case.brief.updated_by  = user_id
    case.brief.updated_at  = utcnow()
    return True


def _notify_project_admins(
    db: Session,
    case: DecisionCase,
    sender_id: int,
    notification_type: str,
    message: str,
) -> list[int]:
    """
    Create ProjectNotification rows for all admin members of the project.
    Returns list of notification IDs created.
    """
    admins = (
        db.query(ProjectMember)
        .filter(
            ProjectMember.project_id == case.project_id,
            ProjectMember.role == "admin",
        )
        .all()
    )

    ids: list[int] = []
    for member in admins:
        if member.user_id == sender_id:
            continue  # don't notify the actor
        notif = ProjectNotification(
            project_id   = case.project_id,
            recipient_id = member.user_id,
            sender_id    = sender_id,
            type         = notification_type,
            object_type  = "decision_case",
            object_id    = str(case.id),
            message      = message,
            created_at   = utcnow(),
            tenant_id    = getattr(case, "tenant_id", "default") or "default",
        )
        db.add(notif)
        db.flush()
        ids.append(notif.id)

    return ids


# ── Main validation entry point ────────────────────────────────────────────────

def _tell_the_authors(db: Session, case: DecisionCase, sender_id: int, message: str) -> None:
    from packages.decisions.services.case_journey_service import tell
    tell(db, case, [case.owner_id, case.created_by], sender_id, message)


def _sent_back_text(case: DecisionCase, user, reason: str) -> str:
    return (f"Decision case #{case.id} '{case.title}' is sent back by {user.display_name or user.username}. "
            f"Reason: {reason[:300]}")


def _acting_authority(db: Session, case: DecisionCase, user_id: int, action: str, declared: Optional[str]) -> str:
    """The authority a signature acts with: the one the triage requires; a declared one may only be higher."""
    if action in ("approve", "accept_no_option") and case.impact_triage is None:
        from packages.decisions.services.auto_triage_service import refresh_triage
        refresh_triage(db, case, user_id)       # nobody signs without knowing at which level
    required = LEVEL_TO_ACTOR.get(case.impact_triage.authority_level if case.impact_triage else "", "analyst")
    if not declared:
        return required
    lower = declared in ESCALATION_CHAIN and ESCALATION_CHAIN.index(declared) < ESCALATION_CHAIN.index(required)
    return required if lower else declared


def _option_to_sign(db: Session, case: DecisionCase, announced) -> Optional[DecisionOption]:
    """The option the case proposes, ready to be signed. Raises ValueError with what is missing."""
    from packages.decisions.services.selection_service import blocker_messages, signature_blockers
    chosen = _get_selected_option(db, case.id)
    if announced and chosen and int(announced) != chosen.id:
        raise ValueError(f"Option #{announced} is not the selected one (#{chosen.id})")
    blockers = signature_blockers(db, case, chosen)
    if blockers:
        raise ValueError("Not ready to be approved. " + " ".join(blocker_messages(blockers)))
    return chosen


def _raise_level(case: DecisionCase, actor: str, reason: str) -> None:
    """After an escalation, the next level is the one that signs."""
    triage = case.impact_triage
    if triage:
        triage.computed_level = triage.computed_level or triage.authority_level
        triage.authority_level = {a: lv for lv, a in LEVEL_TO_ACTOR.items()}[actor]
        triage.analyst_override, triage.override_reason = True, f"Escalated: {reason}"[:500]
        triage.updated_at = utcnow()


def validate_case(
    db: Session,
    case_id: int,
    user_id: int,
    action: str,
    reason: str,
    authority_level: Optional[str] = None,
    selected_option_id: Optional[int] = None,
    sla_deadline: Optional[datetime] = None,
    external_evidence_ref: Optional[str] = None,
) -> ValidationResult:
    """
    Perform a validation action on a DecisionCase.

    Parameters
    ----------
    db                 : SQLAlchemy session (caller commits)
    case_id            : ID of the case to validate
    user_id            : user performing the action
    action             : one of VALIDATION_ACTIONS
    reason             : mandatory justification text
    authority_level    : acting authority (analyst/cdo/excom).
                         If None, derived from ImpactTriage.authority_level.
    selected_option_id : option being approved (required for 'approve')
    sla_deadline       : optional deadline for escalation
    external_evidence_ref : reference to the externally-exercised validation
                         (ExCom meeting date, minutes ref, decision pack
                         version). Expected for excom-level records: STRADA
                         records, it does not host, Level-3 authority.

    Returns
    -------
    ValidationResult with the record id and resulting case status.

    Side effects
    ------------
    - ValidationRecord created (immutable audit entry)
    - DecisionCase.status advanced
    - DecisionBrief frozen on approve/accept_no_option
    - ProjectNotification created for relevant recipients
    - Caller commits
    """
    case = db.query(DecisionCase).filter(DecisionCase.id == case_id).first()
    if not case:
        raise ValueError(f"DecisionCase #{case_id} not found")

    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise ValueError(f"User #{user_id} not found")

    authority_level = _acting_authority(db, case, user_id, action, authority_level)
    if authority_level not in VALIDATION_AUTHORITY_LEVELS:
        raise ValueError(f"Invalid authority_level '{authority_level}'")

    # Permission check
    allowed, deny_reason = can_validate(db, case, user, action, authority_level)
    if not allowed:
        raise PermissionError(f"Validation not permitted: {deny_reason}")

    # Reason is mandatory for all actions
    reason = (reason or "").strip()
    if not reason:
        raise ValueError("reason is mandatory for all validation actions.")

    notes: list[str] = []
    notif_ids: list[int] = []
    brief_frozen = False
    escalated_to: Optional[str] = None

    chosen = _option_to_sign(db, case, selected_option_id) if action == "approve" else None
    opt_id = chosen.id if chosen else None

    # ── Create the immutable ValidationRecord ─────────────────────────────
    record = ValidationRecord(
        case_id            = case_id,
        authority_level    = authority_level,
        action             = action,
        status             = "complete",
        validator_id       = user_id,
        validator_name     = user.display_name or user.username,
        reason             = reason,
        external_evidence_ref = (external_evidence_ref or "").strip() or None,
        selected_option_id = opt_id,
        snapshot_at        = utcnow(),
        sla_deadline       = sla_deadline,
        tenant_id          = getattr(case, "tenant_id", "default") or "default",
        created_at         = utcnow(),
    )
    db.add(record)
    db.flush()

    # ── Execute state transition ───────────────────────────────────────────
    if action in ("approve", "accept_no_option"):
        case.status            = "validated"
        case.status_changed_at = utcnow()
        case.updated_at        = utcnow()

        # The expected consequences are approved with the decision, and their follow-up starts
        from packages.decisions.services.consequence_service import approve_projection
        approve_projection(db, case, record, user_id)
        if action == "approve":
            from packages.decisions.services.domdl_service import record_hitl_validation
            from packages.decisions.services.selection_service import close_the_others
            close_the_others(db, case, chosen)
            record_hitl_validation(db, case_id=case.id, project_id=case.project_id, user_id=user_id)

        # Freeze the brief as it stands at the signature: figures of the day, and never a decision without a brief
        from packages.decisions.services.case_preparation_service import refresh_brief, write_brief
        if case.brief is None:
            write_brief(db, case, user_id)
        refresh_brief(db, case)
        brief_frozen = _freeze_brief(db, case, user_id)
        notes.append(f"Case validated by {user.display_name or user.username} "
                     f"at {authority_level} level.")
        if brief_frozen:
            notes.append("Decision Brief frozen.")

        # The project admins, and the people who prepared the case
        _tell_the_authors(db, case, user_id, f"Decision case #{case_id} '{case.title}' is signed by "
                                             f"{user.display_name or user.username}: its execution can start.")
        notif_ids = _notify_project_admins(
            db, case, user_id,
            notification_type="decision_case",
            message=(
                f"Decision Case #{case_id} '{case.title}' has been "
                f"validated ({action}) by {user.display_name or user.username}. "
                f"Reason: {reason[:120]}"
            ),
        )

    elif action == "reject":
        case.status            = "options_ready"
        case.status_changed_at = utcnow()
        case.updated_at        = utcnow()
        _reopen_options(db, case)
        notes.append(f"Case rejected — returned to options_ready. Reason: {reason}")
        _tell_the_authors(db, case, user_id, _sent_back_text(case, user, reason))

    elif action == "request_rework":
        case.status            = "qualified"
        case.status_changed_at = utcnow()
        case.updated_at        = utcnow()
        _reopen_options(db, case)
        notes.append("Rework requested — case returned to qualified. "
                     "Options will need to be regenerated.")
        _tell_the_authors(db, case, user_id, _sent_back_text(case, user, reason))

    elif action == "escalate":
        next_level = _next_authority_level(authority_level)
        if not next_level:
            raise ValueError(
                f"Cannot escalate beyond '{authority_level}' — "
                "already at the top of the authority chain."
            )
        escalated_to = next_level
        _raise_level(case, next_level, reason)

        # Case stays in options_ready; mark current record as escalated
        record.status = "complete"
        notes.append(
            f"Escalated from {AUTHORITY_LABELS.get(authority_level, authority_level)} "
            f"to {AUTHORITY_LABELS.get(next_level, next_level)}."
        )

        # The people who sign at the next level, then the project admins
        from packages.decisions.services.case_journey_service import hand_over
        hand_over(db, case, user_id)
        notif_ids = _notify_project_admins(
            db, case, user_id,
            notification_type="decision_case",
            message=(
                f"Decision Case #{case_id} '{case.title}' has been escalated "
                f"to {AUTHORITY_LABELS.get(next_level, next_level)} "
                f"by {user.display_name or user.username}. "
                f"Reason: {reason[:120]}"
            ),
        )

    logger.info(
        "Case #%d: validation action=%s authority=%s by user=%d → status=%s",
        case_id, action, authority_level, user_id, case.status,
    )

    new_status = case.status

    return ValidationResult(
        case_id         = case_id,
        action          = action,
        authority_level = authority_level,
        record_id       = record.id,
        new_case_status = new_status,
        brief_frozen    = brief_frozen,
        escalated_to    = escalated_to,
        notifications   = notif_ids,
        notes           = notes,
    )


# ── Read helpers ──────────────────────────────────────────────────────────────

def _reopen_options(db: Session, case: DecisionCase) -> None:
    """A case sent back is compared again: the options set aside by a signature come back, the choice is open, and
    the consequences are no longer followed."""
    from core.models import ConsequenceProjection
    for o in db.query(DecisionOption).filter(DecisionOption.case_id == case.id):
        set_aside = o.status == "rejected" and (o.rejection_reason or "").startswith("Not selected —")
        if o.status == "selected" or set_aside:
            o.status, o.rejection_reason, o.updated_at = "feasible", None, utcnow()
    for proj in db.query(ConsequenceProjection).filter(ConsequenceProjection.case_id == case.id):
        proj.is_active = False
    if case.brief and case.brief.status == "frozen":
        # A new decision needs a new brief; the text that was signed is kept with it, word for word
        kept = safe_json_field(case.brief.source_artefacts, default=[], expect_type=list)
        day = case.brief.snapshot_at.strftime("%Y-%m-%d") if case.brief.snapshot_at else ""
        kept.append({"type": "signed_brief", "label": f"Brief signed on {day}",
                     "sections": safe_json_field(case.brief.sections, default={}, expect_type=dict)})
        case.brief.source_artefacts = json.dumps(kept, ensure_ascii=False)
        case.brief.status = "reviewed"


def get_validation_history(db: Session, case_id: int) -> list[dict[str, Any]]:
    """
    Return all ValidationRecords for a case in chronological order.
    """
    records = (
        db.query(ValidationRecord)
        .filter(ValidationRecord.case_id == case_id)
        .order_by(ValidationRecord.snapshot_at.asc())
        .all()
    )
    return [_serialise_record(r) for r in records]


def get_pending_validations(
    db: Session,
    project_id: int,
    user: User,
) -> list[dict[str, Any]]:
    """
    Return cases in 'options_ready' status that the user can validate,
    for the given project. Used by the analyst dashboard.
    """
    from ..models import DecisionCase

    cases = (
        db.query(DecisionCase)
        .filter(
            DecisionCase.project_id == project_id,
            DecisionCase.status == "options_ready",
        )
        .order_by(DecisionCase.updated_at.desc())
        .all()
    )

    pending: list[dict] = []
    for case in cases:
        allowed, _ = can_validate(db, case, user, "approve")
        if allowed:
            triage = case.impact_triage
            pending.append({
                "case_id":       case.id,
                "title":         case.title,
                "status":        case.status,
                "authority_level": triage.authority_level if triage else None,
                "updated_at":    case.updated_at.isoformat() if case.updated_at else None,
                "no_option":     case.no_option_detected,
            })
    return pending


def _serialise_record(r: ValidationRecord) -> dict[str, Any]:
    return {
        "id":                r.id,
        "case_id":           r.case_id,
        "authority_level":   r.authority_level,
        "action":            r.action,
        "status":            r.status,
        "validator_id":      r.validator_id,
        "validator_name":    r.validator_name,
        "reason":            r.reason,
        "external_evidence_ref": r.external_evidence_ref,
        "selected_option_id": r.selected_option_id,
        "snapshot_at":       r.snapshot_at.isoformat() if r.snapshot_at else None,
        "sla_deadline":      r.sla_deadline.isoformat() if r.sla_deadline else None,
        "created_at":        r.created_at.isoformat() if r.created_at else None,
    }
