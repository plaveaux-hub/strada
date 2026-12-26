"""
api/routes/analyst_routes.py — the analyst's journey (REVIEW-analyst-journey-2026-12-14): value ledger, evidence
map, run closure report, and the consequence message returned after an arbitration.

Every route is under /projects/{project_id}; reads only (the arbitrations themselves stay in signal_routes).
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from core.auth import get_current_user, get_project_role, get_sidebar_context_for_user
from core.database import get_db
from core.i18n import get_lang_from_request, get_translator
from core.models import Project

logger = logging.getLogger("strada.analyst")
router = APIRouter(prefix="/projects/{project_id}", tags=["analyst"])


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
                "can_write": role in ("admin", "analyst") or getattr(user, "role", "") == "admin"})
    return user, ctx, None


def _day(raw: Optional[str], default: date) -> date:
    try:
        return date.fromisoformat(raw) if raw else default
    except ValueError:
        return default


# ── R7: value ledger ─────────────────────────────────────────────────────────

@router.get("/value", response_class=HTMLResponse)
def value_page(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    from packages.documents.services import analyst_service as svc
    until = _day(request.query_params.get("until"), date.today())
    since = _day(request.query_params.get("since"), until - timedelta(days=90))
    if since > until:
        since, until = until, since
    emap = svc.evidence_map(db, project_id)
    from packages.documents.services.semantic_service import health
    ctx.update({"L": svc.value_ledger(db, project_id, since, until), "emap": emap,
                "milestones": svc.milestones(db, project_id, emap), "sem": health(db, project_id)})
    return request.app.state.templates.TemplateResponse(request, "analyst/value.html", ctx)


# ── R8: evidence map ─────────────────────────────────────────────────────────

@router.get("/evidence-map", response_class=HTMLResponse)
def evidence_map_page(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    from packages.documents.services import analyst_service as svc
    ctx.update({"M": svc.evidence_map(db, project_id)})
    return request.app.state.templates.TemplateResponse(request, "analyst/evidence_map.html", ctx)


# ── R4: closure report of a run ──────────────────────────────────────────────

@router.get("/documents/analysis/{run_id}/closure", response_class=HTMLResponse)
def closure_page(request: Request, project_id: int, run_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    from packages.documents.services import analyst_service as svc
    rep = svc.closure(db, project_id, run_id)
    if not rep:
        return HTMLResponse("Not found", status_code=404)
    ctx.update({"C": rep})
    return request.app.state.templates.TemplateResponse(request, "analyst/closure.html", ctx)


# ── R3: consequence message after an arbitration ─────────────────────────────

def consequence_json(request: Request, db: Session, project_id: int, sig, since: datetime) -> dict:
    """JSON returned to an arbitration made without reloading the page: the signal's new status and what it
    changed, as short translated lines with links."""
    from packages.documents.services import analyst_service as svc
    _ = get_translator(get_lang_from_request(request))
    lv = {"absent": _("Absent"), "basic": _("Basic"), "on_par": _("On Par"), "leading": _("Leading")}
    c = svc.consequences(db, project_id, sig, since)
    base = f"/projects/{project_id}"
    lines = []
    for x in c["levels"]:
        what = _("current level") if x["dimension"] == "current_level" else _("commitment")
        lines.append({"kind": "level_up" if x["up"] else "level_down",
                      "text": "%s · %s (%s): %s → %s" % (x["label"], x["component"] or "", what,
                                                         lv.get(x["before"] or "", x["before"] or "—"),
                                                         lv.get(x["after"] or "", x["after"] or "—")),
                      "url": f"{base}/dc-dashboard"})
    kinds = {"contradiction": _("Contradiction opened on %(unit)s"), "rupture": _("Rupture on %(unit)s"),
             "rupture_exposure": _("A realization is exposed on %(unit)s"),
             "recovery": _("Recovery on %(unit)s"), "enablement": _("A realization is enabled on %(unit)s"),
             "expired_promise": _("Expired promise on %(unit)s")}
    for t in c["tensions"]:
        lines.append({"kind": t["kind"], "text": kinds.get(t["kind"], kinds["contradiction"]) % {"unit": t["label"]},
                      "url": f"{base}/documents/tensions#tension-{t['id']}"})
    if c["units"] and not lines:
        lines.append({"kind": "evidence", "text": _("Counts as evidence for: %(units)s") % {
            "units": ", ".join(c["units"])}, "url": f"{base}/evidence-map"})
    out = {"ok": True, "status": sig.status, "signal_id": sig.id, "lines": lines,
           "case": None, "run": c["run"],
           "labels": {"title": _("What this arbitration changed"), "nothing": _("Recorded; nothing else changed."),
                      "case": _("Open a decision case"), "closed": _("Run fully arbitrated: see what it changed"),
                      "close": _("Close")}}
    if c["case_tension_id"]:
        out["case"] = {"url": f"{base}/documents/tensions/{c['case_tension_id']}/create-decision-case"}
    if c["run"] and c["run"]["closed"]:
        out["run"]["closure_url"] = f"{base}/documents/analysis/{c['run']['id']}/closure"
    return out
