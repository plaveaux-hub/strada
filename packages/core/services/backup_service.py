"""
packages/core/services/backup_service.py — Project backup & restore service.

A self-contained ZIP archive with everything needed to rebuild a STRADA project, on the same
instance (as a copy) or on another one:

  strada_backup_{project_slug}_{timestamp}.zip
  ├── manifest.json          — format version, metadata, row counts
  ├── project.json           — Project row + AppSettings snapshot (secrets redacted)
  ├── users.json             — Users of the project (no password hashes)
  ├── data/{table}.json      — Every project table and every table hanging from one
  ├── data/glossary/{table}.json — The instance glossary (merged, never duplicated, at restore)
  ├── files/                 — Uploaded source documents
  └── reparse_archives/      — Re-parse safety archives

Format 2 (28 Nov 2026, ISO 25010 audit, REC-01). The tables are not listed by hand any more:
they are read from the model metadata — every table with a project_id column, then every table
that hangs from one of them through a foreign key. Restore gives every row a new id and rewrites
every reference to it: foreign keys, string references (ProjectEdge.source_id …) and JSON id
lists (Signal.source_document_ids …). Format-1 archives (data/ + data/linked/) restore the same
way. Global data stays global: glossary terms are matched by name and domain, users by user name,
the DOM taxonomy is the instance's own, and the instance keyword file is never overwritten.
"""

from __future__ import annotations
from core.timeutil import utcnow

import io
import json
import logging
import os
import re
import shutil
import zipfile
from datetime import datetime
from typing import Optional

from sqlalchemy import inspect as sa_inspect, text
from sqlalchemy.orm import Session

logger = logging.getLogger("strada.backup")

FORMAT_VERSION = 2

# Runtime state that a backup must not carry (process-bound tasks, delivery logs, sessions).
EXCLUDED_TABLES = frozenset({"background_tasks", "webhook_delivery_log"})

# The glossary is instance-wide: exported for portability, merged at restore.
GLOSSARY_TABLES = (
    "glossary_terms", "glossary_import_batches", "glossary_definitions", "glossary_relations",
    "glossary_comments", "glossary_history", "glossary_notifications",
)

# Project tables created by a migration without a model: described from the live database (REC-02, 25 Dec 2026).
UNMODELLED_TABLES = ("decision_conflicts", "golden_signals", "matrix_ai_calibration_log", "shadow_prompt_log",
                     "signal_calibration_log", "ticket_ingestion_log")

# Tables that are global reference data: never followed when looking for children.
GLOBAL_TABLES = frozenset({"users", "projects", "dom_nodes", "dom_sections", "dom_section_items",
                           "app_settings", "lexicon_entries", "document_type_catalog", "dc_dom_edges",
                           "email_ingestion_system_config", *GLOSSARY_TABLES})

_NODE_TYPES = {"project_node": "project_nodes", "dom_activation": "dom_activations"}
_OBJECT_TYPES = {
    "signal": "signals", "signals": "signals", "decision_case": "decision_cases", "case": "decision_cases",
    "project_node": "project_nodes", "node": "project_nodes", "realization": "project_nodes",
    "business_target": "project_nodes", "critical_capability": "project_nodes",
    "business_process": "project_nodes", "document": "project_documents", "tension": "signal_tensions",
    "edge": "project_edges", "review": "cadenced_reviews", "stakeholder": "stakeholders",
    "re_staging": "re_staging", "dom_activation": "dom_activations",
}

