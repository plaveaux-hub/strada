import os
from core.api_helpers import body_rows, body_text
from core.uploads import read_upload
"""
Organisational Units routes — with L1/L2/L3 DOM DC support
"""
import logging
logger = logging.getLogger("strada.org_units")
from fastapi import APIRouter, Request, Depends
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy.orm import Session
from core.errors import LLMBackendUnavailable
from core.database import get_db
from core.ai_json import safe_json_field
from core.models import (
    Project, DocumentPassage,
    DOMNode, OrgUnit, OrgUnitRelation, OrgUnitDCLink,
    Signal, AnalysisRun
)
import json as _json
from core.auth import get_current_user, get_sidebar_context_for_user, get_project_role, log_action
from core.models import get_setting
from packages.org_units.services.ou_import_service import import_org_units, preview_import
from core.temporal import observed_on
from starlette.concurrency import run_in_threadpool  # slow sync work off the event loop

router = APIRouter()

OU_TYPES = [
    "enterprise", "headquarters", "business_unit", "division", "department",
    "team", "committee", "region", "country",
    "cdo_office", "cfo_office", "cto_office", "data_office",
    "legal", "hr", "it_digital", "operations", "finance",
    "governance", "audit",
    "supplier", "partner", "regulator",   # external entities — kept separate
    "person", "role",
    "custom",
]

# External entity types — AI discovery should NOT include these in org structure
_EXTERNAL_TYPES = {"supplier", "partner", "regulator", "external"}
RACI_ROLES = ["R", "A", "C", "I"]
DOM_LEVELS = ["macro_process", "l2_capability", "l3_sub_capability"]


# ── helpers ────────────────────────────────────────────────────────────────
_MACRO_ORDER = {"GOVERN": 0, "MANAGE": 1, "BUILD": 2, "RUN": 3}

def _get_all_dom_dcs(db: Session) -> list:
    """Return L1 + L2 + L3 DOM nodes ordered GOVERN→MANAGE→BUILD→RUN."""
    nodes = (
        db.query(DOMNode)
        .filter(DOMNode.level.in_(DOM_LEVELS))
        .all()
    )
    nodes.sort(key=lambda n: (
        _MACRO_ORDER.get(n.id.split(".")[0], 99),
        n.id
    ))
    return nodes




def _build_graph(units: list, relations: list) -> dict:
    """
    Build a graph representation of OrgUnits and their relations.

    Returns:
        {
          "nodes": [{id, name, type, territory, status, ...}],
          "edges": [{id, source, target, relation_type, is_primary, valid_to}],
          "roots": [node_ids]   # nodes with no incoming 'part_of' or 'reports_to' edge
        }
    """
    nodes = [
        {
            "id":               u.id,
            "name":             u.name,
            "type":             u.type,
            "territory":        u.territory or "",
            "status":           u.status,
            "valid_from":       u.valid_from or "",
            "valid_to":         u.valid_to or "",
            "source":           u.source,
            "notes":            u.notes or "",
            "description":      u.description or "",
            "responsible_name": getattr(u, "responsible_name", None) or "",
        }
        for u in units
    ]

    edges = []
    for r in relations:
        src = r.source_ou_id or r.child_ou_id
        tgt = r.target_ou_id or r.parent_ou_id
        if src and tgt:
            edges.append({
                "id":            r.id,
                "source":        src,
                "target":        tgt,
                "relation_type": r.relation_type or "part_of",
                "is_primary":    bool(r.is_primary),
                "valid_to":      r.valid_to or "",
            })

    # Roots = nodes that have no incoming structural edge (part_of / reports_to)
    structural = {"part_of", "reports_to"}
    has_parent = {e["source"] for e in edges if e["relation_type"] in structural and not e["valid_to"]}
    roots = [n["id"] for n in nodes if n["id"] not in has_parent]

    return {"nodes": nodes, "edges": edges, "roots": roots}


def _build_tree(units: list) -> list:
    """Legacy tree builder — kept for template backward compat."""
    by_id = {u.id: {
        "id": u.id, "name": u.name, "type": u.type,
        "territory": u.territory, "status": u.status,
        "valid_from": u.valid_from, "valid_to": u.valid_to,
        "source": u.source, "notes": u.notes or "",
        "description": u.description or "",
        "responsible_name": getattr(u, "responsible_name", None) or "",
        "children": []
    } for u in units}
    roots = []
    for u in units:
        node = by_id[u.id]
        if u.parent_id and u.parent_id in by_id:
            by_id[u.parent_id]["children"].append(node)
        else:
            roots.append(node)
    return roots


def _get_or_create_org_run(db, project_id: int, user_id: int) -> AnalysisRun:
    """
    Find or create the singleton AnalysisRun used for organisational Signals.
    One per project, label='org_change', status='completed'.
    """
    run = (
        db.query(AnalysisRun)
        .filter(AnalysisRun.project_id == project_id,
                AnalysisRun.label == "org_change")
        .first()
    )
    if run:
        return run

    # Get next run_number for this project
    from sqlalchemy import func
    max_num = db.query(func.max(AnalysisRun.run_number)).filter(
        AnalysisRun.project_id == project_id
    ).scalar() or 0

    run = AnalysisRun(
        project_id=project_id,
        launched_by=user_id,
        run_number=max_num + 1,
        label="org_change",
        description="System run — organisational change signals",
        status="completed",
        document_count=0,
        passage_count=0,
        signals_created=0,
    )
    db.add(run); db.flush()
    return run


