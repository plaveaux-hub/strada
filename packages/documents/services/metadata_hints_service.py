"""
Metadata hints for a document: what the file itself and its own words say about it.

Proposals only — they fill EMPTY fields, never overwrite what the analyst or the AI classification
already set, and the analyst confirms them in the library. No LLM call: the sources are

  * the file's embedded properties (Office: docProps/core.xml and app.xml; PDF: document info);
  * the period, version and producer written in the title, the description or the file name
    (e.g. "HR Plan ... for 2023-2026" -> covers 2023 to 2026);
  * the producer and version the AI classification found in the content, when it found them.

Each hint carries its source so the screen can say where it comes from.
"""
from __future__ import annotations

import logging
import os
import re
import zipfile
from typing import Optional
from xml.etree import ElementTree

from sqlalchemy.orm import Session

logger = logging.getLogger("strada.metadata_hints")

# Authors written by tools or templates, not by a person or a unit
_GENERIC_AUTHORS = {
    "python-docx", "openpyxl", "python-pptx", "xlsxwriter", "reportlab", "microsoft office user",
    "microsoft office", "office", "user", "utilisateur", "admin", "administrator", "author", "auteur",
    "unknown", "owner", "windows user", "apache poi", "libreoffice", "pdf", "word", "excel",
}

_YEAR = r"((?:19|20)\d{2})"
_RANGE_SEP = r"\s*(?:-|–|—|/|to|until|through|à|a|au|jusqu'?à|bis|al|tot)\s*"
_RANGES = [
    re.compile(r"\b(?:from|de|du|van|von|desde|dal)\s+" + _YEAR + _RANGE_SEP + _YEAR + r"\b", re.I),
    re.compile(r"\b" + _YEAR + _RANGE_SEP + _YEAR + r"\b", re.I),
    re.compile(r"\bFY\s?" + _YEAR + r"\s*(?:-|–|/)\s*(?:FY\s?)?" + _YEAR + r"\b", re.I),
]
_VERSION = re.compile(r"(?:\bversion\s*|\bv\.?\s?)(\d+(?:\.\d+){0,2})\b", re.I)


# ── File properties ───────────────────────────────────────────────────────────

_MAX_PROPS_BYTES = 1_000_000


def _safe_props_xml(z: zipfile.ZipFile, name: str):
    """Parse a docProps part of an uploaded file; refuse DTDs (entity expansion bombs) and huge parts."""
    if z.getinfo(name).file_size > _MAX_PROPS_BYTES:
        return None
    raw = z.read(name)
    if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        return None
    return ElementTree.fromstring(raw)


def _office_properties(path: str) -> dict:
    ns = {
        "cp": "http://schemas.openxmlformats.org/package/2006/metadata/core-properties",
        "dc": "http://purl.org/dc/elements/1.1/",
        "dcterms": "http://purl.org/dc/terms/",
        "ep": "http://schemas.openxmlformats.org/officeDocument/2006/extended-properties",
    }
    out: dict = {}
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        if "docProps/core.xml" in names:
            root = _safe_props_xml(z, "docProps/core.xml")
            for key, tag in (("author", "dc:creator"), ("last_modified_by", "cp:lastModifiedBy"),
                             ("created", "dcterms:created"), ("modified", "dcterms:modified"),
                             ("version", "cp:version"), ("title", "dc:title")):
                el = root.find(tag, ns) if root is not None else None
                if el is not None and (el.text or "").strip():
                    out[key] = el.text.strip()
        if "docProps/app.xml" in names:
            root = _safe_props_xml(z, "docProps/app.xml")
            for key, tag in (("company", "ep:Company"), ("manager", "ep:Manager")):
                el = root.find(tag, ns) if root is not None else None
                if el is not None and (el.text or "").strip():
                    out[key] = el.text.strip()
    return out


def _pdf_properties(path: str) -> dict:
    out: dict = {}
    try:
        import fitz  # type: ignore
        with fitz.open(path) as doc:
            meta = doc.metadata or {}
    except Exception:
        try:
            from pypdf import PdfReader
            info = PdfReader(path).metadata or {}
            meta = {"author": info.get("/Author"), "creationDate": info.get("/CreationDate"),
                    "modDate": info.get("/ModDate"), "title": info.get("/Title")}
        except Exception:
            return out
    if meta.get("author"):
        out["author"] = str(meta["author"]).strip()
    for key, src in (("created", "creationDate"), ("modified", "modDate")):
        m = re.search(r"(\d{4})(\d{2})", str(meta.get(src) or ""))
        if m:
            out[key] = f"{m.group(1)}-{m.group(2)}"
    return out


