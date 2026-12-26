"""
eml_service — Phase 1 extended: EML/MSG extraction for the segmentation pipeline.

Adapts RFC 2822 email parsing to the standard {text, pages, error} format
expected by segment_service and triage_document.

Each 'page' corresponds to:
  - The email body (page 1, or page N for each message in a chain)
  - Each analysable text attachment (page N+1…)

Optional dependency:
    extract-msg — pip install extract-msg  (for .msg Outlook files)

Introduced in v0.44 (SPEC-semantic-segmentation §3).
"""

import email
import email.policy
import logging
import re
from email.header import decode_header

logger = logging.getLogger("strada.inference")

# Email chain detection patterns (replies in body text)
_CHAIN_SPLIT_PATTERNS = [
    re.compile(r"^-{3,}\s*(?:Original Message|Message d'origine|Mensaje original|Mensaje reenviado|Oorspronkelijk bericht|Ursprüngliche Nachricht|Messaggio originale|Mensagem original|Forwarded|Weitergeleitet)\s*-{3,}", re.MULTILINE | re.IGNORECASE),
    re.compile(r"^(?:Le|On)\s+.{5,50}\s+(?:a écrit|wrote)\s*:", re.MULTILINE),
    re.compile(r"^(?:Van|From|De|Von|Da)\s*:.*\n(?:Verzonden|Sent|Envoyé|Gesendet|Enviado el|Enviado|Inviato|Enviada)\s*:", re.MULTILINE),
    re.compile(r"^>{1,3}\s+\S", re.MULTILINE),  # quoted lines
]


# ── Public API ────────────────────────────────────────────────────────────────

def extract_eml(filepath: str) -> dict:
    """
    Extract text + structure from a .eml file (RFC 2822).

    Returns the standard pipeline dict:
        {
            "text":             str,
            "pages":            list[dict],
            "error":            str | None,
            "chain_length":     int,
            "attachment_count": int,
        }

    Each page dict:
        {
            "page":       int,
            "text":       str,
            "email_meta": { from, to, date, subject, message_id,
                            in_reply_to, is_attachment, attachment_name,
                            attachment_type, chain_position }
        }
    """
    try:
        with open(filepath, "rb") as f:
            raw = f.read()
        msg = email.message_from_bytes(raw, policy=email.policy.compat32)
        return _parse_message(msg)
    except Exception as e:
        logger.warning("extract_eml failed for %s: %s", filepath, e)
        return {"text": "", "pages": [], "error": str(e),
                "chain_length": 0, "attachment_count": 0}


def extract_msg(filepath: str) -> dict:
    """
    Extract text from a .msg file (Outlook MAPI compound document).
    Uses extract-msg if available; falls back to raw text extraction.
    """
    try:
        import extract_msg as extractMsg  # type: ignore  (extract-msg package — module name is extract_msg)
        logger.debug("extract_msg: opening %s", filepath)
        msg_obj = extractMsg.Message(filepath)
        body      = msg_obj.body or ""
        html_body = msg_obj.htmlBody  # may be None, bytes, or str depending on version

        # Prefer plain text body; decode HTML as fallback
        if not body and html_body:
            if isinstance(html_body, bytes):
                html_body = html_body.decode("utf-8", errors="replace")
            if isinstance(html_body, str):
                body = _strip_html(html_body)

        sender = msg_obj.sender or ""
        to = msg_obj.to or ""
        subject = msg_obj.subject or ""
        date_str = str(msg_obj.date) if msg_obj.date else ""

        base_meta = {
            "from": sender,
            "to": [t.strip() for t in to.split(";") if t.strip()],
            "cc": [t.strip() for t in (getattr(msg_obj, "cc", None) or "").split(";") if t.strip()],
            "date": date_str,
            "subject": subject,
            "message_id": str(getattr(msg_obj, "messageId", None) or ""),
            "in_reply_to": getattr(msg_obj, "inReplyTo", None) or None,
            "is_attachment": False,
            "attachment_name": None,
            "attachment_type": None,
            "chain_position": 0,
        }

        pages = [{"page": 1, "text": body.strip(), "email_meta": base_meta}]
        chain_messages = _extract_email_chain(body)
        if len(chain_messages) > 1:
            pages = _chain_to_pages(chain_messages, base_meta)

        # Attachments
        att_count = 0
        if hasattr(msg_obj, "attachments"):
            for att in msg_obj.attachments:
                att_count += 1
                att_page = _extract_msg_attachment(att, len(pages) + 1)
                if att_page:
                    pages.append(att_page)

        full_text = "\n\n".join(p["text"] for p in pages if p.get("text"))
        return {
            "text": full_text,
            "pages": pages,
            "error": None,
            "chain_length": len(chain_messages) if len(chain_messages) > 1 else 1,
            "attachment_count": att_count,
        }

    except ImportError:
        logger.debug("extract_msg not installed; falling back to raw text for %s", filepath)
        return _extract_msg_raw_fallback(filepath)
    except Exception as e:
        logger.error("extract_msg FAILED for %s: %s — %s", filepath, type(e).__name__, e)
        return {"text": "", "pages": [], "error": str(e),
                "chain_length": 0, "attachment_count": 0}


