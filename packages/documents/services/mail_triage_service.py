"""
mail_triage_service — e-mails without wasted AI calls (1 Dec 2026).

A mailbox is mostly repetition: replies quote the whole thread, automatic messages carry no organisational fact,
and an e-mail's title, date and author are in its headers. On a local model every avoided call matters.

- `header_classification`: an e-mail's classification comes from its headers (title = subject, date = sending
  month, summary = first lines of the new text). No LLM call.
- `automatic_reason`: automatic messages (auto-replies, calendar answers, no-reply senders, and the senders or
  subject prefixes the administrator lists in the settings) are kept in the library but their passages are set
  aside: no metadata call, no signal detection.
- quoted history: when the message a reply answers is already in the corpus, the quoted pages of the reply are set
  aside — the original carries them. A reply imported before its original is caught up when the original arrives
  (`release_quoted_history`), at no AI cost.

Every passage set aside keeps its text and says why (`chunk_metadata.skipped_reason`); nothing is deleted.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Optional

from sqlalchemy.orm import Session
from core.ai_json import safe_json_field

logger = logging.getLogger("strada.ingestion")

MAIL_TYPES = ("msg", "eml")

AUTO_SUBJECTS = (
    "réponse automatique", "reponse automatique", "automatic reply", "auto reply", "autoreply", "out of office",
    "absence du bureau", "absent du bureau", "respuesta automática", "respuesta automatica", "fuera de la oficina",
    "abwesenheitsnotiz", "automatisch antwoord", "afwezig",
    "accepté :", "accepté:", "accepted:", "refusé :", "refusé:", "declined:", "provisoire :", "tentative:",
    "undeliverable:", "non remis :", "delivery status notification", "mail delivery failed",
)
AUTO_SENDERS = ("noreply", "no-reply", "no_reply", "ne-pas-repondre", "nepasrepondre", "donotreply", "do-not-reply",
                "mailer-daemon", "postmaster", "notification@", "notifications@")

SKIP_AUTOMATIC = "automatic e-mail"
SKIP_QUOTED = "quoted history (original message in the corpus)"
SKIP_BOILERPLATE = "e-mail header, signature or disclaimer only"


def is_mail(doc) -> bool:
    return (doc.file_type or "").lower() in MAIL_TYPES


def _setting_list(db, key: str) -> list:
    try:
        from core.models import get_setting
        raw = get_setting(db, key, "") or ""
    except Exception:
        return []
    return [x.strip().lower() for x in re.split(r"[,;\n]", raw) if x.strip()]


def header(pages: list) -> dict:
    """The e-mail's own header (first non-attachment page)."""
    for p in pages or []:
        meta = p.get("email_meta") or {}
        if meta and not meta.get("is_attachment"):
            return meta
    return {}


def automatic_reason(db: Optional[Session], meta: dict) -> Optional[str]:
    subject = (meta.get("subject") or "").strip().lower()
    sender = (meta.get("from") or "").lower()
    if any(subject.startswith(s) for s in AUTO_SUBJECTS):
        return SKIP_AUTOMATIC
    if any(s in sender for s in AUTO_SENDERS):
        return SKIP_AUTOMATIC
    if db is not None:
        if any(s and s in sender for s in _setting_list(db, "ingestion.mail_ignore_senders")):
            return SKIP_AUTOMATIC
        if any(s and subject.startswith(s) for s in _setting_list(db, "ingestion.mail_ignore_subjects")):
            return SKIP_AUTOMATIC
    return None


def month_of(raw) -> Optional[str]:
    """YYYY-MM of an e-mail date, whether ISO (Outlook) or RFC 2822 (Internet headers)."""
    raw = (str(raw) if raw else "").strip()
    if re.match(r"^\d{4}-\d{2}", raw):
        return raw[:7]
    try:
        from email.utils import parsedate_to_datetime
        d = parsedate_to_datetime(raw)
        return f"{d.year:04d}-{d.month:02d}"
    except (TypeError, ValueError, IndexError):
        return None


