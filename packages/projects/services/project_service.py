"""
Project CRUD and dashboard service.

All functions are pure: take a Session, return data. No HTTP concerns.
"""
from core.timeutil import utcnow

import logging
from typing import Optional, List, Dict, Any, Tuple

from sqlalchemy.orm import Session
from sqlalchemy import String, and_, cast, func

from ..models import (
    Project, ProjectNode, ProjectEdge, DOMActivation, DOMNode,
    STRADA_LEVELS, MATRIX_DEFS,
)


def create_project(
    db: Session,
    *,
    tenant_id: str,
    name: str,
    client: str = "",
    description: str = "",
    owner_id: int = None,
    version_label: str = "",
    activate_l2: bool = True,
) -> Project:
    """
    Create a new project with optional default L2 DOM activation.
    Returns the created project (flushed, not committed).
    """
    project = Project(
        tenant_id=tenant_id,
        name=name.strip(),
        client=client.strip() if client else "",
        description=description.strip() if description else "",
        owner_id=owner_id,
        version_label=version_label.strip() if version_label else "",
    )
    db.add(project)
    db.flush()

    if activate_l2:
        _activate_default_l2(db, project.id)

    # Bootstrap per-project document type catalog from global catalog
    try:
        from packages.documents.services.project_doc_type_service import bootstrap_project_types
        bootstrap_project_types(db, project_id=project.id, tenant_id=tenant_id)
    except Exception as _exc:
        logging.getLogger(__name__).debug("ignored: %s", _exc)  # Non-blocking — catalog table may not exist yet on first run

    return project


def _activate_default_l2(db: Session, project_id: int):
    """Activate all L2 DOM nodes for a new project (baseline, no drill-down)."""
    l2_nodes = db.query(DOMNode).filter(DOMNode.level == "l2_capability").all()
    for node in l2_nodes:
        db.add(DOMActivation(
            project_id=project_id,
            dom_node_id=node.id,
            active=True,
            drill_down=False,
            driver="baseline",
        ))


def get_project(
    db: Session, project_id: int, tenant_id: str = None
) -> Optional[Project]:
    """Get a project by ID, optionally filtered by tenant."""
    query = db.query(Project).filter(Project.id == project_id)
    if tenant_id:
        query = query.filter(Project.tenant_id == tenant_id)
    return query.first()


def list_projects(
    db: Session,
    tenant_id: str,
    *,
    include_archived: bool = False,
) -> Tuple[List[Project], List[Project]]:
    """
    List projects split into active and archived.
    Returns (active_projects, archived_projects).
    """
    base = db.query(Project).filter(Project.tenant_id == tenant_id)
    active = base.filter(Project.archived == False).order_by(Project.updated_at.desc()).all()
    archived = []
    if include_archived:
        archived = base.filter(Project.archived == True).order_by(Project.updated_at.desc()).all()
    return active, archived


def update_project(
    db: Session,
    project: Project,
    *,
    updates: Dict[str, Any],
) -> List[Tuple[str, Any, Any]]:
    """
    Update project fields. Returns list of (field, old_val, new_val) changes.
    Does NOT commit.
    """
    changes = []
    field_map = {
        "name": ("name", lambda v: v.strip()),
        "client": ("client", lambda v: v.strip() if v else ""),
        "description": ("description", lambda v: v.strip() if v else ""),
        "owner_id": ("owner_id", lambda v: int(v) if v else None),
        "version_label": ("version_label", lambda v: v.strip() if v else ""),
    }

    for key, (attr, transform) in field_map.items():
        if key in updates:
            new_val = transform(updates[key])
            old_val = getattr(project, attr)
            if old_val != new_val:
                changes.append((attr, old_val, new_val))
                setattr(project, attr, new_val)

    if changes:
        project.updated_at = utcnow()

    return changes


def detach_audit_log(conn, project_id: int, name: str = "") -> int:
    """Keep the audit entries of a project that is gone, without the link to it. Returns the number of entries.

    The database gives the id of the last deleted project to the next one: an entry that kept its project_id
    would show up in the journal of an unrelated project. The former project is named in the description.
    """
    from sqlalchemy import text
    label = f"[Deleted project #{project_id}{f' {name}' if name else ''}] "
    return conn.execute(text(
        "UPDATE audit_log SET description = :label || description, project_id = NULL, proposal_id = NULL, "
        "rollback_available = :no WHERE project_id = :pid"), {"label": label, "no": False, "pid": project_id}).rowcount