# ── Internal parsing ──────────────────────────────────────────────────────────

def _parse_message(msg) -> dict:
    """Parse a Python email.message.Message object into the pipeline format."""
    base_meta = _extract_headers(msg)
    body = _get_body_text(msg)
    attachments = _collect_attachments(msg)

    chain_messages = _extract_email_chain(body)
    is_chain = len(chain_messages) > 1

    if is_chain:
        pages = _chain_to_pages(chain_messages, base_meta)
    else:
        pages = [{"page": 1, "text": body.strip(), "email_meta": base_meta}]

    att_count = 0
    for att_name, att_type, att_content in attachments:
        att_count += 1
        if att_content:
            att_meta = {**base_meta,
                        "is_attachment": True,
                        "attachment_name": att_name,
                        "attachment_type": att_type,
                        "chain_position": 0}
            pages.append({
                "page": len(pages) + 1,
                "text": att_content.strip(),
                "email_meta": att_meta,
            })

    full_text = "\n\n".join(p["text"] for p in pages if p.get("text"))
    return {
        "text": full_text,
        "pages": pages,
        "error": None,
        "chain_length": len(chain_messages) if is_chain else 1,
        "attachment_count": att_count,
    }


def _extract_headers(msg) -> dict:
    """Extract standard RFC 2822 headers into a flat dict."""
    def _decode(value):
        if not value:
            return ""
        parts = decode_header(str(value))
        result = []
        for part, enc in parts:
            if isinstance(part, bytes):
                # 'unknown-8bit' means raw non-ASCII bytes — try utf-8 first (RFC 6532)
                charset = enc if (enc and enc.lower() != "unknown-8bit") else "utf-8"
                result.append(part.decode(charset, errors="replace"))
            else:
                result.append(str(part))
        return " ".join(result)

    to_raw = _decode(msg.get("To", ""))
    to_list = [t.strip() for t in re.split(r"[,;]", to_raw) if t.strip()]

    return {
        "from": _decode(msg.get("From", "")),
        "to": to_list,
        "date": _decode(msg.get("Date", "")),
        "subject": _decode(msg.get("Subject", "")),
        "message_id": _decode(msg.get("Message-ID", "")),
        "in_reply_to": _decode(msg.get("In-Reply-To", "")) or None,
        "is_attachment": False,
        "attachment_name": None,
        "attachment_type": None,
        "chain_position": 0,
    }


def _get_body_text(msg) -> str:
    """Extract the plain-text body from a message (prefers text/plain)."""
    body_parts = []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            disp = str(part.get("Content-Disposition", ""))
            if "attachment" in disp:
                continue
            if ctype == "text/plain":
                payload = part.get_payload(decode=True)
                if payload:
                    charset = part.get_content_charset() or "utf-8"
                    body_parts.append(payload.decode(charset, errors="replace"))
            elif ctype == "text/html" and not body_parts:
                payload = part.get_payload(decode=True)
                if payload:
                    charset = part.get_content_charset() or "utf-8"
                    body_parts.append(_strip_html(payload.decode(charset, errors="replace")))
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            text = payload.decode(charset, errors="replace")
            if msg.get_content_type() == "text/html":
                text = _strip_html(text)
            body_parts.append(text)

    return "\n\n".join(body_parts)


def _collect_attachments(msg) -> list:
    """Return list of (name, mime_type, text_content) for analysable attachments."""
    result = []
    if not msg.is_multipart():
        return result

    for part in msg.walk():
        disp = str(part.get("Content-Disposition", ""))
        if "attachment" not in disp:
            continue
        filename = part.get_filename() or "attachment"
        ctype = part.get_content_type()
        payload = part.get_payload(decode=True)
        if not payload:
            continue

        text = _try_extract_attachment_text(filename, ctype, payload)
        if text:
            result.append((filename, ctype, text))
        else:
            # Non-analysable — still count it (empty text)
            result.append((filename, ctype, None))

    return result


def _try_extract_attachment_text(filename: str, ctype: str, payload: bytes) -> str | None:
    """Attempt text extraction from an attachment payload."""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""

    # Plain text attachments
    if ctype.startswith("text/plain") or ext in ("txt", "md", "csv"):
        try:
            return payload.decode("utf-8", errors="replace")
        except Exception:
            return None

    # PDF
    if ctype == "application/pdf" or ext == "pdf":
        return _extract_pdf_bytes(payload)

    # DOCX
    if ext == "docx" or "wordprocessingml" in ctype:
        return _extract_docx_bytes(payload)

    return None