def header_classification(meta: dict, pages: list) -> dict:
    """What classify_document would return, taken from the headers."""
    date = month_of(meta.get("date"))
    body = next((p.get("text") or "" for p in pages if not (p.get("email_meta") or {}).get("is_attachment")), "")
    first = " ".join(body.split())[:300]
    return {"title": (meta.get("subject") or "").strip()[:250] or None, "document_type": "internal_communication",
            "summary": first, "document_date": date, "coverage_start": date, "coverage_end": date,
            "source": "e-mail headers", "error": None}


def remember_ids(doc, meta: dict) -> None:
    mid = (meta.get("message_id") or "").strip()
    irt = (meta.get("in_reply_to") or "")
    irt = irt.strip() if isinstance(irt, str) else ""
    doc.email_message_id = mid[:300] or None
    doc.email_in_reply_to = irt[:300] or None


def parent_in_corpus(db: Session, doc) -> bool:
    if not doc.email_in_reply_to:
        return False
    from core.models import ProjectDocument
    return db.query(ProjectDocument.id).filter(ProjectDocument.project_id == doc.project_id,
                                               ProjectDocument.email_message_id == doc.email_in_reply_to,
                                               ProjectDocument.id != doc.id).first() is not None


# ── Boilerplate: header lines, signature blocks, contact details, legal disclaimers ──────────────────
# A passage of an e-mail made only of these carries nothing to analyse. Language-agnostic on purpose:
# header field names in the seven STRADA languages, contact patterns, and a "prose line" test.
_HEADER_LINE = re.compile(
    r"^\s*(from|to|cc|bcc|sent|date|subject|de|à|a|cci|envoyé|objet|para|enviado(\s+el)?|asunto|von|an|"
    r"gesendet|betreff|da|inviato|oggetto|van|aan|verzonden|onderwerp|assunto|enviada|data)\s*:", re.I)
_CONTACT_LINE = re.compile(
    r"(\b(tel|tél|phone|mob|mobile|gsm|fax|móvil|movil|teléfono|telefono|telefoon|cell)\b\.?\s*[:.]?\s*\+?[\d(])"
    r"|(\+?\d[\d .()/-]{7,}\d)|([\w.+-]+@[\w-]+\.[\w.]+)|(\bwww\.|https?://)", re.I)
_DISCLAIMER = re.compile(
    r"(confidential|this (e-?mail|message) and any attachments|ce (message|courriel) et (ses|les) pi[eè]ces jointes|"
    r"este (mensaje|correo)|questo messaggio|diese (e-?mail|nachricht)|dit bericht|esta mensagem|"
    r"please consider the environment|pensez à l'environnement|avant d'imprimer)", re.I)
_FORM_OR_LIST = re.compile(r"^([-•*·▪]|\d+[.)]\s|[^:]{2,30}\s:\s*\S)")    # "Type : near miss", bullets, numbering
_ABBREVIATION_END = re.compile(r"(\b[A-Z](\.[A-Z])*\.|\b(Inc|Ltd|Corp|Cie|Co|S\.A|S\.L|GmbH|N\.V|B\.V)\.?)$")


def _is_prose(line: str) -> bool:
    words = line.split()
    if len(words) >= 8:
        return True
    return len(words) >= 3 and line.rstrip()[-1:] in ".!?" and not _ABBREVIATION_END.search(line.rstrip())


