from core.timeutil import utcnow
from fastapi import HTTPException
from datetime import datetime, timedelta

from fastapi import Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from sqlalchemy.orm import Session

from core.database import get_db
from core.models import (
    Project, User,
)
from core.auth import (
    get_current_user, get_project_role, is_project_admin,
)

from api.routes.projects_pkg._shared import router

# ── Collaboration — personal workspaces (v0.36) ────────────────────────────────

@router.get("/{project_id}/my-workspace", response_class=HTMLResponse)
def my_workspace(request: Request, project_id: int, db: Session = Depends(get_db)):
    """
    Espace personnel de l'analyste sur un projet.
    Shows the user's assigned DCs, their DO Cycle progress, and unread notifications.
    """
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)

    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(404, "Project not found")

    user_project_role = get_project_role(db, user, project_id)
    if user_project_role is None:
        raise HTTPException(403, "Access to this project is not authorised.")

    from core.models import DOMActivation, ProjectNotification
    from packages.dc_dashboard.services.state_service import get_dc_states_batch, DO_CYCLE_ORDER

    # DCs assigned to this analyst
    assigned_activations = (
        db.query(DOMActivation)
        .filter(
            DOMActivation.project_id == project_id,
            DOMActivation.assigned_to == user.id,
            DOMActivation.active == True,
        )
        .all()
    )

    # Batch — 3 queries instead of 3N
    _mw_ids    = [act.dom_node_id for act in assigned_activations]
    _mw_states = get_dc_states_batch(db, project_id=project_id, dc_anchor_ids=_mw_ids)
    _mw_actmap = {act.dom_node_id: act for act in assigned_activations}

    my_dcs = []
    for dc_id, state in _mw_states.items():
        act = _mw_actmap.get(dc_id)
        my_dcs.append({
            "dc_anchor_id":   dc_id,
            "dc_label":       state["dc_label"],
            "do_cycle_state": state["do_cycle"]["state"],
            "do_cycle_pct":   state["do_cycle"]["progress_pct"],
            "ppsd":           state["ppsd"],
            "budget_state":   state["budget"]["state"],
            "roadmap_state":  state["roadmap"]["state"],
            "assigned_at":    act.assigned_at if act else None,
            "last_updated":   state["last_updated"],
        })

    my_dcs.sort(key=lambda x: DO_CYCLE_ORDER.get(x["do_cycle_state"], 0))

    # Unread notifications — project-scoped OR annotation mentions addressed to user
    from sqlalchemy import or_ as _or
    notifications = (
        db.query(ProjectNotification)
        .filter(
            ProjectNotification.recipient_id == user.id,
            ProjectNotification.read_at      == None,
            _or(
                ProjectNotification.project_id == project_id,
                ProjectNotification.type       == "annotation_mention",
            ),
        )
        .order_by(ProjectNotification.created_at.desc())
        .limit(20)
        .all()
    )

    # Prioritisation: stale DCs (no progress for >14 days)
    _stale_thr = utcnow() - timedelta(days=14)

    def _to_dt(v):
        if isinstance(v, datetime):
            return v
        return datetime.fromisoformat(str(v)[:19])

    for dc in my_dcs:
        dc["is_stale"] = (
            dc["do_cycle_state"] not in ("plan_transmitted",)
            and dc.get("last_updated")
            and _to_dt(dc["last_updated"]) < _stale_thr
        )
    my_dcs.sort(key=lambda x: (not x.get("is_stale", False), DO_CYCLE_ORDER.get(x["do_cycle_state"], 0)))

    # What waits for the analyst across runs (R1 / R5 of the analyst-journey review): proposed signals,
    # contradictions, ruptures, overdue recoveries, cases awaiting arbitration — and the project's milestones
    from packages.documents.services import analyst_service as _asv
    inbox = _asv.scope_signals(db, project_id, _asv.inbox(db, project_id), user.id,
                               request.query_params.get("scope", ""))
    milestones = _asv.milestones(db, project_id)

    from core.auth import get_sidebar_context_for_user
    from packages.documents.services.annotation_service import get_my_workspace_annotations
    pending_annotations = get_my_workspace_annotations(db, project_id, user.id, limit=15)
    all_users = db.query(User).filter(User.active == True).order_by(User.display_name).all()

    ctx = get_sidebar_context_for_user(db, project_id, user.id)
    if ctx.get("user_is_cdo"):
        from packages.decisions.services.cdo_queue_service import queue as _cdo_queue
        ctx["cdo_queue"] = _cdo_queue(db, project_id)
    from packages.decisions.services.case_journey_service import my_cases
    in_queue = {c["id"] for k in ("to_sign", "to_record") for c in (ctx.get("cdo_queue") or {}).get(k, [])}
    ctx.update({
        "request":              request,
        "current_user":         user,
        "data_context":         "dc",
        "my_dcs":               my_dcs,
        "notifications":        notifications,
        "user_project_role":    user_project_role,
        "total_assigned":       len(my_dcs),
        "inbox":                inbox,
        "my_cases":             [c for c in my_cases(db, project_id, user) if c["id"] not in in_queue],
        "milestones":           milestones,
        "pending_annotations":  pending_annotations,
        "all_users":            all_users,
        "is_writer":            user_project_role in ("admin", "analyst") or getattr(user, "role", "") == "admin",
    })
    return request.app.state.templates.TemplateResponse(
        request, "collaboration/my_workspace.html", ctx)


