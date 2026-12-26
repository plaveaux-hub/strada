"""Proposals to change the DOM reference (V75-8, SPEC-reference-relation-proposals).

Project side (alignment work: admin, analyst, semantic engineer): propose, list, export to the author.
Exchange (proposal_exchange_service): share, opinions, notes and messages by the semantic engineers, validation by a CDO.
Installation side (STRADA admin): every proposal, the field evidence, the author's decision, the pool pack.
Nothing here changes the reference relations or a project's relations."""
from __future__ import annotations

import json
import logging
from urllib.parse import quote

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from core.auth import (
    can_align, get_current_user, get_project_role, get_sidebar_context_for_user, log_action,
)
from core.database import get_db

logger = logging.getLogger("strada.reference_proposals")
router = APIRouter(tags=["reference-proposals"])


def _svc():
    from packages.readiness.services import reference_proposal_service as rps
    return rps


@router.post("/projects/{project_id}/reference-proposals/export")
def export_project_proposals(request: Request, project_id: int, db: Session = Depends(get_db)):
    """CSV of the project's open proposals, for the author; they become 'sent'."""
    user = get_current_user(request, db)
    if not user or not can_align(db, user, project_id):
        return JSONResponse({"ok": False, "error": "Insufficient role for this action"}, status_code=403)
    body = _svc().export_csv(db, project_id=project_id)
    log_action(db, user, "exported", "Proposals to the DOM model exported", entity_type="project",
               entity_id=str(project_id), project_id=project_id)
    db.commit()
    return Response(body, media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="dom_reference_proposals_p{project_id}.csv"'})


@router.post("/projects/{project_id}/reference-proposals")
async def create_proposal(request: Request, project_id: int, db: Session = Depends(get_db)):
    """Propose a change of the DOM reference: flag a reference relation, propose a missing one, a default
    prerequisite or a readiness profile. JSON body."""
    user = get_current_user(request, db)
    if not user or not can_align(db, user, project_id):
        return JSONResponse({"ok": False, "error": "Insufficient role for this action"}, status_code=403)
    try:
        b = await request.json()
    except (ValueError, json.JSONDecodeError):
        return JSONResponse({"ok": False, "error": "JSON body expected"}, status_code=400)
    evidence = b.get("evidence")
    if isinstance(evidence, str):
        evidence = {"notes": evidence.strip()} if evidence.strip() else None
    try:
        p = _svc().create(db, project_id=project_id, user_id=user.id, object=b.get("object") or "relation",
                          kind=b.get("kind") or "", source=b.get("source") or "", target=b.get("target") or None,
                          relation_type=b.get("type") or None, proposed_type=b.get("proposed_type") or None,
                          proposed_weight=b.get("proposed_weight"), proposed_level=b.get("proposed_level"),
                          reason=b.get("reason") or "", pool_reason=b.get("pool_reason") or "", evidence=evidence)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    log_action(db, user, "created", f"Proposal to the DOM model: {p.kind} {p.source_dc_id} → {p.target_dc_id}",
               entity_type="reference_proposal", entity_id=str(p.id), project_id=project_id)
    db.commit()
    return JSONResponse({"ok": True, "id": p.id})


# ── the exchange: share → opinions and messages → CDO → author ───────────────

def _pex():
    from packages.readiness.services import proposal_exchange_service as pex
    return pex


def _enter(request: Request, db: Session, project_id: int, proposal_id: int):
    """(user, proposal, error response) for a member of the project looking at its own or a shared proposal."""
    user = get_current_user(request, db)
    if not user:
        return None, None, RedirectResponse("/login", status_code=303)
    if get_project_role(db, user, project_id) is None:
        return None, None, HTMLResponse("Access to this project is not authorised.", status_code=403)
    try:
        return user, _pex().get_visible(db, project_id, proposal_id), None
    except LookupError:
        return None, None, HTMLResponse("Not found", status_code=404)


def _to(project_id: int, proposal_id: int, *, error: str = "", notice: str = "", anchor: str = ""):
    q = f"?error={quote(error)}" if error else (f"?notice={quote(notice)}" if notice else "")
    return RedirectResponse(f"/projects/{project_id}/reference-proposals/{proposal_id}{q}{anchor}", status_code=303)


def _refused():
    return HTMLResponse("Insufficient role for this action", status_code=403)


@router.get("/projects/{project_id}/reference-proposals/{proposal_id}", response_class=HTMLResponse)
def proposal_page(request: Request, project_id: int, proposal_id: int, db: Session = Depends(get_db)):
    user, p, resp = _enter(request, db, project_id, proposal_id)
    if resp:
        return resp
    pex, rps = _pex(), _svc()
    own, engineer = p.project_id == project_id, pex.is_engineer(db, user, project_id)
    ctx = get_sidebar_context_for_user(db, project_id, user.id, user=user)
    ctx.update({
        "request": request, "current_user": user, "data_context": "ev", "P": pex.detail(db, p, project_id),
        "T": pex.thread(db, p, project_id=project_id, user_id=user.id), "open": p.status in rps.OPEN,
        "is_engineer": engineer, "can_align": can_align(db, user, project_id),
        "can_steer": own and pex.may_steer(db, user, p), "can_validate": own and pex.may_validate(db, user, p),
        "can_message": engineer or (own and p.proposed_by == user.id),
        "recipients": sorted(((i, n) for i, (n, _p) in pex.engineers(db).items() if i != user.id), key=lambda x: x[1]),
        "error": request.query_params.get("error"), "notice": request.query_params.get("notice"),
        "smtp": False, "n_holders": 0, "n_mails": 0})
    if own and p.shared_at is None:
        smtp = pex.smtp_ready(db)
        ctx.update({"smtp": smtp, "n_holders": len([u for u in pex.holders(db, p) if u != user.id]),
                    "n_mails": len(pex.holder_mails(db, p, "shared", sender_id=user.id)) if smtp else 0})
    return request.app.state.templates.TemplateResponse(request, "semantic/proposal.html", ctx)


@router.post("/projects/{project_id}/reference-proposals/{proposal_id}/share")
async def share_proposal(request: Request, project_id: int, proposal_id: int, tasks: BackgroundTasks,
                         db: Session = Depends(get_db)):
    """Share with every semantic engineer of the installation; the holders of the capabilities are told."""
    user, p, resp = _enter(request, db, project_id, proposal_id)
    if resp:
        return resp
    pex = _pex()
    if p.project_id != project_id or not pex.may_steer(db, user, p):
        return _refused()
    try:
        pex.share(db, p, user_id=user.id, reason=str((await request.form()).get("reason") or ""))
    except ValueError as exc:
        return _to(project_id, proposal_id, error=str(exc))
    held = pex.holders(db, p)
    eng = {u: pr for u, (_n, pr) in pex.engineers(db).items() if u not in held}
    pex.tell(db, p, eng, "A semantic engineer shares a proposal to the DOM model: your project's opinion is awaited.",
             sender_id=user.id)
    n = pex.tell(db, p, held, "A proposal to the DOM model concerns a capability you hold.", sender_id=user.id)
    mails = pex.holder_mails(db, p, "shared", sender_id=user.id) if pex.smtp_ready(db) else []
    log_action(db, user, "updated", f"Proposal to the DOM model {p.id} shared; {n} holder(s) told, {len(mails)} by e-mail",
               entity_type="reference_proposal", entity_id=str(p.id), project_id=project_id)
    db.commit()
    if mails:
        tasks.add_task(pex.send_mails, mails)
    return _to(project_id, proposal_id, notice="Shared with the semantic engineers.")


@router.post("/projects/{project_id}/reference-proposals/{proposal_id}/opinion")
async def give_opinion(request: Request, project_id: int, proposal_id: int, db: Session = Depends(get_db)):
    """The opinion of the project, given by its semantic engineers only (decided 24 December 2026)."""
    user, p, resp = _enter(request, db, project_id, proposal_id)
    if resp:
        return resp
    pex = _pex()
    if not pex.is_engineer(db, user, project_id):
        return _refused()
    f = await request.form()
    try:
        o = pex.give_opinion(db, p, project_id=project_id, user_id=user.id, opinion=str(f.get("opinion") or ""),
                             reason=str(f.get("reason") or ""))
    except ValueError as exc:
        return _to(project_id, proposal_id, error=str(exc))
    log_action(db, user, "updated", f"Opinion on proposal {p.id}: {o.opinion}", entity_type="reference_proposal",
               entity_id=str(p.id), project_id=project_id)
    db.commit()
    return _to(project_id, proposal_id, notice="Opinion recorded.")


@router.post("/projects/{project_id}/reference-proposals/{proposal_id}/submit")
def submit_proposal(request: Request, project_id: int, proposal_id: int, db: Session = Depends(get_db)):
    user, p, resp = _enter(request, db, project_id, proposal_id)
    if resp:
        return resp
    pex = _pex()
    if p.project_id != project_id or not pex.may_steer(db, user, p):
        return _refused()
    try:
        pex.submit(db, p, user_id=user.id)
    except ValueError as exc:
        return _to(project_id, proposal_id, error=str(exc))
    pex.tell_cdos(db, p, "A proposal to the DOM model waits for your validation.", sender_id=user.id)
    log_action(db, user, "updated", f"Proposal to the DOM model {p.id} submitted to the CDO",
               entity_type="reference_proposal", entity_id=str(p.id), project_id=project_id)
    db.commit()
    return _to(project_id, proposal_id, notice="Submitted to the CDO.")


@router.post("/projects/{project_id}/reference-proposals/{proposal_id}/cdo")
async def cdo_decision(request: Request, project_id: int, proposal_id: int, db: Session = Depends(get_db)):
    """Validation by any designated CDO of the project; only a validated proposal reaches the author."""
    user, p, resp = _enter(request, db, project_id, proposal_id)
    if resp:
        return resp
    pex = _pex()
    if p.project_id != project_id or not pex.may_validate(db, user, p):
        return _refused()
    f = await request.form()
    try:
        pex.cdo_decide(db, p, user_id=user.id, decision=str(f.get("decision") or ""), note=str(f.get("note") or ""))
    except ValueError as exc:
        return _to(project_id, proposal_id, error=str(exc))
    done = p.cdo_decision == "validated"
    pex.tell(db, p, {u: project_id for u in (p.proposed_by, p.submitted_by) if u},
             "The CDO validated your proposal to the DOM model: it goes to the author." if done
             else "The CDO sent your proposal to the DOM model back, with a reason.", sender_id=user.id)
    log_action(db, user, "updated", f"Proposal to the DOM model {p.id} {p.cdo_decision} by the CDO",
               entity_type="reference_proposal", entity_id=str(p.id), project_id=project_id)
    db.commit()
    return _to(project_id, proposal_id, notice="Validated." if done else "Sent back.")


@router.post("/projects/{project_id}/reference-proposals/{proposal_id}/messages")
async def write_message(request: Request, project_id: int, proposal_id: int, db: Session = Depends(get_db)):
    """A note for the project (whoever may align), or a message for the engineers (semantic engineers, proposer)."""
    user, p, resp = _enter(request, db, project_id, proposal_id)
    if resp:
        return resp
    pex = _pex()
    f = await request.form()
    kind = str(f.get("kind") or "message")
    proposer = p.project_id == project_id and p.proposed_by == user.id
    allowed = can_align(db, user, project_id) if kind == "note" else (pex.is_engineer(db, user, project_id) or proposer)
    if not allowed:
        return _refused()
    raw = str(f.get("recipient_id") or "")
    try:
        m = pex.add_message(db, p, project_id=project_id, user_id=user.id, kind=kind, body=str(f.get("body") or ""),
                            recipient_id=int(raw) if raw.isdigit() else None)
    except ValueError as exc:
        return _to(project_id, proposal_id, error=str(exc))
    if m.kind == "message":
        pex.tell(db, p, pex.thread_people(db, p, m.recipient_id), "New message on a proposal to the DOM model.",
                 sender_id=user.id)
    db.commit()
    return _to(project_id, proposal_id, anchor="#notes" if m.kind == "note" else "#messages")


@router.post("/projects/{project_id}/reference-proposals/{proposal_id}/messages/{message_id}/remove")
def remove_message(request: Request, project_id: int, proposal_id: int, message_id: int, db: Session = Depends(get_db)):
    user, p, resp = _enter(request, db, project_id, proposal_id)
    if resp:
        return resp
    try:
        _pex().remove_message(db, p, message_id=message_id, user_id=user.id)
    except ValueError as exc:
        return _to(project_id, proposal_id, error=str(exc))
    db.commit()
    return _to(project_id, proposal_id, anchor="#messages")


def _admin(request: Request, db: Session):
    user = get_current_user(request, db)
    return user if user and getattr(user, "role", "") == "admin" else None


@router.get("/admin/reference-proposals", response_class=HTMLResponse)
def admin_proposals(request: Request, db: Session = Depends(get_db)):
    """Every proposal of the installation, the field evidence of the project layers, the decisions."""
    user = _admin(request, db)
    if user is None:
        return RedirectResponse(url="/", status_code=303)
    rps, pex = _svc(), _pex()
    rows = rps.listing(db)
    objs = {p.id: p for p in rps.proposals(db)}
    counts = pex.opinion_counts(db, objs)
    for r in rows:
        c = counts.get(r["id"], {})
        r.update({"stage": pex.stage(objs[r["id"]]), "ready": rps.ready_for_author(objs[r["id"]]),
                  "contest": c.get("contest", 0), "contests": c.get("contests", [])})
    # what the author can decide first, then what most projects observe
    rows.sort(key=lambda r: (r["stage"] in ("accepted", "declined"), not r["ready"], -r["projects"], -r["id"]))
    return request.app.state.templates.TemplateResponse(request, "auth/reference_proposals.html", {
        "current_user": user, "rows": rows, "evidence": rps.field_evidence(db),
        "projects": rps.project_names(db, {r["project_id"] for r in rows}), "owl_version": rps.current_owl_version()})


@router.post("/admin/reference-proposals/export")
def admin_export(request: Request, db: Session = Depends(get_db)):
    user = _admin(request, db)
    if user is None:
        return JSONResponse({"ok": False, "error": "STRADA admin only"}, status_code=403)
    body = _svc().export_csv(db)
    log_action(db, user, "exported", "All proposals to the DOM model exported", entity_type="reference_proposal")
    db.commit()
    return Response(body, media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="dom_reference_proposals.csv"'})


@router.post("/admin/reference-proposals/pool-pack")
async def admin_pool_pack(request: Request, db: Session = Depends(get_db)):
    """The pack for the shared pool: DOM ids, change, reason for the pool, number of projects — nothing else.
    ``mark=1`` records the proposals as pooled (after the admin reviewed the pack)."""
    user = _admin(request, db)
    if user is None:
        return JSONResponse({"ok": False, "error": "STRADA admin only"}, status_code=403)
    form = await request.form()
    mark = form.get("mark") in ("1", "on", "true")
    pack = _svc().pool_pack(db, mark_pooled=mark)
    if mark:
        log_action(db, user, "exported", f"{len(pack['proposals'])} proposal(s) to the DOM model pooled",
                   entity_type="reference_proposal")
        db.commit()
    return Response(json.dumps(pack, indent=2, ensure_ascii=False), media_type="application/json",
                    headers={"Content-Disposition": 'attachment; filename="dom_reference_pool_pack.json"'})


@router.post("/admin/reference-proposals/{proposal_id}/decision")
async def admin_decision(request: Request, proposal_id: int, tasks: BackgroundTasks, db: Session = Depends(get_db)):
    """Record the author's decision (accepted / declined) on a proposal. When it was shared, every semantic engineer
    and the holders of the capabilities are told."""
    user = _admin(request, db)
    if user is None:
        return JSONResponse({"ok": False, "error": "STRADA admin only"}, status_code=403)
    form = await request.form()
    try:
        p = _svc().decide(db, proposal_id=proposal_id, decision=str(form.get("decision") or ""), user_id=user.id,
                          note=str(form.get("note") or ""))
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    log_action(db, user, "updated", f"Proposal to the DOM model {p.id}: {p.status}",
               entity_type="reference_proposal", entity_id=str(p.id), project_id=p.project_id)
    mails = _tell_decision(db, p, user)
    db.commit()
    if mails:
        tasks.add_task(_pex().send_mails, mails)
    return RedirectResponse(url="/admin/reference-proposals", status_code=303)


def _tell_decision(db: Session, p, user) -> list:
    pex = _pex()
    if p.shared_at is None:
        pex.tell(db, p, {p.proposed_by: p.project_id} if p.proposed_by and p.project_id else {},
                 f"The author {p.status} your proposal to the DOM model.", sender_id=user.id)
        return []
    people = {u: pr for u, (_n, pr) in pex.engineers(db).items()}
    people.update(pex.holders(db, p))
    if p.proposed_by and p.project_id:
        people[p.proposed_by] = p.project_id
    pex.tell(db, p, people, f"The author of the DOM model {p.status} a proposal.", sender_id=user.id)
    return pex.holder_mails(db, p, p.status, sender_id=user.id) if pex.smtp_ready(db) else []
