"""
api/routes/readiness_routes.py — DC readiness and accepted risk (F-06). HTML pages and form posts.

Fixed segments (profiles, acceptances) are declared before /dc/{dc_id}.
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
from core.models import PROFILE_MIN_LEVELS, READINESS_LEVELS, RISK_NATURES, Project
from core.ai_json import safe_json_field

logger = logging.getLogger("strada.readiness")
router = APIRouter(prefix="/projects/{project_id}/readiness", tags=["readiness"])
CLOSED_CASES = ("closed", "abandoned")


def _ctx(request: Request, db: Session, project_id: int):
    user = get_current_user(request, db)
    if not user:
        return None, None, RedirectResponse("/login", status_code=303)
    if db.get(Project, project_id) is None:
        return None, None, HTMLResponse("Not found", status_code=404)
    ctx = get_sidebar_context_for_user(db, project_id, user.id, user=user)
    role = get_project_role(db, user, project_id)
    ctx.update({"request": request, "current_user": user, "data_context": "dc",
                "can_write": role in ("admin", "analyst") or getattr(user, "role", "") == "admin",
                "error": request.query_params.get("error"), "notice": request.query_params.get("notice"),
                "PPSD": ("people", "process", "system", "data"), "READINESS_LEVELS": READINESS_LEVELS,
                "PROFILE_MIN_LEVELS": PROFILE_MIN_LEVELS, "RISK_NATURES": RISK_NATURES})
    return user, ctx, None


def _back(project_id: int, path: str, error: Optional[str] = None, notice: Optional[str] = None):
    url = f"/projects/{project_id}/readiness{path}"
    if error:
        url += f"?error={quote(error)}"
    elif notice:
        url += f"?notice={quote(notice)}"
    return RedirectResponse(url, status_code=303)


@router.get("", response_class=HTMLResponse)
def readiness_home(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    from packages.readiness.services import readiness_service as svc
    res = svc.compute(db, project_id)
    order = {"uncovered": 0, "accepted": 1, "ready": 2, "no_requirement": 3, "natives": 4}
    rows = sorted(res["dcs"].values(), key=lambda r: (order[r["status"]], -svc.RANK.get(r["required"] or "absent", 0), r["dc"]))
    status = request.query_params.get("status", "")
    if status in order:
        rows = [r for r in rows if r["status"] == status]
    ctx.update({"res": res, "rows": rows, "status_filter": status, "RANK": svc.RANK})
    return request.app.state.templates.TemplateResponse(request, "readiness/index.html", ctx)


@router.get("/profiles", response_class=HTMLResponse)
def readiness_profiles(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    from core.models import ReadinessProfile
    from core.taxonomy_prerequisites import default_readiness_profiles
    from packages.readiness.services import readiness_service as svc
    res = svc.compute(db, project_id)
    rows = (db.query(ReadinessProfile).filter(ReadinessProfile.project_id == project_id)
            .order_by(ReadinessProfile.dc_anchor_id, ReadinessProfile.level).all())
    ctx.update({"rows": rows, "labels": res["labels"], "dc_choices": sorted((r for r in res["dcs"].values() if not r["native"]), key=lambda r: r["dc"]),
                "n_taxonomy": len(default_readiness_profiles()), "preselect": request.query_params.get("dc", "")})
    return request.app.state.templates.TemplateResponse(request, "readiness/profiles.html", ctx)


@router.post("/profiles")
async def readiness_profile_save(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    if not ctx["can_write"]:
        return _back(project_id, "/profiles", "Read-only access.")
    form = await request.form()
    from packages.readiness.services import readiness_service as svc
    try:
        row = svc.save_profile(db, project_id, dc_id=form.get("dc_id"), level=form.get("level", ""),
                               mins={d: form.get(f"min_{d}") for d in svc.PPSD}, why=form.get("why", ""),
                               user_id=user.id)
    except ValueError as e:
        db.rollback()
        return _back(project_id, "/profiles", str(e))
    log_action(db, user, "updated", f"Readiness profile {row.dc_anchor_id} / {row.level}: {row.why}",
               entity_type="readiness_profile", entity_id=row.dc_anchor_id, project_id=project_id)
    db.commit()
    return _back(project_id, "/profiles")


@router.post("/profiles/{profile_id}/delete")
async def readiness_profile_delete(request: Request, project_id: int, profile_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    if not ctx["can_write"]:
        return _back(project_id, "/profiles", "Read-only access.")
    from packages.readiness.services import readiness_service as svc
    try:
        svc.delete_profile(db, project_id, profile_id)
    except ValueError as e:
        db.rollback()
        return _back(project_id, "/profiles", str(e))
    db.commit()
    return _back(project_id, "/profiles")


@router.post("/acceptances")
async def readiness_accept(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    form = await request.form()
    dc_id = form.get("dc_id", "")
    path = f"/dc/{quote(dc_id)}"
    if not ctx["can_write"]:
        return _back(project_id, path, "Read-only access.")
    if form.get("acknowledged") != "1":
        return _back(project_id, path, "Confirm that you have read what the acceptance covers and exposes.")
    from packages.readiness.services import readiness_service as svc
    try:
        acc = svc.accept_risk(db, project_id, dc_id=dc_id, statement=form.get("statement", ""),
                              nature=form.get("nature", ""), accepted_by=form.get("accepted_by"),
                              owner=form.get("owner") or None, valid_until=form.get("valid_until"),
                              accepted_on=form.get("accepted_on") or None,
                              compensating_measures=form.get("compensating_measures"),
                              evidence_document_id=form.get("evidence_document_id") or None,
                              covers_inherited=form.get("covers_inherited") == "1",
                              decision_case_id=form.get("decision_case_id") or None, user_id=user.id)
    except ValueError as e:
        db.rollback()
        return _back(project_id, path, str(e))
    log_action(db, user, "created", f"Risk accepted on {dc_id} ({acc.nature}) until {acc.valid_until}",
               entity_type="risk_acceptance", entity_id=dc_id, project_id=project_id)
    db.commit()
    return _back(project_id, path, notice="Acceptance recorded")


@router.post("/acceptances/{acceptance_id}/withdraw")
async def readiness_withdraw(request: Request, project_id: int, acceptance_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    form = await request.form()
    path = f"/dc/{quote(form.get('dc_id', ''))}"
    if not ctx["can_write"]:
        return _back(project_id, path, "Read-only access.")
    from packages.readiness.services import readiness_service as svc
    try:
        acc = svc.withdraw(db, project_id, acceptance_id, form.get("reason", ""))
    except ValueError as e:
        db.rollback()
        return _back(project_id, path, str(e))
    log_action(db, user, "updated", f"Risk acceptance on {acc.dc_anchor_id} withdrawn: {acc.withdraw_reason}",
               entity_type="risk_acceptance", entity_id=acc.dc_anchor_id, project_id=project_id)
    db.commit()
    return _back(project_id, path)


@router.get("/dsm", response_class=HTMLResponse)
def readiness_dsm(request: Request, project_id: int, db: Session = Depends(get_db)):
    """DC-DC relations by layer, as a Design Structure Matrix."""
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    from core.models import DOMNode
    from packages.readiness.services import relations_service as rel
    rels = rel.effective(db, project_id)
    chosen = tuple(l for l in (request.query_params.get("layers") or "").split(",") if l in rel.LAYER_ORDER) \
        or ("precedence", "flow", "governance")
    dom = (db.query(DOMNode).filter(DOMNode.level.in_(("l2_capability", "l3_sub_capability")))
           .order_by(DOMNode.sort_order, DOMNode.id).all())
    labels = {n.id: n.label_en for n in dom}
    from core.models import DCRelationRefinement
    refinements = (db.query(DCRelationRefinement).filter(DCRelationRefinement.project_id == project_id)
                   .order_by(DCRelationRefinement.id.desc()).all())
    ctx.update({"m": rel.dsm(rels, labels, chosen), "chosen": chosen, "LAYER_ORDER": rel.LAYER_ORDER,
                "LAYERS": rel.LAYERS, "cycles": rel.precedence_cycles(rels), "dom": dom, "labels": labels,
                "refinements": refinements, "n_rels": len(rels),
                "n_by_layer": {l: sum(1 for r in rels if r["layer"] == l) for l in rel.LAYER_ORDER}})
    return request.app.state.templates.TemplateResponse(request, "readiness/dsm.html", ctx)


@router.post("/relations")
async def readiness_relation_save(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    if not ctx["can_write"]:
        return _back(project_id, "/dsm", "Read-only access.")
    form = await request.form()
    from packages.readiness.services import relations_service as rel
    try:
        row = rel.save_refinement(db, project_id, source=form.get("source", ""), target=form.get("target", ""),
                                  relation_type=form.get("relation_type", ""), action=form.get("action", "add"),
                                  why=form.get("why", ""), weight=form.get("weight") or None,
                                  for_level=form.get("for_level"), min_source_level=form.get("min_source_level"),
                                  user_id=user.id)
    except ValueError as e:
        db.rollback()
        return _back(project_id, "/dsm", str(e))
    log_action(db, user, "updated", f"DC relation {row.action}: {row.source_dc_id} {row.relation_type} "
               f"{row.target_dc_id} ({row.why})", entity_type="dc_relation", entity_id=row.source_dc_id,
               project_id=project_id)
    db.commit()
    return _back(project_id, "/dsm")


@router.post("/relations/{refinement_id}/delete")
async def readiness_relation_delete(request: Request, project_id: int, refinement_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    if not ctx["can_write"]:
        return _back(project_id, "/dsm", "Read-only access.")
    from packages.readiness.services import relations_service as rel
    try:
        rel.delete_refinement(db, project_id, refinement_id)
    except ValueError as e:
        db.rollback()
        return _back(project_id, "/dsm", str(e))
    db.commit()
    return _back(project_id, "/dsm")


@router.get("/dc/{dc_id}", response_class=HTMLResponse)
def readiness_dc(request: Request, project_id: int, dc_id: str, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    from core.models import DecisionCase, ProjectDocument, Stakeholder
    from packages.readiness.services import readiness_service as svc
    res = svc.compute(db, project_id)
    r = res["dcs"].get(dc_id)
    if r is None:
        from core.models import DOMNode
        if db.get(DOMNode, dc_id) is None:
            return HTMLResponse("Not found", status_code=404)
        return _back(project_id, "", "Nothing to read yet on this capability: it has no level, no target and no scored link to a process.")
    project_rows, taxonomy = svc.profile_layers(db, project_id)
    prof_dc = r.get("profile_dc") or r.get("anchor") or dc_id      # a native is read on its anchor's profiles
    profiles = [{"level": lv, **svc.profile_for(prof_dc, lv, project_rows, taxonomy),
                 "held": svc.holds(r["current"], svc.profile_for(prof_dc, lv, project_rows, taxonomy)["mins"])}
                for lv in READINESS_LEVELS]
    stakeholders = (db.query(Stakeholder).filter(Stakeholder.project_id == project_id)
                    .order_by(Stakeholder.full_name).all())
    names = {s.id: s.full_name for s in stakeholders}
    docs = (db.query(ProjectDocument).filter(ProjectDocument.project_id == project_id)
            .order_by(ProjectDocument.filename).all())
    cases = (db.query(DecisionCase).filter(DecisionCase.project_id == project_id,
                                           DecisionCase.status.notin_(CLOSED_CASES))
             .order_by(DecisionCase.id.desc()).all())
    acc_view = [{"a": a, "valid": svc.is_valid(a, res["today"]), "unrelated": svc.unrelated_acceptor(db, r, a),
                 "exposure": safe_json_field(a.exposure, default={}), "gap": safe_json_field(a.gap, default={})}
                for a in r["acceptances"]]
    ctx.update({"natives": [] if r.get("native") else svc.natives_readiness(db, project_id, dc_id, r, res)})
    from packages.collection_runs.services import collection_compare_service as ccs
    ctx["collections"] = ccs.compare(db, project_id, r.get("anchor") or dc_id)
    ctx.update({"r": r, "res": res, "profiles": profiles, "stakeholders": stakeholders, "names": names,
                "docs": docs, "cases": cases, "acc_view": acc_view, "labels": res["labels"],
                "can_accept": r["required"] is not None and (r["own"] != "ready" or bool(r["inherited"]))})
    return request.app.state.templates.TemplateResponse(request, "readiness/dc.html", ctx)
