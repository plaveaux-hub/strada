"""
excel_import_service — Import stakeholders from Excel/CSV (v0.23)

Expected columns (case-insensitive, order-independent):
    Required:
        full_name / name / nom

    Optional identity:
        job_title / title / titre / poste
        data_role / role / rôle
        email
        phone / telephone / téléphone
        linkedin_url / linkedin

    Optional hierarchy (N levels via parent column):
        department / departement / département / dept
        parent_department / parent_dept / parent / département_parent

    Optional misc:
        notes / remarques
        status                  (active | inactive — default active)
        external_id / id_externe

Column aliases are resolved before processing so users can use their
own language / naming conventions.

Hierarchy reconstruction:
    The "parent_department" column is a label matching an existing
    "department" value in the same import batch (or already in DB).
    We build an OrgUnit tree from dept labels and attach each
    Stakeholder to its leaf OrgUnit via org_unit_id + org_path (JSON).

    N levels are supported: a row can have dept "Finance" whose parent
    is "Corporate Functions" whose parent is "Group", etc. — as long as
    every parent label appears as a "department" value somewhere in the
    batch (or is already in org_units for that project).
"""

import json
import logging
from io import BytesIO
from typing import Optional

from sqlalchemy.orm import Session

logger = logging.getLogger("strada.stakeholders.excel")

# ── Column alias map ──────────────────────────────────────────────────────────
_ALIASES: dict[str, str] = {
    # full_name
    "name": "full_name", "nom": "full_name", "prénom nom": "full_name",  # FR aliases — intentional for FR Excel imports
    "prenom nom": "full_name", "full name": "full_name",
    # job_title
    "title": "job_title", "titre": "job_title", "poste": "job_title",
    "fonction": "job_title", "job title": "job_title",
    # data_role
    "role": "data_role", "rôle": "data_role", "data role": "data_role",
    "rôle data": "data_role", "role data": "data_role",
    # department
    "departement": "department", "département": "department",
    "dept": "department", "service": "department", "bu": "department",
    # parent_department
    "parent_dept": "parent_department", "parent": "parent_department",
    "département_parent": "parent_department",
    "departement_parent": "parent_department",
    "parent dept": "parent_department", "parent department": "parent_department",
    # phone
    "telephone": "phone", "téléphone": "phone", "tel": "phone",
    "mobile": "phone", "tél": "phone",
    # linkedin
    "linkedin": "linkedin_url", "linkedin url": "linkedin_url",
    # external_id
    "id_externe": "external_id", "employee_id": "external_id",
    "matricule": "external_id", "id": "external_id",
    # notes
    "remarques": "notes", "commentaires": "notes", "comments": "notes",
}

_CANONICAL = {
    "full_name", "job_title", "data_role", "department",
    "parent_department", "email", "phone", "linkedin_url",
    "notes", "status", "external_id",
}


def _normalise_header(h: str) -> str:
    """Lowercase + strip → resolve alias → canonical or original."""
    h2 = h.strip().lower().replace("-", "_")
    return _ALIASES.get(h2, h2)


def parse_excel_bytes(
    file_bytes: bytes,
    filename: str = "import.xlsx",
) -> tuple[list[dict], list[str]]:
    """
    Parse raw Excel or CSV bytes into a list of row dicts.

    Returns (rows, warnings).
    rows: list of dicts with canonical column names.
    warnings: non-fatal issues (unknown columns, etc.)
    """
    try:
        import openpyxl  # noqa: F401  (availability check: pandas needs it to read .xlsx)
        import pandas as pd
    except ImportError as e:
        raise RuntimeError(f"Missing dependency: {e}. Install openpyxl and pandas.") from e

    warnings: list[str] = []

    if filename.lower().endswith(".csv"):
        df = pd.read_csv(BytesIO(file_bytes), dtype=str, keep_default_na=False)
    else:
        df = pd.read_excel(BytesIO(file_bytes), dtype=str, keep_default_na=False)

    # Normalise headers
    df.columns = [_normalise_header(c) for c in df.columns]

    # Warn about unknown columns
    unknown = [c for c in df.columns if c not in _CANONICAL]
    if unknown:
        warnings.append(f"Unknown columns ignored: {', '.join(unknown)}")

    # Strip whitespace from all cells (pandas >=2.1: applymap → map)
    try:
        df = df.map(lambda x: x.strip() if isinstance(x, str) else x)
    except AttributeError:
        df = df.applymap(lambda x: x.strip() if isinstance(x, str) else x)

    rows = df.to_dict(orient="records")
    return rows, warnings