def delete_project(db: Session, project: Project, user=None) -> None:
    """Delete a project and every row that belongs to it, except its audit entries, which are detached.
    The deletion is logged for ``user`` in the same transaction.

    The tables are read from the model metadata (backup_service._Schema): every table with a
    project_id and every table hanging from one of them, children first — so a new model is
    covered without editing a list. The two hand-kept lists this replaces had drifted: plans,
    effects, actors, readiness, diagnosis and What-If rows were left behind (ISO 25010 audit,
    REC-08). Dialect-aware: foreign keys off on SQLite, deferred on PostgreSQL.
    """
    from sqlalchemy import text
    from migrations._dialect import is_sqlite as _is_sqlite
    from packages.core.services.backup_service import _Schema, _delete_project_data, delete_unmodelled_rows

    pid, name = project.id, project.name
    conn = db.connection()
    _sqlite = _is_sqlite(db.get_bind())
    if _sqlite:
        conn.execute(text("PRAGMA foreign_keys = OFF"))
    else:
        conn.execute(text("SET CONSTRAINTS ALL DEFERRED"))
    try:
        schema = _Schema(db, include_runtime=True)     # first: with a shared pool, reading the schema rolls back
        detach_audit_log(conn, pid, name)
        delete_unmodelled_rows(db, pid, schema, everything=True)
        _delete_project_data(db, pid, schema)
        conn.execute(text("DELETE FROM projects WHERE id = :pid"), {"pid": pid})
        if user is not None:
            from core.auth import log_action
            log_action(db, user, "deleted", f"Deleted project '{name}' and all data",
                       entity_type="project", entity_id=str(pid))
            db.flush()
        if _sqlite:
            conn.execute(text("PRAGMA foreign_keys = ON"))
        db.commit()
    except Exception:
        if _sqlite:
            conn.execute(text("PRAGMA foreign_keys = ON"))
        db.rollback()
        raise


def archive_project(db: Session, project: Project) -> bool:
    """Toggle archive status. Returns new archived state."""
    project.archived = not project.archived
    project.updated_at = utcnow()
    return project.archived


# ── Dashboard aggregation ──

def get_project_stats(db: Session, project_id: int) -> Dict[str, Any]:
    """
    Compute dashboard stats for a project.
    Returns counts per level, DOM activations, edge count, and matrix coverage.
    Uses a single GROUP BY query for level counts instead of one query per level.
    """
    # Single grouped query for all levels (replaces loop of 5 queries)
    level_rows = (
        db.query(ProjectNode.level, func.count(ProjectNode.id))
        .filter(ProjectNode.project_id == project_id)
        .group_by(ProjectNode.level)
        .all()
    )
    level_map = {lvl: cnt for lvl, cnt in level_rows}
    counts = {level: level_map.get(level, 0) for level in STRADA_LEVELS}

    dom_count = (
        db.query(DOMActivation)
        .filter(DOMActivation.project_id == project_id, DOMActivation.active == True)
        .count()
    )

    edge_count = (
        db.query(ProjectEdge)
        .filter(ProjectEdge.project_id == project_id)
        .count()
    )

    matrix_stats = _compute_matrix_coverage(db, project_id, counts, dom_count)

    return {
        "counts": counts,
        "dom_count": dom_count,
        "edge_count": edge_count,
        "matrix_stats": matrix_stats,
    }


def _compute_matrix_coverage(
    db: Session, project_id: int, counts: Dict[str, int], dom_count: int
) -> Dict[str, Dict]:
    """Compute matrix fill percentage for each of the 4 matrices."""
    def ends(side, kind):
        """The edge's end is a cell of this matrix: CC→BP and BP→DC share the type ICT."""
        end_type, end_id = getattr(ProjectEdge, f"{side}_type"), getattr(ProjectEdge, f"{side}_id")
        if kind == "dom_node":
            return end_type == "dom_node"
        ids = db.query(cast(ProjectNode.id, String)).filter(ProjectNode.project_id == project_id, ProjectNode.level == kind)
        return and_(end_type == "project_node", end_id.in_(ids))

    stats = {}
    for mkey, mdef in MATRIX_DEFS.items():
        src_count = dom_count if mdef["src"] == "dom_node" else counts.get(mdef["src"], 0)
        tgt_count = dom_count if mdef["tgt"] == "dom_node" else counts.get(mdef["tgt"], 0)
        total_cells = src_count * tgt_count
        scored = db.query(ProjectEdge).filter(
            ProjectEdge.project_id == project_id,
            ProjectEdge.matrix_type == mdef["type"], ends("source", mdef["src"]), ends("target", mdef["tgt"]),
        ).count()
        stats[mkey] = {
            "label": mdef["label"],
            "scored": scored,
            "total": total_cells,
            "pct": min(100, round(scored / total_cells * 100)) if total_cells > 0 else 0,
        }
    return stats


def get_project_list_stats(
    db: Session, project_ids: List[int]
) -> Dict[int, Dict[str, int]]:
    """Get light stats (node/edge/dom counts) for project list view.

    Uses grouped aggregation queries instead of per-project loops (N+1 fix).
    """
    if not project_ids:
        return {}

    # Single query per model, grouped by project_id
    node_rows = (
        db.query(ProjectNode.project_id, func.count(ProjectNode.id))
        .filter(ProjectNode.project_id.in_(project_ids))
        .group_by(ProjectNode.project_id)
        .all()
    )
    edge_rows = (
        db.query(ProjectEdge.project_id, func.count(ProjectEdge.id))
        .filter(ProjectEdge.project_id.in_(project_ids))
        .group_by(ProjectEdge.project_id)
        .all()
    )
    dom_rows = (
        db.query(DOMActivation.project_id, func.count(DOMActivation.id))
        .filter(DOMActivation.project_id.in_(project_ids), DOMActivation.active == True)
        .group_by(DOMActivation.project_id)
        .all()
    )

    node_map = {pid: cnt for pid, cnt in node_rows}
    edge_map = {pid: cnt for pid, cnt in edge_rows}
    dom_map  = {pid: cnt for pid, cnt in dom_rows}

    return {
        pid: {
            "nodes": node_map.get(pid, 0),
            "edges": edge_map.get(pid, 0),
            "dom":   dom_map.get(pid, 0),
        }
        for pid in project_ids
    }
