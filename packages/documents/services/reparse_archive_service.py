"""
packages/documents/services/reparse_archive_service.py
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Safety net for a confirmed re-parse: everything the cascade is about to delete is saved first,
and the analysts' annotations are moved out of harm's way.

The archive is one ZIP file kept next to the project's documents
(``<project upload dir>/_reparse_archives/reparse_doc<ID>_<YYYYmmdd_HHMMSS>.zip``) holding:

  report.html   readable report (print it to PDF): what was deleted, what the analysts had done,
                which annotations were moved — the same detail the user saw before confirming
  data.json     machine-readable and complete: every deleted row with all its columns and its
                original ids, links that were cleared (table, row, column, old value) and the
                annotation moves — enough to re-implant selected elements by hand or by script
  README.txt    how the files relate and how to re-implant

The re-parse is aborted if the archive cannot be written: nothing is deleted without a backup.
"""
from __future__ import annotations
from core.timeutil import utcnow

import base64
import json
import logging
import os
import re
import zipfile
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

logger = logging.getLogger("strada.documents.reparse_archive")

FORMAT = "strada-reparse-archive/1"
ARCHIVE_DIR = "_reparse_archives"
NAME_RE = re.compile(r"^reparse_doc(\d+)_\d{8}_\d{6}\.zip$")


def _json_default(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (bytes, bytearray)):
        return {"__base64__": base64.b64encode(bytes(value)).decode("ascii")}
    return str(value)


def archive_dir(db, project) -> str:
    from core.models import get_project_upload_dir
    path = os.path.join(get_project_upload_dir(db, project), ARCHIVE_DIR)
    os.makedirs(path, exist_ok=True)
    return path


def archive_path(db, project, name: str) -> Optional[str]:
    """Resolve an archive name safely (None when the name is not one of ours or the file is gone)."""
    if not NAME_RE.match(name or ""):
        return None
    path = os.path.join(archive_dir(db, project), name)
    return path if os.path.isfile(path) else None


def list_archives(db, project, doc_id: Optional[int] = None) -> list:
    out = []
    for name in sorted(os.listdir(archive_dir(db, project)), reverse=True):
        m = NAME_RE.match(name)
        if m and (doc_id is None or int(m.group(1)) == doc_id):
            out.append({"name": name, "size": os.path.getsize(os.path.join(archive_dir(db, project), name))})
    return out


def _dump_rows(db, plan: dict) -> dict:
    from sqlalchemy import select
    from core.pipeline.classify_service import _chunks

    tables = {}
    for name, ids in plan["delete"].items():
        table = plan["tables"][name]
        pk = list(table.primary_key.columns)[0] if len(table.primary_key.columns) == 1 else None
        rows = []
        if pk is not None:
            for part in _chunks(sorted(ids)):
                rows += [dict(r._mapping) for r in db.execute(select(table).where(pk.in_(part)))]
        tables[name] = {"columns": [c.name for c in table.columns], "rows": rows}
    for child, col, ids in plan["leaves"]:                # tables without a single-column key
        entry = tables.setdefault(child.name, {"columns": [c.name for c in child.columns], "rows": []})
        from sqlalchemy import select as _sel
        for part in _chunks(sorted(ids)):
            entry["rows"] += [dict(r._mapping) for r in db.execute(_sel(child).where(col.in_(part)))]
    return tables


def _cleared_links(db, plan: dict) -> list:
    """Nullable references that the cascade will set to NULL on rows that survive."""
    from sqlalchemy import select
    from core.pipeline.classify_service import _CASCADE_NULLABLE, _chunks

    out = []
    for parent, ids in plan["delete"].items():
        for child, col in plan["refs"].get(parent, []):
            if not col.nullable or (child.name, col.name) in _CASCADE_NULLABLE or child.name == "document_passages":
                continue
            if len(child.primary_key.columns) != 1:
                continue
            pk = list(child.primary_key.columns)[0]
            gone = plan["delete"].get(child.name, set())
            for part in _chunks(sorted(ids)):
                for pk_val, old in db.execute(select(pk, col).where(col.in_(part))):
                    if pk_val not in gone:
                        out.append({"table": child.name, "pk": pk_val, "column": col.name, "old_value": old,
                                    "pointed_at": parent})
    return out


