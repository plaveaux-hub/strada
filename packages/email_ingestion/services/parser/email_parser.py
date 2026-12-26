"""
email_parser — RFC 2822 email parsing and attachment extraction.

Pure functions, no I/O.  Input: raw bytes.  Output: ParsedEmail dataclass.
"""

import email
import email.utils
from dataclasses import dataclass
from email.header import decode_header
from typing import Optional


@dataclass
class Attachment:
    filename: str
    content_type: str
    extension: str        # lowercase, no leading dot
    content: bytes
    size_bytes: int


@dataclass
class ParsedEmail:
    message_id: str
    in_reply_to: Optional[str]       # raw In-Reply-To header
    subject: str
    sender: str                       # full address  "Name <addr>"
    sender_address: str               # addr only
    sender_name: str                  # display name
    recipients_to: list[str]
    recipients_cc: list[str]
    date_str: str                     # raw Date header value
    body_text: str
    body_html: str
    attachments: list[Attachment]


# ── Helpers ───────────────────────────────────────────────────────────────────

def _decode_header_value(raw: Optional[str]) -> str:
    """Decode a MIME-encoded header value to a plain Python string."""
    if not raw:
        return ""
    parts = decode_header(raw)
    decoded = []
    for part, charset in parts:
        if isinstance(part, bytes):
            decoded.append(part.decode(charset or "utf-8", errors="replace"))
        else:
            decoded.append(part)
    return " ".join(decoded).strip()


def _decode_body(part) -> str:
    """Decode a message part payload to a string."""
    payload = part.get_payload(decode=True)
    if not payload:
        return ""
    charset = part.get_content_charset() or "utf-8"
    return payload.decode(charset, errors="replace")


def _extract_address(raw: Optional[str]) -> tuple[str, str]:
    """Return (display_name, email_address) from a raw address header."""
    if not raw:
        return "", ""
    name, addr = email.utils.parseaddr(raw)
    return _decode_header_value(name), addr.lower().strip()


def _extract_address_list(raw: Optional[str]) -> list[str]:
    """Return list of 'Name <addr>' strings from a header like To or Cc."""
    if not raw:
        return []
    pairs = email.utils.getaddresses([raw])
    result = []
    for name, addr in pairs:
        name = _decode_header_value(name)
        addr = addr.lower().strip()
        if addr:
            result.append(f"{name} <{addr}>".strip() if name else addr)
    return result


# ── Main parser ───────────────────────────────────────────────────────────────

def parse(raw_bytes: bytes) -> ParsedEmail:
    """
    Parse a raw RFC 2822 email into a ParsedEmail dataclass.

    Extracts plain-text and HTML bodies, and all non-inline attachments.
    """
    msg = email.message_from_bytes(raw_bytes)

    subject       = _decode_header_value(msg.get("Subject"))
    message_id    = (msg.get("Message-ID") or "").strip()
    in_reply_to   = (msg.get("In-Reply-To") or "").strip() or None
    date_str      = (msg.get("Date") or "").strip()

    raw_from = msg.get("From") or ""
    sender_name, sender_address = _extract_address(raw_from)
    sender_full = f"{sender_name} <{sender_address}>" if sender_name else sender_address

    recipients_to = _extract_address_list(msg.get("To"))
    recipients_cc = _extract_address_list(msg.get("Cc"))

    body_text = ""
    body_html = ""
    attachments: list[Attachment] = []

    if msg.is_multipart():
        for part in msg.walk():
            ct = part.get_content_type()
            disp = str(part.get("Content-Disposition") or "")

            # Inline text parts — collect body
            if ct == "text/plain" and "attachment" not in disp:
                body_text += _decode_body(part)
            elif ct == "text/html" and "attachment" not in disp:
                body_html += _decode_body(part)

            # Attachments
            elif part.get_filename():
                filename = _decode_header_value(part.get_filename())
                content  = part.get_payload(decode=True) or b""
                ext      = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
                attachments.append(Attachment(
                    filename=filename,
                    content_type=ct,
                    extension=ext,
                    content=content,
                    size_bytes=len(content),
                ))
    else:
        ct = msg.get_content_type()
        if ct == "text/html":
            body_html = _decode_body(msg)
        else:
            body_text = _decode_body(msg)

    return ParsedEmail(
        message_id=message_id,
        in_reply_to=in_reply_to,
        subject=subject,
        sender=sender_full,
        sender_address=sender_address,
        sender_name=sender_name,
        recipients_to=recipients_to,
        recipients_cc=recipients_cc,
        date_str=date_str,
        body_text=body_text,
        body_html=body_html,
        attachments=attachments,
    )


# ── Routing filter ────────────────────────────────────────────────────────────

def is_allowed(parsed: ParsedEmail, config) -> tuple[bool, str]:
    """
    Apply routing rules from config to decide whether to process an email.

    Returns (allowed: bool, reason: str).
    """
    mode = getattr(config, "routing_mode", "all")
    sender = parsed.sender_address

    # Blocked senders are always rejected regardless of mode
    blocked = config.blocked_senders_list if hasattr(config, "blocked_senders_list") else []
    if sender in blocked:
        return False, f"sender {sender} is in blocked list"

    if mode == "all":
        return True, "accepted (all mode)"

    if mode == "subject_prefix":
        prefix = (config.subject_prefix or "").strip().lower()
        if prefix and not parsed.subject.lower().startswith(prefix):
            return False, f"subject does not start with prefix '{config.subject_prefix}'"
        return True, "accepted (subject prefix match)"

    if mode == "sender_whitelist":
        allowed = config.allowed_senders_list if hasattr(config, "allowed_senders_list") else []
        if sender not in allowed:
            return False, f"sender {sender} not in whitelist"
        return True, "accepted (sender whitelist)"

    if mode == "combined":
        prefix = (config.subject_prefix or "").strip().lower()
        allowed = config.allowed_senders_list if hasattr(config, "allowed_senders_list") else []
        prefix_ok = not prefix or parsed.subject.lower().startswith(prefix)
        sender_ok = not allowed or sender in allowed
        if not prefix_ok:
            return False, f"subject does not match prefix '{config.subject_prefix}'"
        if not sender_ok:
            return False, f"sender {sender} not in whitelist"
        return True, "accepted (combined match)"

    return True, f"accepted (unknown mode '{mode}' — defaulting to accept)"
