"""
Project cloning (versioning) service.

Deep copies a project with full ID remapping for nodes and edges.
"""

from sqlalchemy.orm import Session

from ..models import (
    Project, ProjectNode, ProjectEdge, DOMActivation,
)
from core.models import ProjectGlossaryDomain


def clone_project(
    db: Session,
    source: Project,
    *,
    new_name: str = "",
    new_version: str = "",
    owner_id: int = None,
) -> Project:
    """
    Deep-clone a project: metadata + activations + nodes + edges.
    Node IDs are remapped; edge source/target references updated accordingly.
    Returns the new project (flushed, not committed).
    """
    clone = Project(
        tenant_id=source.tenant_id,
        name=new_name or f"{source.name} (copy)",
        client=source.client,
        description=source.description,
        owner_id=owner_id or source.owner_id,
        version_label=new_version or f"from v{source.version_label or '?'}",
    )
    db.add(clone)
    db.flush()

    _clone_activations(db, source.id, clone.id)
    _clone_glossary_domains(db, source.id, clone.id)
    node_map = _clone_nodes(db, source.id, clone.id)
    _clone_edges(db, source.id, clone.id, node_map)

    return clone


def _clone_activations(db: Session, src_id: int, dst_id: int):
    """Clone DOM activations from source project to destination."""
    for act in db.query(DOMActivation).filter(DOMActivation.project_id == src_id).all():
        db.add(DOMActivation(
            project_id=dst_id,
            dom_node_id=act.dom_node_id,
            active=act.active,
            drill_down=act.drill_down,
            driver=act.driver,
        ))


def _clone_glossary_domains(db: Session, src_id: int, dst_id: int):
    """Clone glossary domain activations from source project to destination."""
    for pgd in db.query(ProjectGlossaryDomain).filter(ProjectGlossaryDomain.project_id == src_id).all():
        db.add(ProjectGlossaryDomain(
            project_id=dst_id,
            domain=pgd.domain,
            activated_by=pgd.activated_by,
        ))


def _clone_nodes(db: Session, src_id: int, dst_id: int) -> dict:
    """Clone nodes with ID remapping. Returns {old_id: new_id}."""
    node_map = {}
    nodes = (
        db.query(ProjectNode)
        .filter(ProjectNode.project_id == src_id)
        .order_by(ProjectNode.id)
        .all()
    )
    for node in nodes:
        new_node = ProjectNode(
            project_id=dst_id,
            level=node.level,
            name=node.name,
            description=node.description,
            current_level=node.current_level, current_note=node.current_note,
            target_level=node.target_level, target_note=node.target_note,
            sort_order=node.sort_order,
            parent_id=node_map.get(node.parent_id),
            external_ref=node.external_ref,
        )
        db.add(new_node)
        db.flush()
        node_map[node.id] = new_node.id
    return node_map


def _clone_edges(db: Session, src_id: int, dst_id: int, node_map: dict):
    """Clone edges, remapping project_node references via node_map."""
    for edge in db.query(ProjectEdge).filter(ProjectEdge.project_id == src_id).all():
        new_src = _remap_id(edge.source_type, edge.source_id, node_map)
        new_tgt = _remap_id(edge.target_type, edge.target_id, node_map)
        db.add(ProjectEdge(
            project_id=dst_id,
            source_type=edge.source_type,
            source_id=new_src,
            target_type=edge.target_type,
            target_id=new_tgt,
            matrix_type=edge.matrix_type,
            impact=edge.impact,
            impact_note=edge.impact_note,
            current_level=edge.current_level,
            current_note=edge.current_note,
            target_level=edge.target_level,
            target_note=edge.target_note,
            fulfillment=edge.fulfillment,
            fulfillment_note=edge.fulfillment_note,
        ))


def _remap_id(entity_type: str, entity_id: str, node_map: dict) -> str:
    """Remap a project_node ID through the node_map; pass through dom_node IDs."""
    if entity_type == "project_node":
        try:
            return str(node_map.get(int(entity_id), entity_id))
        except (ValueError, TypeError):
            return entity_id
    return entity_id
