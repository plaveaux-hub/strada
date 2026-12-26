"""
api/routes/decision_workbench_routes.py — DOM-DL workbench pages (REVIEW-dom-dl-adequacy-2026-12-25).

  /projects/{id}/decisions/action-library          the actions the options are made of, and the project's means
  /projects/{id}/decisions/{case}/evaluation       what each criterion is worth and why; assess, compose, propose
  /projects/{id}/decisions/{case}/commitment       expected consequences, critical resources, drift, before signing

Server-rendered pages with plain form posts. Writes need get_project_role() in {admin, analyst}.
Included before decision_page_routes: "action-library" is a fixed segment.
"""
from __future__ import annotations

import logging
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from core.api_helpers import body_int
from core.auth import get_current_user, get_project_role, get_sidebar_context_for_user, log_action
from core.database import get_db
from core.models import ConsequenceProjection, DecisionCase, DecisionOption, Project
from core.timeutil import utcnow

logger = logging.getLogger("strada.decision_workbench")
router = APIRouter(prefix="/projects/{project_id}/decisions", tags=["decision-workbench"])
WRITERS = ("admin", "analyst")


def _ctx(request: Request, db: Session, project_id: int, write: bool = False):
    """(user, template context, refusal). A page needs a role on the project, a post a writing one."""
    user = get_current_user(request, db)
    if not user:
        return None, None, RedirectResponse("/login", status_code=303)
    project = db.get(Project, project_id)
    role = get_project_role(db, user, project_id) if project else None
    if project is None or role is None or (write and role not in WRITERS):
        return None, None, HTMLResponse("Not found" if project is None else "Forbidden",
                                        status_code=404 if project is None else 403)
    if write:
        return user, {"role": role}, None
    ctx = get_sidebar_context_for_user(db, project_id, user.id, user=user)
    ctx.update({"request": request, "current_user": user, "project": project, "role": role,
                "can_write": role in WRITERS, "error": request.query_params.get("error"),
                "notice": request.query_params.get("notice")})
    return user, ctx, None


def _case(db: Session, project_id: int, case_id: int) -> Optional[DecisionCase]:
    return db.query(DecisionCase).filter_by(id=case_id, project_id=project_id).first()


def _journey(db: Session, case: DecisionCase, user) -> dict:
    from packages.decisions.services.case_journey_service import view
    return view(db, case, user)


def _back(url: str, error: Optional[str] = None, notice: Optional[str] = None, anchor: str = ""):
    for key, text in (("error", error), ("notice", notice)):
        if text:
            url += ("&" if "?" in url else "?") + f"{key}={quote(text)}"
    return RedirectResponse(url + anchor, status_code=303)


def _page(request: Request, name: str, ctx: dict):
    return request.app.state.templates.TemplateResponse(request, name, ctx)


# ── the action library ───────────────────────────────────────────────────────

@router.get("/action-library", response_class=HTMLResponse)
def library_page(request: Request, project_id: int, db: Session = Depends(get_db)):
    _user, ctx, refused = _ctx(request, db, project_id)
    if refused:
        return refused
    from core.models.decisions import ACTION_LEVERS, AI_ABILITY_LEVELS, LEVER_ACTION_CATEGORIES
    from packages.decisions.services import action_library_service as lib
    groups = lib.library(db, project_id)
    db.commit()                                         # the starter library, the first time
    ctx.update(groups=groups, means=lib.means(db, project_id), ACTION_LEVERS=ACTION_LEVERS,
               AI_ABILITY_LEVELS=AI_ABILITY_LEVELS, CATEGORIES=LEVER_ACTION_CATEGORIES)
    return _page(request, "decisions/action_library.html", ctx)