def create_archive(db, *, doc, project, user, strada_version: str = "") -> dict:
    """
    Save everything the cascade will delete, re-anchor the annotations, write the ZIP.
    Raises on any failure so the caller can abort before deleting anything.
    """
    from jinja2 import Environment, FileSystemLoader, select_autoescape
    from core.models import User, WorkAnnotation
    from core.pipeline.classify_service import _plan, reanchor_annotations, reparse_impact
    from packages.documents.services.reparse_details_service import reparse_details

    plan = _plan(db, doc.id)
    impact = reparse_impact(db, doc.id)
    details = reparse_details(db, doc.id, limit=10 ** 9)
    tables = _dump_rows(db, plan)
    cleared = _cleared_links(db, plan)

    moves = reanchor_annotations(db, doc.id, plan)               # annotations are kept, never deleted
    users = {u.id: u.display_name for u in db.query(User)}
    ann_rows = {a.id: a for a in db.query(WorkAnnotation).filter(
        WorkAnnotation.id.in_([m["annotation_id"] for m in moves] or [0]))}
    for m in moves:
        a = ann_rows.get(m["annotation_id"])
        if a is not None:
            m.update(body=a.body, kind=a.annotation_type, author=users.get(a.author_id, ""),
                     created_at=a.created_at, resolved=bool(a.resolved), is_reply=a.parent_id is not None,
                     new_label=a.object_label)

    now = utcnow()
    stamp = now.strftime("%Y%m%d_%H%M%S")
    name = f"reparse_doc{doc.id}_{stamp}.zip"
    meta = {
        "format": FORMAT, "created_at": now.isoformat() + "Z", "strada_version": strada_version,
        "created_by": {"id": getattr(user, "id", None), "name": getattr(user, "display_name", "")},
        "project": {"id": project.id, "name": project.name},
        "document": {"id": doc.id, "title": doc.title, "filename": doc.filename, "file_hash": doc.file_hash,
                     "document_type": doc.document_type, "status": doc.status},
        "summary": details["summary"], "deleted_counts": {t: len(v["rows"]) for t, v in tables.items()},
    }
    payload = {**meta, "tables": tables, "cleared_links": cleared, "annotation_moves": moves}

    env = Environment(loader=FileSystemLoader(os.path.join(os.path.dirname(__file__), "..", "..", "..", "web", "templates")),
                      autoescape=select_autoescape(["html"]), extensions=["jinja2.ext.i18n"])
    from core.i18n import install_on_environment
    install_on_environment(env, "en")          # the archived report is a record: kept in the source language
    report = env.get_template("documents/reparse_archive.html").render(
        meta=meta, details=details, impact=impact, moves=moves, cleared=cleared)

    readme = (
        f"STRADA re-parse archive ({FORMAT})\n"
        f"Document #{doc.id} '{doc.title or doc.filename}', project '{project.name}', saved {now.isoformat()}Z\n\n"
        "report.html  Readable report. Open it in a browser; print it to PDF if you need a paper copy.\n"
        "data.json    Complete data. 'tables' holds every deleted row with all its columns and its ORIGINAL ids\n"
        "             (signals, signal revisions, decision cases, evidence, node proposals, passages, ...).\n"
        "             'cleared_links' lists references that were set to NULL on rows that were kept.\n"
        "             'annotation_moves' lists annotations that were kept and moved onto the document.\n\n"
        "Re-implanting: re-parsing creates NEW passages, so old passage ids no longer exist. To bring an\n"
        "element back, re-create it from its row (text, status, intensity, notes...) against the new passage\n"
        "that holds the same text, then re-apply the cleared links using the new ids.\n"
    )

    path = os.path.join(archive_dir(db, project), name)
    tmp = path + ".part"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("report.html", report)
        zf.writestr("data.json", json.dumps(payload, default=_json_default, ensure_ascii=False, indent=1))
        zf.writestr("README.txt", readme)
    os.replace(tmp, path)
    logger.info("reparse archive written: %s (%d tables, %d annotations kept)", path, len(tables), len(moves))
    return {"name": name, "path": path, "size": os.path.getsize(path), "annotations_kept": len(moves),
            "rows": sum(len(v["rows"]) for v in tables.values())}
