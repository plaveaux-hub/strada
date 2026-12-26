"""
stakeholder_crud_service — CRUD operations for the unified Stakeholder model (v0.23)
"""

from core.ai_json import safe_json_field
import logging
from typing import Optional

from sqlalchemy.orm import Session

from core.models import Stakeholder

logger = logging.getLogger("strada.stakeholders.crud")


def list_stakeholders(
    db: Session,
    *,
    project_id: int,
    source: Optional[str] = None,
    status: Optional[str] = "active",
    search: Optional[str] = None,
) -> list[Stakeholder]:
    """Return all active stakeholders for a project."""
    q = db.query(Stakeholder).filter(Stakeholder.project_id == project_id)
    if source:
        q = q.filter(Stakeholder.source == source)
    if status:
        q = q.filter(Stakeholder.status == status)
    if search:
        term = f"%{search.lower()}%"
        q = q.filter(
            Stakeholder.full_name.ilike(term) |
            Stakeholder.email.ilike(term) |
            Stakeholder.department.ilike(term)
        )
    return q.order_by(Stakeholder.sort_order, Stakeholder.full_name).all()


def get_stakeholder(db: Session, *, project_id: int, stakeholder_id: int) -> Optional[Stakeholder]:
    """Return a single Stakeholder by ID scoped to the project, or None."""
    return db.query(Stakeholder).filter(
        Stakeholder.id == stakeholder_id,
        Stakeholder.project_id == project_id,
    ).first()


def create_stakeholder(
    db: Session,
    *,
    project_id: int,
    full_name: str,
    job_title: Optional[str] = None,
    data_role: str = "Other",
    department: Optional[str] = None,
    parent_dept: Optional[str] = None,
    email: Optional[str] = None,
    phone: Optional[str] = None,
    linkedin_url: Optional[str] = None,
    notes: Optional[str] = None,
    source: str = "manual",
    created_by: Optional[int] = None,
) -> Stakeholder:
    """Create and persist a new Stakeholder. Returns the flushed ORM object."""
    sk = Stakeholder(
        project_id   = project_id,
        full_name    = full_name.strip()[:200],
        job_title    = (job_title or "").strip()[:200] or None,
        data_role    = (data_role or "Other").strip()[:100],
        department   = (department or "").strip()[:200] or None,
        parent_dept  = (parent_dept or "").strip()[:200] or None,
        email        = (email or "").strip()[:320] or None,
        phone        = (phone or "").strip()[:50] or None,
        linkedin_url = (linkedin_url or "").strip()[:500] or None,
        notes        = (notes or "").strip() or None,
        source       = source,
        confidence   = 1.0,
        status       = "active",
        created_by   = created_by,
    )
    db.add(sk)
    db.flush()
    return sk


def update_stakeholder(
    db: Session,
    *,
    project_id: int,
    stakeholder_id: int,
    **fields,
) -> Optional[Stakeholder]:
    """Update stakeholder fields from **fields kwargs. Returns updated object or None."""
    sk = get_stakeholder(db, project_id=project_id, stakeholder_id=stakeholder_id)
    if not sk:
        return None
    allowed = {
        "full_name", "job_title", "data_role", "department", "parent_dept",
        "org_unit_id", "email", "phone", "linkedin_url", "notes",
        "status", "sort_order",
    }
    for k, v in fields.items():
        if k in allowed:
            setattr(sk, k, v)
    db.flush()
    return sk


def delete_stakeholder(db: Session, *, project_id: int, stakeholder_id: int) -> bool:
    """Hard-delete a stakeholder. Returns True if deleted, False if not found."""
    sk = get_stakeholder(db, project_id=project_id, stakeholder_id=stakeholder_id)
    if not sk:
        return False
    from core.cascade import delete_object
    from core.models import ProjectNode
    from core.models.readiness import RiskAcceptance
    signed = db.query(RiskAcceptance.id).filter(RiskAcceptance.accepted_by_stakeholder_id == sk.id).count()
    if signed:          # the signature on an accepted risk is a record, never lost with a contact sheet
        raise ValueError(f"{sk.full_name} signed {signed} risk acceptance(s): deactivate this person instead")
    db.query(ProjectNode).filter(ProjectNode.carried_by_stakeholder_id == sk.id).update(
        {ProjectNode.carried_by_stakeholder_id: None}, synchronize_session=False)
    delete_object(db, sk)
    return True


def to_dict(sk: Stakeholder, include_raci: bool = False) -> dict:
    """Serialise a Stakeholder to a JSON-compatible dict."""
    org_path = None
    if sk.org_path:
        try:
            org_path = safe_json_field(sk.org_path, default=[], expect_type=list)
        except Exception:
            org_path = [sk.org_path]

    d = {
        "id":           sk.id,
        "project_id":   sk.project_id,
        "full_name":    sk.full_name,
        "job_title":    sk.job_title,
        "data_role":    sk.data_role,
        "department":   sk.department,
        "parent_dept":  sk.parent_dept,
        "org_unit_id":  sk.org_unit_id,
        "org_path":     org_path,
        "email":        sk.email,
        "phone":        sk.phone,
        "linkedin_url": sk.linkedin_url,
        "source":       sk.source,
        "external_id":  sk.external_id,
        "confidence":   sk.confidence,
        "status":       sk.status,
        "notes":        sk.notes,
        "sort_order":   sk.sort_order,
        "created_at":   sk.created_at.isoformat() if sk.created_at else None,
        "updated_at":   sk.updated_at.isoformat() if sk.updated_at else None,
    }
    if include_raci:
        d["raci"] = [
            {"dc_node_id": r.dc_node_id, "raci_value": r.raci_value}
            for r in (sk.raci_entries or [])
        ]
    return d
