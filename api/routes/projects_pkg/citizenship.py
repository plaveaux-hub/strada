from core.api_helpers import get_api_key

from fastapi import Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from sqlalchemy.orm import Session

from core.database import get_db
from core.constants import RACI_VALUES
from core.models import (
    Project, ProjectDocument, DocumentPassage,
    DataCitizenshipRole, CitizenshipRaci, get_data_roles_from_taxonomy,
    OrgUnit,
)
from core.auth import (
    log_action,
    get_project_role,
)

from api.routes.projects_pkg._shared import router, _require_user

# ── Data Citizenship Matrix ──────────────────────────────────────────────────

@router.get("/{project_id}/citizenship", response_class=HTMLResponse)
def citizenship_matrix(request: Request, project_id: int, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    project = db.get(Project, project_id)
    if not project:
        return HTMLResponse("Project not found", status_code=404)

    roles = (
        db.query(DataCitizenshipRole)
        .filter(DataCitizenshipRole.project_id == project_id)
        .order_by(DataCitizenshipRole.sort_order, DataCitizenshipRole.id)
        .all()
    )

    # Build DOM tree: L1 → L2 → L3
    from core.models import DOMNode
    all_nodes = db.query(DOMNode).order_by(DOMNode.sort_order, DOMNode.id).all()
    l1_nodes = [n for n in all_nodes if n.level == "macro_process"]
    l2_nodes = [n for n in all_nodes if n.level == "l2_capability"]
    l3_nodes = [n for n in all_nodes if n.level == "l3_sub_capability"]

    # Build RACI map: {stakeholder_id: {dc_node_id: raci_value}}
    all_raci = db.query(CitizenshipRaci).filter(
        CitizenshipRaci.stakeholder_id.in_([r.id for r in roles])
    ).all() if roles else []
    raci_map = {}
    for entry in all_raci:
        raci_map.setdefault(entry.stakeholder_id, {})[entry.dc_node_id] = entry.raci_value

    # OrgUnits with a responsible_name — for "From org units" feature
    ou_with_responsible = (
        db.query(OrgUnit)
        .filter(
            OrgUnit.project_id == project_id,
            OrgUnit.status == "active",
            OrgUnit.responsible_name.isnot(None),
            OrgUnit.responsible_name != "",
        )
        .order_by(OrgUnit.name)
        .all()
    )
    # Names of stakeholders already in the matrix (to mark duplicates)
    existing_names = {r.full_name.strip().lower() for r in roles}

    user_project_role = get_project_role(db, user, project_id)
    is_writer = user_project_role in ("admin", "analyst") or (
        hasattr(user, "role") and user.role == "admin"
    )

    return request.app.state.templates.TemplateResponse(
        request, "projects/citizenship.html",
        {
            "current_user": user,
            "project": project,
            "roles": roles,
            "data_roles": get_data_roles_from_taxonomy(db),
            "raci_values": RACI_VALUES,
            "l1_nodes": l1_nodes,
            "l2_nodes": l2_nodes,
            "l3_nodes": l3_nodes,
            "raci_map": raci_map,
            "ou_with_responsible": ou_with_responsible,
            "existing_stakeholder_names": list(existing_names),
            "is_writer": is_writer,
            "user_project_role": user_project_role,
        },
    )


@router.post("/{project_id}/citizenship/from-org-units")
async def citizenship_from_org_units(
    request: Request, project_id: int, db: Session = Depends(get_db)
):
    """
    Create Stakeholders from selected OrgUnit responsibles.
    Body: JSON { "ou_ids": [int, ...], "data_role": str }
    Idempotent — skips if a stakeholder with the same full_name already exists.
    """
    user = _require_user(request, db)
    user_project_role = get_project_role(db, user, project_id)
    is_writer = user_project_role in ("admin", "analyst") or (
        hasattr(user, "role") and user.role == "admin"
    )
    if not is_writer:
        return JSONResponse({"error": "Insufficient permissions"}, status_code=403)

    body = await request.json()
    from core.api_helpers import body_ids, body_text
    ou_ids = body_ids(body.get("ou_ids"))
    data_role = (body_text(body.get("data_role")) or "Other")[:100]

    if not ou_ids:
        return JSONResponse({"error": "No org units selected."}, status_code=400)

    units = (
        db.query(OrgUnit)
        .filter(
            OrgUnit.id.in_(ou_ids),
            OrgUnit.project_id == project_id,
            OrgUnit.responsible_name.isnot(None),
        )
        .all()
    )

    # Build existing name set for dedup
    existing_names = {
        r.full_name.strip().lower()
        for r in db.query(DataCitizenshipRole)
        .filter(DataCitizenshipRole.project_id == project_id)
        .all()
    }

    created, skipped = 0, 0
    for ou in units:
        full_name = (ou.responsible_name or "").strip()
        if not full_name:
            continue
        if full_name.lower() in existing_names:
            skipped += 1
            continue

        stakeholder = DataCitizenshipRole(
            project_id=project_id,
            full_name=full_name[:200],
            job_title=None,          # not stored in OrgUnit — can be added later
            data_role=data_role,
            department=ou.name[:200],
            parent_dept=None,
            source="manual",
            notes=f"Imported from org unit: {ou.name}",
            created_by=user.id,
        )
        db.add(stakeholder)
        existing_names.add(full_name.lower())
        created += 1

    if created:
        db.commit()
        log_action(
            db, user, "created",
            f"Added {created} stakeholder(s) from org units",
            entity_type="stakeholder", entity_id=None, project_id=project_id,
        )

    return JSONResponse({"ok": True, "created": created, "skipped": skipped})


@router.post("/{project_id}/citizenship/add")
async def citizenship_add(request: Request, project_id: int, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    project = db.get(Project, project_id)
    if not project:
        return HTMLResponse("Project not found", status_code=404)

    form = await request.form()
    full_name = form.get("full_name", form.get("person_name", "")).strip()
    if not full_name:
        return RedirectResponse(url=f"/projects/{project_id}/citizenship", status_code=303)

    row = DataCitizenshipRole(
        project_id   = project_id,
        full_name    = full_name[:200],
        job_title    = form.get("job_title", "").strip()[:200] or None,
        data_role    = form.get("data_role", "Other"),
        department   = form.get("department", "").strip()[:200] or None,
        parent_dept  = form.get("parent_dept", "").strip()[:200] or None,
        email        = form.get("email", "").strip()[:320] or None,
        phone        = form.get("phone", "").strip()[:50] or None,
        linkedin_url = form.get("linkedin_url", "").strip()[:500] or None,
        notes        = form.get("notes", "").strip() or None,
        source       = "manual",
    )
    db.add(row)
    log_action(db, user, "created",
               f"Added stakeholder '{full_name}' [{row.data_role}]",
               entity_type="stakeholder", entity_id=None, project_id=project_id)
    db.commit()
    return RedirectResponse(url=f"/projects/{project_id}/citizenship", status_code=303)


@router.post("/{project_id}/citizenship/{role_id}/update")
async def citizenship_update(request: Request, project_id: int, role_id: int, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    row = db.query(DataCitizenshipRole).filter(
        DataCitizenshipRole.id == role_id,
        DataCitizenshipRole.project_id == project_id,
    ).first()
    if not row:
        return RedirectResponse(url=f"/projects/{project_id}/citizenship", status_code=303)

    form = await request.form()
    full_name = form.get("full_name", form.get("person_name", row.full_name)).strip()
    row.full_name    = full_name[:200] or row.full_name
    row.job_title    = form.get("job_title", "").strip()[:200] or None
    row.data_role    = form.get("data_role", row.data_role)
    row.department   = form.get("department", "").strip()[:200] or None
    row.parent_dept  = form.get("parent_dept", "").strip()[:200] or None
    row.email        = form.get("email", "").strip()[:320] or None
    row.phone        = form.get("phone", "").strip()[:50] or None
    row.linkedin_url = form.get("linkedin_url", "").strip()[:500] or None
    row.notes        = form.get("notes", "").strip() or None

    log_action(db, user, "updated",
               f"Updated stakeholder '{row.full_name}' [{row.data_role}]",
               entity_type="stakeholder", entity_id=str(role_id), project_id=project_id)
    db.commit()
    return RedirectResponse(url=f"/projects/{project_id}/citizenship", status_code=303)


@router.post("/{project_id}/citizenship/{role_id}/raci", response_class=JSONResponse)
async def citizenship_raci_set(
    request: Request,
    project_id: int,
    role_id: int,
    db: Session = Depends(get_db),
):
    """Set the RACI value for a (stakeholder, DC node) cell. value=— deletes the entry."""
    _require_user(request, db)
    role = db.query(DataCitizenshipRole).filter(
        DataCitizenshipRole.id == role_id,
        DataCitizenshipRole.project_id == project_id,
    ).first()
    if not role:
        return JSONResponse({"error": "Not found"}, status_code=404)

    body = await request.json()
    dc_node_id = body.get("dc_node_id", "")
    new_value  = body.get("raci_value", "—")
    if new_value not in ("R", "A", "C", "I", "—"):
        new_value = "—"

    entry = db.query(CitizenshipRaci).filter(
        CitizenshipRaci.stakeholder_id == role_id,
        CitizenshipRaci.dc_node_id == dc_node_id,
    ).first()

    if new_value == "—":
        if entry:
            db.delete(entry)
    else:
        if entry:
            entry.raci_value = new_value
        else:
            db.add(CitizenshipRaci(stakeholder_id=role_id, dc_node_id=dc_node_id, raci_value=new_value))
    db.commit()
    return JSONResponse({"ok": True, "raci_value": new_value})


@router.post("/{project_id}/citizenship/initialize", response_class=JSONResponse)
def citizenship_initialize(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """
    AI-powered initialization of the Data Citizenship Matrix.

    Recognises the people and teams named in every passage of the project (local NER), has the LLM
    qualify them (internal / external, title, department, DOM role) when one is configured, and
    resolves duplicates — in a background thread. Returns a job descriptor; the page polls
    GET /citizenship/initialize/{job_id} for progress and the suggestions.
    """
    user = _require_user(request, db)
    project = db.get(Project, project_id)
    if not project:
        return JSONResponse({"error": "Project not found"}, status_code=404)

    api_key = get_api_key(db)      # optional: without an LLM the recognised people come back unqualified
    has_passages = (
        db.query(DocumentPassage.id)
        .join(ProjectDocument, DocumentPassage.document_id == ProjectDocument.id)
        .filter(ProjectDocument.project_id == project_id)
        .first()
    )
    if not has_passages:
        return JSONResponse({"error": "No passages found — upload and parse documents first"}, status_code=400)

    from packages.stakeholders.services.citizenship_discovery_service import start_discovery
    job = start_discovery(project_id, api_key, getattr(user, "id", None))
    log_action(db, user, "read",
               f"Citizenship discovery started on {job['passages_read']} passages "
               f"(NER: {', '.join(job['ner_backends']) or 'none'}; LLM qualification: {'yes' if api_key else 'no'})",
               entity_type="citizenship_matrix", project_id=project_id)
    db.commit()
    return JSONResponse(_discovery_payload(db, project_id, job))


def _discovery_payload(db, project_id: int, job: dict) -> dict:
    """Job state for the page; flags suggestions already present in the matrix."""
    existing = {
        r.full_name.lower().strip()
        for r in db.query(DataCitizenshipRole).filter(DataCitizenshipRole.project_id == project_id).all()
    }
    valid_roles = set(job.get("dom_roles") or []) | {"Other"}
    suggestions = []
    for s in job.get("suggestions") or []:
        s = dict(s)
        s["_already_exists"] = s["full_name"].lower().strip() in existing
        if s.get("data_role") not in valid_roles:
            s["data_role"] = "Other"
        suggestions.append(s)
    return {k: job.get(k) for k in ("job_id", "status", "phase", "done", "total", "passages_read", "passages_scanned",
                                    "failed_batches", "dom_roles", "qualified", "ner_backends", "error")} | {"suggestions": suggestions}


@router.post("/{project_id}/citizenship/initialize/apply", response_class=JSONResponse)
async def citizenship_initialize_apply(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """Apply selected suggestions from the AI initialization."""
    user = _require_user(request, db)
    project = db.get(Project, project_id)
    if not project:
        return JSONResponse({"error": "Project not found"}, status_code=404)

    body = await request.json()
    from core.api_helpers import body_rows
    rows = body_rows(body.get("rows"))
    if not rows:
        return JSONResponse({"error": "No rows to apply"}, status_code=400)

    VALID_RACI = {"R", "A", "C", "I", "—"}
    created = 0
    for r in rows:
        # Support both key names (AI may return person_name from old prompt)
        name = (r.get("full_name") or r.get("person_name") or "").strip()
        if not name:
            continue
        role = DataCitizenshipRole(
            project_id  = project_id,
            full_name   = name[:200],
            job_title   = (r.get("job_title") or "")[:200] or None,
            data_role   = (r.get("data_role") or "Other")[:100],
            department  = (r.get("department") or "")[:200] or None,
            notes       = f"AI-discovered. Source: {(r.get('source_hint') or '')[:200]}",
            source      = "ai",
            confidence  = float(r.get("confidence", 0.8)),
            sort_order  = created,
        )
        db.add(role)
        db.flush()
        created += 1

    db.commit()
    log_action(db, user, "create",
               f"Applied {created} AI-suggested citizenship roles",
               entity_type="citizenship_matrix", project_id=project_id)

    return JSONResponse({"created": created})


@router.get("/{project_id}/citizenship/initialize/{job_id}", response_class=JSONResponse)
def citizenship_initialize_status(
    request: Request,
    project_id: int,
    job_id: str,
    db: Session = Depends(get_db),
):
    """Progress and current suggestions of a discovery job."""
    _require_user(request, db)
    from packages.stakeholders.services.citizenship_discovery_service import get_job
    job = get_job(job_id)
    if not job or job.get("project_id") != project_id:
        return JSONResponse({"error": "Discovery job not found (the server may have restarted)"}, status_code=404)
    return JSONResponse(_discovery_payload(db, project_id, job))


@router.post("/{project_id}/citizenship/{role_id}/delete")
def citizenship_delete(request: Request, project_id: int, role_id: int, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    row = db.query(DataCitizenshipRole).filter(
        DataCitizenshipRole.id == role_id,
        DataCitizenshipRole.project_id == project_id,
    ).first()
    if row:
        log_action(db, user, "deleted",
                   f"Removed stakeholder '{row.full_name}' [{row.data_role}]",
                   entity_type="stakeholder", entity_id=str(role_id), project_id=project_id)
        db.delete(row)
        db.commit()
    return RedirectResponse(url=f"/projects/{project_id}/citizenship", status_code=303)


