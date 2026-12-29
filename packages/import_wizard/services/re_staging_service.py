"""
re_staging_service — RE import staging pipeline.

Responsibilities:
    1. parse_to_staging()   — read Excel/CSV or API payload → INSERT re_staging rows
    2. run_ai_batch()       — LLM qualification by chunks of 20 (called per chunk)
    3. get_progress()       — progress summary for SSE polling
    4. apply_decision()     — analyst selects / rejects / defers individual rows
    5. bulk_decide()        — bulk select/reject by filter
    6. commit_selected()    — INSERT project_nodes from selected rows, create ImportBatch
    7. dashboard_summary()  — admin view: progress by assignee
    8. pull_jira()          — fetch RE from Jira API into staging
    9. pull_servicenow()    — fetch RE from ServiceNow into staging
"""
from __future__ import annotations
from core.timeutil import utcnow

import json
from core.ai_json import safe_json_field
import logging
from typing import List, Optional, Dict, Any

import pandas as pd
from sqlalchemy.orm import Session

from core.models import (
    REStaging, ProjectNode, ImportBatch, User,
    RE_SUBTYPES,
)
from core.pipeline._anthropic import llm_call
from . import re_dispatch_service
from core.api_helpers import get_api_key

logger = logging.getLogger(__name__)

# ── Constants ─────────────────────────────────────────────────────────────────

AI_BATCH_SIZE = 20

RE_QUALIFICATION_PROMPT = """You are a Data Office analyst assistant.
You will receive a list of programme/project portfolio items (Realizations).
For each item, assess:
  1. suggested_subtype: one of programme | mvp | change_request | dc_initiative
     - dc_initiative: the item is primarily about creating, rescoping, or decommissioning a Data Capability
     - mvp: a bounded, time-boxed proof-of-concept or minimum viable product
     - change_request: a small, scoped change to an existing system or process
     - programme: everything else (large transformation, multi-project programme, etc.)
     Use source_type hint if provided — only override if clearly wrong.
  2. dc_relevance_score: float 0.0–1.0
     How likely is it that at least one Data Capability is materially affected by this item?
     1.0 = certain (item explicitly mentions data governance, data quality, metadata, etc.)
     0.7 = probable (digital transformation, platform modernisation, analytics)
     0.4 = possible (operational change with plausible data dimension)
     0.1 = unlikely (purely HR, facilities, marketing without data dimension)
  3. dc_relevance_reason: one sentence max explaining the score.

Respond ONLY with a JSON array, one object per input item, in the same order:
[
  {
    "index": 0,
    "suggested_subtype": "programme",
    "dc_relevance_score": 0.8,
    "dc_relevance_reason": "Large digital transformation programme likely requiring governance and quality DCs."
  },
  ...
]
No preamble, no markdown, no explanation outside the JSON array."""


# ── Parse source → staging ────────────────────────────────────────────────────

def parse_to_staging(
    db: Session,
    *,
    project_id: int,
    filepath: str,
    sheet_name: str,
    mapping: dict,
    source_origin: str,
) -> dict:
    """
    Read an Excel/CSV file and insert rows into re_staging.
    Returns: {inserted: int, skipped: int, batch_token: str}
    """
    try:
        if filepath.endswith(".csv"):
            df = pd.read_csv(filepath, dtype=str).fillna("")
        else:
            df = pd.read_excel(filepath, sheet_name=sheet_name, dtype=str).fillna("")
    except Exception as e:
        return {"error": f"Failed to read file: {e}"}

    name_col    = mapping.get("name_column", "")
    desc_col    = mapping.get("description_column", "")
    ref_col     = mapping.get("external_ref_column", "")
    domain_col  = mapping.get("domain_column", "")
    subtype_col = mapping.get("subtype_column", "")

    inserted = 0
    skipped  = 0
    rows_to_add = []

    for _, row in df.iterrows():
        name = str(row.get(name_col, "")).strip()
        if not name:
            skipped += 1
            continue
        rows_to_add.append(REStaging(
            project_id        = project_id,
            raw_name          = name[:500],
            raw_description   = str(row.get(desc_col, "")).strip()[:2000] if desc_col else None,
            raw_external_ref  = str(row.get(ref_col, "")).strip()[:200]  if ref_col  else None,
            raw_source_domain = str(row.get(domain_col, "")).strip()[:200] if domain_col else None,
            source_subtype    = str(row.get(subtype_col, "")).strip()[:50] if subtype_col else None,
            source_origin     = source_origin,
            ai_status         = "pending",
            status            = "staged",
        ))
        inserted += 1

    if rows_to_add:
        db.bulk_save_objects(rows_to_add)
        db.commit()
        # Trigger dispatch on newly inserted rows
        new_ids = [
            r.id for r in db.query(REStaging.id)
            .filter(REStaging.project_id == project_id, REStaging.status == "staged",
                    REStaging.ai_status == "pending")
            .all()
        ]
        re_dispatch_service.dispatch_batch(db, project_id=project_id, staging_ids=new_ids)

    return {"inserted": inserted, "skipped": skipped}