# References held in plain columns (no foreign key). Kinds:
#   ("digits", table)          numeric string or int -> id of `table` (DOM ids are never numeric)
#   ("typed", type_col, map)   the sibling type column says which table; numeric values only
#   ("json", table)            JSON list of ids of `table`
STRING_REFS: dict = {
    "project_edges": {"source_id": ("typed", "source_type", _NODE_TYPES),
                      "target_id": ("typed", "target_type", _NODE_TYPES)},
    "matrix_score_snapshots": {"source_id": ("digits", "project_nodes"), "target_id": ("digits", "project_nodes")},
    "score_proposals": {"source_entity_id": ("digits", "project_nodes"),
                        "target_entity_id": ("digits", "project_nodes"),
                        "evidence_link_ids": ("json", "evidence_links")},
    "signals": {"existing_node_id": ("typed", "existing_node_type", _NODE_TYPES),
                "parent_node_id": ("digits", "project_nodes"),
                "created_node_id": ("typed", "created_node_type", _NODE_TYPES),
                "source_document_ids": ("json", "project_documents"),
                "tension_with_signal_ids": ("json", "signals"),
                "superseded_by_document_id": ("digits", "project_documents")},
    "node_proposals": {"existing_node_id": ("typed", "existing_node_type", _NODE_TYPES),
                       "parent_node_id": ("digits", "project_nodes"),
                       "created_node_id": ("typed", "created_node_type", _NODE_TYPES)},
    "edge_moves": {"edge_id": ("digits", "project_edges"), "from_id": ("digits", "project_nodes"),
                   "to_id": ("digits", "project_nodes"), "other_id": ("digits", "project_nodes")},
    "node_history": {"parent_id": ("digits", "project_nodes")},
    "analysis_runs": {"document_ids": ("json", "project_documents")},
    "email_ingestion_log": {"document_ids": ("json", "project_documents")},
    "dc_state_indicators": {"signal_ids": ("json", "signals")},
    "signal_dc_targets": {"target_id": ("typed", "target_type", {"native": "dc_natives"})},
    "dc_state_history": {"signal_ids": ("json", "signals")},
    "skos_inter_mappings": {"source_id": ("typed", "source_type", {"glossary_term": "glossary_terms"}),
                            "target_id": ("typed", "target_type", {"dc_mapping": "dc_mappings",
                                                                   "org_unit": "org_units"})},
    "matrix_ai_calibration_log": {"source_id": ("digits", "project_nodes"), "target_id": ("digits", "project_nodes")},
    "work_annotations": {"object_id": ("typed", "object_type", _OBJECT_TYPES)},
    "project_notifications": {"object_id": ("typed", "object_type", _OBJECT_TYPES)},
}


# ── Helpers ───────────────────────────────────────────────────────────────────

from core.crypto_store import is_secret_name as _is_secret_name  # noqa: E402  (shared with the settings)


def _jsonable(v):
    if isinstance(v, datetime):
        return v.isoformat(sep=" ")           # the form SQLite and PostgreSQL both read back
    if hasattr(v, "isoformat"):
        return v.isoformat()
    if isinstance(v, (bytes, bytearray, memoryview)):
        return None
    if hasattr(v, "__float__") and not isinstance(v, (int, float, bool)):
        return float(v)          # Decimal
    return v


def _chunks(seq: list, size: int = 500):
    for i in range(0, len(seq), size):
        yield seq[i:i + size]


def _metadata():
    """Model metadata with every model module loaded."""
    import importlib
    import core.models  # noqa: F401
    for mod in ("packages.email_ingestion.models", "packages.task_manager.models.task_models"):
        try:
            importlib.import_module(mod)
        except Exception as e:  # optional module
            logger.debug("backup: model module %s not loaded: %s", mod, e)
    from core.models import Base
    return Base.metadata


