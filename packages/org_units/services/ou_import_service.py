"""
ou_import_service — Import OrgUnits (departments + persons) from Excel/CSV

Supported column layouts:

  Layout A — Two-column hierarchy (Direction / Département):
      Direction               Département               Responsable fictif   Missions principales
      Direction générale      Direction générale         Marc Delambre        …
      Direction des ops       Exploitation des unités   Olivier Pennel       …

  Layout B — Flat list with optional parent column:
      Name        Type         Parent         Description
      Finance      division     Group HQ       …
      Tax          department   Finance        …

  Layout C — Person-centric (stakeholder-style):
      full_name   job_title    department      email
      Alice Moy   CDO          Data Office     alice@…

Column aliases are resolved before processing — users can use their own
language / naming conventions (see _ALIASES dict).

Hierarchy reconstruction:
  - In Layout A, Direction = parent department, Département = child unit.
    When Direction == Département the row is the directory-level itself.
  - In layouts B/C, the "parent" column contains the label of an already-seen
    or DB-existing OrgUnit for that project.

Idempotence:
  - Units are matched by (project_id, name, type) — same name + type = update,
    not duplicate.
  - Persons are matched by (project_id, name, type='person').

Returns:
  {
    "created": int,
    "updated": int,
    "skipped": int,
    "errors": [{"row": int, "message": str}],
    "units": [{"id": int, "name": str, "type": str, "parent_name": str|None}],
  }
"""

import logging
from io import BytesIO
from typing import Optional

from sqlalchemy.orm import Session

logger = logging.getLogger("strada.org_units.import")

# ── Column alias normalisation ────────────────────────────────────────────────

_ALIASES: dict[str, str] = {
    # name / unit name
    "nom": "name", "label": "name", "unit": "name",
    "département": "name", "departement": "name", "department": "name",
    "service": "name", "division": "name",
    "entité": "name", "entite": "name",

    # direction (layout A parent column)
    "direction": "direction",

    # type
    "ou_type": "type", "type ou": "type", "category": "type",
    "catégorie": "type", "categorie": "type",

    # description / missions
    "missions": "description", "missions principales": "description",
    "mission": "description", "description": "description",
    "desc": "description",

    # parent
    "parent": "parent", "parent_department": "parent",
    "département parent": "parent", "departement_parent": "parent",
    "reports_to": "parent", "hiérarchie": "parent", "hierarchie": "parent",

    # person columns
    "full_name": "person_name", "nom complet": "person_name",
    "responsable": "person_name", "responsable fictif": "person_name",
    "manager": "person_name", "contact": "person_name",
    "email": "email", "courriel": "email",
    "job_title": "job_title", "titre": "job_title", "poste": "job_title",
    "fonction": "job_title", "title": "job_title",

    # valid dates
    "valid_from": "valid_from", "from": "valid_from",
    "valid_to": "valid_to", "to": "valid_to", "closed": "valid_to",

    # notes
    "notes": "notes", "note": "notes", "remarques": "notes",
    "commentaires": "notes",

    # territory
    "territory": "territory", "pays": "territory", "country": "territory",
    "région": "territory", "region": "territory",
}

# Department-type columns that may appear as the primary name column
_DEPT_SYNONYMS = {
    "département", "departement", "department", "service", "division",
    "direction", "nom", "name", "label", "unit", "entité", "entite",
}

# ── Type inference ────────────────────────────────────────────────────────────

_TYPE_KEYWORDS: list[tuple[str, str]] = [
    ("direction", "division"),
    ("directorate", "division"),
    ("département", "department"),
    ("department", "department"),
    ("service", "department"),
    ("division", "division"),
    ("data office", "data_office"),
    ("office", "cdo_office"),
    ("cdo", "cdo_office"),
    ("cto", "cto_office"),
    ("cfo", "cfo_office"),
    ("team", "team"),
    ("équipe", "team"),
    ("committee", "committee"),
    ("comité", "committee"),
    ("unit", "team"),
    ("région", "region"),
    ("region", "region"),
    ("headquarters", "headquarters"),
    ("siège", "headquarters"),
    ("group", "enterprise"),
    ("enterprise", "enterprise"),
    ("holding", "enterprise"),
]


def _infer_type(name: str) -> str:
    """Infer OrgUnit type from department name — heuristic, not authoritative."""
    low = name.lower()
    for keyword, ou_type in _TYPE_KEYWORDS:
        if keyword in low:
            return ou_type
    return "department"