# ── AI qualification ──────────────────────────────────────────────────────────

def run_ai_batch(
    db: Session,
    *,
    project_id: int,
    batch_offset: int = 0,
) -> dict:
    """
    Process one batch of AI_BATCH_SIZE pending rows.
    Returns: {processed: int, remaining: int, done: bool}
    Called repeatedly by the frontend (SSE progress loop).

    Rate limiting: enforced via AppSettings key 're_staging.last_batch_ts'.
    Minimum 2 seconds between consecutive batch calls per project.

    Stuck-processing recovery: rows stuck in 'processing' for > 5 minutes
    are reset to 'error' before fetching the next batch.
    """
    import time as _time
    from core.models import get_setting, set_setting

    # ── Rate limit: min 2s between batches per project ────────────────────────
    rate_key = f"re_staging.last_batch_ts.{project_id}"
    last_ts_str = get_setting(db, rate_key, default="0")
    try:
        last_ts = float(last_ts_str)
    except ValueError:
        last_ts = 0.0
    now = _time.time()
    if now - last_ts < 2.0:
        return {"processed": 0, "remaining": -1, "done": False, "rate_limited": True}
    set_setting(db, rate_key, str(now))
    db.commit()

    # ── Reset stuck-processing rows (> 5 min) ─────────────────────────────────
    from datetime import timedelta
    stuck_cutoff = utcnow() - timedelta(minutes=5)
    stuck = (
        db.query(REStaging)
        .filter(
            REStaging.project_id == project_id,
            REStaging.ai_status  == "processing",
            REStaging.updated_at <= stuck_cutoff,
        )
        .all()
    )
    for row in stuck:
        row.ai_status = "error"
        row.ai_error  = "Timeout — processing state exceeded 5 minutes, reset to error"
    if stuck:
        db.commit()

    # ── Fetch next pending batch ───────────────────────────────────────────────
    rows = (
        db.query(REStaging)
        .filter(
            REStaging.project_id == project_id,
            REStaging.ai_status.in_(["pending", "error"]),
            REStaging.status     == "staged",
        )
        .order_by(REStaging.id.asc())
        .offset(batch_offset)
        .limit(AI_BATCH_SIZE)
        .all()
    )

    if not rows:
        return {"processed": 0, "remaining": 0, "done": True}

    # Mark as processing
    for row in rows:
        row.ai_status = "processing"
    db.commit()

    # Build prompt payload
    items = []
    for i, row in enumerate(rows):
        items.append({
            "index": i,
            "name": row.raw_name,
            "description": (row.raw_description or "")[:300],
            "source_type": row.source_subtype or "",
            "domain": row.raw_source_domain or "",
        })

    prompt = (
        f"Items to qualify:\n{json.dumps(items, ensure_ascii=False)}\n\n"
        f"Apply the qualification criteria described in the system prompt."
    )

    try:
        api_key = get_api_key(db)
        from core.pipeline._anthropic import unavailable_reason
        reason = unavailable_reason(db, api_key)      # a local engine needs no key
        if reason:
            raise ValueError(reason)

        payload = {
                        "max_tokens": 2000,
            "system":     RE_QUALIFICATION_PROMPT,
            "messages":   [{"role": "user", "content": prompt}],
        }
        result = llm_call(payload, api_key=api_key)
        raw = result.get("content", [{}])[0].get("text", "[]")
        # Strip markdown fences if present
        raw = raw.strip()
        if raw.startswith("```"):
            raw = raw.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
        qualifications = safe_json_field(raw, default=[], expect_type=list)

        qual_map = {q["index"]: q for q in qualifications}
        for i, row in enumerate(rows):
            q       = qual_map.get(i, {})
            subtype = q.get("suggested_subtype", "programme")
            if subtype not in RE_SUBTYPES:
                subtype = "programme"
            row.suggested_subtype   = row.source_subtype if row.source_subtype in RE_SUBTYPES else subtype
            row.dc_relevance_score  = max(0.0, min(1.0, float(q.get("dc_relevance_score", 0.0))))
            row.dc_relevance_reason = (q.get("dc_relevance_reason") or "")[:500]
            row.ai_status           = "done"

    except Exception as e:
        logger.error("RE staging AI batch failed: %s", e)
        try:
            db.rollback()
        except Exception as _exc:  # noqa: silent — intentional fallback
            logging.getLogger(__name__).debug("ignored: %s", _exc)
        # Re-fetch after rollback and mark as error
        rows_reloaded = db.query(REStaging).filter(
            REStaging.project_id == project_id,
            REStaging.ai_status  == "processing",
        ).all()
        for row in rows_reloaded:
            row.ai_status = "error"
            row.ai_error  = str(e)[:500]
        db.commit()

    else:
        db.commit()

    # Re-dispatch after AI (scores may now satisfy dc_score rules)
    ids = [r.id for r in rows]
    re_dispatch_service.dispatch_batch(db, project_id=project_id, staging_ids=ids)

    remaining = (
        db.query(REStaging)
        .filter(
            REStaging.project_id == project_id,
            REStaging.ai_status.in_(["pending"]),
            REStaging.status     == "staged",
        )
        .count()
    )

    return {"processed": len(rows), "remaining": remaining, "done": remaining == 0}


