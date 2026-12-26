"""
ai_policy_service.py — DOM-DL Gap 2: AI Policy Profile management.

DOM-DL §5.4 requires:
  - Versioned profile per project (one active at a time)
  - CDO-level authorization for each revision
  - Automatic propagation to re-evaluate active FeasibilityScore.ai_deployability
    on every revision

Public API:
    get_active_profile(db, project_id)             → AIPolicyProfile | None
    create_or_revise_profile(db, project_id, ...)  → AIPolicyProfile
    propagate_to_options(db, profile)              → list[int]  (option ids updated)
    profile_to_dict(profile)                       → dict
"""
from core.timeutil import utcnow
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # annotations only
    from core.models import AIPolicyProfile

import json
import logging
from datetime import date
from typing import Optional

from sqlalchemy.orm import Session

logger = logging.getLogger("strada.decisions.ai_policy")


# ── Public API ────────────────────────────────────────────────────────────────

def get_active_profile(db: Session, project_id: int) -> Optional["AIPolicyProfile"]:
    """Return the currently active AI Policy Profile for a project, or None."""
    from core.models.decisions import AIPolicyProfile
    return (
        db.query(AIPolicyProfile)
        .filter(
            AIPolicyProfile.project_id == project_id,
            AIPolicyProfile.is_active  == True,  # noqa: E712
        )
        .order_by(AIPolicyProfile.created_at.desc())
        .first()
    )


def authorising_role(db: Session, project_id: int, user) -> Optional[str]:
    """Under which title this user may authorise the AI Policy Profile, or None (DOM-DL P1, RC-R2): the project's
    designated CDO; when no CDO is designated, a STRADA admin or the project admin. The title is decided here,
    never by the request."""
    from core.auth import get_project_role
    from core.models import ProjectMember
    cdos = {u for (u,) in db.query(ProjectMember.user_id).filter(ProjectMember.project_id == project_id,
                                                                 ProjectMember.is_cdo.is_(True)).all()}
    if cdos:
        return "cdo" if getattr(user, "id", None) in cdos else None
    return "admin" if get_project_role(db, user, project_id) == "admin" else None


def create_or_revise_profile(
    db: Session,
    *,
    project_id:              int,
    authorized_by_user_id:   int,
    authorized_by_name:      str,
    authorization_role:      str = "cdo",
    ai_posture:              str = "moderate",
    global_multiplier:       float = 1.0,
    deployability_threshold: float = 0.6,
    regulatory_scope:        Optional[list] = None,
    component_deployability: Optional[dict] = None,
    constraints_narrative:   Optional[str]  = None,
    constraints_json:        Optional[dict] = None,
    revision_reason:         Optional[str]  = None,
    revision_note:           Optional[str]  = None,
    effective_date:          Optional[str]  = None,   # ISO YYYY-MM-DD
) -> "AIPolicyProfile":
    """
    Create the first profile or add a new version, superseding the current one.

    Steps:
      1. Supersede the currently active profile (if any)
      2. Compute new version number
      3. Create new active profile row
      4. Propagate to active options (update FeasibilityScore.ai_deployability_multiplier)
      5. Flush (caller must commit)

    Returns the new AIPolicyProfile.
    """
    from core.models.decisions import AIPolicyProfile

    today_str = effective_date or date.today().isoformat()

    # 1. Supersede current profile
    current = get_active_profile(db, project_id)
    new_version = "1.0"
    if current:
        current.is_active       = False
        current.superseded_date = today_str
        current.updated_at      = utcnow()
        # Increment version
        try:
            major, minor = current.version.split(".")
            new_version = f"{major}.{int(minor) + 1}"
        except (ValueError, AttributeError):
            new_version = f"{int(current.version.split('.')[0]) + 1}.0"

    # 2. Create new profile
    profile = AIPolicyProfile(
        project_id              = project_id,
        version                 = new_version,
        is_active               = True,
        effective_date          = today_str,
        authorized_by_user_id   = authorized_by_user_id,
        authorized_by_name      = authorized_by_name,
        authorization_role      = authorization_role,
        ai_posture              = ai_posture,
        global_multiplier       = max(1.0, min(1.5, float(global_multiplier))),
        deployability_threshold = max(0.0, min(1.0, float(deployability_threshold))),
        regulatory_scope        = json.dumps(regulatory_scope or []),
        component_deployability = json.dumps(component_deployability or {}),
        constraints_narrative   = constraints_narrative,
        constraints_json        = json.dumps(constraints_json or {}),
        revision_reason         = revision_reason,
        revision_note           = revision_note,
        created_at              = utcnow(),
        updated_at              = utcnow(),
    )
    db.add(profile)
    db.flush()   # assign id before propagation

    # 3. Propagate multiplier to active options
    updated_ids = propagate_to_options(db, profile)
    profile.propagated_to_options = json.dumps(updated_ids)
    profile.propagated_at         = utcnow()
    db.flush()

    logger.info(
        "AIPolicyProfile v%s created for project %d (posture=%s, multiplier=%.2f) "
        "— propagated to %d option(s)",
        new_version, project_id, ai_posture, global_multiplier, len(updated_ids),
    )
    return profile