def _mail_header(path: str) -> tuple:
    """(sender, subject, sending datetime or None) read from an e-mail's headers only."""
    if path.lower().endswith(".msg"):
        import extract_msg  # type: ignore
        m = extract_msg.Message(path)
        try:
            return m.sender or "", m.subject or "", m.date
        finally:
            m.close()
    from email import policy
    from email.parser import BytesParser
    from email.utils import parsedate_to_datetime
    with open(path, "rb") as fh:
        msg = BytesParser(policy=policy.default).parse(fh, headersonly=True)
    try:
        date = parsedate_to_datetime(str(msg.get("Date"))) if msg.get("Date") else None
    except (TypeError, ValueError):
        date = None
    return str(msg.get("From") or ""), str(msg.get("Subject") or ""), date


def _mail_date(path: str) -> str:
    """Sending date as sortable text (YYYY-MM-DD HH:MM), or ''."""
    _, _, date = _mail_header(path)
    return date.strftime("%Y-%m-%d %H:%M") if date else ""


def _mail_properties(path: str) -> dict:
    """An e-mail's own properties: its sender is its author, its sending date its date, its subject its title."""
    out = {}
    sender, subject, date = _mail_header(path)
    name = sender.split("<")[0].strip().strip('"') if sender else ""
    if name and "@" not in name:
        out["author"] = name
    if subject:
        out["title"] = subject
    if date:
        out["created"] = out["modified"] = f"{date.year:04d}-{date.month:02d}"
    return out


def file_properties(path: str) -> dict:
    """Embedded properties of an Office or PDF file: author, last_modified_by, created, modified,
    version, company, manager, title — whatever is present. {} for other formats or on error."""
    if not path or not os.path.exists(path):
        return {}
    try:
        low = path.lower()
        if low.endswith(".msg") or low.endswith(".eml"):
            return _mail_properties(path)
        if zipfile.is_zipfile(path):
            return _office_properties(path)
        if path.lower().endswith(".pdf"):
            return _pdf_properties(path)
    except Exception as exc:
        logger.debug("file_properties(%s) failed: %s", path, exc)
    return {}


def _real_name(value: Optional[str]) -> Optional[str]:
    value = " ".join((value or "").split())
    if not value or value.lower() in _GENERIC_AUTHORS or len(value) > 120:
        return None
    return value


def _year_month(value: Optional[str]) -> Optional[str]:
    m = re.match(r"((?:19|20)\d{2})-(\d{2})", value or "")
    return f"{m.group(1)}-{m.group(2)}" if m else None


# ── Words of the document ─────────────────────────────────────────────────────

def period_from_text(*texts: Optional[str]) -> Optional[tuple]:
    """First explicit year range in the texts, in order: ("2023", "2026"). None when none is found,
    when the end is before the start, or when the range spans more than 15 years."""
    for text in texts:
        if not text:
            continue
        for pattern in _RANGES:
            for m in pattern.finditer(text):
                start, end = m.group(1), m.group(2)
                if start <= end and int(end) - int(start) <= 15:
                    return start, end
    return None


def version_from_text(*texts: Optional[str]) -> Optional[str]:
    """First explicit version ("v2", "V1.3", "version 2.0") in the texts, as written ("v1.3")."""
    for text in texts:
        if not text:
            continue
        m = _VERSION.search(text.replace("_", " "))
        if m:
            return f"v{m.group(1)}"
    return None


def match_org_unit(db: Session, project_id: int, name: Optional[str]):
    """The project's organisational unit whose name matches, or None."""
    from core.models import OrgUnit
    name = " ".join((name or "").split()).lower()
    if not name:
        return None
    units = db.query(OrgUnit).filter(OrgUnit.project_id == project_id).all()
    exact = [u for u in units if (u.name or "").strip().lower() == name]
    if exact:
        return exact[0]
    inside = [u for u in units if len(u.name or "") >= 4 and (u.name.lower() in name or name in u.name.lower())]
    return inside[0] if len(inside) == 1 else None


# ── Hints ─────────────────────────────────────────────────────────────────────

def compute_hints(db: Session, doc, filepath: Optional[str] = None,
                  classification: Optional[dict] = None) -> dict:
    """
    Proposals for the metadata fields of ``doc``: {field: {"value": ..., "source": ...}} for
    version_label, document_date, coverage_start, coverage_end, produced_by (and produced_by_ou_id
    when produced_by matches an organisational unit). Fields already set on ``doc`` are skipped.
    """
    classification = classification or {}
    props = file_properties(filepath) if filepath else {}
    hints: dict = {}

    def put(field, value, source):
        if value and not getattr(doc, field, None) and field not in hints:
            hints[field] = {"value": value, "source": source}

    # Period covered: the document's own words first (title, description, AI summary, file name)
    for label, text in (("title", doc.title), ("description", doc.description),
                        ("AI summary", classification.get("summary")), ("file name", doc.filename)):
        found = period_from_text(text)
        if found:
            put("coverage_start", found[0], label)
            put("coverage_end", found[1], label)
            break

    # Version: written in the document > file name or title > file property
    put("version_label", (classification.get("version") or "").strip()[:30] or None, "content")
    put("version_label", version_from_text(doc.filename, doc.title), "file name or title")
    if props.get("version"):
        put("version_label", props["version"][:30], "file properties")

    # Produced by: named in the content > file author > file company
    put("produced_by", _real_name(classification.get("produced_by")), "content")
    put("produced_by", _real_name(props.get("author")), "file properties (author)")
    put("produced_by", _real_name(props.get("company")), "file properties (company)")
    if "produced_by" in hints or getattr(doc, "produced_by", None):
        ou = match_org_unit(db, doc.project_id, hints.get("produced_by", {}).get("value") or doc.produced_by)
        if ou is not None and not getattr(doc, "produced_by_ou_id", None):
            hints["produced_by_ou_id"] = {"value": ou.id, "source": f"matches the unit '{ou.name}'"}

    # Produced on: the date written in the content comes from the classification; the file's own
    # dates are only a fallback (they are often a copy or an export date)
    put("document_date", _year_month(props.get("created")) or _year_month(props.get("modified")),
        "file properties (date)")
    return hints


