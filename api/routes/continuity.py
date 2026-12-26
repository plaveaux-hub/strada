"""
api/routes/continuity.py — JSON API for the doctrine-continuity objects.

Operating-model epochs, legacy (sediment) items, framework registry/coverage, ExCom decisions and
the designation of the project's CDO. Reads: any project member. Writes: analyst or project admin
(CDO designation: project admin only). Mounted under /api/v1/projects.
"""
import logging
from datetime import date
from typing import Optional

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from core.auth import get_current_user, get_project_role, is_project_cdo, log_action
from core.database import get_db
from core.models import (
    ExComDecision, Framework, FrameworkCoverage, LegacyItem, OperatingModelEpoch, ProjectMember,
)
from packages.continuity.services import continuity_service as svc

logger = logging.getLogger("strada.continuity")
router = APIRouter()

_WRITE_ROLES = ("admin", "analyst")


def _err(msg: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": msg}, status_code=status)


def _access(request: Request, db: Session, project_id: int, write: bool = False, admin: bool = False,
            cdo: bool = False):
    """Return (user, error_response)."""
    user = get_current_user(request, db)
    if not user:
        return None, _err("Not authenticated", 401)
    role = get_project_role(db, user, project_id)
    if role is None:
        return None, _err("No access to this project", 403)
    if admin and role != "admin":
        return None, _err("Project admin role required", 403)
    if write and role not in _WRITE_ROLES and not (cdo and is_project_cdo(db, user, project_id)):
        return None, _err("Insufficient role", 403)
    return user, None


def _date(value, field: str) -> date:
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        raise svc.ContinuityError(f"{field} must be an ISO date (YYYY-MM-DD)")


def _epoch(e: OperatingModelEpoch) -> dict:
    return {"id": e.id, "label": e.label, "mode_observed": e.mode_observed, "mode_target": e.mode_target,
            "started_on": e.started_on.isoformat(), "ended_on": e.ended_on.isoformat() if e.ended_on else None,
            "rupture_trigger": e.rupture_trigger, "notes": e.notes}


def _legacy(i: LegacyItem) -> dict:
    return {"id": i.id, "kind": i.kind, "label": i.label, "status": i.status, "dc_anchor_id": i.dc_anchor_id,
            "epoch_id": i.epoch_id, "annual_cost": float(i.annual_cost) if i.annual_cost is not None else None,
            "decision_case_id": i.decision_case_id, "notes": i.notes}


# ── Reports ──────────────────────────────────────────────────────────────────

@router.get("/{project_id}/continuity/report")
def continuity_report(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, err = _access(request, db, project_id)
    if err:
        return err
    return JSONResponse(svc.continuity_report(db, project_id))


@router.get("/{project_id}/continuity/legacy-debt")
def legacy_debt(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, err = _access(request, db, project_id)
    if err:
        return err
    return JSONResponse(svc.legacy_debt(db, project_id))


# ── Epochs ───────────────────────────────────────────────────────────────────

@router.get("/{project_id}/continuity/epochs")
def list_epochs(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, err = _access(request, db, project_id)
    if err:
        return err
    rows = (db.query(OperatingModelEpoch).filter(OperatingModelEpoch.project_id == project_id)
            .order_by(OperatingModelEpoch.started_on).all())
    return JSONResponse({"epochs": [_epoch(e) for e in rows]})


@router.post("/{project_id}/continuity/epochs")
def create_epoch(request: Request, project_id: int, payload: Optional[dict] = Body(default=None),
                 db: Session = Depends(get_db)):
    user, err = _access(request, db, project_id, write=True)
    if err:
        return err
    p = payload or {}
    try:
        e = svc.open_epoch(
            db, project_id, user.id, mode_observed=p.get("mode_observed"),
            started_on=_date(p.get("started_on"), "started_on"), mode_target=p.get("mode_target"),
            rupture_trigger=p.get("rupture_trigger"), label=p.get("label"), notes=p.get("notes"),
        )
    except svc.ContinuityError as exc:
        return _err(str(exc))
    log_action(db, user, "open_epoch", f"Operating-model epoch '{e.mode_observed}' opened",
               entity_type="operating_model_epoch", entity_id=str(e.id), project_id=project_id)
    db.commit()
    return JSONResponse(_epoch(e), status_code=201)


# ── Legacy items ─────────────────────────────────────────────────────────────

@router.get("/{project_id}/continuity/legacy")
def list_legacy(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, err = _access(request, db, project_id)
    if err:
        return err
    rows = db.query(LegacyItem).filter(LegacyItem.project_id == project_id).order_by(LegacyItem.id).all()
    return JSONResponse({"items": [_legacy(i) for i in rows]})


@router.post("/{project_id}/continuity/legacy")
def create_legacy(request: Request, project_id: int, payload: Optional[dict] = Body(default=None),
                  db: Session = Depends(get_db)):
    user, err = _access(request, db, project_id, write=True)
    if err:
        return err
    p = payload or {}
    try:
        item = svc.add_legacy_item(
            db, project_id, user.id, kind=p.get("kind"), label=p.get("label"),
            dc_anchor_id=p.get("dc_anchor_id"), epoch_id=p.get("epoch_id"),
            status=p.get("status") or "kept", annual_cost=p.get("annual_cost"), notes=p.get("notes"),
        )
    except svc.ContinuityError as exc:
        return _err(str(exc))
    db.commit()
    return JSONResponse(_legacy(item), status_code=201)


@router.post("/{project_id}/continuity/legacy/{item_id}/status")
def set_legacy_status(request: Request, project_id: int, item_id: int,
                      payload: Optional[dict] = Body(default=None), db: Session = Depends(get_db)):
    user, err = _access(request, db, project_id, write=True)
    if err:
        return err
    item = db.query(LegacyItem).filter(LegacyItem.id == item_id, LegacyItem.project_id == project_id).first()
    if item is None:
        return _err("Legacy item not found", 404)
    p = payload or {}
    try:
        svc.set_legacy_status(db, item, p.get("status"), p.get("decision_case_id"))
    except svc.ContinuityError as exc:
        return _err(str(exc))
    db.commit()
    return JSONResponse(_legacy(item))


# ── Frameworks ───────────────────────────────────────────────────────────────

@router.get("/{project_id}/continuity/frameworks")
def list_frameworks(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, err = _access(request, db, project_id)
    if err:
        return err
    out = []
    for fw in db.query(Framework).filter(Framework.project_id == project_id).order_by(Framework.name).all():
        cov = db.query(FrameworkCoverage).filter(FrameworkCoverage.framework_id == fw.id).all()
        out.append({"id": fw.id, "name": fw.name, "version": fw.version, "description": fw.description,
                    "coverage": [{"dc_anchor_id": c.dc_anchor_id, "rating": c.rating, "rationale": c.rationale}
                                 for c in cov]})
    return JSONResponse({"frameworks": out})


@router.post("/{project_id}/continuity/frameworks")
def create_framework(request: Request, project_id: int, payload: Optional[dict] = Body(default=None),
                     db: Session = Depends(get_db)):
    user, err = _access(request, db, project_id, write=True)
    if err:
        return err
    p = payload or {}
    try:
        fw = svc.add_framework(db, project_id, user.id, name=p.get("name"),
                               version=p.get("version"), description=p.get("description"))
    except svc.ContinuityError as exc:
        return _err(str(exc))
    db.commit()
    return JSONResponse({"id": fw.id, "name": fw.name}, status_code=201)


@router.post("/{project_id}/continuity/frameworks/{framework_id}/coverage")
def set_coverage(request: Request, project_id: int, framework_id: int,
                 payload: Optional[dict] = Body(default=None), db: Session = Depends(get_db)):
    user, err = _access(request, db, project_id, write=True)
    if err:
        return err
    fw = db.query(Framework).filter(Framework.id == framework_id, Framework.project_id == project_id).first()
    if fw is None:
        return _err("Framework not found", 404)
    p = payload or {}
    try:
        cov = svc.set_framework_coverage(db, framework_id, p.get("dc_anchor_id"), p.get("rating"),
                                         p.get("rationale"))
    except svc.ContinuityError as exc:
        return _err(str(exc))
    db.commit()
    return JSONResponse({"framework_id": framework_id, "dc_anchor_id": cov.dc_anchor_id, "rating": cov.rating})


# ── ExCom decision and CDO designation ───────────────────────────────────────

@router.get("/{project_id}/decisions/{case_id}/excom-decision")
def get_excom_decisions(request: Request, project_id: int, case_id: int, db: Session = Depends(get_db)):
    user, err = _access(request, db, project_id)
    if err:
        return err
    rows = (db.query(ExComDecision)
            .filter(ExComDecision.case_id == case_id, ExComDecision.project_id == project_id)
            .order_by(ExComDecision.decided_on, ExComDecision.id).all())
    return JSONResponse({"decisions": [
        {"id": r.id, "outcome": r.outcome, "decided_by": r.decided_by, "decided_on": r.decided_on.isoformat(),
         "rationale": r.rationale, "reference": r.reference} for r in rows],
        "approved": svc.has_excom_approval(db, case_id)})


@router.post("/{project_id}/decisions/{case_id}/excom-decision")
def post_excom_decision(request: Request, project_id: int, case_id: int,
                        payload: Optional[dict] = Body(default=None), db: Session = Depends(get_db)):
    user, err = _access(request, db, project_id, write=True, cdo=True)
    if err:
        return err
    p = payload or {}
    try:
        rec = svc.record_excom_decision(
            db, project_id, case_id, user.id, outcome=p.get("outcome"), decided_by=p.get("decided_by"),
            decided_on=_date(p.get("decided_on"), "decided_on"), rationale=p.get("rationale"),
            reference=p.get("reference"))
    except svc.ContinuityError as exc:
        return _err(str(exc))
    log_action(db, user, "record_excom_decision", f"ExCom decision '{rec.outcome}' recorded on case #{case_id}",
               entity_type="decision_case", entity_id=str(case_id), project_id=project_id)
    db.commit()
    return JSONResponse({"id": rec.id, "outcome": rec.outcome}, status_code=201)


@router.put("/{project_id}/continuity/cdo")
def designate_cdo(request: Request, project_id: int, payload: Optional[dict] = Body(default=None),
                  db: Session = Depends(get_db)):
    """Designate (or withdraw) the project's CDO. Several members may carry the flag."""
    user, err = _access(request, db, project_id, admin=True)
    if err:
        return err
    p = payload or {}
    member = db.query(ProjectMember).filter(ProjectMember.project_id == project_id,
                                            ProjectMember.user_id == p.get("user_id")).first()
    if member is None:
        return _err("User is not a member of this project", 404)
    member.is_cdo = bool(p.get("is_cdo", True))
    log_action(db, user, "designate_cdo", f"CDO flag set to {member.is_cdo} for user #{member.user_id}",
               entity_type="project_member", entity_id=str(member.user_id), project_id=project_id)
    db.commit()
    return JSONResponse({"user_id": member.user_id, "is_cdo": member.is_cdo})
