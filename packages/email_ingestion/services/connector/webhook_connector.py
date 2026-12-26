"""
webhook_connector — validates and normalises inbound webhook payloads.

Email services (Mailgun, SendGrid Inbound Parse, Postmark) POST a
multipart/form-data payload when an email arrives.  This module:

1. Verifies the HMAC signature (if provided by the sender).
2. Reconstructs a minimal raw RFC 2822 byte string from the form fields
   so the rest of the pipeline can treat it identically to IMAP-fetched mail.
"""

import hashlib
import hmac
import email
import email.utils
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.base import MIMEBase
from email import encoders


# ── HMAC verification ─────────────────────────────────────────────────────────

def verify_signature(
    *,
    secret: str,
    timestamp: str,
    token: str,
    signature: str,
) -> bool:
    """
    Verify a Mailgun-style HMAC-SHA256 webhook signature.

    See https://documentation.mailgun.com/en/latest/user_manual.html#webhooks
    """
    if not secret or not signature:
        return False
    expected = hmac.new(
        secret.encode("utf-8"),
        f"{timestamp}{token}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


def verify_sendgrid_signature(
    *,
    secret: str,
    payload: bytes,
    signature: str,
    timestamp: str,
) -> bool:
    """
    Verify a SendGrid Event Webhook signature (ECDSA — simplified HMAC fallback).
    In production use the official SendGrid library for ECDSA verification.
    """
    if not secret or not signature:
        return False
    expected = hmac.new(
        secret.encode("utf-8"),
        payload,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


# ── Form → raw email reconstruction ──────────────────────────────────────────

def reconstruct_raw_email(form: dict, files: dict) -> bytes:
    """
    Reconstruct a RFC 2822 byte string from a multipart form payload.

    Handles Mailgun and SendGrid Inbound Parse field naming conventions.
    ``form``  — dict of string fields from the POST body
    ``files`` — dict of {filename: bytes} for attachments
    """
    msg = MIMEMultipart("mixed")

    # Headers — try Mailgun names first, fall back to SendGrid names
    msg["From"]       = form.get("from") or form.get("sender") or ""
    msg["To"]         = form.get("to") or form.get("recipient") or ""
    msg["Cc"]         = form.get("cc") or ""
    msg["Subject"]    = form.get("subject") or ""
    msg["Message-ID"] = form.get("Message-Id") or form.get("message-id") or ""
    msg["Date"]       = form.get("Date") or email.utils.formatdate()
    if form.get("In-Reply-To"):
        msg["In-Reply-To"] = form["In-Reply-To"]

    # Body — prefer plain text, fall back to html stripped of tags
    body_text = form.get("body-plain") or form.get("text") or ""
    body_html = form.get("body-html") or form.get("html") or ""

    if body_text:
        msg.attach(MIMEText(body_text, "plain", "utf-8"))
    if body_html:
        msg.attach(MIMEText(body_html, "html", "utf-8"))

    # Attachments
    for filename, content in (files or {}).items():
        part = MIMEBase("application", "octet-stream")
        part.set_payload(content)
        encoders.encode_base64(part)
        part.add_header("Content-Disposition", "attachment", filename=filename)
        msg.attach(part)

    return msg.as_bytes()
