"""
api/routes/diagnosis_routes.py — Expert diagnosis, lots X-2 and X-3 (SPEC-expert-diagnosis.md).
HTML pages and form posts: findings, pattern catalogue, assessment and hypotheses, rule base.

Writes need get_project_role() in {admin, analyst}; the rule base is admin only.
Fixed segments are declared before the routes with a parameter.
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
from core.ai_json import safe_json_field
from core.models import (
    PATTERN_KINDS, SEVERITIES, SIGNATURE_ROLES, VERDICTS, Project, ProjectDocument,
)

logger = logging.getLogger("strada.diagnosis")
router = APIRouter(prefix="/projects/{project_id}/diagnosis", tags=["diagnosis"])


def _ctx(request: Request, db: Session, project_id: int):
    user = get_current_user(request, db)
    if not user:
        return None, None, None, RedirectResponse("/login", status_code=303)
    if db.get(Project, project_id) is None:
        return None, None, None, HTMLResponse("Not found", status_code=404)
    role = get_project_role(db, user, project_id)
    if role is None:
        return None, None, None, HTMLResponse("Forbidden", status_code=403)
    ctx = get_sidebar_context_for_user(db, project_id, user.id, user=user)
    ctx.update({"request": request, "current_user": user, "data_context": "dc", "role": role,
                "can_write": role in ("admin", "analyst"), "is_admin": role == "admin",
                "error": request.query_params.get("error"), "notice": request.query_params.get("notice"),
                "PATTERN_KINDS": PATTERN_KINDS, "SIGNATURE_ROLES": SIGNATURE_ROLES, "VERDICTS": VERDICTS,
                "SEVERITIES": SEVERITIES})
    try:
        from packages.diagnosis.services import diagnosis_service as _dsv
        ctx["dg_progress"] = _dsv.progress(db, project_id)
    except Exception as _e:                                    # never block a page on the guide
        logger.debug("diagnosis progress unavailable: %s", _e)
        ctx["dg_progress"] = []
    return user, role, ctx, None


def _back(project_id: int, path: str, error: Optional[str] = None, notice: Optional[str] = None):
    url = f"/projects/{project_id}/diagnosis{path}"
    if error:
        url += ("&" if "?" in url else "?") + f"error={quote(error)}"
    elif notice:
        url += ("&" if "?" in url else "?") + f"notice={quote(notice)}"
    return RedirectResponse(url, status_code=303)


def _guard(request, db, project_id, admin=False):
    user = get_current_user(request, db)
    if not user:
        return None, RedirectResponse("/login", status_code=303)
    role = get_project_role(db, user, project_id)
    if role not in (("admin",) if admin else ("admin", "analyst")):
        return None, HTMLResponse("Forbidden", status_code=403)
    return user, None


def _labels(db) -> dict:
    from packages.diagnosis.services import intake_service as intake
    return {a["id"]: a["label"] for a in intake.anchor_choices(db)}


# ── sequence (X-4) ───────────────────────────────────────────────────────────

@router.get("/sequence", response_class=HTMLResponse)
def sequence_page(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, role, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    from packages.diagnosis.services import sequence_service as seq
    s = seq.latest(db, project_id)
    params = safe_json_field(s.params, default={}) if s else {}
    options = params.get("options") or dict(seq.DEFAULT_OPTIONS)
    variants = None
    if request.query_params.get("variants"):
        variants = [{k: v for k, v in x.items() if k != "result"}
                    for x in seq.variants(db, project_id, capacity=params.get("capacity"), options=options)]
    ctx.update({"sequence": s, "waves": seq.waves(db, s.id) if s else [], "variants": variants,
                "arbitrations": seq.dsv.arbitration_list(db, project_id), "dc_labels": _labels(db),
                "seq_summary": safe_json_field(s.summary, default={}) if s else {}, "seq_params": params, "seq_options": options})
    return request.app.state.templates.TemplateResponse(request, "diagnosis/sequence.html", ctx)


@router.post("/sequence")
async def sequence_run(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, resp = _guard(request, db, project_id)
    if resp:
        return resp
    from packages.diagnosis.services import sequence_service as seq
    form = await request.form()
    raw = (form.get("capacity") or "").strip()
    options = {k: form.get(k) for k in ("watch_from_pct", "extension_level", "wave_months")}
    options.update({k: form.get(k) == "1" for k in ("feeds_blocking", "extensions")})
    try:
        s = seq.sequence(db, project_id, capacity=int(raw) if raw else None, options=options, user_id=user.id)
    except ValueError as e:
        return _back(project_id, "/sequence", error=str(e))
    log_action(db, user, "create", f"Diagnosis sequence #{s.id}", entity_type="diagnosis", project_id=project_id)
    sm = safe_json_field(s.summary, default={})
    return _back(project_id, "/sequence", notice=f"{sm.get('increments', 0)} increment(s) in {sm.get('waves', 0)} wave(s).")


@router.post("/sequence/arbitrate")
async def sequence_arbitrate(request: Request, project_id: int, db: Session = Depends(get_db)):
    """The analyst arbitrates one start condition: necessary at a level, or not necessary for this step."""
    user, resp = _guard(request, db, project_id)
    if resp:
        return resp
    from packages.diagnosis.services import diagnosis_service as dsv
    form = await request.form()
    try:
        a = dsv.arbitrate(db, project_id, enabler=form.get("enabler"), target=form.get("target"),
                          for_level=form.get("for_level"), min_level=form.get("min_level"),
                          why=form.get("why"), user_id=user.id, perimeter=form.get("perimeter"))
    except ValueError as e:
        return _back(project_id, "/sequence", error=str(e))
    log_action(db, user, "create", f"Start arbitration #{a.id}: {a.enabler_dc} for {a.target_dc} → {a.for_level}",
               entity_type="diagnosis", project_id=project_id)
    db.commit()
    return _back(project_id, "/sequence", notice="Arbitration recorded. Compute the sequence again to apply it.")


@router.post("/sequence/estimate")
async def sequence_estimate(request: Request, project_id: int, db: Session = Depends(get_db)):
    """The analyst's estimate of an increment: duration, build cost, reversibility."""
    user, resp = _guard(request, db, project_id)
    if resp:
        return resp
    from packages.diagnosis.services import estimate_service as est
    form = await request.form()
    try:
        e = est.save(db, project_id, dc=form.get("dc"), to_level=form.get("to_level"), months=form.get("months"),
                     cost=form.get("cost"), currency=form.get("currency"), reversibility=form.get("reversibility"),
                     why=form.get("why"), user_id=user.id)
    except ValueError as ex:
        return _back(project_id, "/sequence", error=str(ex))
    log_action(db, user, "create", f"Increment estimate #{e.id}: {e.dc_anchor_id} → {e.to_level}",
               entity_type="diagnosis", project_id=project_id)
    db.commit()
    return _back(project_id, "/sequence", notice="Estimate recorded. Compute the sequence again to apply it.")


