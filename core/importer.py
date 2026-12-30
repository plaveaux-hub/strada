"""
Excel Import Engine for STRADA.

Supports flexible column mapping, multiple hierarchy detection strategies,
duplicate handling, and full rollback via ImportBatch.
"""
from core.timeutil import utcnow

import json

import pandas as pd
from sqlalchemy.orm import Session

from core.models import ProjectNode, ImportBatch


# ──────────────────────────────────────────────
# Excel File Inspection (for the mapping wizard)
# ──────────────────────────────────────────────

def inspect_excel(filepath: str) -> dict:
    """
    Read an Excel file and return metadata for the mapping wizard:
    - sheet names
    - columns per sheet
    - sample rows per sheet (first 5)
    """
    xls = pd.ExcelFile(filepath)
    sheets = {}
    for name in xls.sheet_names:
        df = pd.read_excel(xls, sheet_name=name, nrows=20, dtype=str)
        df = df.fillna("")
        sheets[name] = {
            "columns": list(df.columns),
            "sample_rows": df.head(5).values.tolist(),
            "total_rows": len(pd.read_excel(xls, sheet_name=name, dtype=str)),
        }
    return {"sheets": sheets, "sheet_names": xls.sheet_names}


# ──────────────────────────────────────────────
# Hierarchy Strategies
# ──────────────────────────────────────────────

HIERARCHY_STRATEGIES = {
    "flat": "Flat list (no hierarchy)",
    "indent_column": "Indentation in a column (level indicated by a Level/Depth column)",
    "parent_ref_name": "Parent reference by name (a column contains the parent's name)",
    "parent_ref_id": "Parent reference by ID (a column contains the parent's external ID)",
    "multi_column": "Multiple columns define levels (e.g., Column A = L1, Column B = L2, Column C = L3)",
}


# ──────────────────────────────────────────────
# Import execution
# ──────────────────────────────────────────────

def execute_import(
    db: Session,
    project_id: int,
    user_id: int,
    level: str,
    filepath: str,
    filename: str,
    sheet_name: str,
    mapping: dict,
    duplicate_strategy: str = "skip",  # skip, update, error
) -> dict:
    """
    Execute the import based on the mapping configuration.

    mapping dict structure:
    {
        "name_column": "Strategy Name",
        "description_column": "Description",       (optional)
        "external_ref_column": "ID",                (optional)
        "hierarchy_strategy": "flat|indent_column|parent_ref_name|parent_ref_id|multi_column",

        # For indent_column:
        "level_column": "Level",

        # For parent_ref_name:
        "parent_name_column": "Parent",

        # For parent_ref_id:
        "parent_id_column": "Parent ID",

        # For multi_column:
        "level_columns": ["L1 Name", "L2 Name", "L3 Name"],
        "level_description_columns": ["L1 Desc", "L2 Desc", "L3 Desc"],  (optional)
    }

    Returns: {"batch_id": int, "imported": int, "skipped": int, "errors": [...]}
    """
    df = pd.read_excel(filepath, sheet_name=sheet_name, dtype=str)
    df = df.fillna("")

    strategy = mapping.get("hierarchy_strategy", "flat")
    errors = []
    imported = 0
    skipped = 0

    # Create import batch
    batch = ImportBatch(
        project_id=project_id,
        user_id=user_id,
        level=level,
        filename=filename,
        sheet_name=sheet_name,
        mapping_config=json.dumps(mapping),
        total_rows=len(df),
    )
    db.add(batch)
    db.flush()

    # Build nodes based on strategy
    if strategy == "multi_column":
        result = _import_multi_column(db, df, project_id, level, batch.id, mapping, duplicate_strategy)
    else:
        result = _import_standard(db, df, project_id, level, batch.id, mapping, duplicate_strategy)

    imported = result["imported"]
    skipped = result["skipped"]
    errors = result["errors"]

    batch.imported_count = imported
    batch.skipped_count = skipped
    db.flush()

    return {
        "batch_id": batch.id,
        "imported": imported,
        "skipped": skipped,
        "errors": errors,
    }


_TRUTHY = {"1", "y", "yes", "true", "x", "dummy", "oui", "o", "vrai", "ja", "si", "sí", "sim"}


def _truthy(value) -> bool:
    return str(value).strip().lower() in _TRUTHY