def _create_org_signal(db, project_id, ou, change_type, reason, user_id):
    """
    Generate a People-dimension Signal for an organisational change.
    Uses the singleton org_change AnalysisRun as container.
    After creation, runs tension detection on the same DC anchor.
    """
    run = _get_or_create_org_run(db, project_id, user_id)

    # Find DC links for this OU (R or A) to anchor the signal
    links = db.query(OrgUnitDCLink).filter(
        OrgUnitDCLink.org_unit_id == ou.id,
        OrgUnitDCLink.raci_role.in_(["R", "A"]),
        OrgUnitDCLink.valid_to.is_(None)
    ).all()
    dc_anchor = links[0].dom_dc_id if links else None

    labels = {
        "dissolved": "dissolution",
        "moved": "restructuring",
        "merged": "merger",
        "restructured": "restructuring",
    }
    sig = Signal(
        analysis_run_id=run.id,
        project_id=project_id,
        description=(
            f"Organisational change: {ou.name} ({ou.type}) — "
            f"{labels.get(change_type, change_type)}. {reason or ''}"
        ),
        temporality="present",
        **observed_on(),
        ppsd_dimension="people",
        motivation="risk",
        direction="uncertain",
        dc_anchor_id=dc_anchor,
        intensity="moderate",
        ai_confidence="high",
        status="proposed",
        signal_class="risk",
        temporal_status="active",
    )
    db.add(sig); db.flush()

    # Update run counter
    run.signals_created = (run.signals_created or 0) + 1

    # Detect tensions: find existing validated signals on same DC
    if dc_anchor:
        _detect_org_tensions(db, project_id, sig, dc_anchor)

    return sig


def _detect_org_tensions(db, project_id: int, new_sig: Signal, dc_anchor: str):
    """
    After generating an org Signal, check for tension with existing signals
    on the same DC anchor that have opposing direction.
    Marks both signals with temporal_status='tension' and links them.
    """
    peers = db.query(Signal).filter(
        Signal.project_id == project_id,
        Signal.id != new_sig.id,
        Signal.dc_anchor_id == dc_anchor,
        Signal.status.in_(["validated", "reformulated", "proposed"]),
        Signal.temporal_status != "superseded",
        Signal.direction.in_(["reinforcement", "degradation"]),
    ).all()

    tensions = []
    for peer in peers:
        directions = {new_sig.direction, peer.direction}
        if directions == {"reinforcement", "degradation"}:
            # Link both
            _add_tension_link_org(new_sig, peer.id)
            _add_tension_link_org(peer, new_sig.id)
            new_sig.temporal_status = "tension"
            peer.temporal_status   = "tension"
            tensions.append(peer.id)

    return tensions


def _add_tension_link_org(sig: Signal, other_id: int):
    """Idempotent — add other_id to sig.tension_with_signal_ids."""
    existing = safe_json_field(sig.tension_with_signal_ids or "[]", default=[], expect_type=list)
    if other_id not in existing:
        existing.append(other_id)
        sig.tension_with_signal_ids = _json.dumps(existing)