def apply_hints(doc, hints: dict) -> list:
    """Fill the empty fields of ``doc`` with the hints; returns the fields filled."""
    filled = []
    for field, hint in hints.items():
        if hasattr(doc, field) and not getattr(doc, field, None):
            setattr(doc, field, hint["value"])
            filled.append(field)
    return filled


def document_file_path(db: Session, doc) -> Optional[str]:
    """Path of the stored file of a document, or None when it is not on disk."""
    from core.models import Project, get_project_upload_dir
    project = db.get(Project, doc.project_id)
    if project is None or not doc.file_hash:
        return None
    store_dir = get_project_upload_dir(db, project)
    safe_name = os.path.basename(doc.filename or "").replace("..", "").strip() or doc.filename
    for name in (safe_name, doc.filename):
        path = os.path.join(store_dir, f"{doc.file_hash[:16]}_{name}")
        if os.path.exists(path):
            return path
    return None


# ── People named in a document's metadata → stakeholders ──────────────────────

_NOT_A_PERSON = (
    "department", "dept", "direction", "division", "team", "équipe", "equipo", "office", "bureau",
    "unit", "service", "group", "groupe", "grupo", "committee", "comité", "board", "council",
    "company", "corporation", "corp", "inc", "ltd", "llc", "gmbh", "s.a", "sa", "sarl", "nv", "bv",
    "plc", "ag", "spa", "srl", "ministry", "ministère", "university", "université", "hospital",
    "project", "programme", "program", "data", "it", "ict", "finance", "hr", "operations",
)
_PARTICLES = {"de", "del", "della", "der", "den", "di", "da", "du", "des", "la", "le", "van", "von", "y", "e", "st", "st."}


def looks_like_person(name: Optional[str]) -> bool:
    """A personal name: 2 to 5 words, letters only, each word capitalised except name particles, and no
    word that names an organisation ("Data Office", "Finance Department", "Petronor S.A." are not people)."""
    name = " ".join((name or "").split())
    if not name or any(ch.isdigit() for ch in name) or "@" in name:
        return False
    words = name.replace(",", " ").split()
    if not 2 <= len(words) <= 5:
        return False
    for w in words:
        lw = w.lower().strip(".")
        if lw in _NOT_A_PERSON or w.lower() in _NOT_A_PERSON:
            return False
        if lw in _PARTICLES:
            continue
        core = w.replace("-", "").replace("'", "").replace("’", "").replace(".", "")
        if not core.isalpha() or not w[0].isupper():
            return False
    return True


def register_people(db: Session, doc, names, user_id: Optional[int] = None) -> list:
    """Add to the project's stakeholders the people named in a document's metadata (producer, file
    author, last editor) who are not there yet. Organisational units and anything that does not look
    like a personal name are skipped. Returns the stakeholders created (source "document")."""
    from core import ner
    from core.models import Stakeholder
    from packages.matrices.services.re_actor_service import match_stakeholder, _norm

    created, seen = [], set()
    for raw in names or ():
        name = _real_name(raw)
        if not name or _norm(name) in seen or not looks_like_person(name):
            continue
        seen.add(_norm(name))
        if ner.is_person(name) is False:              # F-08: a local NER model, when installed, can veto
            continue
        if match_org_unit(db, doc.project_id, name) is not None:
            continue
        if match_stakeholder(db, doc.project_id, name) is not None:
            continue
        if any(_norm(s.full_name) == _norm(name) for s in
               db.query(Stakeholder).filter(Stakeholder.project_id == doc.project_id).all()):
            continue                                  # known, even if inactive: never re-create
        sk = Stakeholder(
            project_id=doc.project_id, full_name=name[:200], data_role="Other", source="document",
            confidence=0.6, status="active", created_by=user_id,
            notes=f"Found in the metadata of document '{(doc.title or doc.filename or '')[:150]}' (#{doc.id}).",
        )
        db.add(sk)
        db.flush()
        created.append(sk)
    return created