@router.get("/action-library/export.csv")
def library_export(request: Request, project_id: int, db: Session = Depends(get_db)):
    _user, _ctx_, refused = _ctx(request, db, project_id)
    if refused:
        return refused
    from packages.decisions.services.action_library_service import export_csv
    content = export_csv(db, project_id)
    db.commit()
    return Response("\ufeff" + content, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="action_library_{project_id}.csv"'})


@router.post("/action-library")
async def library_save(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, _c, refused = _ctx(request, db, project_id, write=True)
    if refused:
        return refused
    from packages.decisions.services import action_library_service as lib
    form = await request.form()
    url, what = f"/projects/{project_id}/decisions/action-library", form.get("do")
    try:
        if what == "means":
            lib.set_means(db, project_id, user.id, form.get("capacity_days"), form.get("budget"))
            notice = "Means of the project saved"
        elif what in ("disable", "enable"):
            lib.set_active(db, project_id, body_int(form.get("id")), what == "enable")
            notice = "Action updated"
        elif what == "import":
            upload = form.get("file")
            raw = await upload.read() if hasattr(upload, "read") else b""
            if not raw or len(raw) > 2_000_000:
                raise ValueError("Choose a CSV file of at most 2 MB")
            report = lib.import_csv(db, project_id, raw.decode("utf-8-sig", errors="replace"), user.id)
            if report["errors"]:
                db.rollback()
                return _back(url, error="Nothing was imported. " + "; ".join(report["errors"][:5]))
            notice = f"{report['saved']} action(s) imported"
        else:
            data = dict(form)
            data["reversible"] = form.get("reversible") == "1"
            lib.save_action(db, project_id, data, user.id, template_id=form.get("id") or None)
            notice = "Action saved"
    except ValueError as exc:
        db.rollback()
        return _back(url, error=str(exc))
    log_action(db, user, "updated", f"Action library: {notice}", entity_type="action_library",
               entity_id=str(project_id), project_id=project_id)
    db.commit()
    return _back(url, notice=notice)


# ── the evaluation of the options ────────────────────────────────────────────

@router.get("/{case_id}/evaluation", response_class=HTMLResponse)
def evaluation_page(request: Request, project_id: int, case_id: int, db: Session = Depends(get_db)):
    _user, ctx, refused = _ctx(request, db, project_id)
    if refused:
        return refused
    case = _case(db, project_id, case_id)
    if case is None:
        return HTMLResponse("Not found", status_code=404)
    from core.models.decisions import ACTION_LEVERS
    from packages.decisions.services import action_library_service as lib
    from packages.decisions.services import evaluation_service as ev
    from packages.decisions.services import selection_service as sel
    options = db.query(DecisionOption).filter(DecisionOption.case_id == case_id, DecisionOption.status.notin_(
        ["rejected", "no_option"])).order_by(DecisionOption.pareto_rank.asc().nullslast(), DecisionOption.id).all()
    wanted = body_int(request.query_params.get("option"))
    current = next((o for o in options if o.id == wanted), None) \
        or next((o for o in options if o.status == "selected"), options[0] if options else None)
    ctx.update(case=case, options=options, o=current, ev=ev.of(current) if current else {},
               said=sel.loads(current.assessments, {}) if current else {},
               features=None if current is None or current.features is None else sel.loads(current.features, []),
               pre=sel.loads(current.preconditions, {}) if current else {},
               conflicts=[c for c in sel.loads(current.conflict_flags, []) if not str(c).startswith("below_sufficiency")]
               if current else [],
               unassessed={o.id: ev.unassessed(o) for o in options},
               effort={o.id: ev.effort_of(o) for o in options}, cost={o.id: ev.cost_of(o) for o in options},
               irreversible=bool(current and sel.is_irreversible(current)),
               sufficient={o.id: sel.is_sufficient(db, o) for o in options},
               groups=lib.library(db, project_id) if ctx["can_write"] else [], ACTION_LEVERS=ACTION_LEVERS,
               ELIGIBILITY=ev.ELIGIBILITY, USABILITY=ev.USABILITY, FEASIBILITY=ev.FEASIBILITY, SCALE=ev.SCALE,
               open_=case.status in ("qualified", "options_ready"), means=lib.means(db, project_id),
               journey=_journey(db, case, _user))
    db.commit()
    return _page(request, "decisions/evaluation.html", ctx)


def _preconditions(form) -> dict:
    """{data|skills: [{label, ready}]} from the rows of the form and the lines added."""
    states = {"yes": True, "no": False}
    out = {}
    for kind in ("data", "skills"):
        rows = [{"label": str(label).strip(), "ready": states.get(state)} for label, state in zip(
            form.getlist(f"{kind}_label"), form.getlist(f"{kind}_ready")) if str(label).strip() and state != "remove"]
        rows += [{"label": x.strip(), "ready": None}
                 for x in str(form.get(f"{kind}_new") or "").splitlines() if x.strip()]
        out[kind] = rows
    return out


def _free_actions(form) -> list:
    return [{"lever": lever, "label": label, "effort_days": effort, "cost": cost, "reversible": rev == "1"}
            for lever, label, effort, cost, rev in zip(*(form.getlist(k) for k in (
                "free_lever", "free_label", "free_effort", "free_cost", "free_reversible"))) if str(label).strip()]


def _assess(db: Session, option: DecisionOption, form, user) -> None:
    import json

    from packages.decisions.services import evaluation_service as ev
    for criterion in ev.CRITERIA:
        if f"v_{criterion}" in form:
            ev.assess(db, option, criterion, form.get(f"v_{criterion}"), form.get(f"n_{criterion}") or "", user)
    if form.get("share"):                       # the same answers for the options nobody answered for
        others = db.query(DecisionOption).filter(DecisionOption.case_id == option.case_id, DecisionOption.id != option.id,
                                                 DecisionOption.status.notin_(["rejected", "no_option"])).all()
        for other in others:
            known = ev.assessments(other)
            for criterion in ev.ELIGIBILITY:
                if form.get(f"v_{criterion}") and criterion not in known:
                    ev.assess(db, other, criterion, form.get(f"v_{criterion}"), form.get(f"n_{criterion}") or "", user)
    if "features" in form or form.get("no_feature"):
        lines = [x.strip() for x in str(form.get("features") or "").splitlines() if x.strip()]
        option.features = json.dumps(lines, ensure_ascii=False) if lines or form.get("no_feature") else None
    option.preconditions = json.dumps(_preconditions(form), ensure_ascii=False)
    if "reversibility_justification" in form:
        option.reversibility_justification = str(form.get("reversibility_justification") or "").strip()[:2000] or None


def _compare_again(db: Session, case: DecisionCase) -> None:
    """A case sent back for rework is compared again as soon as somebody works on its options: no status to change."""
    if case.status == "qualified" and db.query(DecisionOption.id).filter(
            DecisionOption.case_id == case.id, DecisionOption.status.notin_(["rejected", "no_option"])).first():
        case.status, case.status_changed_at = "options_ready", utcnow()


def _generate(db: Session, case: DecisionCase, user) -> tuple:
    """(first new option, notice). Raises ValueError with the reason when the library has nothing more to offer."""
    from packages.decisions.services.option_generator_service import generate_options
    made = generate_options(db, case.id, user.id)
    options = db.query(DecisionOption).filter(DecisionOption.id.in_(made.option_ids or [0]),
                                              DecisionOption.status != "no_option").order_by(DecisionOption.id).all()
    if not options:
        raise ValueError(made.no_option_reason or "No new option was found")
    return options[0], f"{len(options)} option(s) proposed by STRADA"


@router.post("/{case_id}/evaluation")
async def evaluation_save(request: Request, project_id: int, case_id: int, db: Session = Depends(get_db)):
    user, _c, refused = _ctx(request, db, project_id, write=True)
    if refused:
        return refused
    case = _case(db, project_id, case_id)
    if case is None:
        return HTMLResponse("Not found", status_code=404)
    from packages.decisions.services import evaluation_service as ev
    from packages.decisions.services import selection_service as sel
    from packages.decisions.services.auto_triage_service import refresh_triage
    from packages.decisions.services.case_journey_service import hand_over
    from packages.decisions.services.case_preparation_service import refresh_brief
    form = await request.form()
    what, url = form.get("do"), f"/projects/{project_id}/decisions/{case_id}/evaluation"
    option = db.query(DecisionOption).filter_by(id=body_int(form.get("option_id")), case_id=case_id).first()
    try:
        if case.status not in ("qualified", "options_ready"):
            raise ValueError(f"The case is '{case.status}': its options can no longer be changed")
        _compare_again(db, case)
        if what == "generate":
            option, notice = _generate(db, case, user)
        elif what == "write":
            option = sel.write_option(db, case, {
                "title": form.get("title"), "description": form.get("description"), "variant": form.get("variant"),
                "template_ids": form.getlist("template_ids"), "actions": _free_actions(form),
                "hypotheses": str(form.get("hypotheses") or "").splitlines()}, user.id)
            notice = "Option written"
        elif option is None or option.status in ("rejected", "no_option"):
            raise ValueError("Unknown option")
        elif what == "propose":
            sel.select_option(db, case, option, user.id)
            notice = "Option proposed: check the expected consequences before the signature"
            url = f"/projects/{project_id}/decisions/{case_id}/commitment"
        elif what == "discard":
            if option.status == "selected":
                raise ValueError("This option is the one proposed: propose another one first")
            option.status, option.rejection_reason = "rejected", str(form.get("why") or "Set aside")[:500]
            notice = "Option set aside"
        else:
            _assess(db, option, form, user)
            notice = "Evaluation saved"
        if what != "propose":
            db.flush()
            ev.rerun_case(db, case_id, user.id)
            sel.refresh_no_option(db, case)
            db.flush()
            refresh_triage(db, case, user.id)
            refresh_brief(db, case)
            hand_over(db, case, user.id)
            url += f"?option={option.id}" if option.status != "rejected" else ""
    except ValueError as exc:
        db.rollback()
        return _back(f"/projects/{project_id}/decisions/{case_id}/evaluation"
                     + (f"?option={option.id}" if option is not None and option.id else ""), error=str(exc))
    log_action(db, user, "updated", f"{notice} — Case #{case_id}, option #{option.id}", entity_type="decision_case",
               entity_id=str(case_id), project_id=project_id)
    db.commit()
    return _back(url, notice=notice)


# ── before and after the signature: consequences, resources, drift ───────────

@router.get("/{case_id}/commitment", response_class=HTMLResponse)
def commitment_page(request: Request, project_id: int, case_id: int, db: Session = Depends(get_db)):
    _user, ctx, refused = _ctx(request, db, project_id)
    if refused:
        return refused
    case = _case(db, project_id, case_id)
    if case is None:
        return HTMLResponse("Not found", status_code=404)
    from core.models import ProjectNode, Stakeholder
    from packages.decisions.services.inter_cycle_learning_service import _EDGE_RELATIONS
    from packages.decisions.services import consequence_service as cons
    from packages.decisions.services import contingency_service as cont
    from packages.decisions.services import selection_service as sel
    from packages.decisions.services.domdl_service import run_domdl_checks
    from packages.diagnosis.services.intake_service import anchor_choices
    option = sel.selected_option(db, case_id)
    proj = db.query(ConsequenceProjection).filter_by(case_id=case_id).first()
    plan = cons.serialise_projection(proj) if proj else None
    anchors = {a["id"]: a["label"] for a in anchor_choices(db)}
    ctx.update(
        case=case, o=option, plan=plan, proj=proj, anchors=anchors,
        milestones=cons.milestones_of(plan["timeline"]) if plan else [],
        blockers=sel.signature_blockers(db, case, option) if case.status == "options_ready" else [],
        resources=cont.resources(option) if option else [], RESOURCE_TYPES=list(cont.RESOURCE_TYPES),
        people=db.query(Stakeholder).filter_by(project_id=project_id).order_by(Stakeholder.full_name).all(),
        works=db.query(ProjectNode).filter_by(project_id=project_id, level="realization").order_by(ProjectNode.name).all(),
        drift=cons.get_drift_summary(db, case_id), RELATION_TYPES=sorted(_EDGE_RELATIONS),
        checks=run_domdl_checks(db, case_id=case_id, project_id=project_id), journey=_journey(db, case, _user),
        open_=case.status in ("qualified", "options_ready"))
    db.rollback()                                       # reading a page writes nothing (the checks set flags)
    return _page(request, "decisions/commitment.html", ctx)


def _save_plan(db: Session, case: DecisionCase, form, user) -> str:
    from packages.decisions.services import consequence_service as cons
    proj = db.query(ConsequenceProjection).filter_by(case_id=case.id).first()
    if proj is None:
        raise ValueError("Propose an option first")
    plan = cons.serialise_projection(proj)
    effects = {}
    for dc, level, by in zip(form.getlist("dc"), form.getlist("projected"), form.getlist("by")):
        if level not in ("met", "partially_met", "not_met"):
            continue                            # no effect expected on this capability
        known = plan["capability_maturity"].get(dc) or {"before": "unknown"}
        if by and cons._day(by) is None:
            raise ValueError(f"The date of {dc} is not a date")
        effects[dc] = {**known, "projected": level, "by": by or known.get("by"), "drift_threshold": 1}
    marks = []
    for line in str(form.get("milestones") or "").splitlines():
        day, _, label = line.strip().partition(" ")
        if not line.strip():
            continue
        if cons._day(day) is None or not label.strip():
            raise ValueError(f"Milestone '{line.strip()}': write a date (YYYY-MM-DD), a space, then its name")
        marks.append({"label": label.strip(), "expected_date": day, "actual_date": None})
    if form.get("horizon") and cons._day(form.get("horizon")) is None:
        raise ValueError("The horizon is not a date")
    cons.create_projection(db, case.id, user.id, {
        **{k: plan[k] for k in ("tension_resolution", "resource_consumption", "feature_unlocks", "drift_thresholds")},
        "capability_maturity": effects, "monitoring_frequency": body_int(form.get("frequency"), 30),
        "timeline": {**plan["timeline"], "milestones": marks,
                     "horizon_date": form.get("horizon") or plan["horizon_date"]}})
    return "Expected consequences saved"


def _save_resources(db: Session, option: DecisionOption, form, user) -> str:
    from core.models import ProjectNode, Stakeholder
    from packages.decisions.services import contingency_service as cont
    from packages.decisions.services.evaluation_service import rerun_case
    known, rows = cont.resources(option), []
    pid = option.case.project_id
    for i, kind, label, sub, person, work in zip(*(form.getlist(k) for k in (
            "r_index", "r_type", "r_label", "r_substitute", "r_person", "r_work"))):
        base = known[body_int(i)] if str(i).isdigit() and body_int(i) < len(known) else {}
        who = db.query(Stakeholder.id).filter_by(id=body_int(person), project_id=pid).first()
        re_ = db.query(ProjectNode.id).filter_by(id=body_int(work), project_id=pid).first()
        rows.append({**base, "type": kind, "label": label, "substitute": sub,
                     "stakeholder_id": who[0] if who else None, "re_node_id": re_[0] if re_ else None})
    cont.save_resources(option, rows)
    db.flush()
    rerun_case(db, option.case_id, user.id)
    return "Critical resources saved"


def _discovery(db: Session, case: DecisionCase, form, user) -> str:
    from packages.decisions.services import consequence_service as cons
    from packages.decisions.services.inter_cycle_learning_service import propose_discovered_edge
    proj = db.query(ConsequenceProjection).filter_by(case_id=case.id, is_active=True).first()
    if proj is None:
        raise ValueError("Nothing is followed yet: a drift is reported after the signature")
    text = str(form.get("description") or "").strip()
    if not text:
        raise ValueError("Say what was discovered")
    ev = cons.report_drift(db, proj.id, user.id, {
        "drift_type": "discovery", "severity": "high", "description": text[:2000],
        "affected_dimension": "assumption", "affected_entity_label": str(form.get("target") or "")[:200] or None})
    if form.get("source") and form.get("target"):
        made = propose_discovered_edge(db, ev.id, case.id, {
            "source_dc_id": form.get("source"), "target_dc_id": form.get("target"),
            "relation_type": form.get("relation_type") or "depends_on", "weight": body_int(form.get("weight"), 4)})
        if made.get("proposed"):
            return "Discovery recorded, and the relation proposed in the DC-DC matrix"
        return "Discovery recorded. The relation was not proposed: " + str(made.get("reason") or "already known")
    return "Discovery recorded"


DRIFT_ANSWERS = ("assessed", "resolved", "evaluate", "learn")


def _answer_drift(db: Session, case: DecisionCase, what: str, form, user) -> str:
    """The analyst's answer to a drift: explain it, close it, evaluate the option again, keep it as a learning."""
    from core.models import DriftEvent
    from packages.decisions.services import consequence_service as cons
    ev = db.query(DriftEvent).filter_by(id=body_int(form.get("drift_id")), case_id=case.id).first()
    if ev is None:
        raise ValueError("Unknown drift")
    if what == "evaluate":
        out = cons.trigger_re_evaluation(db, ev.id, user.id)
        return "Evaluated again. " + " ".join(out.get("notes") or [])
    if what == "learn":
        from packages.decisions.services.inter_cycle_learning_service import record_discovery_learning
        out = record_discovery_learning(db, ev.id, user.id)
        if not out.get("ok"):
            raise ValueError(str(out.get("message") or out.get("error") or "The learning was not recorded"))
        return "Learning recorded"
    if not str(form.get("cause") or "").strip():
        raise ValueError("Say what caused the drift")
    cons.assess_drift(db, ev.id, user.id, {"root_cause": str(form.get("cause"))[:2000], "new_status": what,
                                           "corrective_action": str(form.get("action") or "")[:2000]})
    return "Drift closed" if what == "resolved" else "Drift explained"


@router.post("/{case_id}/commitment")
async def commitment_save(request: Request, project_id: int, case_id: int, db: Session = Depends(get_db)):
    user, _c, refused = _ctx(request, db, project_id, write=True)
    if refused:
        return refused
    case = _case(db, project_id, case_id)
    if case is None:
        return HTMLResponse("Not found", status_code=404)
    from packages.decisions.services import consequence_service as cons
    from packages.decisions.services import contingency_service as cont
    from packages.decisions.services.selection_service import selected_option
    form = await request.form()
    what, url = form.get("do"), f"/projects/{project_id}/decisions/{case_id}/commitment"
    option = selected_option(db, case_id)
    try:
        if what == "discovery":
            notice = _discovery(db, case, form, user)
        elif option is None and what != "actuals" and what not in DRIFT_ANSWERS:
            raise ValueError("No option is proposed")
        elif what == "plan":
            notice = _save_plan(db, case, form, user)
        elif what == "resources":
            notice = _save_resources(db, option, form, user)
        elif what == "lost":
            out = cont.lose(db, option, body_int(form.get("index"), -1), str(form.get("why") or ""), user.id,
                            by=user.display_name or user.username)
            notice = "Loss recorded: " + ("the option no longer holds, the case is open again" if out["reopened"]
                                          else "the option no longer holds" if not out["viable"]
                                          else "the option still holds")
        elif what == "restored":
            cont.restore(db, option, body_int(form.get("index"), -1), user.id)
            notice = "Resource available again"
        elif what == "draft":
            if case.status not in ("qualified", "options_ready"):
                raise ValueError("The consequences were signed with the decision")
            cons.auto_project_from_case(db, case.id, user.id)
            notice = "Expected consequences drafted from the option"
        elif what in DRIFT_ANSWERS:
            notice = _answer_drift(db, case, what, form, user)
        elif what == "actuals":
            proj = db.query(ConsequenceProjection).filter_by(case_id=case_id, is_active=True).first()
            if proj is None:
                raise ValueError("Nothing is followed yet")
            events = cons.record_actuals(db, proj, dict(zip(form.getlist("res"), form.getlist("consumed"))),
                                         dict(zip(form.getlist("mark"), form.getlist("reached"))))
            notice = f"Observations saved, {len(events)} new drift(s)"
        else:
            raise ValueError("Unknown request")
    except ValueError as exc:
        db.rollback()
        return _back(url, error=str(exc))
    log_action(db, user, "updated", f"{notice} — Case #{case_id}", entity_type="decision_case",
               entity_id=str(case_id), project_id=project_id)
    from packages.decisions.services.case_journey_service import hand_over
    hand_over(db, case, user.id)
    db.commit()
    return _back(url, notice=notice)