class _Schema:
    """The live database schema joined with the model metadata."""

    def __init__(self, db: Session, include_runtime: bool = False):
        self.md = _metadata()
        excluded = frozenset() if include_runtime else EXCLUDED_TABLES
        bind = db.get_bind()
        self.sqlite = bind.dialect.name == "sqlite"
        insp = sa_inspect(bind)
        self.live = set(insp.get_table_names())
        self.cols = {}
        for name in self.live:
            try:
                self.cols[name] = [c["name"] for c in insp.get_columns(name)]
            except Exception:
                self.cols[name] = []
        tables = {t.name: t for t in self.md.sorted_tables if t.name in self.live}
        owned = {n for n, t in tables.items()
                 if "project_id" in t.c and n not in excluded and n not in GLOBAL_TABLES}
        changed = True
        while changed:                       # tables hanging from a project table
            changed = False
            for n, t in tables.items():
                if n in owned or n in GLOBAL_TABLES or n in excluded:
                    continue
                if any(fk.column.table.name in owned for c in t.c for fk in c.foreign_keys):
                    owned.add(n)
                    changed = True
        self.owned = owned
        self.order = self._parents_first([t for t in self.md.sorted_tables if t.name in owned])
        self.glossary = [tables[n] for n in GLOSSARY_TABLES if n in tables]
        for t in self._unmodelled(bind):                            # they point at modelled rows: last
            self.owned.add(t.name)
            self.order.append(t)

    @staticmethod
    def _parents_first(tables: list) -> list:
        """A table after the ones it cannot live without. ``sorted_tables`` gives up on tables that point at each
        other (case, option, projection, drift, task...): the projections then came before their case, and a backup
        lost them. Only a required reference orders two tables; an optional one is written afterwards."""
        by_name = {t.name: t for t in tables}
        out: list = []
        seen: set = set()

        def visit(t):
            if t.name in seen:
                return
            seen.add(t.name)
            for c in t.c:
                for fk in c.foreign_keys:
                    parent = by_name.get(fk.column.table.name)
                    if parent is not None and not c.nullable:
                        visit(parent)
            out.append(t)
        for t in tables:
            visit(t)
        return out

    def _unmodelled(self, bind) -> list:
        """The project tables without a model, read from the live database."""
        from sqlalchemy import MetaData, Table
        md = MetaData()
        return [Table(n, md, autoload_with=bind, resolve_fks=False) for n in UNMODELLED_TABLES
                if n in self.live and n not in self.md.tables and "project_id" in self.cols[n]]

    def fks(self, table) -> dict:
        """column -> referenced table name."""
        out = {}
        for c in table.c:
            for fk in c.foreign_keys:
                out[c.name] = fk.target_fullname.split(".")[-2]
        return out

    def has_id(self, table) -> bool:
        return "id" in table.c and table.c["id"].primary_key


def _select(db: Session, table: str, cols: list, where: str, params: dict) -> list:
    rows = db.execute(text(f'SELECT * FROM "{table}" WHERE {where}'), params).fetchall()
    return [{k: _jsonable(v) for k, v in zip(cols, r)} for r in rows]


def _collect(db: Session, schema: _Schema, project_id: int) -> dict:
    """Rows of every project-owned table: {table: [row dict]} in dependency order."""
    out: dict = {}
    ids: dict = {}
    for t in schema.order:
        cols = schema.cols.get(t.name, [])
        if "project_id" in t.c:
            rows = _select(db, t.name, cols, "project_id = :pid", {"pid": project_id})
        else:
            rows, seen = [], set()
            for col, ref in schema.fks(t).items():
                parent_ids = sorted(ids.get(ref, ()))
                if ref not in schema.owned or not parent_ids or col not in cols:
                    continue
                for part in _chunks(parent_ids):
                    ph = ", ".join(f":v{i}" for i in range(len(part)))
                    for r in _select(db, t.name, cols, f'"{col}" IN ({ph})',
                                     {f"v{i}": v for i, v in enumerate(part)}):
                        key = r.get("id") if "id" in r else json.dumps(r, sort_keys=True, default=str)
                        if key not in seen:
                            seen.add(key)
                            rows.append(r)
        out[t.name] = rows
        if schema.has_id(t):
            ids[t.name] = {r["id"] for r in rows if r.get("id") is not None}
    return out


# ── Export ────────────────────────────────────────────────────────────────────