def get_progress(db: Session, *, project_id: int) -> dict:
    """Summary of AI staging progress for SSE polling."""
    from sqlalchemy import func
    rows = (
        db.query(REStaging.ai_status, func.count(REStaging.id))
        .filter(REStaging.project_id == project_id, REStaging.status == "staged")
        .group_by(REStaging.ai_status)
        .all()
    )
    counts = {status: count for status, count in rows}
    total  = sum(counts.values())
    done   = counts.get("done", 0)
    return {
        "total":      total,
        "done":       done,
        "pending":    counts.get("pending", 0),
        "processing": counts.get("processing", 0),
        "error":      counts.get("error", 0),
        "pct":        round(done / total * 100) if total else 0,
        "complete":   total > 0 and (done + counts.get("error", 0)) == total,
    }


# ── Analyst decisions ─────────────────────────────────────────────────────────

def apply_decision(
    db: Session,
    *,
    staging_id: int,
    project_id: int,
    decision: str,
    analyst_subtype: Optional[str],
    user_id: int,
) -> Optional[REStaging]:
    """Apply a single analyst decision to a staging row."""
    if decision not in ("selected", "rejected", "deferred"):
        raise ValueError(f"Invalid decision '{decision}'")
    row = db.query(REStaging).filter(
        REStaging.id == staging_id,
        REStaging.project_id == project_id,
        REStaging.status == "staged",
    ).first()
    if not row:
        return None
    row.analyst_decision = decision
    if analyst_subtype and analyst_subtype in RE_SUBTYPES:
        row.analyst_subtype = analyst_subtype
    row.reviewed_by  = user_id
    row.reviewed_at  = utcnow()
    db.commit()
    db.refresh(row)
    return row


