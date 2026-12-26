"""
email_digest_service.py — Option D P1

Sends daily/weekly email digests for unread ProjectNotifications.

SMTP config from app_settings keys:
  smtp_host, smtp_port, smtp_user, smtp_password, smtp_from, smtp_tls

Per-user prefs (m074):
  users.email_digest_enabled  (bool, default True)
  users.email_digest_frequency ('daily' | 'weekly')

Called by email_digest_scheduler.start_scheduler() at startup.
"""
from __future__ import annotations
from core.timeutil import utcnow

import logging
import smtplib
import ssl
from datetime import timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Optional

logger = logging.getLogger("strada.email_digest")

_TYPE_PRIORITY = {
    "catalogue_drift":       1,
    "catalogue_drift_owner": 1,
    "annotation_stale":      2,
    "decision_case":         3,
    "signal_validated":      4,
    "corpus_complete":       5,
}


def _get_smtp_config(db) -> Optional[dict]:
    """Read SMTP settings from app_settings. Returns None if not configured."""
    try:
        from core.models import get_setting
        host = get_setting(db, "smtp_host", "")
        if not host:
            return None
        return {
            "host":     host,
            "port":     int(get_setting(db, "smtp_port", "587")),
            "user":     get_setting(db, "smtp_user", ""),
            "password": get_setting(db, "smtp_password", ""),
            "from":     get_setting(db, "smtp_from", "") or get_setting(db, "smtp_user", ""),
            "tls":      get_setting(db, "smtp_tls", "true").lower() == "true",
        }
    except Exception as e:
        logger.warning("email_digest: cannot read SMTP config: %s", e)
        return None


def _build_html(user_name: str, notifications: list, base_url: str) -> str:
    """Build HTML email body."""
    rows = ""
    for n in notifications[:30]:
        icon = {
            "catalogue_drift":       "⚠",
            "catalogue_drift_owner": "⚠",
            "annotation_stale":      "📝",
            "decision_case":         "⚖",
            "signal_validated":      "📡",
        }.get(n.get("type", ""), "🔔")
        project_label = n.get("project_name", "")
        msg = (n.get("message") or "")[:200]
        rows += f"""
        <tr>
          <td style="padding:8px 12px;vertical-align:top;font-size:18px;">{icon}</td>
          <td style="padding:8px 0;">
            <div style="font-size:11px;color:#64748b;margin-bottom:2px;">{project_label}</div>
            <div style="font-size:13px;color:#1e293b;line-height:1.5;">{msg}</div>
          </td>
        </tr>"""

    count  = len(notifications)
    extra  = (f"<p style='color:#64748b;font-size:12px;'>…and {count-30} more in STRADA.</p>"
              if count > 30 else "")
    date_s = utcnow().strftime("%B %d, %Y")

    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"></head>
<body style="margin:0;padding:0;background:#f8fafc;
             font-family:'DM Sans',Arial,sans-serif;">
  <div style="max-width:600px;margin:32px auto;background:#fff;
              border-radius:12px;overflow:hidden;
              box-shadow:0 4px 20px rgba(0,0,0,.08);">
    <div style="background:#0d1117;padding:24px 32px;">
      <div style="font-family:Georgia,serif;font-style:italic;
                  font-size:22px;color:#4f8cff;">STRADA</div>
      <div style="color:rgba(255,255,255,.5);font-size:12px;
                  margin-top:4px;letter-spacing:.08em;">
        GOVERNANCE DIGEST · {date_s}
      </div>
    </div>
    <div style="padding:24px 32px;">
      <p style="color:#1e293b;font-size:14px;margin-bottom:20px;">
        Hello <strong>{user_name}</strong>,<br>
        {count} notification{'s' if count != 1 else ''} require your attention.
      </p>
      <table style="width:100%;border-collapse:collapse;">{rows}</table>
      {extra}
    </div>
    <div style="padding:16px 32px;background:#f8fafc;
                border-top:1px solid #e2e8f0;">
      <a href="{base_url}"
         style="display:inline-block;padding:10px 20px;background:#4f8cff;
                color:#fff;border-radius:6px;text-decoration:none;
                font-size:13px;font-weight:600;">Open STRADA →</a>
      <span style="margin-left:16px;font-size:11px;color:#94a3b8;">
        Manage in Settings → Notifications
      </span>
    </div>
    <div style="padding:12px 32px;font-size:10px;color:#cbd5e1;text-align:center;">
      You received this because email digest is enabled for your account.
    </div>
  </div>