def export_project(
    db: Session,
    project_id: int,
    *,
    include_files: bool = True,
) -> tuple[bytes, str]:
    """Build a ZIP backup of the project. Returns (zip_bytes, filename)."""
    from core.models import AppSettings, Project, ProjectMember, User, get_project_upload_dir
    from packages.core import __version__ as version

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise ValueError(f"Project {project_id} not found")

    schema = _Schema(db)
    data = _collect(db, schema, project_id)

    slug = re.sub(r"[^a-z0-9]+", "_", (project.name or "project").lower()).strip("_")[:40] or "project"
    ts = utcnow().strftime("%Y%m%d_%H%M%S")
    filename = f"strada_backup_{slug}_{ts}.zip"

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        settings_snap = {s.key: ("*** REDACTED ***" if _is_secret_name(s.key) else s.value)
                         for s in db.query(AppSettings).all()}
        proj_dict = {
            "id": project.id, "name": project.name, "client": project.client,
            "description": project.description, "version_label": project.version_label,
            "archived": project.archived,
            "created_at": project.created_at.isoformat() if project.created_at else None,
        }
        zf.writestr("project.json", json.dumps({"project": proj_dict, "app_settings_snapshot": settings_snap},
                                               indent=2, default=str))

        # Members, and every user a row points at (uploader, author, assignee...).
        member_ids = {m.user_id for m in db.query(ProjectMember.user_id).filter(ProjectMember.project_id == project_id)}
        for t in schema.order:
            for col, ref in schema.fks(t).items():
                if ref == "users":
                    member_ids |= {r[col] for r in data.get(t.name, []) if r.get(col) is not None}
        users_out = [{
            "id": u.id, "username": u.username, "display_name": u.display_name, "role": u.role,
            "active": u.active, "email": u.email, "phone_office": u.phone_office, "phone_mobile": u.phone_mobile,
            "created_at": u.created_at.isoformat() if u.created_at else None,
        } for u in db.query(User).filter(User.id.in_(member_ids)).all()]
        zf.writestr("users.json", json.dumps(users_out, indent=2, default=str))

        for table, rows in data.items():
            for row in rows:                      # credentials never leave the instance
                for c in list(row):
                    if _is_secret_name(c) and row.get(c):
                        row[c] = None
            zf.writestr(f"data/{table}.json", json.dumps(rows, indent=2, default=str))

        glossary_counts = {}
        for t in schema.glossary:
            rows = _select(db, t.name, schema.cols.get(t.name, []), "1 = 1", {})
            glossary_counts[t.name] = len(rows)
            zf.writestr(f"data/glossary/{t.name}.json", json.dumps(rows, indent=2, default=str))

        file_manifest = []
        if include_files:
            upload_dir = get_project_upload_dir(db, project)
            if os.path.isdir(upload_dir):
                for fname in os.listdir(upload_dir):
                    fpath = os.path.join(upload_dir, fname)
                    if os.path.isfile(fpath):
                        zf.write(fpath, f"files/{fname}")
                        file_manifest.append(fname)
            from packages.documents.services.reparse_archive_service import ARCHIVE_DIR, NAME_RE
            arch_dir = os.path.join(upload_dir, ARCHIVE_DIR)
            if os.path.isdir(arch_dir):
                for fname in sorted(os.listdir(arch_dir)):
                    fpath = os.path.join(arch_dir, fname)
                    if NAME_RE.match(fname) and os.path.isfile(fpath):
                        zf.write(fpath, f"reparse_archives/{fname}")

        from core.pipeline.vocab_loader import get_yaml_path
        yaml_path = get_yaml_path()
        if os.path.isfile(yaml_path):
            zf.write(yaml_path, "anchor_keywords.yaml")

        manifest = {
            "export_type":    "strada_project_backup",
            "format_version": FORMAT_VERSION,
            "version":        version,
            "exported_at":    utcnow().isoformat() + "Z",
            "project_id":     project_id,
            "project_name":   project.name,
            "tables":         {"project": {t: len(r) for t, r in data.items()}, "glossary": glossary_counts},
            "files":          file_manifest,
            "includes_vocab": os.path.isfile(yaml_path),
        }
        zf.writestr("manifest.json", json.dumps(manifest, indent=2, default=str))

    logger.info("backup_service: exported project=%d tables=%d files=%d",
                project_id, len(data), len(file_manifest))
    return buf.getvalue(), filename


# ── Restore ───────────────────────────────────────────────────────────────────

