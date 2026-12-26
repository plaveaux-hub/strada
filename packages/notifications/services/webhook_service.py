"""
webhook_service.py — Option D P2

Outbound webhook dispatcher for STRADA events.

Supported platforms  : slack | teams | generic (JSON)
Supported events     : catalogue_drift | annotation_stale | decision_case |
                       signal_validated | corpus_complete

Delivery:
  - HMAC-SHA256 signature on payload (header: X-Strada-Signature)
  - 3 retry attempts with exponential backoff (2s, 4s, 8s)
  - All attempts logged in webhook_delivery_log

Usage:
    from packages.notifications.services.webhook_service import dispatch_event
    dispatch_event(db, project_id=6, event_type="catalogue_drift", payload={...})
"""
from __future__ import annotations
from core.timeutil import utcnow

import hashlib
import hmac
import json
import logging
import threading
import time
import urllib.request
import urllib.error
from typing import Any
from core.ai_json import safe_json_field

logger = logging.getLogger("strada.webhook")

_MAX_RETRIES    = 3
_RETRY_DELAYS   = [2, 4, 8]   # seconds
_TIMEOUT        = 8            # seconds per attempt


def dispatch_event(
    db,
    *,
    project_id: int,
    event_type: str,
    payload: dict[str, Any],
) -> int:
    """
    Fire the event to all enabled webhooks subscribed to event_type
    for this project. Runs delivery in a daemon thread (non-blocking).

    Returns the number of webhooks targeted.
    """
    try:
        from core.models.citizenship.collaboration import ProjectWebhookConfig

        configs = db.query(ProjectWebhookConfig).filter(
            ProjectWebhookConfig.project_id == project_id,
            ProjectWebhookConfig.enabled    == True,       # noqa: E712
        ).all()

        targeted = 0
        for cfg in configs:
            try:
                subscribed = safe_json_field(cfg.events, default=[])
            except Exception:
                subscribed = []

            # Empty list means subscribe to all events
            if subscribed and event_type not in subscribed:
                continue

            t = threading.Thread(
                target=_deliver,
                args=(db, cfg.id, cfg.url, cfg.secret or "",
                      cfg.platform or "generic", event_type, payload),
                daemon=True,
            )
            t.start()
            targeted += 1

        return targeted

    except Exception as e:
        logger.error("webhook dispatch_event failed: %s", e)
        return 0


def _deliver(
    db,
    webhook_id: int,
    url: str,
    secret: str,
    platform: str,
    event_type: str,
    payload: dict,
) -> None:
    """Deliver to one webhook with retry. Runs in daemon thread."""
    from core.database import SessionLocal

    body = _build_body(platform, event_type, payload)
    body_bytes = json.dumps(body, ensure_ascii=False).encode()
    signature  = _sign(secret, body_bytes)

    for attempt in range(1, _MAX_RETRIES + 1):
        http_status = None
        error_msg   = None
        success     = False

        try:
            from core.net_safety import check_outbound_url
            check_outbound_url(url)          # http(s) only; never the machine itself or metadata
            req = urllib.request.Request(
                url,
                data=body_bytes,
                headers={
                    "Content-Type":       "application/json",
                    "X-Strada-Event":     event_type,
                    "X-Strada-Signature": signature,
                    "User-Agent":         "STRADA-Webhook/0.63",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
                http_status = resp.status
                success     = 200 <= http_status < 300

        except urllib.error.HTTPError as e:
            http_status = e.code
            error_msg   = f"HTTP {e.code}: {e.reason}"
        except urllib.error.URLError as e:
            error_msg = f"URLError: {e.reason}"
        except Exception as e:
            error_msg = str(e)[:200]

        # Log attempt
        try:
            log_db = SessionLocal()
            try:
                from core.models.citizenship.collaboration import (
                    WebhookDeliveryLog, ProjectWebhookConfig,
                )
                log_db.add(WebhookDeliveryLog(
                    webhook_id   = webhook_id,
                    event_type   = event_type,
                    payload_hash = hashlib.sha256(body_bytes).hexdigest()[:16],
                    http_status  = http_status,
                    attempt      = attempt,
                    success      = success,
                    error_msg    = error_msg,
                ))
                # Update last_fired_at and last_status
                cfg = log_db.query(ProjectWebhookConfig).filter(
                    ProjectWebhookConfig.id == webhook_id
                ).first()
                if cfg:
                    cfg.last_fired_at = utcnow()
                    cfg.last_status   = "ok" if success else "error"
                log_db.commit()
            finally:
                log_db.close()
        except Exception as _log_e:
            logger.debug("webhook: delivery log failed: %s", _log_e)

        if success:
            logger.info("webhook %d delivered %s (attempt %d)", webhook_id, event_type, attempt)
            return

        if attempt < _MAX_RETRIES:
            time.sleep(_RETRY_DELAYS[attempt - 1])

    logger.warning("webhook %d: all %d attempts failed for %s", webhook_id, _MAX_RETRIES, event_type)


def _sign(secret: str, body: bytes) -> str:
    if not secret:
        return "unsigned"
    mac = hmac.new(secret.encode(), body, hashlib.sha256)
    return "sha256=" + mac.hexdigest()


def _build_body(platform: str, event_type: str, payload: dict) -> dict:
    """Build platform-specific payload."""
    if platform == "slack":
        return _build_slack(event_type, payload)
    if platform == "teams":
        return _build_teams(event_type, payload)
    # Generic JSON
    return {
        "event":      event_type,
        "timestamp":  utcnow().isoformat() + "Z",
        "source":     "STRADA",
        "payload":    payload,
    }


def _build_slack(event_type: str, payload: dict) -> dict:
    """Slack Block Kit card."""
    icon = {
        "catalogue_drift": "⚠️",
        "annotation_stale": "📝",
        "decision_case": "⚖️",
        "signal_validated": "📡",
    }.get(event_type, "🔔")
    title   = payload.get("title", event_type.replace("_", " ").title())
    message = payload.get("message", "")
    project = payload.get("project_name", "")
    url     = payload.get("url", "")

    blocks = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": f"{icon} STRADA — {title}"}
        },
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": message[:300]}
        },
    ]
    if project:
        blocks.append({
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": f"Project: *{project}*"}]
        })
    if url:
        blocks.append({
            "type": "actions",
            "elements": [{
                "type": "button",
                "text": {"type": "plain_text", "text": "Open in STRADA"},
                "url": url,
                "style": "primary",
            }]
        })
    return {"blocks": blocks}


def _build_teams(event_type: str, payload: dict) -> dict:
    """MS Teams Adaptive Card (MessageCard format for simplicity)."""
    title   = payload.get("title", event_type.replace("_", " ").title())
    message = payload.get("message", "")
    url     = payload.get("url", "")
    project = payload.get("project_name", "")

    card: dict = {
        "@type":      "MessageCard",
        "@context":   "http://schema.org/extensions",
        "themeColor": "4f8cff",
        "summary":    title,
        "sections": [{
            "activityTitle":    f"**STRADA** — {title}",
            "activitySubtitle": project,
            "activityText":     message[:400],
        }],
    }
    if url:
        card["potentialAction"] = [{
            "@type": "OpenUri",
            "name":  "Open in STRADA",
            "targets": [{"os": "default", "uri": url}],
        }]
    return card
