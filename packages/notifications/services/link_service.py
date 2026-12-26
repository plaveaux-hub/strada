"""link_service — the page a notification speaks of. One rule per object, whatever the screen that shows it."""
from __future__ import annotations

from typing import Optional

from sqlalchemy.orm import Session


def url_of(db: Session, n) -> Optional[str]:
    """The address to open for a ProjectNotification; None when it has none (an annotation opens its drawer)."""
    base, oid = f"/projects/{n.project_id}", str(n.object_id or "")
    if n.type == "annotation_mention":
        return None
    # rows written before 25 Dec 2026 announce a decision case as "dc_modified": the object says what it is
    if n.object_type == "decision_case" and oid.isdigit():
        return f"{base}/decisions/{oid}"
    if n.object_type == "analysis_run" and oid.isdigit():
        return f"{base}/documents/analysis/{oid}/review"
    if n.object_type == "reference_proposal" and oid.isdigit():
        return f"{base}/reference-proposals/{oid}"
    if n.object_type == "signal" and oid.isdigit():
        return _signal(db, n.project_id, int(oid)) or f"{base}/my-workspace"
    if n.object_type == "project_node" and oid.isdigit():
        return _node(db, n.project_id, int(oid))
    if n.type in ("dc_assigned", "dc_modified") and oid and not oid.isdigit():
        return f"{base}/dc-dashboard/{oid}"
    if n.type in ("signal_created", "ppsd_field_signal"):
        return f"{base}/my-workspace"
    return base


def _signal(db: Session, project_id: int, signal_id: int) -> Optional[str]:
    from core.models import Signal
    row = db.query(Signal.analysis_run_id).filter(Signal.id == signal_id, Signal.project_id == project_id).first()
    return f"/projects/{project_id}/documents/analysis/{row[0]}/review#sig-{signal_id}" if row and row[0] else None


def _node(db: Session, project_id: int, node_id: int) -> str:
    from core.models import ProjectNode
    row = db.query(ProjectNode.level).filter(ProjectNode.id == node_id, ProjectNode.project_id == project_id).first()
    return f"/projects/{project_id}/nodes/{row[0]}/{node_id}" if row else f"/projects/{project_id}"
