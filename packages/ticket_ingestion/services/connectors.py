"""
connectors.py — Ticketing entrant P2

Polling connectors for Jira Cloud, ServiceNow, and Azure DevOps.
Each connector fetches recent tickets and delegates to ticket_service.ingest_ticket().

Config keys in app_settings (per-project prefix: ticket.<project_id>.<system>.*):
  ticket.<pid>.jira.url           https://company.atlassian.net
  ticket.<pid>.jira.token         API token (base64 user:token)
  ticket.<pid>.jira.project_keys  DATA,INFRA  (comma-separated)
  ticket.<pid>.jira.label_filter  strada-dc   (optional label)

  ticket.<pid>.servicenow.url     https://company.service-now.com
  ticket.<pid>.servicenow.user    api_user
  ticket.<pid>.servicenow.token   api_password
  ticket.<pid>.servicenow.table   incident    (default)

  ticket.<pid>.ado.url            https://dev.azure.com/org/project
  ticket.<pid>.ado.token          PAT token
  ticket.<pid>.ado.area_path      DataOffice  (optional)
"""
from __future__ import annotations
from core.timeutil import utcnow

import base64
import json
import logging
import urllib.request
import urllib.error
from datetime import timedelta
from typing import Optional

from sqlalchemy.orm import Session

logger = logging.getLogger("strada.ticket_ingestion.connectors")

_TIMEOUT = 15  # seconds


def _get(url: str, headers: dict) -> Optional[dict]:
    """Simple GET with JSON response. Returns None on error."""
    try:
        from core.net_safety import check_outbound_url
        check_outbound_url(url, allow_loopback=True)
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        logger.warning("ticket connector GET %s → HTTP %d", url, e.code)
        return None
    except Exception as e:
        logger.warning("ticket connector GET %s → %s", url, e)
        return None


# ── Jira Cloud ────────────────────────────────────────────────────────────────

def poll_jira(db: Session, project_id: int, cfg: dict) -> int:
    """
    Poll Jira for issues updated in the last 24h (or since last poll).
    Returns number of tickets ingested.
    """
    from packages.ticket_ingestion.services.ticket_service import ingest_ticket

    base_url     = cfg.get("url", "").rstrip("/")
    token        = cfg.get("token", "")
    project_keys = [k.strip() for k in cfg.get("project_keys", "").split(",") if k.strip()]
    label_filter = cfg.get("label_filter", "")

    if not base_url or not token or not project_keys:
        logger.debug("jira: missing config for project %d", project_id)
        return 0

    since = (utcnow() - timedelta(hours=25)).strftime("%Y-%m-%d %H:%M")
    keys_jql = " OR ".join(f'project="{k}"' for k in project_keys)
    jql = f'({keys_jql}) AND updated >= "{since}"'
    if label_filter:
        jql += f' AND labels = "{label_filter}"'

    auth = base64.b64encode(token.encode()).decode()
    headers = {
        "Authorization": f"Basic {auth}",
        "Content-Type":  "application/json",
        "Accept":        "application/json",
    }

    url    = f"{base_url}/rest/api/3/search?jql={urllib.parse.quote(jql)}&maxResults=50&fields=summary,description,issuetype,priority,status,labels,customfield_dc_reference"
    data   = _get(url, headers)
    if not data:
        return 0

    ingested = 0
    for issue in data.get("issues", []):
        fields      = issue.get("fields", {})
        ticket_id   = issue.get("key", "")
        title       = fields.get("summary", "")
        desc        = (fields.get("description") or {}).get("text", "")[:2000] \
                      if isinstance(fields.get("description"), dict) \
                      else str(fields.get("description") or "")[:2000]
        issue_type  = (fields.get("issuetype") or {}).get("name", "").lower()
        dc_ref      = str(fields.get("customfield_dc_reference") or "").strip()

        log_id = ingest_ticket(
            db,
            project_id    = project_id,
            ticket_id     = ticket_id,
            ticket_system = "jira",
            title         = title,
            description   = desc,
            ticket_type   = issue_type,
            dc_reference  = dc_ref,
        )
        if log_id:
            ingested += 1

    if ingested:
        db.commit()
    logger.info("jira: polled project %d → %d tickets ingested", project_id, ingested)
    return ingested


# ── ServiceNow ────────────────────────────────────────────────────────────────

def poll_servicenow(db: Session, project_id: int, cfg: dict) -> int:
    """Poll ServiceNow for records updated in the last 24h."""
    from packages.ticket_ingestion.services.ticket_service import ingest_ticket

    base_url = cfg.get("url", "").rstrip("/")
    user     = cfg.get("user", "")
    token    = cfg.get("token", "")
    table    = cfg.get("table", "incident")

    if not base_url or not user or not token:
        return 0

    since  = (utcnow() - timedelta(hours=25)).strftime("%Y-%m-%d %H:%M:%S")
    auth   = base64.b64encode(f"{user}:{token}".encode()).decode()
    headers = {
        "Authorization": f"Basic {auth}",
        "Accept":        "application/json",
    }

    url  = (f"{base_url}/api/now/table/{table}"
            f"?sysparm_query=sys_updated_on>={since}"
            f"&sysparm_fields=number,short_description,description,category,subcategory,"
            f"u_dc_reference,priority,state"
            f"&sysparm_limit=50")
    data = _get(url, headers)
    if not data:
        return 0

    ingested = 0
    for record in data.get("result", []):
        ticket_id  = record.get("number", "")
        title      = record.get("short_description", "")
        desc       = record.get("description", "")[:2000]
        category   = record.get("category", "") or record.get("subcategory", "")
        dc_ref     = record.get("u_dc_reference", "").strip()

        log_id = ingest_ticket(
            db,
            project_id    = project_id,
            ticket_id     = ticket_id,
            ticket_system = "servicenow",
            title         = title,
            description   = desc,
            ticket_type   = category.lower().replace(" ", "_"),
            dc_reference  = dc_ref,
        )
        if log_id:
            ingested += 1

    if ingested:
        db.commit()
    logger.info("servicenow: polled project %d → %d tickets ingested", project_id, ingested)
    return ingested