def _build_org_tree(
    rows: list[dict],
    db: Session,
    project_id: int,
) -> dict[str, int]:
    """
    Build / reuse OrgUnit nodes from department + parent_department columns.

    Returns a mapping: dept_label → org_unit_id
    Supports N levels by resolving parent → grandparent etc.
    """
    from core.models import OrgUnit

    # Collect all (dept, parent_dept) pairs from rows
    pairs: dict[str, Optional[str]] = {}
    for row in rows:
        dept = (row.get("department") or "").strip()
        parent = (row.get("parent_department") or "").strip() or None
        if dept:
            # If seen twice with conflicting parent, keep first
            if dept not in pairs:
                pairs[dept] = parent
            # Ensure parent is in the map too (may have no own row)
            if parent and parent not in pairs:
                pairs[parent] = None

    if not pairs:
        return {}

    # Load existing OrgUnits for this project (by name, case-insensitive)
    existing_ous: dict[str, OrgUnit] = {}
    for ou in db.query(OrgUnit).filter(OrgUnit.project_id == project_id).all():
        existing_ous[ou.name.lower()] = ou

    # Topological create: process nodes whose parent is already resolved
    resolved: dict[str, int] = {}   # label → org_unit_id

    def _get_or_create(label: str) -> int:
        if label in resolved:
            return resolved[label]
        key = label.lower()
        if key in existing_ous:
            resolved[label] = existing_ous[key].id
            return resolved[label]
        # Create
        parent_label = pairs.get(label)
        parent_id = _get_or_create(parent_label) if parent_label else None
        ou = OrgUnit(
            project_id = project_id,
            name       = label,
            type       = "department",
            parent_id  = parent_id,
            source     = "excel",
            status     = "active",
        )
        db.add(ou)
        db.flush()
        existing_ous[key] = ou
        resolved[label] = ou.id
        return ou.id

    for label in list(pairs.keys()):
        _get_or_create(label)

    return resolved


def _build_org_path(
    dept_label: str,
    parent_dept: Optional[str],
    dept_to_id: dict[str, int],
    db: Session,
) -> list[str]:
    """
    Walk up the dept → parent chain and return ordered path from root.
    e.g. ["Group", "Corporate Functions", "Finance"]
    """
    from core.models import OrgUnit

    path = [dept_label]
    current_parent = parent_dept
    seen = set()
    while current_parent and current_parent not in seen:
        seen.add(current_parent)
        path.insert(0, current_parent)
        ou_id = dept_to_id.get(current_parent)
        if not ou_id:
            break
        ou = db.get(OrgUnit, ou_id)
        if not ou or not ou.parent_id:
            break
        parent_ou = db.get(OrgUnit, ou.parent_id)
        current_parent = parent_ou.name if parent_ou else None
    return path


