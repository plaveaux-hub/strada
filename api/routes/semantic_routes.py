"""
api/routes/semantic_routes.py — the Semantic Engineer's journey (REVIEW-semantic-engineer-journey-2026-12-14):
vocabulary work, governed calibration thresholds, unrecognised-terms lexicon, relations proposed from definitions.

Writes are under segments the route guard opens to semantic engineers (``calibration``, ``lexicon``, ``vocab``),
and to analysts and admins as for any project write.
"""
from __future__ import annotations

import logging
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from core.auth import ALIGNMENT_ROLES, get_current_user, get_project_role, get_sidebar_context_for_user
from core.database import get_db
from core.models import Project

logger = logging.getLogger("strada.semantic")
router = APIRouter(prefix="/projects/{project_id}", tags=["semantic"])


def _ctx(request: Request, db: Session, project_id: int):
    user = get_current_user(request, db)
    if not user:
        return None, None, RedirectResponse("/login", status_code=303)
    project = db.get(Project, project_id)
    if project is None:
        return None, None, HTMLResponse("Not found", status_code=404)
    role = get_project_role(db, user, project_id)
    if role is None:
        return None, None, HTMLResponse("Access to this project is not authorised.", status_code=403)
    ctx = get_sidebar_context_for_user(db, project_id, user.id, user=user)
    ctx.update({"request": request, "current_user": user, "project": project, "data_context": "ev",
                "can_align": role in ALIGNMENT_ROLES or getattr(user, "role", "") == "admin",
                "error": request.query_params.get("error"), "notice": request.query_params.get("notice")})
    return user, ctx, None


def _back(project_id: int, path: str, error: Optional[str] = None, notice: Optional[str] = None):
    url = f"/projects/{project_id}/{path}"
    if error:
        url += ("&" if "?" in url else "?") + f"error={quote(error)}"
    elif notice:
        url += ("&" if "?" in url else "?") + f"notice={quote(notice)}"
    return RedirectResponse(url, status_code=303)


# ── S4 / S5 / S10: vocabulary work ───────────────────────────────────────────

@router.get("/vocabulary-work", response_class=HTMLResponse)
def vocabulary_work(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    from packages.documents.services import semantic_service as svc
    h = svc.health(db, project_id)
    from packages.readiness.services import proposal_exchange_service as pex, reference_proposal_service as rps
    ctx.update({"W": svc.work(db, project_id), "H": h, "milestones": svc.milestones(db, project_id, h),
                "ref_proposals": rps.listing(db, project_id=project_id), "ref_evidence": rps.field_evidence(db),
                "ref_shared": pex.shared_elsewhere(db, project_id), "is_engineer": pex.is_engineer(db, user, project_id),
                "ref_stages": {p.id: pex.stage(p) for p in rps.proposals(db, project_id=project_id)},
                "proposals": svc.proposed_relations(db, project_id) if request.query_params.get("propose") else None})
    return request.app.state.templates.TemplateResponse(request, "semantic/work.html", ctx)


@router.post("/vocab/relations/accept")
async def accept_relation(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    from packages.documents.services import semantic_service as svc
    form = await request.form()
    try:
        added = svc.accept_relation(db, source_id=int(form.get("source_id") or 0),
                                    target_id=int(form.get("target_id") or 0),
                                    relation_type=str(form.get("relation_type") or "related_to"), user_id=user.id)
    except ValueError as e:
        return _back(project_id, "vocabulary-work?propose=1", error=str(e))
    return _back(project_id, "vocabulary-work?propose=1",
                 notice="Relation recorded." if added else "This relation already exists.")


# ── S8: governed calibration thresholds ──────────────────────────────────────

@router.get("/calibration", response_class=HTMLResponse)
def calibration_page(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    from packages.decisions.services.signal_calibration_service import get_calibration_report
    from packages.documents.services import semantic_service as svc
    try:
        report = get_calibration_report(db, project_id, days_back=365).to_dict()
    except Exception as exc:  # noqa: BLE001 — the page still shows the thresholds and the sample
        logger.warning("calibration report failed for project %s: %s", project_id, exc)
        report = {"buckets": {}}
    ctx.update({"thresholds": svc.thresholds(db), "sample": svc.calibration_sample(db, project_id),
                "report": report, "history": svc.threshold_history(db),
                "MIN_DECIDED": svc.MIN_DECIDED, "MIN_REJECTED": svc.MIN_REJECTED})
    return request.app.state.templates.TemplateResponse(request, "semantic/calibration.html", ctx)


@router.post("/calibration/thresholds")
async def change_threshold(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    from packages.documents.services import semantic_service as svc
    form = await request.form()
    try:
        r = svc.change_threshold(db, project_id, key=str(form.get("key") or ""), value=form.get("value"),
                                 reason=str(form.get("reason") or ""), user=user)
    except ValueError as e:
        db.rollback()
        return _back(project_id, "calibration", error=str(e))
    return _back(project_id, "calibration", notice=f"{r['key']}: {r['before']} → {r['after']}")


# ── S9: unrecognised terms ───────────────────────────────────────────────────

@router.get("/lexicon", response_class=HTMLResponse)
def lexicon_page(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    from packages.documents.services import semantic_service as svc
    ctx.update({"terms": svc.unrecognised_terms(db, project_id)})
    return request.app.state.templates.TemplateResponse(request, "semantic/lexicon.html", ctx)


@router.post("/lexicon/promote")
async def promote_term(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    from packages.documents.services import semantic_service as svc
    form = await request.form()
    try:
        t = svc.promote(db, project_id, term=str(form.get("term") or ""), kind=str(form.get("kind") or ""),
                        user_id=user.id)
    except ValueError as e:
        db.rollback()
        return _back(project_id, "lexicon", error=str(e))
    return _back(project_id, "lexicon", notice=f"“{t.term}” is now a draft glossary term.")