def propagate_to_options(db: Session, profile: "AIPolicyProfile") -> list[int]:
    """Evaluate the open options of the project again under a new profile (DOM-DL §5.4: a policy change re-opens the
    feasibility it supported). Options whose feasibility changed after being chosen are listed on the profile, and
    the owners of their cases are told. Returns the ids of the options evaluated."""
    from core.models.decisions import DecisionCase, DecisionOption
    from packages.decisions.services.consequence_service import reopen_case
    from packages.decisions.services.evaluation_service import rerun_case
    from packages.decisions.services.selection_service import selected_option

    cases = (
        db.query(DecisionCase)
        .filter(DecisionCase.project_id == profile.project_id,
                DecisionCase.status.notin_(["closed", "abandoned", "draft"]))
        .all()
    )
    updated, needs_review = [], []
    for case in cases:
        options = [o for o in db.query(DecisionOption).filter(
            DecisionOption.case_id == case.id,
            DecisionOption.status.notin_(["rejected", "no_option", "draft"])) if o.feasibility]
        if not options:
            continue
        before = {o.id: (o.feasibility.total_score, o.feasibility.ai_deployability_multiplier or 1.0) for o in options}
        rerun_case(db, case.id, profile.authorized_by_user_id)
        updated += [o.id for o in options]
        changed = [o.id for o in options
                   if (o.feasibility.total_score, o.feasibility.ai_deployability_multiplier or 1.0) != before[o.id]]
        needs_review += changed
        if case.status in ("validated", "executing", "monitoring") and selected_option(db, case.id) is None:
            reopen_case(db, case)               # the approved option no longer holds under this policy
        if changed:
            _tell_the_owner(db, case, len(changed), profile)
    db.flush()
    profile.options_needing_review = needs_review
    return updated


def _tell_the_owner(db: Session, case, count: int, profile) -> None:
    from core.auth import notify_project
    notify_project(db, project_id=case.project_id, sender_id=profile.authorized_by_user_id,
                   recipient_ids=[u for u in {case.owner_id, case.created_by} if u], type="dc_modified",
                   object_type="decision_case", object_id=str(case.id),
                   message=f"AI policy v{profile.version}: the feasibility of {count} option(s) of Decision Case "
                           f"#{case.id} changed. Review the choice.")


def get_profile_history(
    db: Session,
    project_id: int,
    limit: int = 10,
) -> list[dict]:
    """Return all profile versions for a project, most recent first."""
    from core.models.decisions import AIPolicyProfile
    profiles = (
        db.query(AIPolicyProfile)
        .filter(AIPolicyProfile.project_id == project_id)
        .order_by(AIPolicyProfile.created_at.desc())
        .limit(limit)
        .all()
    )
    return [p.to_dict() for p in profiles]
