"""
Document Type Catalog service — CRUD for managed document categories.

Pure functions: Session in, data out. No HTTP concerns.

The catalog is global (not per-project): all projects in a tenant share
the same document type definitions.  System types (is_system=True) are
seeded by migration m011 and can be edited or deactivated but not deleted.
"""
from core.timeutil import utcnow

from typing import Optional

from sqlalchemy.orm import Session
from sqlalchemy import func

from core.models import DocumentTypeCatalog, DOCUMENT_TYPE_ORIGINS


# ── Helpers ──────────────────────────────────────────────────────────────────

def _to_dict(dt: DocumentTypeCatalog) -> dict:
    return {
        "id":          dt.id,
        "slug":        dt.slug,
        "label":       dt.label,
        "origin":      dt.origin,
        "relevance":   dt.relevance,
        "description": dt.description,
        "sort_order":  dt.sort_order,
        "is_active":   bool(dt.is_active),
        "is_system":   bool(dt.is_system),
        "created_at":  dt.created_at.isoformat() if dt.created_at else None,
        "updated_at":  dt.updated_at.isoformat() if dt.updated_at else None,
    }


def _slugify(text: str) -> str:
    """Convert a label to a safe slug."""
    import re
    s = text.lower().strip()
    s = re.sub(r"[^\w\s-]", "", s)
    s = re.sub(r"[\s-]+", "_", s)
    return s[:80]


# ── Queries ──────────────────────────────────────────────────────────────────

def list_types(
    db: Session,
    *,
    tenant_id: str = "default",
    include_inactive: bool = False,
) -> list:
    """Return all document types ordered by sort_order, then label."""
    q = (
        db.query(DocumentTypeCatalog)
        .filter(DocumentTypeCatalog.tenant_id == tenant_id)
    )
    if not include_inactive:
        q = q.filter(DocumentTypeCatalog.is_active == 1)
    return q.order_by(DocumentTypeCatalog.sort_order, DocumentTypeCatalog.label).all()


def list_types_as_dicts(
    db: Session,
    *,
    tenant_id: str = "default",
    include_inactive: bool = False,
) -> list:
    """Return all document types as serialised dicts."""
    return [_to_dict(dt) for dt in list_types(db, tenant_id=tenant_id, include_inactive=include_inactive)]


def get_type(db: Session, *, type_id: int, tenant_id: str = "default") -> Optional[DocumentTypeCatalog]:
    """Return a DocumentType ORM object by ID, or None."""
    return (
        db.query(DocumentTypeCatalog)
        .filter(DocumentTypeCatalog.id == type_id, DocumentTypeCatalog.tenant_id == tenant_id)
        .first()
    )


def get_type_by_slug(db: Session, *, slug: str, tenant_id: str = "default") -> Optional[DocumentTypeCatalog]:
    """Return a DocumentType ORM object by slug, or None."""
    return (
        db.query(DocumentTypeCatalog)
        .filter(DocumentTypeCatalog.slug == slug, DocumentTypeCatalog.tenant_id == tenant_id)
        .first()
    )


def get_slug_label_map(db: Session, *, tenant_id: str = "default") -> dict:
    """Return {slug: label} for all active types — useful in templates."""
    rows = list_types(db, tenant_id=tenant_id)
    return {r.slug: r.label for r in rows}


# ── Mutations ─────────────────────────────────────────────────────────────────