class _Remapper:
    """Old id -> new id per table, and the inserts that wait for a referenced row."""

    def __init__(self, db: Session, schema: _Schema):
        self.db = db
        self.schema = schema
        self.maps: dict = {}
        self.inserted: dict = {}      # table -> [(new_id, original row)]
        self.deferred: list = []      # (table, new_id, column, ref_table, old_value)
        self.maps_done: set = set()   # tables already restored
        self.fallback_user: Optional[int] = None

    def map(self, table: str, old):
        if old is None:
            return None
        m = self.maps.get(table, {})
        if old in m:
            return m[old]
        try:
            return m.get(int(old))
        except (TypeError, ValueError):
            return None

    def insert(self, t, row: dict, *, fixed: Optional[dict] = None, warnings: list) -> Optional[int]:
        """Insert one row. Returns its new id, -1 for a table without id, None when not restored."""
        from sqlalchemy import DateTime
        cols = set(self.schema.cols.get(t.name, []))
        data = {k: v for k, v in row.items() if k in cols}
        old_id = data.pop("id", None) if self.schema.has_id(t) else None
        pending = []
        for col, ref in self.schema.fks(t).items():
            if (fixed and col in fixed) or data.get(col) is None:
                continue
            if not (ref in self.schema.owned or ref in GLOSSARY_TABLES or ref in ("users", "projects")):
                continue        # DOM taxonomy, catalogues: the same ids on every instance
            old = data[col]
            new = self.map(ref, old)
            if new is None and ref == "users" and not t.c[col].nullable:
                new = self.fallback_user          # an author unknown here: the restoring admin
            if new is None and ref in self.schema.owned and (ref == t.name or ref not in self.maps_done):
                pending.append((col, ref, old))      # the referenced row comes later
            if new is None and not t.c[col].nullable:
                warnings.append(f"{t.name}: row skipped — {col}={old} has no counterpart")
                return None
            data[col] = new
        if fixed:
            data.update({k: v for k, v in fixed.items() if k in cols})
        for k, v in list(data.items()):
            if isinstance(v, (dict, list)):
                data[k] = json.dumps(v)
            elif isinstance(v, str) and k in t.c and isinstance(t.c[k].type, DateTime) and "T" in v[:11]:
                data[k] = v.replace("T", " ", 1)     # format-1 archives used ISO "T"
        col_list = ", ".join(f'"{c}"' for c in data)
        ph = ", ".join(f":{c}" for c in data)
        has_id = self.schema.has_id(t)
        returning = ' RETURNING "id"' if has_id and not self.schema.sqlite else ""
        try:
            with self.db.begin_nested():
                res = self.db.execute(text(f'INSERT INTO "{t.name}" ({col_list}) VALUES ({ph}){returning}'), data)
                new_id = (res.scalar() if returning else res.lastrowid) if has_id else -1
        except Exception as e:
            warnings.append(f"{t.name}: row not restored ({str(e).splitlines()[0][:120]})")
            return None
        if old_id is not None and new_id not in (None, -1):
            m = self.maps.setdefault(t.name, {})
            m[old_id] = new_id
            try:
                m[int(old_id)] = new_id
            except (TypeError, ValueError):
                pass
        if new_id not in (None, -1):
            self.inserted.setdefault(t.name, []).append((new_id, row))
            for col, ref, old in pending:
                self.deferred.append((t.name, new_id, col, ref, old))
        return new_id

    def resolve_deferred(self, warnings: list) -> None:
        for table, new_id, col, ref, old in self.deferred:
            new = self.map(ref, old)
            if new is None:
                warnings.append(f"{table}.{col}: reference {old} to {ref} not found in the backup")
                continue
            self.db.execute(text(f'UPDATE "{table}" SET "{col}" = :v WHERE id = :id'), {"v": new, "id": new_id})

    def rewrite_string_refs(self) -> int:
        changed = 0
        for table, specs in STRING_REFS.items():
            for new_id, row in self.inserted.get(table, []):
                updates = {}
                for col, spec in specs.items():
                    if col not in row or row[col] in (None, "", "[]"):
                        continue
                    value = row[col]
                    if spec[0] == "json":
                        try:
                            items = json.loads(value) if isinstance(value, str) else value
                        except (TypeError, ValueError):
                            continue
                        if not isinstance(items, list):
                            continue
                        new_items = [self.map(spec[1], i) if self.map(spec[1], i) is not None else i for i in items]
                        if new_items != items:
                            updates[col] = json.dumps(new_items)
                        continue
                    if not str(value).strip().isdigit():
                        continue                     # DOM ids, slugs, free concepts
                    target = spec[1] if spec[0] == "digits" else spec[2].get(row.get(spec[1]))
                    if spec[0] == "typed" and target is None and row.get(spec[1]) in (None, "", "project_node"):
                        target = "project_nodes"
                    if target is None:
                        continue
                    new = self.map(target, value)
                    if new is not None and str(new) != str(value):
                        updates[col] = new if isinstance(value, int) else str(new)
                if updates:
                    sets = ", ".join(f'"{c}" = :{c}' for c in updates)
                    self.db.execute(text(f'UPDATE "{table}" SET {sets} WHERE id = :_id'), {**updates, "_id": new_id})
                    changed += 1
        return changed