def _normalise_col(raw: str) -> str:
    """Lowercase + strip + alias resolution."""
    cleaned = raw.strip().lower()
    return _ALIASES.get(cleaned, cleaned)


# ── Layout detection ──────────────────────────────────────────────────────────

def _detect_layout(columns: list[str]) -> str:
    """
    Detect which layout the sheet uses.

    A: has both 'direction' and a name/dept column (Direction+Département pattern)
    C: has 'person_name' (person-centric)
    B: default (flat with optional parent)
    """
    norm = {_normalise_col(c) for c in columns}
    if "direction" in norm and "name" in norm:
        return "A"
    if "person_name" in norm:
        return "C"
    return "B"


# ── Excel / CSV parsing ────────────────────────────────────────────────────────

def _read_dataframe(file_bytes: bytes, filename: str):
    """Read Excel or CSV into a pandas DataFrame. Returns (df, error_str|None)."""
    try:
        import pandas as pd
    except ImportError:
        return None, "pandas is not installed"

    fname = filename.lower()
    try:
        if fname.endswith(".csv") or fname.endswith(".tsv"):
            sep = "\t" if fname.endswith(".tsv") else ","
            df = pd.read_csv(BytesIO(file_bytes), sep=sep, dtype=str)
        elif fname.endswith(".xls"):
            df = pd.read_excel(BytesIO(file_bytes), engine="xlrd", dtype=str)
        else:
            df = pd.read_excel(BytesIO(file_bytes), dtype=str)
    except Exception as exc:
        return None, f"Cannot read file: {exc}"

    # Drop fully-empty rows
    df = df.dropna(how="all").reset_index(drop=True)
    return df, None


# ── Core import logic ─────────────────────────────────────────────────────────

def import_org_units(
    db: Session,
    project_id: int,
    file_bytes: bytes,
    filename: str,
    user_id: int,
    *,
    dry_run: bool = False,
    valid_from: Optional[str] = None,
) -> dict:
    """
    Parse *file_bytes* and upsert OrgUnits + hierarchy into the database.

    Parameters
    ----------
    db          : SQLAlchemy session
    project_id  : Target project
    file_bytes  : Raw bytes of the uploaded file
    filename    : Original filename (used for format detection)
    user_id     : Creator user id
    dry_run     : If True, parse and validate without writing to DB
    valid_from  : Optional YYYY-MM-DD date applied to created units

    Returns
    -------
    dict with keys: created, updated, skipped, errors, units, layout
    """
    from core.models import OrgUnit, OrgUnitRelation

    result: dict = {
        "created": 0,
        "updated": 0,
        "skipped": 0,
        "errors": [],
        "units": [],
        "layout": "unknown",
    }

    # ── 1. Read file ──────────────────────────────────────────────────────────
    df, read_error = _read_dataframe(file_bytes, filename)
    if read_error:
        result["errors"].append({"row": 0, "message": read_error})
        return result

    if df is None or df.empty:
        result["errors"].append({"row": 0, "message": "File is empty or unreadable."})
        return result

    # ── 2. Normalise column names ─────────────────────────────────────────────
    rename_map: dict[str, str] = {}
    for col in df.columns:
        norm = _normalise_col(str(col))
        rename_map[col] = norm
    df = df.rename(columns=rename_map)

    layout = _detect_layout(list(df.columns))
    result["layout"] = layout
    logger.info("ou_import: project=%s file=%s layout=%s rows=%s",
                project_id, filename, layout, len(df))

    # ── 3. Load existing units for idempotence ────────────────────────────────
    existing_units: dict[str, OrgUnit] = {
        u.name.strip().lower(): u
        for u in db.query(OrgUnit).filter(
            OrgUnit.project_id == project_id,
            OrgUnit.status == "active",
        ).all()
    }

    # name → id mapping built during this run (includes newly created)
    name_to_id: dict[str, int] = {
        name: u.id for name, u in existing_units.items()
    }

    def _upsert_unit(
        name: str,
        ou_type: str,
        description: Optional[str],
        parent_id: Optional[int],
        territory: Optional[str],
        notes: Optional[str],
        person_name: Optional[str],
        job_title: Optional[str],
    ) -> tuple[Optional[int], str]:
        """
        Create or update one OrgUnit.
        Returns (id, action) where action in ('created','updated','skipped').
        """
        key = name.strip().lower()
        existing = existing_units.get(key)

        if existing:
            # Update description / parent if supplied and different
            changed = False
            if description and existing.description != description:
                if not dry_run:
                    existing.description = description
                changed = True
            if parent_id and parent_id not in (existing.id, existing.parent_id):
                if not dry_run:
                    existing.parent_id = parent_id
                changed = True
            if person_name and existing.responsible_name != person_name:
                if not dry_run:
                    existing.responsible_name = person_name
                changed = True
            if not dry_run and changed:
                db.add(existing)
            return existing.id, "updated" if changed else "skipped"

        # Create
        if dry_run:
            # Return a placeholder id for preview
            return None, "created"

        ou = OrgUnit(
            project_id=project_id,
            name=name.strip(),
            type=ou_type,
            description=description or None,
            parent_id=parent_id or None,
            territory=territory or None,
            responsible_name=person_name or None,
            notes=notes or None,
            valid_from=valid_from or None,
            source="excel_import",
            status="active",
            created_by=user_id,
        )
        db.add(ou)
        db.flush()  # get ou.id

        # Record creation relation if parent exists
        if parent_id:
            rel = OrgUnitRelation(
                project_id=project_id,
                child_ou_id=ou.id,
                parent_ou_id=parent_id,
                valid_from=valid_from or None,
                change_type="created",
            )
            db.add(rel)

        existing_units[key] = ou
        name_to_id[key] = ou.id
        return ou.id, "created"

    # ── 4. Process rows ───────────────────────────────────────────────────────
    if layout == "A":
        _process_layout_a(df, project_id, result, _upsert_unit, name_to_id, dry_run)
    elif layout == "C":
        _process_layout_c(df, project_id, result, _upsert_unit, name_to_id, dry_run)
    else:
        _process_layout_b(df, project_id, result, _upsert_unit, name_to_id, dry_run)

    # ── 5. Commit ─────────────────────────────────────────────────────────────
    if not dry_run:
        try:
            db.commit()
        except Exception as exc:
            db.rollback()
            logger.error("ou_import commit failed: %s", exc)
            result["errors"].append({"row": 0, "message": f"Database error: {exc}"})
            result["created"] = 0
            result["updated"] = 0

    return result