def import_stakeholders(
    db: Session,
    *,
    project_id: int,
    file_bytes: bytes,
    filename: str = "import.xlsx",
    created_by: Optional[int] = None,
    dry_run: bool = False,
) -> dict:
    """
    Main entry point: parse file, build org tree, upsert Stakeholders.

    Returns:
        {
            created: int,
            updated: int,
            skipped: int,
            errors:  list[str],
            warnings: list[str],
            rows_total: int,
        }
    """
    from core.models import Stakeholder

    rows, warnings = parse_excel_bytes(file_bytes, filename)

    if not rows:
        return {
            "created": 0, "updated": 0, "skipped": 0,
            "errors": ["File is empty or no data rows found"],
            "warnings": warnings, "rows_total": 0,
        }

    # Validate: full_name column must exist
    if "full_name" not in rows[0]:
        return {
            "created": 0, "updated": 0, "skipped": 0,
            "errors": [
                "Required column 'full_name' (or alias: name, nom) not found. "
                "Please check the template."
            ],
            "warnings": warnings, "rows_total": len(rows),
        }

    # Build org tree (creates OrgUnit rows for departments)
    dept_to_id = _build_org_tree(rows, db, project_id)

    created = updated = skipped = 0
    errors: list[str] = []

    for i, row in enumerate(rows, start=2):  # row 1 = header
        full_name = (row.get("full_name") or "").strip()[:200]
        if not full_name:
            skipped += 1
            continue

        dept_label  = (row.get("department") or "").strip()
        parent_dept = (row.get("parent_department") or "").strip() or None
        org_unit_id = dept_to_id.get(dept_label) if dept_label else None
        org_path    = None
        if dept_label:
            path = _build_org_path(dept_label, parent_dept, dept_to_id, db)
            org_path = json.dumps(path, ensure_ascii=False)

        data_role = (row.get("data_role") or "Other").strip()[:100]
        status    = (row.get("status") or "active").strip().lower()
        if status not in ("active", "inactive"):
            status = "active"

        # Upsert by (project_id, full_name) case-insensitive
        existing = (
            db.query(Stakeholder)
            .filter(Stakeholder.project_id == project_id)
            .all()
        )
        match = next(
            (s for s in existing if s.full_name.lower() == full_name.lower()),
            None,
        )

        try:
            if match:
                # Update fields — never overwrite with empty
                if row.get("job_title"):
                    match.job_title = row["job_title"].strip()[:200]
                if data_role and data_role != "Other":
                    match.data_role = data_role
                if dept_label:
                    match.department  = dept_label
                    match.org_unit_id = org_unit_id
                    match.org_path    = org_path
                if parent_dept:
                    match.parent_dept = parent_dept
                if row.get("email"):
                    match.email = row["email"].strip()[:320]
                if row.get("phone"):
                    match.phone = row["phone"].strip()[:50]
                if row.get("linkedin_url"):
                    match.linkedin_url = row["linkedin_url"].strip()[:500]
                if row.get("notes"):
                    match.notes = row["notes"].strip()
                if row.get("external_id"):
                    match.external_id = row["external_id"].strip()[:200]
                match.status = status
                if not dry_run:
                    db.flush()
                updated += 1
            else:
                sk = Stakeholder(
                    project_id   = project_id,
                    full_name    = full_name,
                    job_title    = (row.get("job_title") or "").strip()[:200] or None,
                    data_role    = data_role,
                    department   = dept_label or None,
                    parent_dept  = parent_dept,
                    org_unit_id  = org_unit_id,
                    org_path     = org_path,
                    email        = (row.get("email") or "").strip()[:320] or None,
                    phone        = (row.get("phone") or "").strip()[:50] or None,
                    linkedin_url = (row.get("linkedin_url") or "").strip()[:500] or None,
                    notes        = (row.get("notes") or "").strip() or None,
                    external_id  = (row.get("external_id") or "").strip()[:200] or None,
                    status       = status,
                    source       = "excel",
                    confidence   = 1.0,
                    created_by   = created_by,
                )
                if not dry_run:
                    db.add(sk)
                    db.flush()
                created += 1

        except Exception as e:
            errors.append(f"Row {i} ({full_name!r}): {e}")
            skipped += 1

    if not dry_run:
        db.commit()

    return {
        "created":    created,
        "updated":    updated,
        "skipped":    skipped,
        "errors":     errors,
        "warnings":   warnings,
        "rows_total": len(rows),
    }


def generate_template_bytes() -> bytes:
    """Return a ready-to-download Excel template with headers + one example row."""
    try:
        import openpyxl
        from openpyxl.styles import Font, PatternFill, Alignment
    except ImportError:
        raise RuntimeError("openpyxl is required to generate the template.")

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Stakeholders"

    headers = [
        "full_name", "job_title", "data_role", "department",
        "parent_department", "email", "phone", "linkedin_url",
        "notes", "status", "external_id",
    ]

    header_fill = PatternFill("solid", fgColor="4F46E5")
    header_font = Font(color="FFFFFF", bold=True)

    for col, h in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col, value=h)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center")
        ws.column_dimensions[cell.column_letter].width = max(len(h) + 4, 18)

    # Example row
    example = [
        "Marie Dupont", "Chief Data Officer", "Data Owner",
        "Data Office", "Corporate Functions",
        "marie.dupont@company.com", "+33 6 12 34 56 78",
        "https://linkedin.com/in/mariedupont",
        "", "active", "EMP-001",
    ]
    for col, val in enumerate(example, start=1):
        ws.cell(row=2, column=col, value=val)

    # Instructions sheet
    ws2 = wb.create_sheet("Instructions")
    instructions = [
        ("full_name", "Required. First + Last name.", "Marie Dupont"),
        ("job_title", "HR job title.", "Chief Data Officer"),
        ("data_role", "DOM data role. Default: Other.", "Data Owner"),
        ("department", "Direct department / team label.", "Data Office"),
        ("parent_department", "Parent dept label (matches another dept in this file).", "Corporate Functions"),
        ("email", "Professional email.", "marie.dupont@company.com"),
        ("phone", "Phone / mobile.", "+33 6 12 34 56 78"),
        ("linkedin_url", "LinkedIn profile URL.", "https://linkedin.com/in/..."),
        ("notes", "Free text.", ""),
        ("status", "active or inactive. Default: active.", "active"),
        ("external_id", "HR system ID / employee number.", "EMP-001"),
    ]
    ws2.append(["Column", "Description", "Example"])
    for row in instructions:
        ws2.append(row)
    for col in ["A", "B", "C"]:
        ws2.column_dimensions[col].width = 35

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()