# ── Main page ──────────────────────────────────────────────────────────────
@router.get("/{project_id}/org", response_class=HTMLResponse)
def org_page(request: Request, project_id: int, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/login")

    project = db.get(Project, project_id)
    if not project:
        return HTMLResponse("Not found", status_code=404)

    units = (
        db.query(OrgUnit)
        .filter(OrgUnit.project_id == project_id)
        .order_by(OrgUnit.type, OrgUnit.name)
        .all()
    )
    dc_links = (
        db.query(OrgUnitDCLink)
        .filter(OrgUnitDCLink.project_id == project_id)
        .all()
    )
    relations = (
        db.query(OrgUnitRelation)
        .filter(OrgUnitRelation.project_id == project_id)
        .order_by(OrgUnitRelation.created_at.desc())
        .limit(50).all()
    )
    dom_dcs_all = _get_all_dom_dcs(db)
    dom_dc_map  = {n.id: n for n in dom_dcs_all}
    # JSON-ready DC map for the client (built server-side to avoid Jinja control flow inside the script)
    dom_dc_map_json = {
        str(n.id): {"label": n.label_en, "level": n.level, "parent_id": n.parent_id}
        for n in dom_dcs_all
    }
    import json as _json_
    links_by_ou_raw = {}
    for lk in dc_links:
        links_by_ou_raw.setdefault(lk.org_unit_id, []).append({
            "id": lk.id,
            "dom_dc_id": lk.dom_dc_id,
            "raci_role": lk.raci_role,
            "valid_from": lk.valid_from or "",
            "valid_to": lk.valid_to or "",
            "notes": lk.notes or "",
            "source": lk.source or "manual",
        })
    links_by_ou = _json_.dumps(links_by_ou_raw)

    user_project_role = get_project_role(db, user, project_id)
    is_project_admin = user_project_role == "admin" or (
        hasattr(user, "role") and user.role == "admin"
    )
    is_writer = user_project_role in ("admin", "analyst") or (
        hasattr(user, "role") and user.role == "admin"
    )

    ctx = get_sidebar_context_for_user(db, project_id, user.id, user=user)
    graph = _build_graph(units, relations)
    ctx.update({
        "request": request,
        "data_context": "org", "current_user": user, "project": project,
        "user_project_role": user_project_role,
        "is_writer": is_writer,
        "is_project_admin": is_project_admin,
        "units": units, "tree": _build_tree(units),
        "graph": graph,
        "graph_json": _json_.dumps(graph),
        "dc_links": dc_links, "links_by_ou": links_by_ou, "links_by_ou_raw": links_by_ou_raw,
        "dom_dc_map": dom_dc_map,
        "dom_dc_map_json": dom_dc_map_json,
        "dom_dcs_all": dom_dcs_all,
        "relations": relations,
        "ou_types": OU_TYPES, "raci_roles": RACI_ROLES,
        "org_relation_types": [
            "part_of", "member_of", "reports_to", "functional_link",
            "serves", "sponsors", "co_owns", "collaborates",
            "delegates_to", "represents",
        ],
        "stats": {
            "total": len(units),
            "active": sum(1 for u in units if not u.valid_to),
            "with_dc": len({lk.org_unit_id for lk in dc_links}),
            "changes": sum(1 for r in relations if r.valid_to),
        }
    })
    return request.app.state.templates.TemplateResponse(
        request, "org_units/index.html", ctx)


# ── Excel / CSV import ─────────────────────────────────────────────────────

@router.get("/{project_id}/org/import", response_class=HTMLResponse)
def org_import_page(project_id: int, request: Request,
                          db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/login")

    user_project_role = get_project_role(db, user, project_id)
    is_project_admin = user_project_role == "admin" or (
        hasattr(user, "role") and user.role == "admin"
    )
    is_writer = user_project_role in ("admin", "analyst") or is_project_admin
    if not is_writer:
        return JSONResponse({"error": "Insufficient permissions"}, status_code=403)

    ctx = get_sidebar_context_for_user(db, project_id, user.id, user=user)
    ctx.update({
        "current_user": user,
        "user_project_role": user_project_role,
        "is_writer": is_writer,
        "is_project_admin": is_project_admin,
        "page_title": "Import Org Units",
    })
    return request.app.state.templates.TemplateResponse(
        request, "org_units/import.html", ctx)


@router.post("/{project_id}/org/units/import-preview")
async def org_import_preview(project_id: int, request: Request,
                              db: Session = Depends(get_db)):
    """Parse the uploaded file and return a preview (dry-run — no DB write)."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    user_project_role = get_project_role(db, user, project_id)
    is_writer = user_project_role in ("admin", "analyst") or (
        hasattr(user, "role") and user.role == "admin"
    )
    if not is_writer:
        return JSONResponse({"error": "Insufficient permissions"}, status_code=403)

    form = await request.form()
    upload = form.get("file")
    if not upload or not hasattr(upload, "filename"):
        return JSONResponse({"error": "No file uploaded."}, status_code=400)

    filename = os.path.basename(upload.filename or "import.xlsx").replace("..", "") or "import.xlsx"
    ext = filename.rsplit(".", 1)[-1].lower()
    if ext not in ("xlsx", "xls", "xlsm", "csv", "tsv"):
        return JSONResponse(
            {"error": f"Unsupported file format: .{ext}. Use .xlsx, .xls, .csv, or .tsv."},
            status_code=400,
        )

    file_bytes = await read_upload(upload)
    if len(file_bytes) > 5 * 1024 * 1024:
        return JSONResponse({"error": "File too large (max 5 MB)."}, status_code=400)

    try:
        result = (await run_in_threadpool(lambda: preview_import(db, project_id, file_bytes, filename)))
    except Exception as exc:
        import logging
        logging.getLogger("strada.org_units").error("import preview failed: %s", exc)
        return JSONResponse({"error": "Failed to parse file."}, status_code=500)

    return JSONResponse(result)


@router.post("/{project_id}/org/units/import-excel")
async def org_import_excel(project_id: int, request: Request,
                            db: Session = Depends(get_db)):
    """
    Import OrgUnits from an uploaded Excel or CSV file.

    Form fields:
        file        : uploaded file (xlsx / xls / csv / tsv)
        valid_from  : optional date string YYYY-MM-DD applied to created units
    """
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    user_project_role = get_project_role(db, user, project_id)
    is_writer = user_project_role in ("admin", "analyst") or (
        hasattr(user, "role") and user.role == "admin"
    )
    if not is_writer:
        return JSONResponse({"error": "Insufficient permissions"}, status_code=403)

    form = await request.form()
    upload = form.get("file")
    if not upload or not hasattr(upload, "filename"):
        return JSONResponse({"error": "No file uploaded."}, status_code=400)

    filename = os.path.basename(upload.filename or "import.xlsx").replace("..", "") or "import.xlsx"
    ext = filename.rsplit(".", 1)[-1].lower()
    if ext not in ("xlsx", "xls", "xlsm", "csv", "tsv"):
        return JSONResponse(
            {"error": f"Unsupported file format: .{ext}. Use .xlsx, .xls, .csv, or .tsv."},
            status_code=400,
        )

    file_bytes = await read_upload(upload)
    if len(file_bytes) > 5 * 1024 * 1024:
        return JSONResponse({"error": "File too large (max 5 MB)."}, status_code=400)

    valid_from: str | None = (form.get("valid_from") or "").strip() or None

    try:
        result = (await run_in_threadpool(lambda: import_org_units(
            db, project_id, file_bytes, filename,
            user_id=user.id,
            valid_from=valid_from,
        )))
    except Exception as exc:
        import logging
        logging.getLogger("strada.org_units").error("import failed: %s", exc)
        return JSONResponse({"error": "Import failed due to an internal error."}, status_code=500)

    if result["created"] or result["updated"]:
        try:
            from core.auth import notify_project
            from core.models import ProjectMember
            notify_project(
                db, project_id,
                recipient_ids=[u for (u,) in db.query(ProjectMember.user_id).filter(
                    ProjectMember.project_id == project_id).all()],
                type="org_import",
                message=(
                    f"Org structure imported: {result['created']} created, "
                    f"{result['updated']} updated ({filename})"
                ),
                sender_id=user.id,
                object_id=project_id,
            )
        except Exception as _e:
            logger.debug("org_units: notification failed (non-blocking): %s", _e)

    return JSONResponse({
        "ok": True,
        "created": result["created"],
        "updated": result["updated"],
        "skipped": result["skipped"],
        "errors": result["errors"],
        "layout": result["layout"],
        "unit_count": len(result["units"]),
        "units_preview": result["units"][:50],
    })


# ── OrgUnit CRUD ───────────────────────────────────────────────────────────
@router.post("/{project_id}/org/units")
async def create_ou(project_id: int, request: Request,
                    db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    body = await request.json()
    name = (body.get("name") or "").strip()
    if not name:
        return JSONResponse({"error": "name required"}, status_code=400)
    if body.get("parent_id") and not _in_project(db, body["parent_id"], project_id):
        return JSONResponse({"error": "Parent unit not found in this project"}, status_code=400)

    ou = OrgUnit(
        project_id=project_id,
        name=name,
        type=body.get("type", "custom"),
        territory=body.get("territory") or None,
        description=body.get("description") or None,
        parent_id=body.get("parent_id") or None,
        valid_from=body.get("valid_from") or None,
        valid_to=body.get("valid_to") or None,
        source=body.get("source", "manual"),
        notes=body.get("notes") or None,
        created_by=user.id,
    )
    db.add(ou); db.commit(); db.refresh(ou)

    # Record initial relation if parent given
    if ou.parent_id:
        rel = OrgUnitRelation(
            project_id=project_id,
            source_ou_id=ou.id,
            target_ou_id=ou.parent_id or ou.id,
            child_ou_id=ou.id,
            parent_ou_id=ou.parent_id,
            valid_from=ou.valid_from,
            change_type="created",
        )
        db.add(rel); db.commit()

    log_action(db, user, "created",
               f"Org unit '{ou.name}' added (type: {ou.type})",
               entity_type="org_unit", entity_id=str(ou.id), project_id=project_id)
    db.commit()

    return JSONResponse({"id": ou.id, "name": ou.name, "created": True})


@router.patch("/{project_id}/org/units/{uid}")
async def update_ou(project_id: int, uid: int, request: Request,
                    db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    body = await request.json()
    ou = db.query(OrgUnit).filter(OrgUnit.id == uid,
                                  OrgUnit.project_id == project_id).first()
    if not ou:
        return JSONResponse({"error": "Not found"}, status_code=404)

    old_parent = ou.parent_id
    for field in ["name","type","territory","description",
                  "valid_from","valid_to","status","notes"]:
        if field in body:
            setattr(ou, field, body[field] or None)

    new_parent = body.get("parent_id")
    if new_parent and not _in_project(db, new_parent, project_id):
        return JSONResponse({"error": "Parent unit not found in this project"}, status_code=400)
    if new_parent and _under(db, new_parent, uid):
        return JSONResponse({"error": "A unit cannot be placed under itself or one of its own sub-units"},
                            status_code=400)
    if new_parent is not None and new_parent != old_parent:
        # Close old relation
        old_rel = db.query(OrgUnitRelation).filter(
            OrgUnitRelation.child_ou_id == uid,
            OrgUnitRelation.valid_to.is_(None)
        ).first()
        if old_rel:
            old_rel.valid_to = body.get("change_date", "")
        # Create new relation
        ou.parent_id = new_parent
        new_rel = OrgUnitRelation(
            project_id=project_id,
            source_ou_id=uid,
            target_ou_id=new_parent or uid,
            child_ou_id=uid,
            parent_ou_id=new_parent,
            valid_from=body.get("change_date") or None,
            change_type="moved",
            change_reason=body.get("reason") or None,
        )
        db.add(new_rel)

    db.commit()

    if new_parent is not None and new_parent != old_parent:
        new_parent_ou = db.query(OrgUnit).filter(OrgUnit.id == new_parent).first()
        parent_name = new_parent_ou.name if new_parent_ou else str(new_parent)
        log_action(db, user, "updated",
                   f"Org unit '{ou.name}' moved → '{parent_name}'",
                   entity_type="org_unit", entity_id=str(uid), project_id=project_id)
        db.commit()

    return JSONResponse({"id": ou.id, "updated": True})


@router.post("/{project_id}/org/units/{uid}/close")
async def close_ou(project_id: int, uid: int, request: Request,
                   db: Session = Depends(get_db)):
    """Mark an OrgUnit as closed (valid_to set) → auto-generate Signal."""
    user = get_current_user(request, db)
    body = await request.json()
    ou = db.query(OrgUnit).filter(OrgUnit.id == uid,
                                  OrgUnit.project_id == project_id).first()
    if not ou:
        return JSONResponse({"error": "Not found"}, status_code=404)

    change_type = body.get("change_type", "dissolved")
    reason = body.get("reason", "")
    valid_to = body.get("valid_to", "")

    ou.valid_to = valid_to
    ou.status = "inactive" if change_type == "dissolved" else "merged"

    # Close open relation
    rel = db.query(OrgUnitRelation).filter(
        OrgUnitRelation.child_ou_id == uid,
        OrgUnitRelation.valid_to.is_(None)
    ).first()
    if rel:
        rel.valid_to = valid_to
        rel.change_type = change_type
        rel.change_reason = reason

    # Generate Signal
    sig = _create_org_signal(db, project_id, ou, change_type, reason, user.id)

    # Record closure relation
    closure = OrgUnitRelation(
        project_id=project_id,
        source_ou_id=uid,
        target_ou_id=ou.parent_id or uid,
        child_ou_id=uid,
        parent_ou_id=ou.parent_id or uid,
        valid_from=valid_to or None, valid_to=valid_to or None,
        change_type=change_type, change_reason=reason,
        signal_id=sig.id,
    )
    db.add(closure)
    db.commit()

    log_action(db, user, "updated",
               f"Org unit '{ou.name}' {change_type}" + (f" — {reason}" if reason else ""),
               entity_type="org_unit", entity_id=str(uid), project_id=project_id)
    db.commit()

    return JSONResponse({
        "id": ou.id, "signal_id": sig.id,
        "message": f"OrgUnit closed — Signal #{sig.id} generated (People / Risk)"
    })


def _in_project(db: Session, unit_id, project_id: int) -> bool:
    return db.query(OrgUnit.id).filter(OrgUnit.id == unit_id, OrgUnit.project_id == project_id).first() is not None


def _under(db: Session, unit_id, ancestor_id: int) -> bool:
    """True when unit_id is the ancestor itself or sits below it: used as a parent it would close a loop."""
    seen: set = set()
    current = db.get(OrgUnit, unit_id) if str(unit_id).isdigit() else None
    while current is not None and current.id not in seen:
        if current.id == ancestor_id:
            return True
        seen.add(current.id)
        current = db.get(OrgUnit, current.parent_id) if current.parent_id else None
    return False


@router.delete("/{project_id}/org/units/{uid}")
def delete_ou(project_id: int, uid: int, request: Request,
                    db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user: return JSONResponse({"error": "Authentication required"}, status_code=401)
    ou = db.query(OrgUnit).filter(OrgUnit.id == uid,
                                  OrgUnit.project_id == project_id).first()
    if not ou:
        return JSONResponse({"error": "Not found"}, status_code=404)
    ou_name = ou.name
    db.query(OrgUnitDCLink).filter(OrgUnitDCLink.org_unit_id == uid).delete()
    db.query(OrgUnitRelation).filter(
        (OrgUnitRelation.child_ou_id == uid) |
        (OrgUnitRelation.parent_ou_id == uid)
    ).delete()
    from core.cascade import delete_object
    delete_object(db, ou); db.commit()

    log_action(db, user, "deleted",
               f"Org unit '{ou_name}' deleted",
               entity_type="org_unit", entity_id=str(uid), project_id=project_id)
    db.commit()

    return JSONResponse({"deleted": True})


@router.delete("/{project_id}/org/units")
def clear_all_ou(project_id: int, request: Request,
                        db: Session = Depends(get_db)):
    """
    Delete ALL OrgUnits, OrgUnitRelations and OrgUnitDCLinks for a project.
    Admin only. Irreversible — caller must confirm via UI.
    """
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    user_project_role = get_project_role(db, user, project_id)
    is_project_admin = user_project_role == "admin" or (
        hasattr(user, "role") and user.role == "admin"
    )
    if not is_project_admin:
        return JSONResponse({"error": "Insufficient permissions — admin only"}, status_code=403)

    # Cascade: DC links → relations → units
    links_deleted = db.query(OrgUnitDCLink).filter(
        OrgUnitDCLink.project_id == project_id
    ).delete(synchronize_session=False)

    relations_deleted = db.query(OrgUnitRelation).filter(
        OrgUnitRelation.project_id == project_id
    ).delete(synchronize_session=False)

    from core.cascade import delete_rows
    unit_ids = [i for (i,) in db.query(OrgUnit.id).filter(OrgUnit.project_id == project_id)]
    units_deleted = delete_rows(db, OrgUnit.__tablename__, unit_ids).get(OrgUnit.__tablename__, 0)
    db.expire_all()

    db.commit()

    import logging
    logging.getLogger("strada.org_units").info(
        "clear_all_ou: project=%s user=%s — %s units, %s relations, %s dc_links deleted",
        project_id, user.id, units_deleted, relations_deleted, links_deleted,
    )

    return JSONResponse({
        "ok": True,
        "units_deleted": units_deleted,
        "relations_deleted": relations_deleted,
        "dc_links_deleted": links_deleted,
    })


# ── Tree JSON ──────────────────────────────────────────────────────────────
@router.get("/{project_id}/org/units/tree")
def get_tree(project_id: int, request: Request,
             db: Session = Depends(get_db)):
    units = db.query(OrgUnit).filter(OrgUnit.project_id == project_id).all()
    return JSONResponse({"tree": _build_tree(units)})


# ── DC Links ───────────────────────────────────────────────────────────────
@router.post("/{project_id}/org/dc-links")
async def create_dc_link(project_id: int, request: Request,
                         db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    body = await request.json()
    ou_id     = body.get("org_unit_id")
    dom_dc_id = body_text(body.get("dom_dc_id"))
    raci      = body_text(body.get("raci_role")).upper()

    if not ou_id or not dom_dc_id or raci not in RACI_ROLES:
        return JSONResponse({"error": "org_unit_id, dom_dc_id and raci_role required"},
                            status_code=400)

    # Verify DC exists at any level (L2 or L3)
    dom_node = db.query(DOMNode).filter(
        DOMNode.id == dom_dc_id,
        DOMNode.level.in_(DOM_LEVELS)
    ).first()
    if not dom_node:
        return JSONResponse({"error": f"DOM DC '{dom_dc_id}' not found"}, status_code=404)

    existing = db.query(OrgUnitDCLink).filter(
        OrgUnitDCLink.project_id == project_id,
        OrgUnitDCLink.org_unit_id == ou_id,
        OrgUnitDCLink.dom_dc_id == dom_dc_id,
        OrgUnitDCLink.raci_role == raci,
    ).first()
    if existing:
        return JSONResponse({"error": "Link already exists", "id": existing.id},
                            status_code=409)

    lk = OrgUnitDCLink(
        project_id=project_id,
        org_unit_id=ou_id,
        dom_dc_id=dom_dc_id,
        raci_role=raci,
        valid_from=body.get("valid_from") or None,
        notes=body.get("notes") or None,
        source="manual",
    )
    db.add(lk); db.commit(); db.refresh(lk)

    ou_obj = db.query(OrgUnit).filter(OrgUnit.id == ou_id).first()
    log_action(db, user, "created",
               f"DC link: '{ou_obj.name if ou_obj else ou_id}' → {dom_node.label_en} [{raci}]",
               entity_type="org_unit_dc_link", entity_id=str(lk.id), project_id=project_id)
    db.commit()

    return JSONResponse({"id": lk.id, "created": True,
                         "dc_label": dom_node.label_en, "level": dom_node.level})


@router.post("/{project_id}/org/dc-links/{lid}/close")
async def close_dc_link(project_id: int, lid: int, request: Request,
                        db: Session = Depends(get_db)):
    """Close a DC link (set valid_to) → generate Signal if R or A."""
    user = get_current_user(request, db)
    body = await request.json()
    lk = db.query(OrgUnitDCLink).filter(
        OrgUnitDCLink.id == lid,
        OrgUnitDCLink.project_id == project_id
    ).first()
    if not lk:
        return JSONResponse({"error": "Not found"}, status_code=404)

    lk.valid_to = body.get("valid_to", "")
    sig_id = None

    if lk.raci_role in ("R", "A"):
        ou = db.get(OrgUnit, lk.org_unit_id)
        run = _get_or_create_org_run(db, project_id, user.id if user else 1)
        sig = Signal(
            analysis_run_id=run.id,
            project_id=project_id,
            description=(
                f"RACI change: {ou.name} loses role {lk.raci_role} "
                f"on DC {lk.dom_dc_id}. {body.get('reason','')}"
            ),
            temporality="present", ppsd_dimension="people",
            **observed_on(),
            motivation="risk", direction="degradation",
            dc_anchor_id=lk.dom_dc_id,
            intensity="moderate", ai_confidence="high",
            status="proposed", signal_class="risk",
            temporal_status="active",
        )
        db.add(sig); db.flush()
        run.signals_created = (run.signals_created or 0) + 1
        _detect_org_tensions(db, project_id, sig, lk.dom_dc_id)
        sig_id = sig.id

    db.commit()
    resp = {"id": lid, "closed": True}
    if sig_id:
        resp["signal_id"] = sig_id
        resp["message"] = f"DC link closed — Signal #{sig_id} generated (People / Degradation)"
    return JSONResponse(resp)


@router.delete("/{project_id}/org/dc-links/{lid}")
def delete_dc_link(project_id: int, lid: int, request: Request,
                         db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user: return JSONResponse({"error": "Authentication required"}, status_code=401)
    lk = db.query(OrgUnitDCLink).filter(
        OrgUnitDCLink.id == lid,
        OrgUnitDCLink.project_id == project_id
    ).first()
    if not lk:
        return JSONResponse({"error": "Not found"}, status_code=404)
    dc_label = lk.dom_dc_id
    ou_name  = lk.org_unit.name if lk.org_unit else str(lk.org_unit_id)
    db.delete(lk); db.commit()

    log_action(db, user, "deleted",
               f"DC link removed: '{ou_name}' → {dc_label}",
               entity_type="org_unit_dc_link", entity_id=str(lid), project_id=project_id)
    db.commit()

    return JSONResponse({"deleted": True})


# ── AI Discovery ───────────────────────────────────────────────────────────
@router.post("/{project_id}/org/units/discover")
def discover_org_units(project_id: int, request: Request,
                             db: Session = Depends(get_db)):
    """
    Scan project documents for organisational structure mentions.
    Returns proposed OrgUnits with hierarchy and territory.
    """
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    api_key = get_setting(db, "anthropic_api_key")
    from core.pipeline._anthropic import unavailable_reason
    reason = unavailable_reason(db, api_key)          # a local engine needs no key
    if reason:
        return JSONResponse({"error": reason}, status_code=400)

    # Gather document passages (up to 80)
    passages = (
        db.query(DocumentPassage)
        .join(DocumentPassage.document)
        .filter(DocumentPassage.document.has(project_id=project_id))
        .order_by(DocumentPassage.id)
        .limit(80)
        .all()
    )
    if not passages:
        return JSONResponse({"error": "No passages found — upload and parse documents first"},
                            status_code=400)

    text_corpus = "\n---\n".join(
        f"[Doc: {p.document.title}] {p.content[:400]}" for p in passages
    )

    existing_names = [u.name for u in
                      db.query(OrgUnit).filter(OrgUnit.project_id == project_id).all()]
    existing_str = ", ".join(existing_names) if existing_names else "none yet"

    prompt = f"""You are analysing corporate documents to extract the organisational structure as a GRAPH.

DOCUMENT PASSAGES:
{text_corpus[:8000]}

ALREADY KNOWN ORG UNITS: {existing_str}

TASK:
Extract all organisational entities that are INTERNAL to the organisation described in the documents (enterprises, business units, departments, teams, offices, committees, AND named individuals with data-governance roles).

⚠ EXCLUDE the following — do NOT include them:
- Suppliers, vendors, service providers, or technology providers (e.g. IBM, Salesforce, SAP, Accenture, Capgemini, consulting firms)
- External partners or joint-venture partners unless they are a subsidiary of the same group
- Regulators, supervisory bodies, or industry associations
- Client organisations or customer companies
- Any entity that does not belong to the reporting organisation's own structure

For each INTERNAL entity:
  - name: the entity's name
  - type: one of enterprise | holding | headquarters | region | country | business_unit | division | department | team | committee | cdo_office | data_office | it_digital | operations | finance | legal | hr | governance | audit | person | role | custom
    (if you identify an entity as external — supplier, partner, vendor, regulator — use type "supplier" or "partner" or "regulator" so it can be filtered out)
  - territory: site / region if mentioned, or null
  - evidence: short verbatim quote (max 80 chars)
  - relations: list of named directed relationships FROM this entity TO other entities

Each relation object:
  - target: name of the target entity (must exist in this same list)
  - type: one of part_of | member_of | reports_to | functional_link | serves | sponsors | co_owns | collaborates | delegates_to | represents
  - is_primary: true if this is the main/structural link, false if secondary (dotted-line)

RULES:
- An entity CAN have multiple relations to different targets (e.g. a person reports_to their manager AND member_of a committee)
- Use part_of for structural containment (department inside BU)
- Use reports_to for direct hierarchical line
- Use functional_link for dotted-line relationships
- Use member_of for persons belonging to a team or committee
- Do NOT invent names — only use what appears in the text
- Do NOT repeat units already known unless they have new relations

Return ONLY a JSON array:
[
  {{
    "name": "Data Office",
    "type": "data_office",
    "territory": "HQ",
    "evidence": "The Data Office, reporting to the CDO, coordinates...",
    "relations": [
      {{"target": "CDO", "type": "reports_to", "is_primary": true}},
      {{"target": "Group IT", "type": "functional_link", "is_primary": false}}
    ]
  }},
  {{
    "name": "Marie Dupont",
    "type": "person",
    "territory": null,
    "evidence": "Marie Dupont, Group Data Steward",
    "relations": [
      {{"target": "Data Office", "type": "member_of", "is_primary": true}},
      {{"target": "Finance BU", "type": "functional_link", "is_primary": false}}
    ]
  }}
]
Return [] if nothing found."""

    from core.pipeline._anthropic import llm_call
    payload = {
                "max_tokens": 2048,
        "messages":   [{"role": "user", "content": prompt}],
    }
    try:
        data        = llm_call(payload, api_key=api_key, timeout=60.0)
        raw         = (data.get("content") or [{}])[0].get("text", "[]")
        from core.ai_json import safe_json_field
        suggestions = safe_json_field(raw, default=[], expect_type=list)
        if not isinstance(suggestions, list):
            suggestions = []
    except LLMBackendUnavailable as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except Exception as exc:
        logger.error("AI org unit discovery failed: %s", exc)
        return JSONResponse({"ok": False, "error": "AI call failed — check API key and model settings."}, status_code=500)

    # Filter externals (supplier / partner / regulator flagged by the LLM)
    # + defensive filter for malformed (non-dict) items — see nodes.discover_nodes()
    _external_types = {"supplier", "partner", "regulator"}
    suggestions = [
        s for s in suggestions
        if isinstance(s, dict) and s.get("type", "") not in _external_types
    ]

    return JSONResponse({
        "suggestions":    suggestions,
        "passages_count": len(passages),
    })


@router.post("/{project_id}/org/units/discover/apply")
async def apply_discovered_units(project_id: int, request: Request,
                                 db: Session = Depends(get_db)):
    """Apply selected AI-discovered org units + their graph relations."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    body = await request.json()
    rows = body_rows(body.get("rows"))

    # Build name→id map including already existing units
    existing = {u.name: u.id for u in
                db.query(OrgUnit).filter(OrgUnit.project_id == project_id).all()}
    created_count = 0
    rel_count = 0

    # Pass 1 — create all OrgUnit nodes (without relations)
    # Filter out external entities even if LLM included them
    for r in rows:
        name = (r.get("name") or "").strip()
        ou_type = r.get("type", "custom")
        if not name or name in existing:
            continue
        if ou_type in _EXTERNAL_TYPES:
            logger.info("Skipping external entity '%s' (type=%s)", name, ou_type)
            continue
        ou = OrgUnit(
            project_id=project_id,
            name=name,
            type=r.get("type", "custom"),
            territory=r.get("territory") or None,
            source="ai",
            notes=r.get("evidence") or None,
            created_by=user.id,
        )
        db.add(ou)
        db.flush()
        existing[name] = ou.id
        created_count += 1

    db.commit()

    # Pass 2 — wire graph relations
    for r in rows:
        name = (r.get("name") or "").strip()
        source_id = existing.get(name)
        if not source_id:
            continue

        relations = r.get("relations") or []
        # Backward compat: if old format with parent_name, convert
        if not relations and r.get("parent_name"):
            relations = [{"target": r["parent_name"], "type": "part_of", "is_primary": True}]

        for rel in relations:
            target_name = (rel.get("target") or "").strip()
            rel_type = rel.get("type", "part_of")
            is_primary = bool(rel.get("is_primary", True))
            target_id = existing.get(target_name)
            if not target_id or target_id == source_id:
                continue

            # Avoid exact duplicate
            already = db.query(OrgUnitRelation).filter(
                OrgUnitRelation.project_id  == project_id,
                OrgUnitRelation.source_ou_id == source_id,
                OrgUnitRelation.target_ou_id == target_id,
                OrgUnitRelation.relation_type == rel_type,
                OrgUnitRelation.valid_to.is_(None),
            ).first()
            if already:
                continue

            ou_rel = OrgUnitRelation(
                project_id   = project_id,
                source_ou_id = source_id,
                target_ou_id = target_id,
                child_ou_id  = source_id,   # compat
                parent_ou_id = target_id,   # compat
                relation_type = rel_type,
                is_primary   = is_primary,
                source       = "ai",
                change_type  = "created",
            )
            # Also wire legacy parent_id on OrgUnit for part_of + reports_to
            if rel_type in ("part_of", "reports_to") and is_primary:
                ou_obj = db.get(OrgUnit, source_id)
                if ou_obj and not ou_obj.parent_id and not _under(db, target_id, ou_obj.id):
                    ou_obj.parent_id = target_id

            db.add(ou_rel)
            rel_count += 1

    db.commit()
    return JSONResponse({"created": created_count, "relations": rel_count, "total_rows": len(rows)})


# ── Graph Relation CRUD ────────────────────────────────────────────────────────

@router.post("/{project_id}/org/relations")
async def create_relation(project_id: int, request: Request,
                          db: Session = Depends(get_db)):
    """Manually create a named relation between two OrgUnits."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    body = await request.json()
    source_id   = body.get("source_ou_id")
    target_id   = body.get("target_ou_id")
    rel_type    = body.get("relation_type", "part_of")
    is_primary  = bool(body.get("is_primary", True))
    valid_from  = body.get("valid_from") or None
    change_reason = body.get("change_reason") or None

    if not source_id or not target_id:
        return JSONResponse({"error": "source_ou_id and target_ou_id required"}, status_code=400)
    if source_id == target_id:
        return JSONResponse({"error": "Self-relations not allowed"}, status_code=400)

    # Validate both units belong to project
    src = db.query(OrgUnit).filter(OrgUnit.id == source_id,
                                    OrgUnit.project_id == project_id).first()
    tgt = db.query(OrgUnit).filter(OrgUnit.id == target_id,
                                    OrgUnit.project_id == project_id).first()
    if not src or not tgt:
        return JSONResponse({"error": "OrgUnit not found in project"}, status_code=404)

    # Avoid exact duplicate
    existing = db.query(OrgUnitRelation).filter(
        OrgUnitRelation.project_id   == project_id,
        OrgUnitRelation.source_ou_id == source_id,
        OrgUnitRelation.target_ou_id == target_id,
        OrgUnitRelation.relation_type == rel_type,
        OrgUnitRelation.valid_to.is_(None),
    ).first()
    if existing:
        return JSONResponse({"id": existing.id, "already_exists": True})

    rel = OrgUnitRelation(
        project_id    = project_id,
        source_ou_id  = source_id,
        target_ou_id  = target_id,
        child_ou_id   = source_id,
        parent_ou_id  = target_id,
        relation_type = rel_type,
        is_primary    = is_primary,
        valid_from    = valid_from,
        source        = "manual",
        change_type   = "created",
        change_reason = change_reason,
    )
    if rel_type in ("part_of", "reports_to") and is_primary and not src.parent_id \
            and not _under(db, target_id, src.id):      # a loop would hide both units from the tree
        src.parent_id = target_id

    db.add(rel)
    db.commit()
    return JSONResponse({"id": rel.id, "created": True})


@router.delete("/{project_id}/org/relations/{rel_id}")
def delete_relation(project_id: int, rel_id: int, request: Request,
                          db: Session = Depends(get_db)):
    """Delete a graph relation."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    rel = db.query(OrgUnitRelation).filter(
        OrgUnitRelation.id         == rel_id,
        OrgUnitRelation.project_id == project_id,
    ).first()
    if not rel:
        return JSONResponse({"error": "Not found"}, status_code=404)

    db.delete(rel)
    db.commit()
    return JSONResponse({"deleted": True})


@router.get("/{project_id}/org/graph")
def get_org_graph(project_id: int, request: Request,
                  db: Session = Depends(get_db)):
    """Return the full org graph as JSON {nodes, edges, roots}."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    units = (db.query(OrgUnit)
             .filter(OrgUnit.project_id == project_id)
             .order_by(OrgUnit.type, OrgUnit.name).all())
    relations = (db.query(OrgUnitRelation)
                 .filter(OrgUnitRelation.project_id == project_id).all())

    return JSONResponse(_build_graph(units, relations))