# ── Layout A: Direction / Département two-column ──────────────────────────────

def _process_layout_a(df, project_id, result, upsert_fn, name_to_id, dry_run):
    """
    Layout A: rows have 'direction' (parent) and 'name' (child).
    When direction == name, the row represents the directory itself.
    Person name optionally in 'person_name' column.
    """
    # First pass: create all directions (top-level)
    directions_seen: set[str] = set()
    for _, row in df.iterrows():
        direction = _cell(row, "direction")
        if not direction:
            continue
        key = direction.strip().lower()
        if key in directions_seen:
            continue
        directions_seen.add(key)

        # Find description if this direction has a self-row
        description = None
        person_name = None
        for _, r2 in df.iterrows():
            d2 = _cell(r2, "direction") or ""
            n2 = _cell(r2, "name") or ""
            if d2.strip().lower() == key and n2.strip().lower() == key:
                description = _cell(r2, "description")
                person_name = _cell(r2, "person_name")
                break

        ou_id, action = upsert_fn(
            name=direction.strip(),
            ou_type=_infer_type(direction),
            description=description,
            parent_id=None,
            territory=None,
            notes=None,
            person_name=person_name,
            job_title=None,
        )
        if ou_id:
            name_to_id[direction.strip().lower()] = ou_id
        _record_action(result, ou_id, direction, action, None, person_name)

    # Second pass: create child departments
    for row_idx, row in df.iterrows():
        direction = _cell(row, "direction")
        name = _cell(row, "name")
        if not direction or not name:
            result["errors"].append({
                "row": row_idx + 2,
                "message": f"Row {row_idx+2}: missing Name/Direction column — skipped.",
            })
            continue

        # Skip self-rows (already handled above)
        if direction.strip().lower() == name.strip().lower():
            continue

        parent_id = name_to_id.get(direction.strip().lower())
        description = _cell(row, "description")
        person_name = _cell(row, "person_name")
        territory = _cell(row, "territory")
        notes = _cell(row, "notes")

        ou_id, action = upsert_fn(
            name=name.strip(),
            ou_type=_infer_type(name),
            description=description,
            parent_id=parent_id,
            territory=territory,
            notes=notes,
            person_name=person_name,
            job_title=_cell(row, "job_title"),
        )
        if ou_id:
            name_to_id[name.strip().lower()] = ou_id
        _record_action(result, ou_id, name, action,
                       direction if parent_id else None, person_name)


# ── Layout B: flat / generic with optional parent column ─────────────────────