def bulk_decide(
    db: Session,
    *,
    project_id: int,
    staging_ids: List[int],
    decision: str,
    user_id: int,
) -> int:
    """Apply the same decision to multiple rows. Returns count updated."""
    if decision not in ("selected", "rejected", "deferred"):
        raise ValueError(f"Invalid decision '{decision}'")
    rows = (
        db.query(REStaging)
        .filter(
            REStaging.project_id == project_id,
            REStaging.id.in_(staging_ids),
            REStaging.status == "staged",
        )
        .all()
    )
    now = utcnow()
    for row in rows:
        row.analyst_decision = decision
        row.reviewed_by      = user_id
        row.reviewed_at      = now
    db.commit()
    return len(rows)


# ── Commit ────────────────────────────────────────────────────────────────────

def commit_selected(
    db: Session,
    *,
    project_id: int,
    user_id: int,
) -> dict:
    """
    Insert all selected RE staging rows into project_nodes.
    Creates an ImportBatch record.
    Returns: {committed: int, batch_id: int}
    """
    selected = (
        db.query(REStaging)
        .filter(
            REStaging.project_id       == project_id,
            REStaging.analyst_decision == "selected",
            REStaging.status           == "staged",
        )
        .all()
    )
    if not selected:
        return {"committed": 0, "batch_id": None}

    try:
        batch = ImportBatch(
            project_id     = project_id,
            user_id        = user_id,
            level          = "realization",
            filename       = f"re_staging_commit_{utcnow().strftime('%Y%m%d_%H%M%S')}",
            total_rows     = len(selected),
            imported_count = len(selected),
            status         = "completed",
        )
        db.add(batch)
        db.flush()

        committed = 0
        for row in selected:
            node = ProjectNode(
                project_id      = project_id,
                level           = "realization",
                name            = row.raw_name,
                description     = row.raw_description,
                external_ref    = row.raw_external_ref,
                node_subtype    = row.effective_subtype,
                import_batch_id = batch.id,
                status          = "draft",
            )
            db.add(node)
            row.status          = "committed"
            row.import_batch_id = batch.id
            committed += 1

        # Archive rejected/deferred
        db.query(REStaging).filter(
            REStaging.project_id       == project_id,
            REStaging.analyst_decision.in_(["rejected", "deferred"]),
            REStaging.status           == "staged",
        ).update({"status": "archived"}, synchronize_session=False)

        db.commit()

    except Exception as e:
        db.rollback()
        logger.error("commit_selected failed for project %d: %s", project_id, e)
        raise

    return {"committed": committed, "batch_id": batch.id}


# ── Dashboard ─────────────────────────────────────────────────────────────────

def dashboard_summary(db: Session, *, project_id: int) -> dict:
    """
    Admin view: staging progress by analyst.
    Returns per-analyst breakdown + pool summary.
    """
    from sqlalchemy import func

    rows = (
        db.query(
            REStaging.assigned_to,
            REStaging.analyst_decision,
            func.count(REStaging.id).label("cnt"),
        )
        .filter(REStaging.project_id == project_id, REStaging.status == "staged")
        .group_by(REStaging.assigned_to, REStaging.analyst_decision)
        .all()
    )

    by_user: Dict[Optional[int], Dict[str, int]] = {}
    for assigned_to, decision, cnt in rows:
        key = assigned_to
        if key not in by_user:
            by_user[key] = {"total": 0, "selected": 0, "rejected": 0, "deferred": 0, "pending": 0}
        by_user[key]["total"] += cnt
        slot = decision if decision in ("selected", "rejected", "deferred") else "pending"
        by_user[key][slot] += cnt

    # Resolve user names
    user_ids = [uid for uid in by_user if uid is not None]
    users = {u.id: u.username for u in db.query(User).filter(User.id.in_(user_ids)).all()} if user_ids else {}

    result = []
    for uid, stats in by_user.items():
        result.append({
            "user_id":   uid,
            "username":  users.get(uid, "Pool") if uid else "Unassigned pool",
            **stats,
            "completion_pct": round(
                (stats["selected"] + stats["rejected"] + stats["deferred"]) / stats["total"] * 100
            ) if stats["total"] else 0,
        })

    result.sort(key=lambda x: (x["user_id"] is None, x["username"]))
    return {"analysts": result, "total": sum(r["total"] for r in result)}


