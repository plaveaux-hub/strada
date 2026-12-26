"""
Document CRUD service — upload, metadata update, delete, list, detail.

Pure functions: Session in, data out. No HTTP concerns.
"""

import os
import hashlib
from typing import Optional

from sqlalchemy.orm import Session

from core.models import (
    ProjectDocument, DocumentPassage, EvidenceLink,
    DOCUMENT_TYPES,
)


# ── Queries ──────────────────────────────────────

def list_documents(
    db: Session,
    *,
    project_id: int,
) -> list:
    """List all documents for a project, newest first."""
    return (
        db.query(ProjectDocument)
        .filter(ProjectDocument.project_id == project_id)
        .order_by(ProjectDocument.uploaded_at.desc())
        .all()
    )


def get_document(db: Session, *, doc_id: int, project_id: int) -> Optional[ProjectDocument]:
    """Get a single document, verifying project ownership."""
    doc = db.get(ProjectDocument, doc_id)
    if doc and doc.project_id == project_id:
        return doc
    return None


def get_document_detail(db: Session, *, doc_id: int, project_id: int) -> Optional[dict]:
    """Get document with passages and evidence counts."""
    doc = get_document(db, doc_id=doc_id, project_id=project_id)
    if not doc:
        return None

    passages = (
        db.query(DocumentPassage)
        .filter(DocumentPassage.document_id == doc_id)
        .order_by(DocumentPassage.page_number, DocumentPassage.paragraph_index)
        .all()
    )

    return {
        "document": {
            "id": doc.id,
            "title": doc.title,
            "filename": doc.filename,
            "file_type": doc.file_type,
            "document_type": doc.document_type,
            "description": doc.description,
            "version_label": doc.version_label,
            "status": doc.status,
            "passage_count": doc.passage_count,
            "file_size": doc.file_size,
            "uploaded_at": doc.uploaded_at.isoformat() if doc.uploaded_at else None,
        },
        "passages": [
            {
                "id": p.id,
                "page_number": p.page_number,
                "section_title": p.section_title,
                "content": p.content[:300],
                "language": p.language,
                "evidence_count": len(p.evidence_links),
            }
            for p in passages
        ],
    }


def get_library_stats(db: Session, *, project_id: int) -> dict:
    """Compute library statistics for a project."""
    documents = list_documents(db, project_id=project_id)
    total_passages = sum(d.passage_count or 0 for d in documents)
    evidence_count = (
        db.query(EvidenceLink)
        .join(DocumentPassage)
        .join(ProjectDocument)
        .filter(ProjectDocument.project_id == project_id)
        .count()
    )
    return {
        "document_count": len(documents),
        "total_passages": total_passages,
        "evidence_count": evidence_count,
    }


# ── Mutations ────────────────────────────────────

def create_document(
    db: Session,
    *,
    project_id: int,
    uploaded_by: int,
    filename: str,
    content: bytes,
    title: str = "",
    document_type: str = "other",
    description: str = "",
    version_label: str = "",
    upload_dir: str = "",
) -> tuple:
    """
    Create a document record and save the file to disk: the project's document folder, or
    ``{upload_dir}/{project_id}`` when ``upload_dir`` is given. Returns (ProjectDocument, file_path, is_duplicate_hash).
    """
    file_hash = hashlib.sha256(content).hexdigest()
    ext = os.path.splitext(filename)[1].lower().lstrip(".")

    # Check hash-based duplicate
    existing = (
        db.query(ProjectDocument)
        .filter(
            ProjectDocument.project_id == project_id,
            ProjectDocument.file_hash == file_hash,
        )
        .first()
    )

    # Save file to disk
    safe_filename = os.path.basename(filename).replace("..", "").strip() or filename
    if upload_dir:
        store_dir = os.path.join(upload_dir, str(project_id))
        os.makedirs(store_dir, exist_ok=True)
    else:                                   # the project's document folder, where triage and re-parse look
        from core.models import Project, get_project_upload_dir
        store_dir = get_project_upload_dir(db, db.get(Project, project_id))
    file_path = os.path.join(store_dir, f"{file_hash[:16]}_{safe_filename}")
    with open(file_path, "wb") as f:
        f.write(content)

    doc = ProjectDocument(
        project_id=project_id,
        uploaded_by=uploaded_by,
        filename=safe_filename,
        file_type=ext,
        file_size=len(content),
        file_hash=file_hash,
        document_type=document_type if document_type in DOCUMENT_TYPES else "other",
        title=title or safe_filename,
        description=description,
        version_label=version_label,
        status="uploaded",
    )
    db.add(doc)
    db.flush()

    return doc, file_path, bool(existing)


def update_document(
    db: Session,
    *,
    doc_id: int,
    project_id: int,
    title: str = "",
    document_type: str = "other",
    description: str = "",
    version_label: str = "",
) -> Optional[dict]:
    """Update document metadata. Returns dict of changes."""
    doc = get_document(db, doc_id=doc_id, project_id=project_id)
    if not doc:
        return None

    changes = {}
    old_title = doc.title
    if title and title != doc.title:
        changes["title"] = {"old": doc.title, "new": title}
        doc.title = title
    if document_type != doc.document_type:
        changes["document_type"] = {"old": doc.document_type, "new": document_type}
        doc.document_type = document_type
    if description != (doc.description or ""):
        changes["description"] = {"old": doc.description, "new": description}
        doc.description = description
    if version_label != (doc.version_label or ""):
        changes["version_label"] = {"old": doc.version_label, "new": version_label}
        doc.version_label = version_label

    db.flush()
    return changes


def delete_document(db: Session, *, doc_id: int, project_id: int) -> Optional[str]:
    """Delete a document and all associated passages/evidence. Returns title of deleted doc."""
    doc = get_document(db, doc_id=doc_id, project_id=project_id)
    if not doc:
        return None
    title = doc.title
    from packages.documents.services import document_deletion_service
    document_deletion_service.delete_document(db, doc.id, doc.project_id)
    return title