def _extract_pdf_bytes(payload: bytes) -> str | None:
    try:
        import fitz  # type: ignore
        import io
        doc = fitz.open(stream=io.BytesIO(payload), filetype="pdf")
        texts = [page.get_text() for page in doc]
        doc.close()
        return "\n\n".join(t for t in texts if t.strip()) or None
    except Exception:
        return None


def _extract_docx_bytes(payload: bytes) -> str | None:
    try:
        from docx import Document  # type: ignore
        import io
        doc = Document(io.BytesIO(payload))
        paras = [p.text for p in doc.paragraphs if p.text.strip()]
        return "\n\n".join(paras) or None
    except Exception:
        return None


def _extract_email_chain(body: str) -> list:
    """
    Split email body into individual messages in a chain.
    Returns list of message text strings in chronological order (oldest last → reversed).
    If no chain detected, returns [body].
    """
    if not body:
        return [body]

    # Try each pattern to find a split point
    for pattern in _CHAIN_SPLIT_PATTERNS:
        parts = pattern.split(body)
        if len(parts) > 1:
            # Reverse so oldest is last (standard email order)
            return [p.strip() for p in parts if p.strip()]

    return [body]


def _chain_to_pages(chain_messages: list, base_meta: dict) -> list:
    """Convert a list of chain message texts to page dicts."""
    pages = []
    for i, msg_text in enumerate(chain_messages):
        meta = {**base_meta,
                "chain_position": i,
                "is_attachment": False}
        pages.append({
            "page": i + 1,
            "text": msg_text,
            "email_meta": meta,
        })
    return pages


def _extract_msg_attachment(att, page_num: int) -> dict | None:
    """Extract text from an extractMsg attachment object."""
    try:
        filename = getattr(att, "longFilename", "") or getattr(att, "shortFilename", "") or "attachment"
        data = att.data
        if not data:
            return None
        ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        text = _try_extract_attachment_text(filename, f"application/{ext}", data)
        if text:
            return {
                "page": page_num,
                "text": text.strip(),
                "email_meta": {
                    "from": "", "to": [], "date": "", "subject": "",
                    "message_id": "", "in_reply_to": None,
                    "is_attachment": True,
                    "attachment_name": filename,
                    "attachment_type": ext,
                    "chain_position": 0,
                },
            }
    except Exception as e:
        logger.debug("MSG attachment extract failed: %s", e)
    return None


def _extract_msg_raw_fallback(filepath: str) -> dict:
    """Last-resort extraction for .msg files without extract-msg."""
    try:
        with open(filepath, "rb") as f:
            raw = f.read()
        # OLE compound files contain UTF-16 strings — try to extract readable text
        text = raw.decode("utf-16-le", errors="replace")
        # Strip non-printable characters, keep reasonable lines
        lines = [l.strip() for l in text.splitlines()
                 if l.strip() and len(l.strip()) > 5 and l.strip().isprintable()]
        body = "\n".join(lines[:200])  # cap at 200 lines for safety
        if body:
            return {
                "text": body,
                "pages": [{"page": 1, "text": body, "email_meta": {
                    "from": "", "to": [], "date": "", "subject": "(MSG — raw extraction)",
                    "message_id": "", "in_reply_to": None,
                    "is_attachment": False, "attachment_name": None,
                    "attachment_type": None, "chain_position": 0,
                }}],
                "error": None,
                "chain_length": 1,
                "attachment_count": 0,
            }
    except Exception as e:
        logger.warning("MSG raw fallback failed: %s", e)
    return {"text": "", "pages": [], "error": "Cannot extract .msg without extract-msg package",
            "chain_length": 0, "attachment_count": 0}


def _strip_html(html: str) -> str:
    """Very lightweight HTML tag stripping for email bodies."""
    # Remove script/style blocks
    html = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", html, flags=re.DOTALL | re.IGNORECASE)
    # Replace block tags with newlines
    html = re.sub(r"<(?:br|p|div|tr|li|h[1-6])[^>]*>", "\n", html, flags=re.IGNORECASE)
    # Strip all remaining tags
    html = re.sub(r"<[^>]+>", "", html)
    # Decode common HTML entities
    for entity, char in [("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"),
                          ("&nbsp;", " "), ("&quot;", '"'), ("&#39;", "'")]:
        html = html.replace(entity, char)
    # Collapse whitespace
    lines = [l.strip() for l in html.splitlines()]
    return "\n".join(l for l in lines if l)