@router.post("/sequence/arbitrations/{arbitration_id}/revoke")
def sequence_arbitration_revoke(request: Request, project_id: int, arbitration_id: int,
                                db: Session = Depends(get_db)):
    user, resp = _guard(request, db, project_id)
    if resp:
        return resp
    from packages.diagnosis.services import diagnosis_service as dsv
    try:
        dsv.revoke_arbitration(db, project_id, arbitration_id)
    except LookupError:
        return HTMLResponse("Not found", status_code=404)
    log_action(db, user, "delete", f"Start arbitration #{arbitration_id} revoked", entity_type="diagnosis",
               project_id=project_id)
    db.commit()
    return _back(project_id, "/sequence", notice="Arbitration revoked. Compute the sequence again to apply it.")


@router.post("/sequence/{sequence_id}/propose")
async def sequence_propose(request: Request, project_id: int, sequence_id: int, db: Session = Depends(get_db)):
    user, resp = _guard(request, db, project_id)
    if resp:
        return resp
    from datetime import date as _date
    from packages.diagnosis.services import roadmap_service as rm
    form = await request.form()
    try:
        start = _date.fromisoformat(form["start"] + "-01") if form.get("start") else None
        from starlette.concurrency import run_in_threadpool
        res = await run_in_threadpool(rm.propose, db, project_id, sequence_id, start=start,
                                      wave_months=int(form.get("wave_months") or 3), user_id=user.id)
    except LookupError:
        return HTMLResponse("Not found", status_code=404)
    except ValueError as e:
        return _back(project_id, "/sequence", error=str(e))
    log_action(db, user, "create", f"Diagnosis roadmap proposal from sequence #{sequence_id}",
               entity_type="diagnosis", project_id=project_id)
    return _back(project_id, "/sequence", notice=f"{len(res['realizations'])} proposed realization(s) created.")


