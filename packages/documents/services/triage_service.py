"""
Triage service — text extraction, AI classification, passage segmentation.

Wraps core.inference functions into clean service calls.
Pure functions: Session in, data out. No HTTP concerns.
"""

import os

from sqlalchemy.orm import Session

from core.models import ProjectDocument


def triage_document(
    db: Session,
    *,
    doc: ProjectDocument,
    file_path: str,
    api_key: str = None,
    cascade_results: bool = False,
) -> dict:
    """
    Run the full triage pipeline on a document:
    1. Extract text from file
    2. Classify via AI (if api_key provided)
    3. Segment into passages

    Returns: {"passages_created": int, "classification": dict|None, "error": str|None}
    """
    from core.inference import triage_document as _triage
    return _triage(db=db, doc=doc, filepath=file_path, api_key=api_key, cascade_results=cascade_results)


def reparse_document(
    db: Session,
    *,
    doc_id: int,
    project_id: int,
    upload_dir: str = None,
    api_key: str = None,
    cascade_results: bool = False,
) -> dict:
    """
    Re-parse a document (re-run triage pipeline).
    ``cascade_results`` confirms the deletion of results built on the old passages.
    Returns: {"passages_created": int, "error": str|None}
    """
    doc = db.get(ProjectDocument, doc_id)
    if not doc or doc.project_id != project_id:
        return {"error": "Document not found"}

    # Find stored file: the project's document folder (where uploads are stored), or {upload_dir}/{project_id}
    if upload_dir:
        store_dir = os.path.join(upload_dir, str(project_id))
    else:
        from core.models import Project, get_project_upload_dir
        store_dir = get_project_upload_dir(db, db.get(Project, project_id))
    file_path = os.path.join(store_dir, f"{doc.file_hash[:16]}_{doc.filename}")

    if not os.path.exists(file_path):
        doc.status = "error"
        doc.parse_error = "Source file not found on disk"
        db.flush()
        return {"error": "Source file not found"}

    try:
        result = triage_document(db, doc=doc, file_path=file_path, api_key=api_key, cascade_results=cascade_results)
        if not (result or {}).get("error"):
            from core import journal
            journal.record(db, project_id, "reparsed", document_id=doc.id, content_hash=doc.file_hash,
                           detail={"passages": (result or {}).get("passages_created")})
        db.flush()
        return result
    except Exception as e:
        from core.pipeline.classify_service import ReparseBlocked
        if isinstance(e, ReparseBlocked):       # results depend on the passages: leave the document untouched
            return {"error": str(e), "reparse_blocked": True, "dependents": e.dependents, "impact": e.impact}
        doc.status = "error"
        doc.parse_error = str(e)[:500]
        db.flush()
        return {"error": "Document processing failed — check file format"}


def get_api_key(db: Session) -> str:
    """Resolve Anthropic API key from environment or database setting."""
    from core.api_helpers import get_api_key as resolve
    return resolve(db)