# ── Azure DevOps ──────────────────────────────────────────────────────────────

def poll_ado(db: Session, project_id: int, cfg: dict) -> int:
    """Poll Azure DevOps Work Items updated in the last 24h."""
    from packages.ticket_ingestion.services.ticket_service import ingest_ticket
    import urllib.parse

    base_url  = cfg.get("url", "").rstrip("/")
    token     = cfg.get("token", "")
    area_path = cfg.get("area_path", "")

    if not base_url or not token:
        return 0

    since   = (utcnow() - timedelta(hours=25)).strftime("%Y-%m-%dT%H:%M:%SZ")
    auth    = base64.b64encode(f":{token}".encode()).decode()
    headers = {
        "Authorization": f"Basic {auth}",
        "Content-Type":  "application/json",
    }

    wiql = f"SELECT [System.Id] FROM WorkItems WHERE [System.ChangedDate] >= '{since}'"
    if area_path:
        wiql += " AND [System.AreaPath] UNDER '%s'" % area_path.replace("'", "''")   # WIQL string literal

    # WIQL query
    wiql_url  = f"{base_url}/_apis/wit/wiql?api-version=7.1"
    wiql_data = None
    try:
        from core.net_safety import check_outbound_url
        check_outbound_url(wiql_url, allow_loopback=True)
        body  = json.dumps({"query": wiql}).encode()
        req   = urllib.request.Request(wiql_url, data=body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
            wiql_data = json.loads(resp.read().decode())
    except Exception as e:
        logger.warning("ado: WIQL query failed: %s", e)
        return 0

    work_item_ids = [str(wi["id"]) for wi in (wiql_data or {}).get("workItems", [])[:50]]
    if not work_item_ids:
        return 0

    # Batch fetch details
    ids_param = ",".join(work_item_ids)
    detail_url = (f"{base_url}/_apis/wit/workitems?ids={ids_param}"
                  f"&fields=System.Title,System.Description,System.WorkItemType,"
                  f"Custom.DCReference&api-version=7.1")
    detail_data = _get(detail_url, headers)
    if not detail_data:
        return 0

    ingested = 0
    for wi in detail_data.get("value", []):
        fields    = wi.get("fields", {})
        ticket_id = str(wi.get("id", ""))
        title     = fields.get("System.Title", "")
        desc      = fields.get("System.Description", "")[:2000]
        wi_type   = fields.get("System.WorkItemType", "").lower().replace(" ", "_")
        dc_ref    = str(fields.get("Custom.DCReference") or "").strip()

        log_id = ingest_ticket(
            db,
            project_id    = project_id,
            ticket_id     = ticket_id,
            ticket_system = "ado",
            title         = title,
            description   = desc,
            ticket_type   = wi_type,
            dc_reference  = dc_ref,
        )
        if log_id:
            ingested += 1

    if ingested:
        db.commit()
    logger.info("ado: polled project %d → %d tickets ingested", project_id, ingested)
    return ingested


# ── Dispatcher ────────────────────────────────────────────────────────────────

def poll_all_projects(db: Session) -> dict:
    """
    Poll all projects that have at least one ticket connector configured.
    Called by the ticket polling scheduler.
    """
    from core.models import Project, get_setting

    stats = {"jira": 0, "servicenow": 0, "ado": 0, "projects": 0}
    try:
        projects = db.query(Project).filter(Project.archived == False).all()  # noqa: E712
        for project in projects:
            pid = project.id
            had_connector = False

            # Jira
            jira_url = get_setting(db, f"ticket.{pid}.jira.url", "")
            if jira_url:
                had_connector = True
                cfg = {
                    "url":          jira_url,
                    "token":        get_setting(db, f"ticket.{pid}.jira.token", ""),
                    "project_keys": get_setting(db, f"ticket.{pid}.jira.project_keys", ""),
                    "label_filter": get_setting(db, f"ticket.{pid}.jira.label_filter", ""),
                }
                stats["jira"] += poll_jira(db, pid, cfg)

            # ServiceNow
            snow_url = get_setting(db, f"ticket.{pid}.servicenow.url", "")
            if snow_url:
                had_connector = True
                cfg = {
                    "url":   snow_url,
                    "user":  get_setting(db, f"ticket.{pid}.servicenow.user", ""),
                    "token": get_setting(db, f"ticket.{pid}.servicenow.token", ""),
                    "table": get_setting(db, f"ticket.{pid}.servicenow.table", "incident"),
                }
                stats["servicenow"] += poll_servicenow(db, pid, cfg)

            # Azure DevOps
            ado_url = get_setting(db, f"ticket.{pid}.ado.url", "")
            if ado_url:
                had_connector = True
                cfg = {
                    "url":       ado_url,
                    "token":     get_setting(db, f"ticket.{pid}.ado.token", ""),
                    "area_path": get_setting(db, f"ticket.{pid}.ado.area_path", ""),
                }
                stats["ado"] += poll_ado(db, pid, cfg)

            if had_connector:
                stats["projects"] += 1

    except Exception as e:
        logger.error("ticket poll_all_projects failed: %s", e)

    return stats