</body></html>"""


def _send_smtp(cfg: dict, to_email: str, subject: str,
               html: str, plain: str) -> bool:
    """Send one email. Returns True on success."""
    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"]    = cfg["from"]
        msg["To"]      = to_email
        msg.attach(MIMEText(plain, "plain"))
        msg.attach(MIMEText(html,  "html"))

        context = ssl.create_default_context()
        if cfg["tls"]:
            with smtplib.SMTP(cfg["host"], cfg["port"], timeout=10) as s:
                s.starttls(context=context)
                if cfg["user"]:
                    s.login(cfg["user"], cfg["password"])
                s.sendmail(cfg["from"], to_email, msg.as_string())
        else:
            with smtplib.SMTP(cfg["host"], cfg["port"], timeout=10) as s:
                if cfg["user"]:
                    s.login(cfg["user"], cfg["password"])
                s.sendmail(cfg["from"], to_email, msg.as_string())
        return True
    except Exception as e:
        logger.warning("email_digest: SMTP send failed → %s: %s", to_email, e)
        return False


def send_digests(db, *, base_url: str = "http://localhost:8000") -> dict:
    """
    Main entry point — called by the scheduler.

    Sends one digest per user with unread notifications older than
    their preferred frequency cutoff (24h daily, 7d weekly).
    """
    cfg = _get_smtp_config(db)
    if not cfg:
        logger.debug("email_digest: SMTP not configured — skipping run")
        return {"sent": 0, "failed": 0, "error": "SMTP not configured"}

    stats: dict = {"sent": 0, "failed": 0,
                   "skipped_no_email": 0, "skipped_opt_out": 0}

    try:
        from core.models import User, Project
        from core.models.citizenship.collaboration import ProjectNotification

        now = utcnow()

        users = db.query(User).filter(
            User.email_digest_enabled == True,   # noqa: E712
            User.email.isnot(None),
        ).all()

        for user in users:
            if not user.email:
                stats["skipped_no_email"] += 1
                continue

            freq   = getattr(user, "email_digest_frequency", "daily") or "daily"
            cutoff = now - timedelta(days=7 if freq == "weekly" else 1)

            notifs = db.query(ProjectNotification).filter(
                ProjectNotification.recipient_id == user.id,
                ProjectNotification.read_at      == None,      # noqa: E711
                ProjectNotification.created_at   <= cutoff,
            ).order_by(ProjectNotification.created_at.desc()).all()

            if not notifs:
                continue

            project_ids = {n.project_id for n in notifs}
            projects    = {
                p.id: p.name
                for p in db.query(Project).filter(
                    Project.id.in_(project_ids)
                ).all()
            }

            notif_dicts = sorted([{
                "type":         n.type,
                "message":      n.message or "",
                "project_name": projects.get(n.project_id, ""),
            } for n in notifs],
            key=lambda x: _TYPE_PRIORITY.get(x["type"], 99))

            count   = len(notif_dicts)
            subject = (f"STRADA — {count} notification"
                       f"{'s' if count != 1 else ''} awaiting review")
            html    = _build_html(
                user.display_name or user.username, notif_dicts, base_url
            )
            plain   = (f"STRADA Digest\n\n{count} notification(s) in STRADA."
                       f"\n\nOpen: {base_url}\n")

            ok = _send_smtp(cfg, user.email, subject, html, plain)
            if ok:
                stats["sent"] += 1
                logger.info("email_digest: sent to %s (%d notifs)", user.email, count)
            else:
                stats["failed"] += 1

    except Exception as e:
        logger.error("email_digest: send_digests failed: %s", e)
        stats["error"] = str(e)

    return stats