def _read_tables(zf: zipfile.ZipFile, names: list) -> tuple[dict, dict]:
    """(project tables, glossary tables) from format 2 (data/, data/glossary/) or 1 (data/, data/linked/)."""
    project, glossary = {}, {}
    for n in names:
        if not (n.startswith("data/") and n.endswith(".json")):
            continue
        table = n.rsplit("/", 1)[-1][:-5]
        rows = json.loads(zf.read(n))
        if not isinstance(rows, list):
            continue
        (glossary if table in GLOSSARY_TABLES else project)[table] = rows
    return project, glossary


def restore_project(
    db: Session,
    zip_bytes: bytes,
    *,
    restore_files: bool = True,
    mode: str = "new",
    owner_id: Optional[int] = None,
) -> dict:
    """
    Restore a project from a ZIP backup (format 1 or 2).

    mode='new'       — creates a fresh project; fails if the name already exists.
    mode='overwrite' — deletes the existing project's data, then imports into it.
    """
    from core.models import Project, User, get_project_upload_dir

    result: dict = {
        "project_name": None, "mode": mode,
        "tables_restored": {}, "files_restored": 0, "references_rewritten": 0,
        "warnings": [], "ok": False,
    }
    _MAX_BACKUP_SIZE = 200 * 1024 * 1024
    if len(zip_bytes) > _MAX_BACKUP_SIZE:
        raise ValueError(f"Backup file too large ({len(zip_bytes) // (1024*1024)} MB — max 200 MB)")

    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        names = zf.namelist()
        if sum(info.file_size for info in zf.infolist()) > 500 * 1024 * 1024:
            raise ValueError("Backup archive is too large when decompressed (max 500 MB)")
        if "manifest.json" not in names:
            raise ValueError("Not a valid STRADA project backup — manifest.json missing")
        manifest = json.loads(zf.read("manifest.json"))
        if manifest.get("export_type") != "strada_project_backup":
            raise ValueError("Not a valid STRADA project backup")
        result["project_name"] = manifest.get("project_name")

        proj_data = json.loads(zf.read("project.json"))["project"]
        old_pid = manifest.get("project_id") or proj_data.get("id")
        existing = db.query(Project).filter(Project.name == proj_data["name"]).first()
        if existing and mode == "new":
            raise ValueError(f"Project '{proj_data['name']}' already exists. Use mode='overwrite' to replace its data.")

        schema = _Schema(db)
        rm = _Remapper(db, schema)
        warnings = result["warnings"]

        if existing and mode == "overwrite":
            _delete_project_data(db, existing.id, schema)
            project = existing
        else:
            project = Project(name=proj_data["name"], client=proj_data.get("client"),
                              description=proj_data.get("description"),
                              version_label=proj_data.get("version_label"),
                              archived=proj_data.get("archived", False))
            if owner_id is not None and hasattr(project, "owner_id"):
                project.owner_id = owner_id
            db.add(project)
            db.flush()                                   # id needed below; committed at the end
        project_id = project.id
        if old_pid is not None:
            rm.maps["projects"] = {old_pid: project_id}
            try:
                rm.maps["projects"][int(old_pid)] = project_id
            except (TypeError, ValueError):
                pass

        # Users: matched by user name; a missing user is created, never as admin.
        umap = {}
        if "users.json" in names:
            import secrets
            from core.auth import hash_password
            for u in json.loads(zf.read("users.json")):
                user = db.query(User).filter(User.username == u["username"]).first()
                if user is None:
                    role = u.get("role", "analyst")
                    if role not in ("analyst", "semantic_engineer", "viewer"):
                        role = "analyst"
                    temp_pw = secrets.token_urlsafe(12)
                    user = User(username=u["username"], display_name=u.get("display_name", u["username"]),
                                password_hash=hash_password(temp_pw), role=role, active=u.get("active", True),
                                email=u.get("email"), phone_office=u.get("phone_office"),
                                phone_mobile=u.get("phone_mobile"))
                    if hasattr(user, "must_change_password"):
                        user.must_change_password = True
                    db.add(user)
                    db.flush()
                    warnings.append(f"User '{u['username']}' created as {role} — one-time password: {temp_pw} "
                                    "(to be changed at first sign-in)")
                if u.get("id") is not None:
                    umap[u["id"]] = user.id
        rm.maps["users"] = umap
        if owner_id is not None:
            rm.fallback_user = owner_id
        else:
            first_admin = db.query(User.id).filter(User.role == "admin").order_by(User.id).first()
            rm.fallback_user = first_admin[0] if first_admin else None

        project_rows, glossary_rows = _read_tables(zf, names)
        for table in sorted(set(project_rows) - schema.owned):
            # Only the tables an export writes: a crafted archive must not reach users, settings...
            warnings.append(f"Unexpected table '{table}' — skipped")

        # Glossary: matched by term and domain; only new terms bring their definitions, relations...
        _merge_glossary(db, schema, rm, glossary_rows, warnings, result)

        # Project tables, parents first; every reference rewritten.
        for t in schema.order:
            rows = project_rows.get(t.name)
            if not rows:
                rm.maps_done.add(t.name)
                continue
            fixed = {"project_id": project_id} if "project_id" in t.c else None
            n = sum(1 for row in rows if rm.insert(t, row, fixed=fixed, warnings=warnings) is not None)
            rm.maps_done.add(t.name)
            result["tables_restored"][t.name] = n
        rm.resolve_deferred(warnings)
        result["references_rewritten"] = rm.rewrite_string_refs()

        # Files
        if restore_files:
            upload_dir = get_project_upload_dir(db, project)
            os.makedirs(upload_dir, exist_ok=True)
            upload_dir_resolved = os.path.realpath(upload_dir)
            for name in names:
                if name.startswith("files/") and name != "files/":
                    safe_fname = os.path.basename(name[6:])
                    if not safe_fname or safe_fname in (".", ".."):
                        warnings.append(f"Skipped unsafe path in backup: {name!r}")
                        continue
                    dest = os.path.join(upload_dir, safe_fname)
                    if not os.path.realpath(dest).startswith(upload_dir_resolved + os.sep):
                        warnings.append(f"Skipped path traversal attempt: {name!r}")
                        continue
                    with zf.open(name) as src, open(dest, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    result["files_restored"] += 1
            from packages.documents.services.reparse_archive_service import NAME_RE, archive_dir
            arch_dir = archive_dir(db, project)
            for name in names:
                if name.startswith("reparse_archives/"):
                    fname = os.path.basename(name)
                    dest = os.path.join(arch_dir, fname)
                    if not NAME_RE.match(fname) or os.path.exists(dest):
                        if fname and not NAME_RE.match(fname):
                            warnings.append(f"Skipped unexpected archive entry: {name!r}")
                        continue
                    with zf.open(name) as src, open(dest, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    result["reparse_archives_restored"] = result.get("reparse_archives_restored", 0) + 1

        # The keyword file is instance-wide: installed only when the instance has none.
        if "anchor_keywords.yaml" in names:
            from core.pipeline.vocab_loader import get_yaml_path, reload_keywords
            yaml_path = get_yaml_path()
            if os.path.isfile(yaml_path):
                side = os.path.join(os.path.dirname(yaml_path), "anchor_keywords.from_backup.yaml")
                with zf.open("anchor_keywords.yaml") as src, open(side, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                warnings.append("The backup's anchor keywords were saved as anchor_keywords.from_backup.yaml; "
                                "the instance file was left unchanged")
            else:
                os.makedirs(os.path.dirname(yaml_path), exist_ok=True)
                with zf.open("anchor_keywords.yaml") as src, open(yaml_path, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                reload_keywords()

        db.commit()
        result["ok"] = True
        result["project_id"] = project_id
        logger.info("backup_service: restored project='%s' id=%d tables=%d files=%d refs=%d",
                    result["project_name"], project_id, len(result["tables_restored"]),
                    result["files_restored"], result["references_rewritten"])
    return result


def _merge_glossary(db: Session, schema: _Schema, rm: _Remapper, glossary_rows: dict,
                    warnings: list, result: dict) -> None:
    from sqlalchemy import func
    from core.models import GlossaryTerm
    tables = {t.name: t for t in schema.glossary}
    new_terms: set = set()
    terms = glossary_rows.get("glossary_terms") or []
    if terms and "glossary_terms" in tables:
        t = tables["glossary_terms"]
        principal = []
        for row in terms:
            found = (db.query(GlossaryTerm.id)
                     .filter(func.lower(GlossaryTerm.term) == (row.get("term") or "").strip().lower(),
                             GlossaryTerm.domain == row.get("domain"))
                     .first())
            if found:
                rm.maps.setdefault("glossary_terms", {})[row.get("id")] = found[0]
                continue
            p = row.get("principal_term_id")
            new_id = rm.insert(t, {**row, "principal_term_id": None}, warnings=warnings)
            if new_id is not None:
                new_terms.add(new_id)
                if p:
                    principal.append((new_id, p))
        for new_id, old in principal:
            target = rm.map("glossary_terms", old)
            if target is not None:
                db.execute(text('UPDATE glossary_terms SET principal_term_id = :v WHERE id = :id'),
                           {"v": target, "id": new_id})
        result["tables_restored"]["glossary_terms"] = len(new_terms)
    for name in GLOSSARY_TABLES[2:]:          # import batches are the history of another instance
        rows = glossary_rows.get(name) or []
        if not rows or name not in tables:
            continue
        t = tables[name]
        n = 0
        for row in rows:
            term_refs = [rm.map("glossary_terms", row.get(c)) for c in ("term_id", "source_term_id", "target_term_id")
                         if row.get(c) is not None]
            if not any(r in new_terms for r in term_refs):
                continue          # belongs to a term the instance already had: nothing to add
            if rm.insert(t, row, warnings=warnings) is not None:
                n += 1
        result["tables_restored"][name] = n


def delete_unmodelled_rows(db: Session, project_id: int, schema: _Schema, everything: bool = False) -> None:
    """Rows of the tables that exist in the database without a model (calibration logs, golden signals, conflicts,
    e-mail settings...). By default only the tables that point at project data about to be deleted: the foreign key
    would refuse it. With ``everything`` (the project itself goes), all of them."""
    insp = sa_inspect(db.connection())
    for name in sorted(schema.live - set(schema.md.tables)):
        if "project_id" not in schema.cols.get(name, []):
            continue
        if everything or any(fk["referred_table"] in schema.owned for fk in insp.get_foreign_keys(name)):
            db.execute(text(f'DELETE FROM "{name}" WHERE project_id = :pid'), {"pid": project_id})


def _release_references(db: Session, project_id: int, schema: _Schema, data: dict) -> None:
    """Clear every optional reference to the project's rows (audit entries to a proposal, a signal to its tension, a
    tension to its parent): they form cycles, so no order of deletes alone satisfies the foreign keys. ``data`` is what
    _collect found: it names the rows of the tables without a project_id (a decision's options, validations, tasks)."""
    from core.cascade import ForeignKeyMap
    for parent, refs in ForeignKeyMap(db).children.items():
        if parent not in schema.owned:
            continue
        by_project = "project_id" in schema.cols.get(parent, [])
        for child, col, nullable, parent_col in refs:
            if not nullable:
                continue
            if not by_project:
                keys = [r[parent_col] for r in data.get(parent, []) if r.get(parent_col) is not None]
                for part in _chunks(keys):
                    ph = ", ".join(f":v{i}" for i in range(len(part)))
                    db.execute(text(f'UPDATE "{child}" SET "{col}" = NULL WHERE "{col}" IN ({ph})'),
                               {f"v{i}": v for i, v in enumerate(part)})
            else:
                db.execute(text(f'UPDATE "{child}" SET "{col}" = NULL WHERE "{col}" IN '
                                f'(SELECT "{parent_col}" FROM "{parent}" WHERE project_id = :pid)'), {"pid": project_id})


def _delete_project_data(db: Session, project_id: int, schema: Optional[_Schema] = None) -> None:
    """Delete every project-owned row, children first (the project row itself is kept)."""
    schema = schema or _Schema(db)
    delete_unmodelled_rows(db, project_id, schema)
    data = _collect(db, schema, project_id)
    _release_references(db, project_id, schema, data)
    for t in reversed(schema.order):
        rows = data.get(t.name) or []
        if "project_id" in t.c:
            db.execute(text(f'DELETE FROM "{t.name}" WHERE project_id = :pid'), {"pid": project_id})
        elif schema.has_id(t):
            for part in _chunks([r["id"] for r in rows if r.get("id") is not None]):
                ph = ", ".join(f":v{i}" for i in range(len(part)))
                db.execute(text(f'DELETE FROM "{t.name}" WHERE id IN ({ph})'),
                           {f"v{i}": v for i, v in enumerate(part)})
    db.flush()   # part of the restore transaction, committed by restore_project
