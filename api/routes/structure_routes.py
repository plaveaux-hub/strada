"""
api/routes/structure_routes.py — Partial structure (F-07): dummy CC / BP and on-the-fly
reassignment of BT–CC, CC–BP and BP–DC links. HTML page and form posts.
"""
from __future__ import annotations

import logging
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from core.auth import get_current_user, get_project_role, get_sidebar_context_for_user, log_action
from core.database import get_db
from core.models import COMMITMENT_LEVELS, IMPACT_VALUES, Project, ProjectNode

logger = logging.getLogger("strada.structure")
router = APIRouter(prefix="/projects/{project_id}/structure", tags=["structure"])


def _ctx(request: Request, db: Session, project_id: int):
    user = get_current_user(request, db)
    if not user:
        return None, None, RedirectResponse("/login", status_code=303)
    if db.get(Project, project_id) is None:
        return None, None, HTMLResponse("Not found", status_code=404)
    ctx = get_sidebar_context_for_user(db, project_id, user.id, user=user)
    role = get_project_role(db, user, project_id)
    ctx.update({"request": request, "current_user": user, "data_context": "bt",
                "can_write": role in ("admin", "analyst") or getattr(user, "role", "") == "admin",
                "error": request.query_params.get("error"), "notice": request.query_params.get("notice"),
                "IMPACT_VALUES": IMPACT_VALUES, "COMMITMENT_LEVELS": [c for c in COMMITMENT_LEVELS if c != "na"]})
    return user, ctx, None


def _back(project_id: int, back: Optional[str], error: Optional[str] = None, notice: Optional[str] = None):
    base = f"/projects/{project_id}/"
    url = back if back and back.startswith(base) and "//" not in back[len(base):] else f"/projects/{project_id}/structure"
    sep = "&" if "?" in url else "?"
    if error:
        url += f"{sep}error={quote(error)}"
    elif notice:
        url += f"{sep}notice={quote(notice)}"
    return RedirectResponse(url, status_code=303)