def _add_node(db, **fields) -> ProjectNode:
    """Create one element; a refused one raises and leaves those already created alone."""
    with db.begin_nested():
        node = ProjectNode(**fields)
        db.add(node)
    return node


def _import_standard(db, df, project_id, level, batch_id, mapping, duplicate_strategy):
    """Handle flat, indent_column, parent_ref_name, parent_ref_id strategies."""
    strategy = mapping.get("hierarchy_strategy", "flat")
    name_col = mapping["name_column"]
    desc_col = mapping.get("description_column", "")
    ref_col = mapping.get("external_ref_column", "")
    # F-07: a column flagging rows that stand for capabilities / processes not modelled yet
    dummy_col = mapping.get("dummy_column", "") if level in ("critical_capability", "business_process") else ""

    imported = 0
    skipped = 0
    errors = []

    # For parent lookups: name → node
    name_lookup = {}
    ref_lookup = {}

    # Pre-load existing nodes for duplicate detection
    existing = (
        db.query(ProjectNode)
        .filter(ProjectNode.project_id == project_id, ProjectNode.level == level)
        .all()
    )
    existing_names = {(n.name, n.parent_id): n for n in existing}
    existing_refs = {n.external_ref: n for n in existing if n.external_ref}

    for idx, row in df.iterrows():
        row_num = idx + 2  # Excel row (1-indexed + header)
        name = str(row.get(name_col, "")).strip()
        if not name:
            continue

        desc = str(row.get(desc_col, "")).strip() if desc_col else ""
        ext_ref = str(row.get(ref_col, "")).strip() if ref_col else ""

        # Determine parent
        parent_id = None
        if strategy == "indent_column":
            level_col = mapping.get("level_column", "")
            lvl_val = str(row.get(level_col, "1")).strip()
            try:
                depth = int(lvl_val)
            except (ValueError, TypeError):
                depth = 1
            if depth > 1:
                # Find last node with depth-1
                for prev_name, prev_node in reversed(list(name_lookup.items())):
                    if prev_node["depth"] == depth - 1:
                        parent_id = prev_node["id"]
                        break

        elif strategy == "parent_ref_name":
            parent_name = str(row.get(mapping.get("parent_name_column", ""), "")).strip()
            if parent_name and parent_name in name_lookup:
                parent_id = name_lookup[parent_name]["id"]

        elif strategy == "parent_ref_id":
            parent_ref = str(row.get(mapping.get("parent_id_column", ""), "")).strip()
            if parent_ref and parent_ref in ref_lookup:
                parent_id = ref_lookup[parent_ref]["id"]

        # Duplicate detection
        dup_key = (name, parent_id)
        if dup_key in existing_names:
            if duplicate_strategy == "skip":
                skipped += 1
                node = existing_names[dup_key]
                name_lookup[name] = {"id": node.id, "depth": _get_depth(mapping, row)}
                if ext_ref:
                    ref_lookup[ext_ref] = {"id": node.id}
                continue
            elif duplicate_strategy == "update":
                node = existing_names[dup_key]
                node.description = desc or node.description
                if ext_ref:
                    node.external_ref = ext_ref
                name_lookup[name] = {"id": node.id, "depth": _get_depth(mapping, row)}
                if ext_ref:
                    ref_lookup[ext_ref] = {"id": node.id}
                imported += 1
                continue

        # Check by external ref
        if ext_ref and ext_ref in existing_refs:
            if duplicate_strategy == "skip":
                skipped += 1
                node = existing_refs[ext_ref]
                name_lookup[name] = {"id": node.id, "depth": _get_depth(mapping, row)}
                continue
            elif duplicate_strategy == "update":
                node = existing_refs[ext_ref]
                node.name = name
                node.description = desc or node.description
                node.parent_id = parent_id
                name_lookup[name] = {"id": node.id, "depth": _get_depth(mapping, row)}
                imported += 1
                continue

        # Create new node
        try:
            node = _add_node(
                db,
                project_id=project_id,
                level=level,
                parent_id=parent_id,
                name=name,
                description=desc,
                external_ref=ext_ref or None,
                sort_order=imported + 1,
                import_batch_id=batch_id,
                is_dummy=bool(dummy_col) and _truthy(row.get(dummy_col, "")),
            )

            depth = _get_depth(mapping, row)
            name_lookup[name] = {"id": node.id, "depth": depth}
            if ext_ref:
                ref_lookup[ext_ref] = {"id": node.id}
            existing_names[dup_key] = node
            if ext_ref:
                existing_refs[ext_ref] = node

            imported += 1
        except Exception as e:
            errors.append(f"Row {row_num}: {str(e)}")

    return {"imported": imported, "skipped": skipped, "errors": errors}


