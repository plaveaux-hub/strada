"""
ticket_ingestion.py — Webhook entrant + config endpoints

POST /api/v1/projects/{project_id}/ingest/ticket
    Generic webhook endpoint. Accepts normalised payload or raw Jira/ServiceNow payload.
    Authenticated by X-Strada-Ticket-Secret header.

GET/POST /api/v1/projects/{project_id}/ticket-connectors
    List or save connector configuration (admin only).

GET /api/v1/projects/{project_id}/ticket-log
    Recent ingestion log entries (admin/analyst).
"""
from __future__ import annotations

import hmac
import logging

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.database import get_db
from starlette.concurrency import run_in_threadpool  # slow sync work off the event loop

router = APIRouter()
logger = logging.getLogger("strada.ticket_ingestion.api")


def _verify_secret(request: Request, db, project_id: int) -> bool:
    """Verify X-Strada-Ticket-Secret header against app_settings."""
    from core.models import get_setting
    expected = get_setting(db, f"ticket.{project_id}.webhook_secret", "")
    if not expected:
        return True  # no secret configured → open endpoint (dev mode)
    provided = request.headers.get("X-Strada-Ticket-Secret", "")
    return hmac.compare_digest(expected, provided)


@router.post("/api/v1/projects/{project_id}/ingest/ticket")
async def ingest_ticket_webhook(
    project_id: int, request: Request, db: Session = Depends(get_db),
):
    """
    Generic webhook endpoint for ticket ingestion.

    Accepted payload (normalised):
    {
        "ticket_id":    "JIRA-1234",
        "ticket_system": "jira",
        "title":        "...",
        "description":  "...",
        "ticket_type":  "incident",
        "dc_reference": "dc_042",   // optional
        "priority":     "high"
    }
    """
    if not _verify_secret(request, db, project_id):
        return JSONResponse({"ok": False, "error": "Invalid secret"}, status_code=401)

    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid JSON"}, status_code=400)

    ticket_system = body.get("ticket_system", "generic")

    # Auto-detect Jira webhook format
    if "issue" in body and "webhookEvent" in body:
        issue         = body["issue"]
        fields        = issue.get("fields", {})
        ticket_system = "jira"
        body = {
            "ticket_id":    issue.get("key", ""),
            "ticket_system": "jira",
            "title":        fields.get("summary", ""),
            "description":  str(fields.get("description") or "")[:2000],
            "ticket_type":  (fields.get("issuetype") or {}).get("name", "").lower(),
            "dc_reference": str(fields.get("customfield_dc_reference") or "").strip(),
        }

    # Auto-detect ServiceNow webhook format
    elif "sys_id" in body and "short_description" in body:
        ticket_system = "servicenow"
        body = {
            "ticket_id":    body.get("number", body.get("sys_id", "")),
            "ticket_system": "servicenow",
            "title":        body.get("short_description", ""),
            "description":  body.get("description", "")[:2000],
            "ticket_type":  body.get("category", "").lower(),
            "dc_reference": body.get("u_dc_reference", "").strip(),
        }

    from packages.ticket_ingestion.services.ticket_service import ingest_ticket
    log_id = (await run_in_threadpool(lambda: ingest_ticket(
        db,
        project_id    = project_id,
        ticket_id     = str(body.get("ticket_id", "")),
        ticket_system = ticket_system,
        title         = str(body.get("title", ""))[:500],
        description   = str(body.get("description", ""))[:2000],
        ticket_type   = str(body.get("ticket_type", "")),
        dc_reference  = str(body.get("dc_reference", "")),
        priority      = str(body.get("priority", "")),
    )))
    db.commit()

    if log_id:
        # P3+P4: extract signal immediately (webhook → real-time processing)
        try:
            from packages.ticket_ingestion.services.signal_extractor import (
                extract_signals_from_ticket, flag_ppsd_indicator,
            )
            signal_id = (await run_in_threadpool(lambda: extract_signals_from_ticket(
                db, log_id=log_id, project_id=project_id
            )))
            if signal_id:
                row = db.execute(text("""
                    SELECT dc_anchor_id, ppsd_dimension FROM ticket_ingestion_log
                    WHERE id=:lid
                """), {"lid": log_id}).fetchone()
                if row and row[0] and row[1]:
                    flag_ppsd_indicator(
                        db, project_id=project_id,
                        dc_anchor_id=row[0], ppsd_dimension=row[1],
                        signal_id=signal_id,
                    )
            db.commit()
        except Exception as _sig_e:
            logger.debug("signal extraction failed for log %d: %s", log_id, _sig_e)

        return JSONResponse({"ok": True, "log_id": log_id})
    return JSONResponse({"ok": False, "error": "Duplicate or ingest failed"}, status_code=409)


@router.get("/api/v1/projects/{project_id}/ticket-log")
def get_ticket_log(
    project_id: int, request: Request, db: Session = Depends(get_db),
    limit: int = 50,
):
    """Return recent ticket ingestion log entries."""
    from core.auth import get_current_user, get_project_role
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)
    if get_project_role(db, user, project_id) not in ("admin", "analyst"):
        return JSONResponse({"ok": False, "error": "Insufficient role"}, status_code=403)

    rows = db.execute(text("""
        SELECT id, ticket_id, ticket_system, title, dc_anchor_id,
               ppsd_dimension, status, received_at
        FROM ticket_ingestion_log
        WHERE project_id = :pid
        ORDER BY received_at DESC
        LIMIT :lim
    """), {"pid": project_id, "lim": min(limit, 200)}).fetchall()

    return JSONResponse({"ok": True, "entries": [
        {"id": r[0], "ticket_id": r[1], "system": r[2], "title": r[3],
         "dc_anchor_id": r[4], "ppsd_dimension": r[5],
         "status": r[6], "received_at": str(r[7])}
        for r in rows
    ]})


@router.post("/api/v1/projects/{project_id}/ticket-connectors")
async def save_ticket_connector(
    project_id: int, request: Request, db: Session = Depends(get_db),
):
    """Save connector configuration for a ticket system (admin only)."""
    from core.auth import get_current_user, get_project_role
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)
    if get_project_role(db, user, project_id) != "admin":
        return JSONResponse({"ok": False, "error": "Admin only"}, status_code=403)

    body = await request.json()
    system = body.get("system", "")  # jira | servicenow | ado
    if system not in ("jira", "servicenow", "ado"):
        return JSONResponse({"ok": False, "error": "Invalid system"}, status_code=400)

    from core.models import set_setting
    for key, value in body.items():
        if key == "system":
            continue
        setting_key = f"ticket.{project_id}.{system}.{key}"
        set_setting(db, setting_key, str(value), user_id=user.id)
    db.commit()
    return JSONResponse({"ok": True})