def _process_layout_b(df, project_id, result, upsert_fn, name_to_id, dry_run):
    """
    Generic flat layout. Columns: name, type (optional), parent (optional),
    description (optional), person_name (optional), …
    """
    # Two passes: first roots (no parent), then children
    for pass_num in (1, 2):
        for row_idx, row in df.iterrows():
            name = _cell(row, "name") or _first_non_null(row)
            if not name:
                continue
            parent_label = _cell(row, "parent")
            is_root = not parent_label

            if pass_num == 1 and not is_root:
                continue
            if pass_num == 2 and is_root:
                continue

            parent_id: Optional[int] = None
            if parent_label:
                parent_id = name_to_id.get(parent_label.strip().lower())
                if not parent_id:
                    result["errors"].append({
                        "row": row_idx + 2,
                        "message": (
                            f"Row {row_idx+2}: parent '{parent_label}' not found — "
                            f"'{name}' will be created as root."
                        ),
                    })

            ou_type = _cell(row, "type") or _infer_type(name)
            ou_id, action = upsert_fn(
                name=name.strip(),
                ou_type=ou_type,
                description=_cell(row, "description"),
                parent_id=parent_id,
                territory=_cell(row, "territory"),
                notes=_cell(row, "notes"),
                person_name=_cell(row, "person_name"),
                job_title=_cell(row, "job_title"),
            )
            if ou_id:
                name_to_id[name.strip().lower()] = ou_id
            _record_action(result, ou_id, name, action, parent_label)


# ── Layout C: person-centric ─────────────────────────────────────────────────

def _process_layout_c(df, project_id, result, upsert_fn, name_to_id, dry_run):
    """
    Person-centric: 'person_name' column is the primary unit (type=person).
    'department' column links to a parent OrgUnit.
    Creates department units on-the-fly if not found.
    """
    # Pass 1: create departments
    for row_idx, row in df.iterrows():
        dept = _cell(row, "name") or _cell(row, "department")
        if not dept:
            continue
        if dept.strip().lower() in name_to_id:
            continue
        ou_id, action = upsert_fn(
            name=dept.strip(),
            ou_type=_infer_type(dept),
            description=None,
            parent_id=None,
            territory=None,
            notes=None,
            person_name=None,
            job_title=None,
        )
        if ou_id:
            name_to_id[dept.strip().lower()] = ou_id
        _record_action(result, ou_id, dept, action, None)

    # Pass 2: create persons
    for row_idx, row in df.iterrows():
        person = _cell(row, "person_name")
        if not person:
            continue
        dept = _cell(row, "name") or _cell(row, "department")
        parent_id = name_to_id.get(dept.strip().lower()) if dept else None

        ou_id, action = upsert_fn(
            name=person.strip(),
            ou_type="person",
            description=_cell(row, "description"),
            parent_id=parent_id,
            territory=_cell(row, "territory"),
            notes=_cell(row, "notes"),
            person_name=None,
            job_title=_cell(row, "job_title"),
        )
        if ou_id:
            name_to_id[person.strip().lower()] = ou_id
        _record_action(result, ou_id, person, action,
                       dept if parent_id else None)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _cell(row, col: str) -> Optional[str]:
    """Return stripped cell value or None if missing/NaN."""
    import pandas as pd
    val = row.get(col)
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return None
    s = str(val).strip()
    return s if s else None


def _first_non_null(row) -> Optional[str]:
    """Return first non-null cell in a row (fallback name detection)."""
    import pandas as pd
    for val in row.values:
        if val is not None and not (isinstance(val, float) and pd.isna(val)):
            s = str(val).strip()
            if s:
                return s
    return None


def _record_action(result, ou_id, name, action, parent_name, responsible_name=None):
    """Accumulate counters and unit list."""
    if action == "created":
        result["created"] += 1
    elif action == "updated":
        result["updated"] += 1
    else:
        result["skipped"] += 1

    result["units"].append({
        "id": ou_id,
        "name": name,
        "action": action,
        "parent_name": parent_name,
        "responsible_name": responsible_name,
    })


# ── Preview (dry-run wrapper) ─────────────────────────────────────────────────

def preview_import(
    db: Session,
    project_id: int,
    file_bytes: bytes,
    filename: str,
) -> dict:
    """
    Run import in dry-run mode. Returns parse result without DB writes.
    Useful for showing a confirmation table before committing.
    """
    return import_org_units(
        db, project_id, file_bytes, filename,
        user_id=0, dry_run=True
    )