def is_boilerplate(text: str) -> bool:
    """True when an e-mail passage holds no prose: only header fields, a signature, contact details or a
    legal disclaimer. A single sentence of three words or more ("Budget approved by the board.") is prose."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip() and set(ln.strip()) - set("-_=*—–")]
    if not lines:
        return True
    if sum(1 for ln in lines if ln.count(";") >= 2 or ln.count("|") >= 2 or "\t" in ln) >= 2:
        return False                    # a table (CSV, pasted grid): data, not a signature
    if any(_DISCLAIMER.search(ln) for ln in lines):
        prose = [ln for ln in lines if not _DISCLAIMER.search(ln)]
        return not any(_is_prose(ln) for ln in prose if len(ln.split()) >= 8)
    content = [ln for ln in lines if not _HEADER_LINE.match(ln) and not _CONTACT_LINE.search(ln)]
    if len(content) > 4 or any(_FORM_OR_LIST.match(ln) for ln in content):
        return False                    # longer than a signature, or a form / a list: may carry facts
    return not any(_is_prose(ln) for ln in content)


def analysable(passages: list, mail_doc_ids) -> list:
    """The passages a corpus or analysis run sends to the AI: not set aside, and for e-mails not boilerplate
    (also catches passages ingested before boilerplate was set aside at import)."""
    mail_ids = set(mail_doc_ids or ())
    return [p for p in passages
            if not p.metadata_skipped and not (p.document_id in mail_ids and _boilerplate_part(p))]


def _is_attachment(passage) -> bool:
    try:
        return bool(safe_json_field(passage.email_meta, default={}).get("is_attachment"))
    except (TypeError, ValueError, AttributeError):
        return False


def _boilerplate_part(passage) -> bool:
    """A part of the message itself (not an attached file) that holds no prose."""
    return not _is_attachment(passage) and is_boilerplate(passage.content)


def _set_aside(passage, reason: str) -> None:
    meta = {}
    if passage.chunk_metadata:
        try:
            meta = safe_json_field(passage.chunk_metadata, default={})
        except (TypeError, ValueError):
            meta = {}
    meta["skipped_reason"] = reason
    passage.chunk_metadata = json.dumps(meta, ensure_ascii=False)
    passage.metadata_skipped = True


def _is_quoted(passage) -> bool:
    if not passage.email_chain_position:
        return False
    try:
        meta = safe_json_field(passage.email_meta, default={})
    except (TypeError, ValueError):
        meta = {}
    return not meta.get("is_attachment")


def set_aside_passages(db: Session, doc, *, automatic: Optional[str]) -> int:
    """Mark the passages that need no AI work. Returns how many were set aside."""
    from core.models import DocumentPassage
    quoted = parent_in_corpus(db, doc)
    n = 0
    for p in db.query(DocumentPassage).filter(DocumentPassage.document_id == doc.id).all():
        if automatic:
            _set_aside(p, automatic); n += 1
        elif quoted and _is_quoted(p):
            _set_aside(p, SKIP_QUOTED); n += 1
        elif _boilerplate_part(p):
            _set_aside(p, SKIP_BOILERPLATE); n += 1
    return n


def release_quoted_history(db: Session, doc) -> int:
    """The original of earlier-imported replies has just arrived: set their quoted pages aside."""
    if not doc.email_message_id:
        return 0
    from core.models import DocumentPassage, ProjectDocument
    replies = db.query(ProjectDocument).filter(ProjectDocument.project_id == doc.project_id,
                                               ProjectDocument.email_in_reply_to == doc.email_message_id).all()
    n = 0
    for r in replies:
        for p in db.query(DocumentPassage).filter(DocumentPassage.document_id == r.id).all():
            if _is_quoted(p) and not p.metadata_skipped:
                _set_aside(p, SKIP_QUOTED); n += 1
    return n


def prepare(db: Session, doc, pages: list) -> tuple:
    """(header, automatic reason) of an e-mail — ({}, None) for any other document. Records its identifiers."""
    if not is_mail(doc):
        return {}, None
    meta = header(pages)
    if not meta:
        return {}, None
    remember_ids(doc, meta)
    return meta, automatic_reason(db, meta)


def after_segmentation(db: Session, doc, automatic: Optional[str]) -> int:
    """Set aside what needs no AI work, catch up earlier replies, commit. Returns how many passages were set aside."""
    n = set_aside_passages(db, doc, automatic=automatic)
    release_quoted_history(db, doc)
    if n:
        from core import journal
        journal.record(db, doc.project_id, "set_aside", document_id=doc.id,
                       detail={"passages": n, "reason": automatic or "quoted / boilerplate"})
    db.commit()
    return n
