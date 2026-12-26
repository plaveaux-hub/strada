from fastapi import HTTPException
from fastapi.responses import JSONResponse as _JRE, Response as FastAPIResponse

from fastapi import Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from sqlalchemy.orm import Session

from core.database import get_db
from core.dc_tree import get_dc_anchor_tree
from core.models import (
    Project, User,
)
from core.auth import (
    get_current_user, get_project_role, is_project_admin,
    get_unread_notification_count,
)

from api.routes.projects_pkg._shared import router, logger

@router.get("/{project_id}/sdri", response_class=HTMLResponse)
def sdri_dashboard(request: Request, project_id: int, db: Session = Depends(get_db)):
    """Strategic Data Risk Index — 3-tab dashboard (Score / Alerts / History)."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(404, "Project not found")

    from core.auth import get_sidebar_context_for_user
    from packages.dc_dashboard.services.state_service import take_sdri_snapshot
    # Auto-snapshot on page load — skips if one already exists today
    try:
        snap = take_sdri_snapshot(db, project_id=project_id)
        db.commit()
    except Exception as _e:
        logger.warning("sdri_dashboard: auto-snapshot failed for project %d (non-blocking): %s", project_id, _e)

    ctx = get_sidebar_context_for_user(db, project_id, user.id)
    ctx.update({
        "request":      request,
        "current_user": user,
        "data_context": "dc",
    })
    ctx["dc_tree"] = get_dc_anchor_tree(db, project_id=project_id)
    return request.app.state.templates.TemplateResponse(request, "projects/sdri.html", ctx)

@router.get("/{project_id}/excom", response_class=HTMLResponse)
def excom_dashboard(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """EXCOM Dashboard — 4 views: BT Alignment, Roadmap Exposure, Budget/Risk, Tensions."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    project = db.query(Project).filter(
        Project.id == project_id, Project.tenant_id == "default"
    ).first()
    if not project:
        return RedirectResponse(url="/projects", status_code=303)

    from packages.excom.services.excom_service import get_excom_payload
    from packages.excom.services.excom_service import get_roadmap_exposure_full
    from core.models import ProjectNode

    has_in_progress = db.query(ProjectNode).filter(
        ProjectNode.project_id == project_id,
        ProjectNode.roadmap_status == "In Progress",
    ).count() > 0

    payload = get_excom_payload(db, project_id=project_id)

    # v0.45 — FR-02: Executive summary
    from packages.excom.services.executive_summary_service import get_executive_summary
    try:
        executive_summary = get_executive_summary(db, project_id=project_id)
    except Exception as _es_err:
        logger.warning("executive_summary failed for project %d: %s", project_id, _es_err)
        executive_summary = None

    _upr = get_project_role(db, user, project_id)
    from core.auth import get_sidebar_context_for_user
    ctx = get_sidebar_context_for_user(db, project_id, user.id, user=user)
    ctx.update({
        "request":           request,
        "current_user":      user,
        "user":              user,
        "project":           project,
        "data_context":      "dash",
        "bt_alignment":      payload["bt_alignment"],
        "roadmap_exposure":  payload["roadmap_exposure"],
        "roadmap_exposure_full": get_roadmap_exposure_full(db, project_id=project_id),
        "budget_risk":       payload["budget_risk"],
        "tensions_excom":    payload["tensions_excom"],
        "sdri_trend":        payload["sdri_trend"],
        "sdri_current":      payload["sdri_current"],
        "sdri_delta":        payload["sdri_delta"],
        "temporal":          payload.get("temporal", {}),
        "has_in_progress":   has_in_progress,
        "user_project_role": _upr,
        "is_writer":         _upr in ("admin", "analyst") or getattr(user, "role", "") == "admin",
        "all_users":         db.query(User).filter(User.active == True).order_by(User.display_name).all(),
        "executive_summary": executive_summary,
        "strong_signals":    payload.get("strong_signals", []),
        "re_portfolio":      payload.get("re_portfolio", {}),
        "readiness_excom":   payload.get("readiness", {}),
    })
    dc_tree = get_dc_anchor_tree(db, project_id=project_id)
    # Build COMPLETE dc_id → macro/l1 lookup from ALL DOMNodes (not just active ones).
    # budget_risk and roadmap_exposure may reference L3 sub-capability nodes
    # that are activated via drill_down — these must also map to a macro group.
    from core.models import DOMNode as _DOMNode
    all_dom_nodes = {n.id: n for n in db.query(_DOMNode).all()}

    ex_dc_to_macro: dict = {}
    ex_dc_to_macro_id: dict = {}   # dc_id -> macro DOMNode.id (for openDomInfo)
    ex_dc_to_l1: dict = {}

    def _resolve_macro(node_id: str) -> tuple[str, str, str]:
        """Walk up the DOMNode tree to find macro label, L1 id, and macro node id."""
        node = all_dom_nodes.get(node_id)
        if not node:
            return ("", node_id, "")
        if node.level == "l2_capability":
            # L1 in display hierarchy — get macro from parent
            parent = all_dom_nodes.get(node.parent_id)
            macro_label = parent.label_en.replace("Data ", "").upper() if parent else ""
            macro_id    = parent.id if parent else ""
            return (macro_label, node_id, macro_id)
        elif node.level == "l3_sub_capability":
            # L2 in display hierarchy — parent is l2_capability (L1)
            parent = all_dom_nodes.get(node.parent_id)
            if parent:
                grandparent = all_dom_nodes.get(parent.parent_id)
                macro_label = grandparent.label_en.replace("Data ", "").upper() if grandparent else ""
                macro_id    = grandparent.id if grandparent else ""
                return (macro_label, parent.id, macro_id)
            return ("", node_id, "")
        elif node.level == "macro_process":
            return (node.label_en.replace("Data ", "").upper(), node_id, node.id)
        return ("", node_id, "")

    for node_id in all_dom_nodes:
        macro_label, l1_id, macro_id = _resolve_macro(node_id)
        if macro_label:
            ex_dc_to_macro[node_id]    = macro_label
            ex_dc_to_macro_id[node_id] = macro_id
            ex_dc_to_l1[node_id]       = l1_id

    # Build sort keys from dc_tree (active DCs in DOM hierarchy order)
    _ex_sort_key: dict = {}
    for m_idx, _m in enumerate(dc_tree):
        for l1_idx, _l1 in enumerate(_m.get("l1s", [])):
            _ex_sort_key[_l1["id"]] = (m_idx, l1_idx, 0)
            for l2_idx, _l2 in enumerate(_l1.get("l2s", [])):
                _ex_sort_key[_l2["id"]] = (m_idx, l1_idx, l2_idx + 1)

    # Re-sort roadmap_exposure by DOM hierarchy
    re_list = ctx.get("roadmap_exposure") or []
    if re_list:
        re_list.sort(key=lambda d: _ex_sort_key.get(d["dc_id"], (999, 999, 999)))

    # ORG-05: build native label map for excom DC Native toggle
    from core.dc_tree import _build_native_label_map
    try:
        ex_native_labels = _build_native_label_map(db, project_id)
    except Exception as _e:
        logger.warning("analytics: _build_native_label_map failed project=%s: %s", project_id, _e)
        ex_native_labels = {}

    ctx["dc_tree"]           = dc_tree
    ctx["ex_dc_to_macro"]    = ex_dc_to_macro
    ctx["ex_dc_to_macro_id"] = ex_dc_to_macro_id
    ctx["ex_dc_to_l1"]       = ex_dc_to_l1
    ctx["ex_native_labels"]  = ex_native_labels
    return request.app.state.templates.TemplateResponse(request, "excom/dashboard.html", ctx)


