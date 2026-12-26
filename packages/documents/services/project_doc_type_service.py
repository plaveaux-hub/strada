"""
packages/documents/services/project_doc_type_service.py

Manages per-project document type configuration.

Each project has its own copy of the document type catalog, seeded from the
global DocumentTypeCatalog on bootstrap. Projects can then activate/deactivate
types or add custom ones without affecting other projects.

Public API:
  bootstrap_project_types(db, project_id, tenant_id)  — seed from global catalog
  list_project_types(db, project_id, include_inactive) — active types for a project
  get_type_label_map(db, project_id)                   — {slug: label} dict
  update_project_type(db, project_id, type_id, **kw)  — edit label/origin/relevance
  toggle_project_type(db, project_id, type_id)        — flip is_active
  add_project_type(db, project_id, **kw)              — custom type
  delete_project_type(db, project_id, type_id)        — delete non-system custom types
"""

from sqlalchemy.orm import Session
import re

from core.models import ProjectDocumentType, DocumentTypeCatalog


def bootstrap_project_types(
    db: Session,
    *,
    project_id: int,
    tenant_id: str = "default",
    force: bool = False,
) -> int:
    """
    Seed project_document_types from the global catalog.

    Idempotent: skips rows that already exist (by slug).
    If force=True, re-inserts missing rows even if some already exist.

    Returns the number of rows inserted.
    """
    existing_slugs = {
        row.slug
        for row in db.query(ProjectDocumentType.slug)
        .filter(ProjectDocumentType.project_id == project_id)
        .all()
    }

    global_types = (
        db.query(DocumentTypeCatalog)
        .filter(
            DocumentTypeCatalog.tenant_id == tenant_id,
            DocumentTypeCatalog.is_active == 1,
        )
        .order_by(DocumentTypeCatalog.sort_order, DocumentTypeCatalog.label)
        .all()
    )

    inserted = 0
    for gt in global_types:
        if gt.slug in existing_slugs and not force:
            continue
        if gt.slug in existing_slugs:
            continue
        pdt = ProjectDocumentType(
            project_id=project_id,
            slug=gt.slug,
            label=gt.label,
            origin=gt.origin,
            relevance=gt.relevance,
            description=gt.description,
            sort_order=gt.sort_order,
            is_active=1,
            is_system=gt.is_system,
        )
        db.add(pdt)
        inserted += 1

    if inserted:
        db.flush()

    return inserted


def list_project_types(
    db: Session,
    *,
    project_id: int,
    include_inactive: bool = False,
):
    """Return ProjectDocumentType rows for a project, ordered by sort_order."""
    q = db.query(ProjectDocumentType).filter(
        ProjectDocumentType.project_id == project_id
    )
    if not include_inactive:
        q = q.filter(ProjectDocumentType.is_active == 1)
    return q.order_by(ProjectDocumentType.sort_order, ProjectDocumentType.label).all()


def get_type_label_map(db: Session, *, project_id: int) -> dict:
    """Return {slug: label} for all active project doc types."""
    rows = list_project_types(db, project_id=project_id)
    return {r.slug: r.label for r in rows}


def add_project_type(
    db: Session,
    *,
    project_id: int,
    label: str,
    slug: str = "",
    origin: str = "Internal",
    relevance: int = 2,
    description: str = "",
    sort_order: int = 500,
) -> dict:
    """Create a new custom type for this project."""
    label = label.strip()
    if not label:
        return {"error": "Label is required"}

    # Auto-generate slug
    if not slug:
        slug = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")

    # Uniqueness check within project
    existing = (
        db.query(ProjectDocumentType)
        .filter(
            ProjectDocumentType.project_id == project_id,
            ProjectDocumentType.slug == slug,
        )
        .first()
    )
    if existing:
        return {"error": f"Slug '{slug}' already exists in this project"}

    pdt = ProjectDocumentType(
        project_id=project_id,
        slug=slug,
        label=label,
        origin=origin,
        relevance=relevance,
        description=description,
        sort_order=sort_order,
        is_active=1,
        is_system=0,
    )
    db.add(pdt)
    db.flush()
    return {"created": _to_dict(pdt)}


def update_project_type(
    db: Session,
    *,
    project_id: int,
    type_id: int,
    label: str = None,
    origin: str = None,
    relevance: int = None,
    description: str = None,
    sort_order: int = None,
    is_active: bool = None,
) -> dict:
    """Update a project doc type. Returns {updated: dict, changes: dict} or {error: str}."""
    pdt = (
        db.query(ProjectDocumentType)
        .filter(
            ProjectDocumentType.id == type_id,
            ProjectDocumentType.project_id == project_id,
        )
        .first()
    )
    if not pdt:
        return {"error": "Type not found"}

    changes = {}
    if label is not None and label.strip() and label.strip() != pdt.label:
        changes["label"] = (pdt.label, label.strip())
        pdt.label = label.strip()
    if origin is not None and origin != pdt.origin:
        changes["origin"] = (pdt.origin, origin)
        pdt.origin = origin
    if relevance is not None and relevance != pdt.relevance:
        changes["relevance"] = (pdt.relevance, relevance)
        pdt.relevance = relevance
    if description is not None and description != (pdt.description or ""):
        changes["description"] = (pdt.description, description)
        pdt.description = description
    if sort_order is not None and sort_order != pdt.sort_order:
        changes["sort_order"] = (pdt.sort_order, sort_order)
        pdt.sort_order = sort_order
    if is_active is not None and bool(is_active) != bool(pdt.is_active):
        changes["is_active"] = (pdt.is_active, int(is_active))
        pdt.is_active = int(is_active)

    db.flush()
    return {"updated": _to_dict(pdt), "changes": changes}


def toggle_project_type(db: Session, *, project_id: int, type_id: int) -> dict:
    """Flip is_active for a project doc type."""
    pdt = (
        db.query(ProjectDocumentType)
        .filter(
            ProjectDocumentType.id == type_id,
            ProjectDocumentType.project_id == project_id,
        )
        .first()
    )
    if not pdt:
        return {"error": "Type not found"}
    pdt.is_active = 0 if pdt.is_active else 1
    db.flush()
    return {"slug": pdt.slug, "is_active": bool(pdt.is_active)}


def delete_project_type(db: Session, *, project_id: int, type_id: int) -> dict:
    """Delete a custom (non-system) project doc type."""
    pdt = (
        db.query(ProjectDocumentType)
        .filter(
            ProjectDocumentType.id == type_id,
            ProjectDocumentType.project_id == project_id,
        )
        .first()
    )
    if not pdt:
        return {"error": "Type not found"}
    if pdt.is_system:
        return {"error": "System types cannot be deleted — deactivate them instead"}
    slug = pdt.slug
    label = pdt.label
    db.delete(pdt)
    db.flush()
    return {"deleted": slug, "label": label}


def _to_dict(pdt: ProjectDocumentType) -> dict:
    return {
        "id": pdt.id,
        "project_id": pdt.project_id,
        "slug": pdt.slug,
        "label": pdt.label,
        "origin": pdt.origin,
        "relevance": pdt.relevance,
        "description": pdt.description or "",
        "sort_order": pdt.sort_order,
        "is_active": bool(pdt.is_active),
        "is_system": bool(pdt.is_system),
    }