@router.post("/{project_id}/my-workspace/mark-read", response_class=JSONResponse)
def mark_notifications_read_web(
    request: Request, project_id: int, db: Session = Depends(get_db)
):
    """Marks all unread notifications as read (called from my-workspace)."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)
    from core.models import ProjectNotification
    db.query(ProjectNotification).filter(
        ProjectNotification.project_id   == project_id,
        ProjectNotification.recipient_id == user.id,
        ProjectNotification.read_at      == None,
    ).update({"read_at": utcnow()})
    db.commit()
    return JSONResponse({"ok": True})


@router.get("/{project_id}/admin-workspace", response_class=HTMLResponse)
def admin_workspace(request: Request, project_id: int, db: Session = Depends(get_db)):
    """
    Tableau de bord de l'admin projet.
    Overview of assignments, unassigned DCs, members, recent activity.
    Restricted to project admins and STRADA admins.
    """
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)

    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(404, "Project not found")

    if not is_project_admin(user, project_id, db):
        raise HTTPException(403, "Project admin required.")

    from core.models import (
        DOMActivation, ProjectMember, User,
        AuditLog,
    )
    from packages.dc_dashboard.services.state_service import get_dc_states_batch

    # All project members
    members = (
        db.query(ProjectMember)
        .filter(ProjectMember.project_id == project_id)
        .all()
    )
    member_user_ids = {m.user_id for m in members}

    # All active users (for assignment selector)
    all_users = db.query(User).filter(User.active == True).order_by(User.display_name).all()
    member_users = [u for u in all_users if u.id in member_user_ids]

    # All active DCs in the project
    activations = (
        db.query(DOMActivation)
        .filter(DOMActivation.project_id == project_id, DOMActivation.active == True)
        .all()
    )

    # Build per-analyst view
    by_analyst: dict = {}          # user_id → {user, dcs: []}
    unassigned_dcs = []

    # Batch — 3 queries instead of 3N
    _dc_ids  = [act.dom_node_id for act in activations]
    _states  = get_dc_states_batch(db, project_id=project_id, dc_anchor_ids=_dc_ids)
    _act_map = {act.dom_node_id: act for act in activations}

    # Load all assignees in a single query
    _assignee_ids = {act.assigned_to for act in activations if act.assigned_to}
    _assignees    = {}
    if _assignee_ids:
        for u in db.query(User).filter(User.id.in_(_assignee_ids)).all():
            _assignees[u.id] = u

    for dc_id, state in _states.items():
        act     = _act_map.get(dc_id)
        dc_info = {
            "dc_anchor_id":   dc_id,
            "dc_label":       state["dc_label"],
            "do_cycle_state": state["do_cycle"]["state"],
            "do_cycle_pct":   state["do_cycle"]["progress_pct"],
            "budget_state":   state["budget"]["state"],
            "roadmap_state":  state["roadmap"]["state"],
            "assigned_to":    act.assigned_to if act else None,
            "assigned_at":    act.assigned_at if act else None,
        }
        if act and act.assigned_to:
            uid = act.assigned_to
            if uid not in by_analyst:
                by_analyst[uid] = {
                    "user":    _assignees.get(uid),
                    "dcs":     [],
                    "avg_pct": 0,
                }
            by_analyst[uid]["dcs"].append(dc_info)
        else:
            unassigned_dcs.append(dc_info)

    # Compute average progress per analyst
    for uid, data in by_analyst.items():
        if data["dcs"]:
            data["avg_pct"] = round(
                sum(d["do_cycle_pct"] for d in data["dcs"]) / len(data["dcs"])
            )

    # Sort unassigned DCs by label
    # (unassigned_dcs keeps alpha sort for the analyst panel's reference)
    unassigned_dcs.sort(key=lambda x: x["dc_label"])

    # Full DOM tree in depth-first order for DC Table Horizontal Design
    from core.models import DOMNode as _DOMNodeAW
    _aw_dom_raw = (
        db.query(_DOMNodeAW)
        .filter(_DOMNodeAW.level.in_(["macro_process", "l2_capability", "l3_sub_capability"]))
        .order_by(_DOMNodeAW.sort_order)
        .all()
    )
    _aw_children: dict = {}
    _aw_macros: list = []
    for _n in _aw_dom_raw:
        if _n.level == "macro_process":
            _aw_macros.append(_n)
        else:
            _aw_children.setdefault(_n.parent_id, []).append(_n)
    _aw_full: list = []
    for _m in _aw_macros:
        _aw_full.append(_m)
        for _l1 in _aw_children.get(_m.id, []):
            _aw_full.append(_l1)
            for _l2 in _aw_children.get(_l1.id, []):
                _aw_full.append(_l2)

    # active_ids from DOMActivation (already have activations list)
    _aw_active_ids: set = {act.dom_node_id for act in activations}

    # Build l1_parent lookup for L2 nodes
    _aw_l1_of: dict = {}
    for _n in _aw_dom_raw:
        if _n.level == "l3_sub_capability":
            _aw_l1_of[_n.id] = _n.parent_id

    # Recent project activity (10 latest audit entries)
    recent_activity = (
        db.query(AuditLog)
        .filter(AuditLog.project_id == project_id)
        .order_by(AuditLog.timestamp.desc())
        .limit(10)
        .all()
    )

    # Global stats
    total_dc       = len(activations)
    total_assigned = sum(len(d["dcs"]) for d in by_analyst.values())
    coverage_pct   = round(total_assigned / total_dc * 100) if total_dc else 0

    # Stale DCs — batch query: 1 query for all last_change timestamps
    from sqlalchemy import func as _func
    from core.models import DCStateHistory
    _stale_thr_aw = utcnow() - timedelta(days=14)

    # Subquery: MAX(changed_at) per dc_anchor_id for do_cycle dimension
    _last_changes = (
        db.query(
            DCStateHistory.dc_anchor_id,
            _func.max(DCStateHistory.changed_at).label("last_change"),
        )
        .filter(
            DCStateHistory.project_id == project_id,
            DCStateHistory.dc_anchor_id.in_(_dc_ids),
            DCStateHistory.dimension == "do_cycle",
        )
        .group_by(DCStateHistory.dc_anchor_id)
        .all()
    )
    _last_change_map = {row.dc_anchor_id: row.last_change for row in _last_changes}

    # Build flat index of all dc_infos (by_analyst + unassigned)
    _all_dc_info = {
        d["dc_anchor_id"]: d
        for ad in by_analyst.values() for d in ad["dcs"]
    }
    _all_dc_info.update({d["dc_anchor_id"]: d for d in unassigned_dcs})

    stale_dcs = []
    for act in activations:
        _last_dt = _last_change_map.get(act.dom_node_id)
        if _last_dt and _last_dt < _stale_thr_aw:
            _dc_info = _all_dc_info.get(act.dom_node_id)
            if not _dc_info:
                continue
            _do = _dc_info.get("do_cycle_state", "not_started")
            if _do == "plan_transmitted":
                continue
            _assignee = _assignees.get(act.assigned_to) if act.assigned_to else None
            stale_dcs.append({
                "dc_anchor_id":   act.dom_node_id,
                "dc_label":       _dc_info.get("dc_label", act.dom_node_id),
                "do_cycle_state": _do,
                "assigned_to":    act.assigned_to,
                "assignee_name":  _assignee.display_name if _assignee else None,
                "last_change":    _last_dt.strftime("%d/%m/%Y"),
            })
    stale_dcs = stale_dcs[:10]

    from core.auth import get_sidebar_context_for_user, get_project_role
    user_project_role = get_project_role(db, user, project_id)
    ctx = get_sidebar_context_for_user(db, project_id, user.id, user=user)
    ctx.update({
        "request":         request,
        "current_user":    user,
        "data_context":    "dc",
        "members":         members,
        "member_users":    member_users,
        "all_users":       member_users,
        "by_analyst":      by_analyst,
        "unassigned_dcs":  unassigned_dcs,
        "aw_full_tree":    [
            {"dc_id": _n.id, "dc_name": _n.label_en or _n.id,
             "dc_level": _n.level, "definition": _n.definition_en or ""}
            for _n in _aw_full
        ],
        "aw_active_ids":   _aw_active_ids,
        "aw_all_dc_info":  _all_dc_info,   # dc_anchor_id → dc_info dict
        "aw_l1_of":        _aw_l1_of,      # L2 dc_id → parent L1 dc_id
        "recent_activity": recent_activity,
        "stale_dcs":       stale_dcs,
        "backlog":         _backlog(db, project_id),
        **_setup(db, project_id),
        "user_project_role": user_project_role,
        "is_writer":       user_project_role in ("admin", "analyst") or getattr(user, "role", "") == "admin",
        "stats": {
            "total_dc":       total_dc,
            "total_assigned": total_assigned,
            "unassigned":     len(unassigned_dcs),
            "coverage_pct":   coverage_pct,
            "analysts":       len(by_analyst),
            "stale":          len(stale_dcs),
        },
    })
    return request.app.state.templates.TemplateResponse(
        request, "collaboration/admin_workspace.html", ctx)




def _setup(db, project_id: int) -> dict:
    """Checklist, intake health, holder proposals and the capability tree of the bulk assignment (PA-R1/2/3/8)."""
    from core.models import DOMActivation, DOMNode
    from packages.projects.services import setup_service as svc
    held = dict(db.query(DOMActivation.dom_node_id, DOMActivation.assigned_to)
                .filter(DOMActivation.project_id == project_id, DOMActivation.active == True).all())  # noqa: E712
    nodes = {n.id: n for n in db.query(DOMNode).all()}

    def up(i, level):
        while i in nodes and nodes[i].level != level:
            i = nodes[i].parent_id
        return i if i in nodes else None
    groups: dict = {}
    for dc in held:
        for level in ("macro_process", "l2_capability"):
            g = up(dc, level)
            if g:
                groups.setdefault(g, {"id": g, "label": nodes[g].label_en, "level": level, "dcs": []})["dcs"].append(dc)
    return {"checklist": svc.checklist(db, project_id), "intake": svc.intake_health(db, project_id),
            "holder_proposals": svc.holder_proposals(db, project_id), "bulk_held": held,
            "bulk_groups": sorted(groups.values(), key=lambda g: g["id"])}


def _backlog(db, project_id: int) -> list:
    """V75-9: signals waiting for arbitration per DC holder (Admin Workspace)."""
    from packages.documents.services.analyst_service import backlog_by_holder
    return backlog_by_holder(db, project_id)
