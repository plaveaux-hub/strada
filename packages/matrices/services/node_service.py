"""
Project node service — CRUD for BT, CC, BP, RE items with hierarchy.

Extracted from api/routes/nodes.py (230 lines).
"""

from typing import Optional, List, Dict, Any

from sqlalchemy.orm import Session

from ..models import ProjectNode, LEVEL_LABELS


def list_nodes_tree(
    db: Session, project_id: int, level: str
) -> List[ProjectNode]:
    """
    Build a flat list from the hierarchical tree, annotated with _depth.
    Returns nodes in tree order (parent → children, depth-first).
    Orphans (broken parent ref) are included at root level.
    """
    all_nodes = (
        db.query(ProjectNode)
        .filter(ProjectNode.project_id == project_id, ProjectNode.level == level)
        .order_by(ProjectNode.sort_order, ProjectNode.id)
        .all()
    )

    children_map: Dict[Optional[int], List[ProjectNode]] = {}
    for n in all_nodes:
        children_map.setdefault(n.parent_id, []).append(n)

    result = []

    def walk(parent_id: Optional[int], depth: int):
        """Recursively yield all nodes in a tree, depth-first."""
        for node in children_map.get(parent_id, []):
            node._depth = depth
            result.append(node)
            walk(node.id, depth + 1)

    walk(None, 0)

    # Include orphans at root
    found_ids = {n.id for n in result}
    for n in all_nodes:
        if n.id not in found_ids:
            n._depth = 0
            result.append(n)

    return result


def add_node(
    db: Session,
    project_id: int,
    level: str,
    name: str,
    description: str = "",
    parent_id: Optional[int] = None,
) -> ProjectNode:
    """
    Add a new node at the end of the sort order.
    Returns the created node (flushed, not committed).
    """
    if level not in LEVEL_LABELS:
        raise ValueError(f"Invalid level: {level}")

    max_order = (
        db.query(ProjectNode.sort_order)
        .filter(ProjectNode.project_id == project_id, ProjectNode.level == level)
        .order_by(ProjectNode.sort_order.desc())
        .first()
    )
    next_order = (max_order[0] + 1) if max_order else 1

    node = ProjectNode(
        project_id=project_id,
        level=level,
        parent_id=parent_id,
        name=name.strip(),
        description=description.strip() if description else "",
        sort_order=next_order,
    )
    db.add(node)
    db.flush()
    return node


def delete_node(db: Session, node: ProjectNode) -> int:
    """
    Delete a node, reparenting its children to the node's parent.
    Returns number of reparented children.

    Done in SQL, through the live schema's foreign keys (core.cascade), not through the ORM:
      - the ORM backref "history" first set node_history.node_id to NULL, a NOT NULL column
        (IntegrityError on delete, 25 Nov 2026);
      - the loaded "children" backref of the deleted node overrode the reparenting at flush;
      - tables added later (RE plans, effects, actors, AI proposals, running costs...) are covered
        without listing them: a nullable reference is cleared, a NOT NULL one goes with the node.
    """
    from sqlalchemy import update
    from core.cascade import delete_rows
    from packages.matrices.services.structure_service import delete_node_edges

    node_id, project_id, new_parent = node.id, node.project_id, node.parent_id
    db.flush()
    reparented = db.execute(
        update(ProjectNode.__table__)
        .where(ProjectNode.__table__.c.parent_id == node_id)
        .values(parent_id=new_parent)
    ).rowcount or 0
    # its matrix links go with it (they were left orphaned before F-07)
    delete_node_edges(db, project_id, node_id)
    db.flush()
    db.expire_all()                   # no loaded ORM state may write back over the SQL below
    delete_rows(db, ProjectNode.__tablename__, [node_id])
    db.expire_all()
    return reparented


def update_node(
    db: Session,
    node: ProjectNode,
    name: str,
    description: str = "",
    parent_id: Optional[int] = None,
) -> str:
    """
    Update a node's fields. Prevents circular parent reference.
    Returns old name for audit trail.
    """
    old_name = node.name

    # Prevent circular reference
    if parent_id == node.id:
        parent_id = node.parent_id

    node.name = name.strip()
    node.description = description.strip() if description else ""
    node.parent_id = parent_id
    return old_name


def inline_edit(
    db: Session, node: ProjectNode, field: str, value: str
) -> bool:
    """
    Edit a single field via inline AJAX.
    Returns True if update was applied.
    """
    value = value.strip()
    if field == "name" and value:
        node.name = value
        return True
    elif field == "description":
        node.description = value
        return True
    return False


def validate_node(db: Session, node: ProjectNode) -> str:
    """Set node status to 'validated'. Returns old status."""
    old_status = node.status or "draft"
    node.status = "validated"
    return old_status


def unvalidate_node(db: Session, node: ProjectNode) -> None:
    """Reset node status back to 'draft'."""
    node.status = "draft"


def get_project_items(
    db: Session, project_id: int, level: str
) -> List[Dict[str, Any]]:
    """
    Get project nodes as simple dicts for matrix row/column rendering.
    """
    nodes = (
        db.query(ProjectNode)
        .filter(ProjectNode.project_id == project_id, ProjectNode.level == level)
        .order_by(ProjectNode.sort_order)
        .all()
    )
    return [
        {"id": str(n.id), "name": n.name, "type": "project_node", "parent": None, "dummy": bool(n.is_dummy)}
        for n in nodes
    ]