# ── trajectory (30 Nov 2026): paths, risks, timeline with milestones, costs ─────

@router.get("/trajectory", response_class=HTMLResponse)
def trajectory_page(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, role, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    from packages.diagnosis.services import trajectory_service as trj
    from packages.diagnosis.services import perturbation_service as prt
    with_variants = bool(request.query_params.get("variants"))
    ctx.update({"data": trj.build(db, project_id, with_variants=with_variants, labels=_labels(db)),
                "with_variants": with_variants, "perturbations": prt.detect(db, project_id)})
    return request.app.state.templates.TemplateResponse(request, "diagnosis/trajectory.html", ctx)


@router.post("/trajectory/resequence")
async def trajectory_resequence(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, resp = _guard(request, db, project_id)
    if resp:
        return resp
    from starlette.concurrency import run_in_threadpool
    from packages.diagnosis.services import perturbation_service as prt
    try:
        res = await run_in_threadpool(prt.resequence, db, project_id, user_id=user.id)
    except ValueError as e:
        return _back(project_id, "/trajectory", error=str(e))
    log_action(db, user, "create", f"Diagnosis re-sequencing #{res['sequence'].id} (after #{res['previous']})",
               entity_type="diagnosis", project_id=project_id)
    return RedirectResponse(f"/projects/{project_id}/whatif/{res['whatif_scenario']}", status_code=303)


# ── AI suggestions (X-7) — proposals only ──────────────────────────────────

@router.get("/ai", response_class=HTMLResponse)
def ai_page(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, role, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    from core.models import DiagHypothesis, DiagPattern
    from packages.diagnosis.services import ai_service as ai
    rows = ai.suggestions(db, project_id)
    hyps = {h.id: h for h in db.query(DiagHypothesis).filter(DiagHypothesis.project_id == project_id)}
    pats = {p.id: p for p in db.query(DiagPattern).filter(DiagPattern.project_id == project_id)}
    ctx.update({"suggestions": [{"s": x, "prov": safe_json_field(x.provenance, default={})} for x in rows],
                "hyps": hyps, "pats": pats, "labels": _labels(db)})
    return request.app.state.templates.TemplateResponse(request, "diagnosis/ai.html", ctx)


@router.post("/ai/{action}")
def ai_run(request: Request, project_id: int, action: str, db: Session = Depends(get_db)):
    user, resp = _guard(request, db, project_id)
    if resp:
        return resp
    from packages.diagnosis.services import ai_service as ai
    from packages.diagnosis.services import intake_service as intake
    try:
        if action == "evidence":
            a = intake.current_assessment(db, project_id)
            open_h = [h for h in (intake.hypotheses(db, a.id) if a else []) if h.verdict == "unknown"][:10]
            if not open_h:
                raise ValueError("No open hypothesis to search evidence for.")
            n, skipped = 0, 0
            for h in open_h:
                try:
                    n += len(ai.evidence_for(db, project_id, h.id, user_id=user.id))
                except ValueError:
                    skipped += 1
            msg = f"{n} proposal(s) with a quote; {skipped} hypothesis(es) without a passage naming them."
        elif action == "patterns":
            msg = f"{len(ai.suggest_patterns(db, project_id, user_id=user.id))} pattern proposal(s) with a quote."
        elif action == "narrative":
            ai.narrative(db, project_id, user_id=user.id)
            msg = "Narrative drafted."
        else:
            return HTMLResponse("Not found", status_code=404)
    except ValueError as e:
        return _back(project_id, "/ai", error=str(e))
    except Exception as e:                                   # the model server may be down
        from core.errors import internal_error_ref
        return _back(project_id, "/ai", error=internal_error_ref(e))
    log_action(db, user, "create", f"Diagnosis AI {action}", entity_type="diagnosis", project_id=project_id)
    return _back(project_id, "/ai", notice=msg)


@router.post("/suggestions/{suggestion_id}/status")
async def suggestion_status(request: Request, project_id: int, suggestion_id: int, db: Session = Depends(get_db)):
    user, resp = _guard(request, db, project_id)
    if resp:
        return resp
    from packages.diagnosis.services import ai_service as ai
    form = await request.form()
    try:
        ai.set_status(db, project_id, suggestion_id, form.get("status", ""))
    except LookupError:
        return HTMLResponse("Not found", status_code=404)
    except ValueError as e:
        return _back(project_id, "/ai", error=str(e))
    return _back(project_id, "/ai")


# ── risk register (X-5) ─────────────────────────────────────────────────────

def _int_or_none(v):
    v = (v or "").strip() if isinstance(v, str) else v
    return int(v) if v not in (None, "") else None


@router.get("/risks", response_class=HTMLResponse)
def risks_page(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, role, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    from core.models import RISK_NATURES, RISK_STATUSES
    from packages.diagnosis.services import risk_service as rk
    reg = rk.register(db, project_id)
    ctx.update({"reg": reg, "scale": rk.scale(db, project_id), "scale_history": rk.scale_history(db, project_id),
                "labels": _labels(db), "RISK_NATURES": RISK_NATURES, "RISK_STATUSES": RISK_STATUSES})
    return request.app.state.templates.TemplateResponse(request, "diagnosis/risks.html", ctx)


@router.post("/risks/generate")
def risks_generate(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, resp = _guard(request, db, project_id)
    if resp:
        return resp
    from packages.diagnosis.services import risk_service as rk
    try:
        res = rk.generate(db, project_id, user_id=user.id)
    except ValueError as e:
        return _back(project_id, "/risks", error=str(e))
    log_action(db, user, "update", "Diagnosis risk register refreshed", entity_type="diagnosis", project_id=project_id)
    return _back(project_id, "/risks", notice=f"{res['created']} new risk(s), {res['refreshed']} refreshed.")


@router.post("/risks/scale")
async def risks_scale(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, resp = _guard(request, db, project_id, admin=True)
    if resp:
        return resp
    from packages.diagnosis.services import risk_service as rk
    form = await request.form()
    try:
        bands = None
        if (form.get("bands") or "").strip():
            bands = [[int(x) for x in part.split(":")[0].split("-")] + [part.split(":")[1]]
                     for part in form.get("bands").split(",") if part.strip()]
        rk.update_scale(db, project_id, appetite=int(form.get("appetite") or 0),
                        evidence_window_months=int(form.get("evidence_window_months") or 0), bands=bands,
                        why=form.get("why", ""), user_id=user.id)
    except (ValueError, IndexError) as e:
        return _back(project_id, "/risks", error=str(e) if isinstance(e, ValueError) and str(e) else
                     "Bands are written from-to:name, separated by commas.")
    return _back(project_id, "/risks", notice="Risk scale saved.")


@router.post("/risks/new")
async def risk_new(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, resp = _guard(request, db, project_id)
    if resp:
        return resp
    from datetime import date as _date
    from packages.diagnosis.services import risk_service as rk
    form = await request.form()
    try:
        due = _date.fromisoformat(form["due_date"]) if form.get("due_date") else None
        rk.add_manual(db, project_id, statement=form.get("statement", ""), nature=form.get("nature", "operational"),
                      dc_anchor_id=(form.get("dc_anchor_id") or "").strip() or None, due_date=due, user_id=user.id)
    except ValueError as e:
        return _back(project_id, "/risks", error=str(e))
    return _back(project_id, "/risks", notice="Risk added.")


@router.post("/risks/{risk_id}/override")
async def risk_override(request: Request, project_id: int, risk_id: int, db: Session = Depends(get_db)):
    user, resp = _guard(request, db, project_id)
    if resp:
        return resp
    from packages.diagnosis.services import risk_service as rk
    form = await request.form()
    try:
        rk.override(db, project_id, risk_id, probability=_int_or_none(form.get("probability")),
                    impact=_int_or_none(form.get("impact")), why=form.get("why", ""))
    except LookupError:
        return HTMLResponse("Not found", status_code=404)
    except ValueError as e:
        return _back(project_id, f"/risks#r{risk_id}", error=str(e))
    return _back(project_id, f"/risks#r{risk_id}", notice="Override saved.")


@router.post("/risks/{risk_id}")
async def risk_update(request: Request, project_id: int, risk_id: int, db: Session = Depends(get_db)):
    user, resp = _guard(request, db, project_id)
    if resp:
        return resp
    from packages.diagnosis.services import risk_service as rk
    form = await request.form()
    try:
        rk.update(db, project_id, risk_id, status=form.get("status") or None,
                  acceptance_id=(_int_or_none(form.get("acceptance_id")) or 0) if "acceptance_id" in form else None)
    except LookupError:
        return HTMLResponse("Not found", status_code=404)
    except ValueError as e:
        return _back(project_id, "/risks", error=str(e))
    return _back(project_id, "/risks", notice="Risk updated.")


# ── findings ─────────────────────────────────────────────────────────────────

@router.get("", response_class=HTMLResponse)
def diagnosis_home(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, role, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    from packages.diagnosis.services import diagnosis_service as dsv
    from packages.diagnosis.services import intake_service as intake
    run = dsv.latest_run(db, project_id)
    rows = dsv.findings(db, run.id) if run else []
    f_status, f_sev, f_rule = (request.query_params.get(k, "") for k in ("status", "severity", "rule"))
    shown = [f for f in rows if (not f_status or f.status == f_status) and (not f_sev or f.severity == f_sev)
             and (not f_rule or f.rule_id == f_rule)]
    items = [{"f": f, "facts": safe_json_field(f.facts, default={}), "related": safe_json_field(f.related, default=[])} for f in shown]
    ctx.update({"run": run, "items": items, "all": rows, "labels": _labels(db),
                "summary": safe_json_field(run.summary, default={}) if run else {}, "rule_titles": {k: v["title"] for k, v in dsv.DEFAULT_RULES.items()},
                "assessment": intake.current_assessment(db, project_id),
                "f_status": f_status, "f_sev": f_sev, "f_rule": f_rule,
                "counts": {s: sum(1 for f in rows if f.status == s) for s in ("open", "addressed", "dismissed")}})
    return request.app.state.templates.TemplateResponse(request, "diagnosis/index.html", ctx)


@router.post("/run")
def diagnosis_run(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, resp = _guard(request, db, project_id)
    if resp:
        return resp
    from packages.diagnosis.services import diagnosis_service as dsv
    run = dsv.run(db, project_id, user_id=user.id)
    log_action(db, user, "create", f"Diagnosis run #{run.id}", entity_type="diagnosis", project_id=project_id)
    total = safe_json_field(run.summary, default={}).get("total", 0)
    return _back(project_id, "", notice=f"{total} finding(s).")


@router.post("/findings/{finding_id}/status")
async def finding_status(request: Request, project_id: int, finding_id: int, db: Session = Depends(get_db)):
    user, resp = _guard(request, db, project_id)
    if resp:
        return resp
    from packages.diagnosis.services import diagnosis_service as dsv
    form = await request.form()
    try:
        dsv.decide(db, project_id, finding_id, form.get("status", ""), form.get("why", ""), user_id=user.id)
    except ValueError as e:
        db.rollback()
        return _back(project_id, "", error=str(e))
    return _back(project_id, "")


# ── pattern catalogue ────────────────────────────────────────────────────────

@router.get("/catalogue", response_class=HTMLResponse)
def catalogue_page(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, role, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    from packages.diagnosis.services import intake_service as intake
    show_archived = request.query_params.get("archived") == "1"
    ctx.update({"rows": intake.catalogue(db, project_id, include_archived=show_archived),
                "show_archived": show_archived})
    return request.app.state.templates.TemplateResponse(request, "diagnosis/catalogue.html", ctx)


@router.post("/catalogue")
async def catalogue_save(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, resp = _guard(request, db, project_id)
    if resp:
        return resp
    from packages.diagnosis.services import intake_service as intake
    f = await request.form()
    try:
        p = intake.save_pattern(db, project_id, kind=f.get("kind", ""), name=f.get("name", ""),
                                category=f.get("category"), jurisdiction=f.get("jurisdiction"),
                                description=f.get("description"), source_note=f.get("source_note"),
                                pattern_id=f.get("pattern_id") or None, user_id=user.id)
    except ValueError as e:
        db.rollback()
        return _back(project_id, f"/catalogue/{f.get('pattern_id')}" if f.get("pattern_id") else "/catalogue", error=str(e))
    return _back(project_id, f"/catalogue/{p.id}")


@router.post("/signatures/{signature_id}/delete")
def signature_delete(request: Request, project_id: int, signature_id: int, db: Session = Depends(get_db)):
    user, resp = _guard(request, db, project_id)
    if resp:
        return resp
    from core.models import DiagPatternSignature
    from packages.diagnosis.services import intake_service as intake
    s = db.get(DiagPatternSignature, signature_id)
    pid = s.pattern_id if s else None
    try:
        intake.delete_signature(db, project_id, signature_id)
    except ValueError as e:
        db.rollback()
        return _back(project_id, "/catalogue", error=str(e))
    return _back(project_id, f"/catalogue/{pid}")


@router.post("/obligations/{obligation_id}/delete")
def obligation_delete(request: Request, project_id: int, obligation_id: int, db: Session = Depends(get_db)):
    user, resp = _guard(request, db, project_id)
    if resp:
        return resp
    from core.models import DiagPatternObligation
    from packages.diagnosis.services import intake_service as intake
    o = db.get(DiagPatternObligation, obligation_id)
    pid = o.pattern_id if o else None
    try:
        intake.delete_obligation(db, project_id, obligation_id)
    except ValueError as e:
        db.rollback()
        return _back(project_id, "/catalogue", error=str(e))
    return _back(project_id, f"/catalogue/{pid}")


@router.get("/catalogue/{pattern_id}", response_class=HTMLResponse)
def pattern_page(request: Request, project_id: int, pattern_id: int, db: Session = Depends(get_db)):
    user, role, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    from packages.diagnosis.services import intake_service as intake
    try:
        p = intake.get_pattern(db, project_id, pattern_id)
    except ValueError:
        return HTMLResponse("Not found", status_code=404)
    row = next(r for r in intake.catalogue(db, project_id, include_archived=True) if r["pattern"].id == p.id)
    ctx.update({"p": p, "row": row, "anchors": intake.anchor_choices(db), "labels": _labels(db),
                "obl_anchors": {o.id: intake.obligation_anchors(o) for o in row["obligations"]}})
    return request.app.state.templates.TemplateResponse(request, "diagnosis/pattern.html", ctx)


@router.post("/catalogue/{pattern_id}/archive")
async def pattern_archive(request: Request, project_id: int, pattern_id: int, db: Session = Depends(get_db)):
    user, resp = _guard(request, db, project_id)
    if resp:
        return resp
    from packages.diagnosis.services import intake_service as intake
    f = await request.form()
    try:
        intake.archive_pattern(db, project_id, pattern_id, archived=f.get("archived") == "1")
    except ValueError as e:
        db.rollback()
        return _back(project_id, "/catalogue", error=str(e))
    return _back(project_id, f"/catalogue/{pattern_id}")


@router.post("/catalogue/{pattern_id}/signatures")
async def signature_add(request: Request, project_id: int, pattern_id: int, db: Session = Depends(get_db)):
    user, resp = _guard(request, db, project_id)
    if resp:
        return resp
    from packages.diagnosis.services import intake_service as intake
    f = await request.form()
    try:
        intake.add_signature(db, project_id, pattern_id, dc_anchor_id=f.get("dc_anchor_id", ""),
                             role=f.get("role", ""), why=f.get("why", ""))
    except ValueError as e:
        db.rollback()
        return _back(project_id, f"/catalogue/{pattern_id}", error=str(e))
    return _back(project_id, f"/catalogue/{pattern_id}")


@router.post("/catalogue/{pattern_id}/obligations")
async def obligation_save(request: Request, project_id: int, pattern_id: int, db: Session = Depends(get_db)):
    user, resp = _guard(request, db, project_id)
    if resp:
        return resp
    from packages.diagnosis.services import intake_service as intake
    f = await request.form()
    try:
        intake.save_obligation(db, project_id, pattern_id, obligation=f.get("obligation", ""),
                               target_anchors=f.getlist("target_anchors"),
                               required_level=f.get("required_level", "basic"), what_to_do=f.get("what_to_do"),
                               evidence_expected=f.get("evidence_expected"), due_date=f.get("due_date") or None,
                               obligation_id=f.get("obligation_id") or None)
    except ValueError as e:
        db.rollback()
        return _back(project_id, f"/catalogue/{pattern_id}", error=str(e))
    return _back(project_id, f"/catalogue/{pattern_id}")


# ── assessment and hypotheses ────────────────────────────────────────────────

@router.get("/assessment", response_class=HTMLResponse)
def assessment_page(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, role, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    from packages.diagnosis.services import intake_service as intake
    all_a = intake.assessments(db, project_id)
    wanted = request.query_params.get("id")
    a = next((x for x in all_a if str(x.id) == wanted), None) or intake.current_assessment(db, project_id)
    cat = intake.catalogue(db, project_id)
    pats = {r["pattern"].id: r["pattern"] for r in intake.catalogue(db, project_id, include_archived=True)}
    sel = intake.selection(a) if a else []
    docs = (db.query(ProjectDocument).filter(ProjectDocument.project_id == project_id)
            .order_by(ProjectDocument.id.desc()).limit(500).all())
    ctx.update({"a": a, "all_a": all_a, "catalogue": cat, "pats": pats, "sel": sel,
                "sel_ids": {s["pattern_id"] for s in sel},
                "hyps": intake.hypotheses(db, a.id) if a else [], "labels": _labels(db), "docs": docs,
                "obligations": intake.selected_obligations(db, a),
                "obl_anchors": {o.id: intake.obligation_anchors(o) for _p, o in intake.selected_obligations(db, a)},
                "scope": sorted(intake.scope_anchors(db, a))})
    return request.app.state.templates.TemplateResponse(request, "diagnosis/assessment.html", ctx)


@router.post("/assessment/new")
async def assessment_new(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, resp = _guard(request, db, project_id)
    if resp:
        return resp
    from packages.diagnosis.services import intake_service as intake
    f = await request.form()
    try:
        a = intake.new_assessment(db, project_id, name=f.get("name", ""), assessed_on=f.get("assessed_on") or None,
                                  user_id=user.id)
    except ValueError as e:
        db.rollback()
        return _back(project_id, "/assessment", error=str(e))
    return _back(project_id, f"/assessment?id={a.id}")


@router.post("/hypotheses/{hypothesis_id}/verdict")
async def hypothesis_verdict(request: Request, project_id: int, hypothesis_id: int, db: Session = Depends(get_db)):
    user, resp = _guard(request, db, project_id)
    if resp:
        return resp
    from packages.diagnosis.services import intake_service as intake
    f = await request.form()
    try:
        h = intake.set_verdict(db, project_id, hypothesis_id, verdict=f.get("verdict", ""), note=f.get("note"),
                               document_id=f.get("document_id") or None, user_id=user.id)
    except ValueError as e:
        db.rollback()
        return _back(project_id, "/assessment", error=str(e))
    return _back(project_id, f"/assessment?id={h.assessment_id}#h{h.id}")


@router.post("/assessment/{assessment_id}/{action}")
async def assessment_action(request: Request, project_id: int, assessment_id: int, action: str,
                            db: Session = Depends(get_db)):
    user, resp = _guard(request, db, project_id)
    if resp:
        return resp
    from packages.diagnosis.services import intake_service as intake
    f = await request.form()
    back = f"/assessment?id={assessment_id}"
    try:
        if action == "select":
            intake.select_pattern(db, project_id, assessment_id, f.get("pattern_id", 0), f.get("why", ""))
        elif action == "unselect":
            intake.unselect_pattern(db, project_id, assessment_id, f.get("pattern_id", 0))
        elif action == "hypotheses":
            n = intake.generate_hypotheses(db, project_id, assessment_id)
            return _back(project_id, back, notice=f"{n} new hypothesis(es).")
        elif action == "confirm":
            intake.confirm(db, project_id, assessment_id)
        else:
            return HTMLResponse("Not found", status_code=404)
    except ValueError as e:
        db.rollback()
        return _back(project_id, back, error=str(e))
    return _back(project_id, back)


# ── rule base ────────────────────────────────────────────────────────────────

@router.get("/rules", response_class=HTMLResponse)
def rules_page(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, role, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    from packages.diagnosis.services import diagnosis_service as dsv
    rb = dsv.rules(db, project_id)
    ctx.update({"rules": [{"r": rb[k], "params": dsv.params_of(rb[k]), "title": dsv.DEFAULT_RULES[k]["title"],
                           "history": dsv.history(db, project_id, k)} for k in sorted(rb)]})
    return request.app.state.templates.TemplateResponse(request, "diagnosis/rules.html", ctx)


@router.post("/rules/{rule_id}")
async def rule_update(request: Request, project_id: int, rule_id: str, db: Session = Depends(get_db)):
    user, resp = _guard(request, db, project_id, admin=True)
    if resp:
        return resp
    from packages.diagnosis.services import diagnosis_service as dsv
    f = await request.form()
    params = {k[2:]: v for k, v in f.items() if k.startswith("p_")}
    try:
        dsv.update_rule(db, project_id, rule_id, enabled=f.get("enabled") == "1", severity=f.get("severity") or None,
                        params=params, why=f.get("why", ""), user_id=user.id)
    except ValueError as e:
        db.rollback()
        return _back(project_id, "/rules", error=str(e))
    log_action(db, user, "update", f"Diagnosis rule {rule_id} changed", entity_type="diagnosis", project_id=project_id)
    return _back(project_id, "/rules")