_REFUSED = object()      # in place of a node id: the element could not be created


def _import_multi_column(db, df, project_id, level, batch_id, mapping, duplicate_strategy):
    """
    Multi-column strategy: each column represents a hierarchy level.
    E.g., Col A = "Strategic Pillar", Col B = "Objective", Col C = "Sub-objective"
    Rows with only Col A filled create L1 nodes, rows with A+B create L2 under A, etc.
    """
    level_cols = mapping.get("level_columns", [])
    desc_cols = mapping.get("level_description_columns", [])

    imported = 0
    skipped = 0
    errors = []

    # Track last seen node at each depth
    last_at_depth = {}  # depth (0,1,2...) → node_id
    existing = (
        db.query(ProjectNode)
        .filter(ProjectNode.project_id == project_id, ProjectNode.level == level)
        .all()
    )
    existing_names = {(n.name, n.parent_id): n for n in existing}

    for idx, row in df.iterrows():
        row_num = idx + 2

        # Find deepest non-empty column
        deepest = -1
        for d, col in enumerate(level_cols):
            val = str(row.get(col, "")).strip()
            if val:
                deepest = d

        if deepest < 0:
            continue

        # Process each filled level column up to deepest
        for d in range(deepest + 1):
            col = level_cols[d]
            name = str(row.get(col, "")).strip()
            if not name:
                continue

            desc = ""
            if d < len(desc_cols) and desc_cols[d]:
                desc = str(row.get(desc_cols[d], "")).strip()

            parent_id = last_at_depth.get(d - 1) if d > 0 else None
            if parent_id is _REFUSED:
                last_at_depth[d] = _REFUSED
                errors.append(f"Row {row_num}, Col {col}: '{name}' not imported, its parent was refused")
                continue

            dup_key = (name, parent_id)
            if dup_key in existing_names:
                node = existing_names[dup_key]
                last_at_depth[d] = node.id
                if duplicate_strategy == "update" and desc:
                    node.description = desc
                    imported += 1
                else:
                    skipped += 1
                continue

            try:
                node = _add_node(
                    db,
                    project_id=project_id,
                    level=level,
                    parent_id=parent_id,
                    name=name,
                    description=desc,
                    sort_order=imported + 1,
                    import_batch_id=batch_id,
                )

                last_at_depth[d] = node.id
                existing_names[dup_key] = node
                imported += 1
            except Exception as e:
                errors.append(f"Row {row_num}, Col {col}: {str(e)}")
                last_at_depth[d] = _REFUSED

    return {"imported": imported, "skipped": skipped, "errors": errors}


def _get_depth(mapping, row):
    """Helper to extract depth from a row based on strategy."""
    strategy = mapping.get("hierarchy_strategy", "flat")
    if strategy == "indent_column":
        lvl_col = mapping.get("level_column", "")
        try:
            return int(str(row.get(lvl_col, "1")).strip())
        except (ValueError, TypeError):
            return 1
    return 1


# ──────────────────────────────────────────────
# Rollback
# ──────────────────────────────────────────────

def rollback_import(db: Session, batch_id: int) -> dict:
    """
    Delete all nodes created by a specific import batch.
    Returns count of deleted nodes.
    """
    batch = db.get(ImportBatch, batch_id)
    if not batch or batch.status == "rolled_back":
        return {"deleted": 0, "error": "Batch not found or already rolled back"}

    # Delete nodes in reverse order (children first via sort_order desc)
    nodes = (
        db.query(ProjectNode)
        .filter(ProjectNode.import_batch_id == batch_id)
        .order_by(ProjectNode.id.desc())
        .all()
    )

    from packages.matrices.services.node_service import delete_node
    count = 0
    for node_id in [n.id for n in nodes]:        # with their matrix links; a child added since goes up one level
        delete_node(db, db.get(ProjectNode, node_id))
        count += 1

    batch.status = "rolled_back"
    batch.rolled_back_at = utcnow()
    db.flush()

    return {"deleted": count}