@router.get("/{project_id}/excom/export/pdf")
def excom_export_pdf(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    # F-15 — verify role for export
    _upr_e = get_project_role(db, user, project_id)
    if _upr_e not in ("admin", "analyst") and getattr(user, "role", "") != "admin":
        return _JRE({"error": "Forbidden — analyst or admin role required"}, status_code=403)

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        return RedirectResponse(url="/projects", status_code=303)

    from packages.excom.services.excom_service import get_excom_payload
    from packages.excom.services.pdf_service import generate_excom_pdf

    payload = get_excom_payload(db, project_id=project_id)
    pdf_bytes = generate_excom_pdf(payload)

    safe_name = "".join(c if c.isalnum() or c in "-_ " else "_"
                        for c in project.name).strip()[:40]

    return FastAPIResponse(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition":
                f'attachment; filename="STRADA_EXCOM_{safe_name}.pdf"',
        },
    )


@router.get("/{project_id}/excom/export/pptx")
def excom_export_pptx(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """Download EXCOM dashboard as PowerPoint (PPTX)."""
    from fastapi.responses import Response as FastAPIResponse
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    # F-15 — verify role for export
    _upr_e = get_project_role(db, user, project_id)
    if _upr_e not in ("admin", "analyst") and getattr(user, "role", "") != "admin":
        return _JRE({"error": "Forbidden — analyst or admin role required"}, status_code=403)

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        return RedirectResponse(url="/projects", status_code=303)

    from packages.excom.services.excom_service import get_excom_payload
    from packages.excom.services.pptx_service import generate_excom_pptx

    payload = get_excom_payload(db, project_id=project_id)
    pptx_bytes = generate_excom_pptx(payload)

    safe_name = "".join(c if c.isalnum() or c in "-_ " else "_"
                        for c in project.name).strip()[:40]

    return FastAPIResponse(
        content=pptx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
        headers={
            "Content-Disposition":
                f'attachment; filename="STRADA_EXCOM_{safe_name}.pptx"',
        },
    )



# ── RE Staging web routes + connector API (v0.35 — m041) ─────────────────────

@router.get("/{project_id}/import/re/review", response_class=HTMLResponse)
def re_staging_review(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """RE staging review page for analysts."""
    user    = get_current_user(request, db)
    project = db.get(Project, project_id)
    if not project:
        return HTMLResponse("Not found", status_code=404)

    is_admin = is_project_admin(user, project_id, db)

    from core.auth import get_sidebar_context_for_user
    ctx = get_sidebar_context_for_user(db, project_id, user.id)
    ctx.update({
        "request":      request,
        "project":      project,
        "current_user": user,
        "is_admin":     is_admin,
        "threshold":    project.re_relevance_threshold or 0.5,
        "unread_count": get_unread_notification_count(db, user.id),
        "all_users":    db.query(User).filter(User.active == True).order_by(User.display_name).all(),
    })
    return request.app.state.templates.TemplateResponse(request, "import/re_staging_review.html", ctx)


@router.get("/{project_id}/import/re/dashboard", response_class=HTMLResponse)
def re_staging_dashboard(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """Admin-only: staging progress dashboard by analyst."""
    user    = get_current_user(request, db)
    project = db.get(Project, project_id)
    if not project:
        return HTMLResponse("Not found", status_code=404)

    if not is_project_admin(user, project_id, db):
        return HTMLResponse("Forbidden — project admin required", status_code=403)

    from packages.import_wizard.services import re_staging_service
    summary = re_staging_service.dashboard_summary(db, project_id=project_id)

    from core.auth import get_sidebar_context_for_user
    ctx = get_sidebar_context_for_user(db, project_id, user.id)
    ctx.update({
        "request":   request,
        "project":   project,
        "current_user": user,
        "summary":   summary,
    })
    return request.app.state.templates.TemplateResponse(request, "import/re_staging_dashboard.html", ctx)


@router.get("/{project_id}/import/re/dispatch-rules", response_class=HTMLResponse)
def re_dispatch_rules_page(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """Admin: configure dispatch rules for RE staging."""
    user    = get_current_user(request, db)
    project = db.get(Project, project_id)
    if not project:
        return HTMLResponse("Not found", status_code=404)

    if not is_project_admin(user, project_id, db):
        return HTMLResponse("Forbidden — project admin required", status_code=403)

    from core.models import ProjectMember
    members = (
        db.query(ProjectMember)
        .filter(ProjectMember.project_id == project_id)
        .all()
    )
    from core.auth import get_sidebar_context_for_user
    ctx = get_sidebar_context_for_user(db, project_id, user.id)
    ctx.update({
        "request":  request,
        "project":  project,
        "current_user": user,
        "members":  members,
    })
    return request.app.state.templates.TemplateResponse(request, "import/re_dispatch_rules.html", ctx)


@router.patch("/{project_id}/settings/connectors", response_class=JSONResponse)
async def save_connector_settings(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """Save RE connector settings. Requires project admin or app admin."""
    user    = get_current_user(request, db)
    project = db.get(Project, project_id)
    if not project:
        return JSONResponse({"error": {"code": "NOT_FOUND"}}, status_code=404)

    if not is_project_admin(user, project_id, db):
        return JSONResponse({"error": {"code": "FORBIDDEN", "message": "Project admin required"}}, status_code=403)

    body = await request.json()
    allowed = {
        "re_relevance_threshold", "jira_url", "jira_token",
        "jira_project_key", "servicenow_url", "servicenow_token",
    }
    for key, val in body.items():
        if key in allowed:
            setattr(project, key, val)
    db.commit()
    return {"data": {"saved": True}}