# ── External connectors ───────────────────────────────────────────────────────

def pull_jira(
    db: Session,
    *,
    project_id: int,
    jira_url: str,
    jira_token: str,
    jira_project_key: str,
) -> dict:
    """
    Pull issues from Jira REST API v3 and insert into re_staging.
    Fetches Epics and Stories (issue types configurable via JQL).
    Returns: {inserted: int, skipped: int, error: str|None}
    """
    try:
        import requests
    except ImportError:
        return {"error": "requests library not available", "inserted": 0, "skipped": 0}

    jql    = f"project = {jira_project_key} AND issuetype in (Epic, Story) ORDER BY created DESC"
    url    = f"{jira_url.rstrip('/')}/rest/api/3/search"
    headers = {
        "Authorization": f"Bearer {jira_token}",
        "Content-Type": "application/json",
    }
    params  = {"jql": jql, "fields": "summary,description,issuetype,components", "maxResults": 1000}

    try:
        from core.net_safety import check_outbound_url
        check_outbound_url(url, allow_loopback=True)
        resp = requests.get(url, headers=headers, params=params, timeout=30)
        resp.raise_for_status()
        issues = resp.json().get("issues", [])
    except Exception as e:
        return {"error": str(e), "inserted": 0, "skipped": 0}

    origin   = f"jira:{jira_project_key}"
    inserted = 0
    skipped  = 0
    rows_to_add = []

    for issue in issues:
        fields = issue.get("fields", {})
        name   = (fields.get("summary") or "").strip()[:500]
        if not name:
            skipped += 1
            continue
        desc_obj = fields.get("description") or {}
        desc     = _extract_jira_text(desc_obj)[:2000]
        domain   = ", ".join(c.get("name", "") for c in (fields.get("components") or []))
        subtype  = (fields.get("issuetype", {}).get("name") or "").lower()

        rows_to_add.append(REStaging(
            project_id        = project_id,
            raw_name          = name,
            raw_description   = desc or None,
            raw_external_ref  = issue.get("key"),
            raw_source_domain = domain or None,
            source_subtype    = subtype or None,
            source_origin     = origin,
            ai_status         = "pending",
            status            = "staged",
        ))
        inserted += 1

    if rows_to_add:
        db.bulk_save_objects(rows_to_add)
        db.commit()
        new_ids = [
            r.id for r in db.query(REStaging.id)
            .filter(REStaging.project_id == project_id,
                    REStaging.source_origin == origin,
                    REStaging.ai_status == "pending")
            .all()
        ]
        re_dispatch_service.dispatch_batch(db, project_id=project_id, staging_ids=new_ids)

    return {"inserted": inserted, "skipped": skipped, "error": None}


def pull_servicenow(
    db: Session,
    *,
    project_id: int,
    servicenow_url: str,
    servicenow_token: str,
) -> dict:
    """
    Pull demand/project records from ServiceNow Table API.
    Returns: {inserted: int, skipped: int, error: str|None}
    """
    try:
        import requests
    except ImportError:
        return {"error": "requests library not available", "inserted": 0, "skipped": 0}

    url     = f"{servicenow_url.rstrip('/')}/api/now/table/pm_project"
    headers = {
        "Authorization": f"Bearer {servicenow_token}",
        "Accept": "application/json",
    }
    params  = {"sysparm_limit": 1000, "sysparm_fields": "name,short_description,business_unit,phase"}

    try:
        from core.net_safety import check_outbound_url
        check_outbound_url(url, allow_loopback=True)
        resp = requests.get(url, headers=headers, params=params, timeout=30)
        resp.raise_for_status()
        records = resp.json().get("result", [])
    except Exception as e:
        return {"error": str(e), "inserted": 0, "skipped": 0}

    origin   = f"servicenow:{servicenow_url}"
    inserted = 0
    skipped  = 0
    rows_to_add = []

    for rec in records:
        name = (rec.get("name") or "").strip()[:500]
        if not name:
            skipped += 1
            continue
        domain  = (rec.get("business_unit") or "").strip()[:200]
        subtype = (rec.get("phase") or "").strip()[:50]
        rows_to_add.append(REStaging(
            project_id        = project_id,
            raw_name          = name,
            raw_description   = (rec.get("short_description") or "").strip()[:2000] or None,
            raw_source_domain = domain or None,
            source_subtype    = subtype or None,
            source_origin     = origin,
            ai_status         = "pending",
            status            = "staged",
        ))
        inserted += 1

    if rows_to_add:
        db.bulk_save_objects(rows_to_add)
        db.commit()

    return {"inserted": inserted, "skipped": skipped, "error": None}