def create_type(
    db: Session,
    *,
    tenant_id: str = "default",
    label: str,
    slug: str = "",
    origin: str = "Internal",
    relevance: int = 2,
    description: str = "",
    sort_order: Optional[int] = None,
) -> dict:
    """Create a new custom document type. Returns dict or error."""
    label = label.strip()
    if not label:
        return {"error": "Label is required"}
    if len(label) > 200:
        return {"error": "Label must be 200 characters or less"}

    # Auto-generate slug if not provided
    final_slug = _slugify(slug) if slug else _slugify(label)
    if not final_slug:
        return {"error": "Could not generate a valid slug"}

    # Check uniqueness
    existing = get_type_by_slug(db, slug=final_slug, tenant_id=tenant_id)
    if existing:
        return {"error": f"A document type with slug '{final_slug}' already exists"}

    if origin not in DOCUMENT_TYPE_ORIGINS:
        origin = "Internal"
    relevance = max(1, min(3, int(relevance)))

    # Default sort_order: after last item
    if sort_order is None:
        max_order = db.query(func.max(DocumentTypeCatalog.sort_order)).filter(
            DocumentTypeCatalog.tenant_id == tenant_id
        ).scalar() or 0
        sort_order = max_order + 10

    dt = DocumentTypeCatalog(
        tenant_id=tenant_id,
        slug=final_slug,
        label=label,
        origin=origin,
        relevance=relevance,
        description=description.strip() or None,
        sort_order=sort_order,
        is_active=1,
        is_system=0,
    )
    db.add(dt)
    db.flush()
    return {"created": _to_dict(dt)}


def update_type(
    db: Session,
    *,
    type_id: int,
    tenant_id: str = "default",
    label: str = "",
    origin: str = "",
    relevance: Optional[int] = None,
    description: str = "",
    sort_order: Optional[int] = None,
    is_active: Optional[bool] = None,
) -> dict:
    """Update a document type. Slug is immutable. Returns dict of changes or error."""
    dt = get_type(db, type_id=type_id, tenant_id=tenant_id)
    if not dt:
        return {"error": "Document type not found"}

    changes = {}

    if label:
        label = label.strip()
        if len(label) > 200:
            return {"error": "Label must be 200 characters or less"}
        if label != dt.label:
            changes["label"] = {"old": dt.label, "new": label}
            dt.label = label

    if origin and origin in DOCUMENT_TYPE_ORIGINS and origin != dt.origin:
        changes["origin"] = {"old": dt.origin, "new": origin}
        dt.origin = origin

    if relevance is not None:
        relevance = max(1, min(3, int(relevance)))
        if relevance != dt.relevance:
            changes["relevance"] = {"old": dt.relevance, "new": relevance}
            dt.relevance = relevance

    new_desc = description.strip() or None
    if new_desc != dt.description:
        changes["description"] = {"old": dt.description, "new": new_desc}
        dt.description = new_desc

    if sort_order is not None and sort_order != dt.sort_order:
        changes["sort_order"] = {"old": dt.sort_order, "new": sort_order}
        dt.sort_order = sort_order

    if is_active is not None and bool(is_active) != bool(dt.is_active):
        changes["is_active"] = {"old": bool(dt.is_active), "new": is_active}
        dt.is_active = 1 if is_active else 0

    if changes:
        dt.updated_at = utcnow()
        db.flush()

    return {"updated": _to_dict(dt), "changes": changes}


def delete_type(
    db: Session,
    *,
    type_id: int,
    tenant_id: str = "default",
) -> dict:
    """
    Delete a custom document type.
    System types (is_system=True) cannot be deleted — only deactivated.
    Documents using this type are reassigned to 'other' if the type is removed.
    """
    dt = get_type(db, type_id=type_id, tenant_id=tenant_id)
    if not dt:
        return {"error": "Document type not found"}
    if dt.is_system:
        return {"error": "System document types cannot be deleted. Use deactivate instead."}

    slug = dt.slug
    label = dt.label

    # Reassign documents using this type to strategic_document (generic fallback)
    from core.models import ProjectDocument
    db.query(ProjectDocument).filter(
        ProjectDocument.document_type == slug
    ).update({"document_type": "strategic_document"}, synchronize_session=False)

    db.delete(dt)
    db.flush()
    return {"deleted": slug, "label": label}


def reorder_types(
    db: Session,
    *,
    tenant_id: str = "default",
    ordered_ids: list,
) -> dict:
    """
    Bulk-reorder types by providing an ordered list of IDs.
    Assigns sort_order = index * 10.
    """
    for i, type_id in enumerate(ordered_ids):
        dt = get_type(db, type_id=type_id, tenant_id=tenant_id)
        if dt:
            dt.sort_order = i * 10
    db.flush()
    return {"reordered": len(ordered_ids)}
