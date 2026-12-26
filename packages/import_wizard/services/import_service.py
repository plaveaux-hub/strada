"""
Import service — Excel/CSV import with column mapping, hierarchy, rollback.

Wraps core/importer.py functions into the standard service pattern.
Pure functions: Session in, data out. No HTTP concerns.
"""

from typing import Optional

import pandas as pd
from sqlalchemy.orm import Session

from core.models import ImportBatch, ProjectNode
from core.importer import (
    inspect_excel,
    execute_import as _execute_import,
    rollback_import as _rollback_import,
)


# ── Inspection ───────────────────────────────────

def inspect_file(filepath: str) -> dict:
    """
    Inspect an Excel/CSV file for the mapping wizard.
    Returns: {"sheets": {name: {columns, sample_rows, total_rows}}, "sheet_names": [...]}
    """
    return inspect_excel(filepath)


# ── Preview ──────────────────────────────────────

def preview_import(
    db: Session,
    *,
    project_id: int,
    level: str,
    filepath: str,
    sheet_name: str,
    mapping: dict,
) -> dict:
    """
    Preview what would be imported based on the mapping configuration.
    Returns: {"total_rows", "preview_nodes", "existing_count"}
    """
    try:
        df = pd.read_excel(filepath, sheet_name=sheet_name, dtype=str)
        df = df.fillna("")
    except Exception as e:
        return {"error": "Failed to read sheet — check file format and encoding"}

    strategy = mapping.get("hierarchy_strategy", "flat")
    name_col = mapping.get("name_column", "")
    desc_col = mapping.get("description_column", "")
    preview_nodes = []

    if strategy == "multi_column":
        level_cols = mapping.get("level_columns", [])
        for idx, row in df.head(30).iterrows():
            for d, col in enumerate(level_cols):
                name = str(row.get(col, "")).strip()
                if name:
                    preview_nodes.append({
                        "row": idx + 2,
                        "depth": d,
                        "name": name,
                        "description": "",
                    })
    else:
        for idx, row in df.head(30).iterrows():
            name = str(row.get(name_col, "")).strip()
            if not name:
                continue

            depth = 0
            if strategy == "indent_column":
                lvl_col = mapping.get("level_column", "")
                try:
                    depth = int(str(row.get(lvl_col, "1")).strip()) - 1
                except (ValueError, TypeError):
                    depth = 0
            elif strategy == "parent_ref_name":
                parent = str(row.get(mapping.get("parent_name_column", ""), "")).strip()
                depth = 1 if parent else 0
            elif strategy == "parent_ref_id":
                parent = str(row.get(mapping.get("parent_id_column", ""), "")).strip()
                depth = 1 if parent else 0

            desc = str(row.get(desc_col, "")).strip() if desc_col else ""
            preview_nodes.append({
                "row": idx + 2,
                "depth": depth,
                "name": name,
                "description": desc[:80] + ("..." if len(desc) > 80 else ""),
            })

    existing_count = (
        db.query(ProjectNode)
        .filter(ProjectNode.project_id == project_id, ProjectNode.level == level)
        .count()
    )

    return {
        "total_rows": len(df),
        "preview_nodes": preview_nodes,
        "existing_count": existing_count,
    }


# ── Execute ──────────────────────────────────────

def execute(
    db: Session,
    *,
    project_id: int,
    user_id: int,
    level: str,
    filepath: str,
    filename: str,
    sheet_name: str,
    mapping: dict,
    duplicate_strategy: str = "skip",
) -> dict:
    """
    Execute the import. Delegates to core.importer.execute_import().
    Returns: {"batch_id", "imported", "skipped", "errors"}
    """
    return _execute_import(
        db=db,
        project_id=project_id,
        user_id=user_id,
        level=level,
        filepath=filepath,
        filename=filename,
        sheet_name=sheet_name,
        mapping=mapping,
        duplicate_strategy=duplicate_strategy,
    )


# ── Rollback ─────────────────────────────────────

def rollback(db: Session, *, batch_id: int, project_id: int) -> dict:
    """
    Rollback an import batch. Verifies project ownership.
    Returns: {"deleted": int}
    """
    batch = db.get(ImportBatch, batch_id)
    if not batch or batch.project_id != project_id:
        return {"error": "Batch not found", "deleted": 0}
    return _rollback_import(db, batch_id)


# ── Queries ──────────────────────────────────────

def list_batches(
    db: Session,
    *,
    project_id: int,
    level: str = None,
) -> list:
    """List import batches for a project, optionally filtered by level."""
    q = db.query(ImportBatch).filter(ImportBatch.project_id == project_id)
    if level:
        q = q.filter(ImportBatch.level == level)
    return q.order_by(ImportBatch.created_at.desc()).all()


def get_batch(db: Session, *, batch_id: int, project_id: int) -> Optional[ImportBatch]:
    """Get a single batch, verifying project ownership."""
    batch = db.get(ImportBatch, batch_id)
    if batch and batch.project_id == project_id:
        return batch
    return None