# ── Query helpers ─────────────────────────────────────────────────────────────

def list_staged(
    db: Session,
    *,
    project_id: int,
    user_id: Optional[int],
    is_admin: bool,
    min_score: float = 0.0,
    subtype_filter: Optional[str] = None,
    decision_filter: Optional[str] = None,
    search: Optional[str] = None,
    limit: int = 200,
    offset: int = 0,
) -> dict:
    """
    Return staged rows visible to the requesting user.
    Admins see all. Analysts see their assigned rows + pool (assigned_to=NULL).
    Uses joinedload to avoid N+1 on assignee relationship.
    """
    from sqlalchemy.orm import joinedload
    q = (
        db.query(REStaging)
        .options(joinedload(REStaging.assignee))
        .filter(
            REStaging.project_id == project_id,
            REStaging.status     == "staged",
        )
    )
    if not is_admin:
        from sqlalchemy import or_
        q = q.filter(
            or_(REStaging.assigned_to == user_id, REStaging.assigned_to.is_(None))
        )
    if min_score > 0:
        q = q.filter(REStaging.dc_relevance_score >= min_score)
    if subtype_filter:
        from sqlalchemy import or_
        q = q.filter(
            or_(REStaging.suggested_subtype == subtype_filter,
                REStaging.source_subtype    == subtype_filter)
        )
    if decision_filter == "undecided":
        q = q.filter(REStaging.analyst_decision.is_(None))
    elif decision_filter:
        q = q.filter(REStaging.analyst_decision == decision_filter)
    if search:
        q = q.filter(REStaging.raw_name.ilike(f"%{search}%"))

    total = q.count()
    rows  = q.order_by(REStaging.dc_relevance_score.desc()).offset(offset).limit(limit).all()
    return {"total": total, "rows": rows}


def serialize(row: REStaging) -> dict:
    return {
        "id":                   row.id,
        "raw_name":             row.raw_name,
        "raw_description":      row.raw_description,
        "raw_source_domain":    row.raw_source_domain,
        "source_subtype":       row.source_subtype,
        "source_origin":        row.source_origin,
        "suggested_subtype":    row.suggested_subtype,
        "effective_subtype":    row.effective_subtype,
        "dc_relevance_score":   row.dc_relevance_score,
        "dc_relevance_reason":  row.dc_relevance_reason,
        "ai_status":            row.ai_status,
        "assigned_to":          row.assigned_to,
        "assignee_name":        row.assignee.username if row.assignee else None,
        "assignment_mode":      row.assignment_mode,
        "analyst_subtype":      row.analyst_subtype,
        "analyst_decision":     row.analyst_decision,
        "status":               row.status,
    }


# ── Internal helpers ──────────────────────────────────────────────────────────

def _extract_jira_text(content_obj: Any, depth: int = 0) -> str:
    """Recursively extract plain text from Jira Atlassian Document Format."""
    if depth > 5 or not isinstance(content_obj, dict):
        return ""
    if content_obj.get("type") == "text":
        return content_obj.get("text", "")
    parts = []
    for child in content_obj.get("content", []):
        parts.append(_extract_jira_text(child, depth + 1))
    return " ".join(p for p in parts if p)