@router.get("", response_class=HTMLResponse)
def structure_home(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    from api.routes.matrix import _get_dom_targets
    from packages.matrices.services import structure_service as svc
    ov = svc.overview(db, project_id)
    parents = (db.query(ProjectNode)
               .filter(ProjectNode.project_id == project_id,
                       ProjectNode.level.in_((svc.BT, svc.CC)), ProjectNode.is_dummy.is_(False))
               .order_by(ProjectNode.level, ProjectNode.sort_order, ProjectNode.name).all())
    dummy_choices = {str(d["node"].id): d for d in ov["dummies"]}
    ctx.update({"ov": ov, "parents": parents, "dc_options": _get_dom_targets(db, project_id),
                "dummy_choices": dummy_choices, "preselect": request.query_params.get("parent", ""),
                "moves": svc.move_history(db, project_id, limit=20)})
    return request.app.state.templates.TemplateResponse(request, "structure/index.html", ctx)


@router.get("/dc-bp", response_class=HTMLResponse)
def structure_dc_bp(request: Request, project_id: int, db: Session = Depends(get_db)):
    """Reverse navigation: for each DC, the business processes that rely on it."""
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    from packages.matrices.services import structure_service as svc
    ctx.update({"usage": svc.dc_bp_usage(db, project_id), "data_context": "dc"})
    return request.app.state.templates.TemplateResponse(request, "structure/dc_bp.html", ctx)


@router.post("/attach")
async def structure_attach(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    form = await request.form()
    back = form.get("back")
    if not ctx["can_write"]:
        return _back(project_id, back, "Read-only access.")
    from packages.matrices.services import structure_service as svc
    try:
        r = svc.attach_dc(db, project_id, dc_id=form.get("dc_id"), parent_id=form.get("parent_id"),
                          impact=form.get("impact") or None, target_level=form.get("target_level") or None,
                          dummy_cc_id=form.get("dummy_cc_id") or None, dummy_bp_id=form.get("dummy_bp_id") or None,
                          cc_name=form.get("cc_name"), bp_name=form.get("bp_name"), user_id=user.id)
    except ValueError as e:
        db.rollback()
        return _back(project_id, back, str(e))
    log_action(db, user, "created", f"Attached {form.get('dc_id')} through '{r['bp'].name}'",
               entity_type="node", entity_id=str(r["bp"].id), project_id=project_id)
    db.commit()
    return _back(project_id, back, notice=f"Attached through {r['bp'].name}")


@router.post("/edges/{edge_id}/move")
async def structure_move(request: Request, project_id: int, edge_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    form = await request.form()
    back = form.get("back")
    if not ctx["can_write"]:
        return _back(project_id, back, "Read-only access.")
    from packages.matrices.services import structure_service as svc
    try:
        r = svc.move_edge(db, project_id, edge_id, end=form.get("end", ""), to_id=form.get("to_id"),
                          why=form.get("why", ""), mode=form.get("mode") or "move",
                          merge=form.get("merge") == "1", user_id=user.id)
    except ValueError as e:
        db.rollback()
        return _back(project_id, back, str(e))
    log_action(db, user, "updated", f"Link {r['mode']}d: {form.get('why', '').strip()}",
               entity_type="edge", entity_id=str(r["edge"].id), project_id=project_id)
    db.commit()
    return _back(project_id, back, notice="Link moved: confirm its scores")


@router.post("/edges/{edge_id}/confirm")
async def structure_confirm(request: Request, project_id: int, edge_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    form = await request.form()
    back = form.get("back")
    if not ctx["can_write"]:
        return _back(project_id, back, "Read-only access.")
    from packages.matrices.services import structure_service as svc
    try:
        svc.confirm_scores(db, project_id, edge_id)
    except ValueError as e:
        db.rollback()
        return _back(project_id, back, str(e))
    db.commit()
    return _back(project_id, back)


@router.post("/dummies/{node_id}/promote")
async def structure_promote(request: Request, project_id: int, node_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    form = await request.form()
    back = form.get("back")
    if not ctx["can_write"]:
        return _back(project_id, back, "Read-only access.")
    from packages.matrices.services import structure_service as svc
    try:
        n = svc.promote(db, project_id, node_id, name=form.get("name"))
    except ValueError as e:
        db.rollback()
        return _back(project_id, back, str(e))
    log_action(db, user, "updated", f"Dummy promoted to a real element: '{n.name}'",
               entity_type="node", entity_id=str(n.id), project_id=project_id)
    db.commit()
    return _back(project_id, back)


@router.post("/dummies/{node_id}/dissolve")
async def structure_dissolve(request: Request, project_id: int, node_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    form = await request.form()
    back = form.get("back")
    if not ctx["can_write"]:
        return _back(project_id, back, "Read-only access.")
    from packages.matrices.services import structure_service as svc
    try:
        name = svc.dissolve(db, project_id, node_id)
    except ValueError as e:
        db.rollback()
        return _back(project_id, back, str(e))
    log_action(db, user, "deleted", f"Dummy '{name}' dissolved", entity_type="node",
               entity_id=str(node_id), project_id=project_id)
    db.commit()
    if back and "/nodes/" in back and back.rstrip("/").endswith(f"/{node_id}"):
        back = None     # the node page is gone
    return _back(project_id, back)


@router.post("/dummies/{node_id}/split")
async def structure_split(request: Request, project_id: int, node_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    form = await request.form()
    back = form.get("back")
    if not ctx["can_write"]:
        return _back(project_id, back, "Read-only access.")
    from packages.matrices.services import structure_service as svc
    assignments = [(k[3:], form.get(k), form.get("mode_" + k[3:]) or "move")
                   for k in form.keys() if k.startswith("to_") and k[3:].isdigit()]
    try:
        n = svc.split_dummy(db, project_id, node_id, assignments, why=form.get("why", ""), user_id=user.id)
    except ValueError as e:
        db.rollback()
        return _back(project_id, back, str(e))
    if n:
        log_action(db, user, "updated", f"Dummy split: {n} link(s) moved", entity_type="node",
                   entity_id=str(node_id), project_id=project_id)
    db.commit()
    return _back(project_id, back, notice=f"{n} link(s) moved: confirm their scores" if n else None)
