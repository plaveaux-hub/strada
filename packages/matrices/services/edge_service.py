"""
Edge (matrix cell) scoring service.

Handles single-cell scoring, batch scoring, and edge lookups.
"""

from typing import Dict, Optional, Any

from sqlalchemy.orm import Session

from ..models import ProjectEdge, MATRICES


def get_edge(
    db: Session,
    project_id: int,
    source_type: str,
    source_id: str,
    target_type: str,
    target_id: str,
) -> Optional[ProjectEdge]:
    """Find an existing edge by its unique composite key."""
    return (
        db.query(ProjectEdge)
        .filter(
            ProjectEdge.project_id == project_id,
            ProjectEdge.source_type == source_type,
            ProjectEdge.source_id == source_id,
            ProjectEdge.target_type == target_type,
            ProjectEdge.target_id == target_id,
        )
        .first()
    )


def get_edge_map(
    db: Session, project_id: int, matrix_type: str
) -> Dict[str, ProjectEdge]:
    """
    Load all edges for a matrix into a lookup dict.
    Key format: "source_type:source_id|target_type:target_id"
    """
    edges = (
        db.query(ProjectEdge)
        .filter(
            ProjectEdge.project_id == project_id,
            ProjectEdge.matrix_type == matrix_type,
        )
        .all()
    )
    return {
        f"{e.source_type}:{e.source_id}|{e.target_type}:{e.target_id}": e
        for e in edges
    }


def score_cell(
    db: Session,
    project_id: int,
    matrix_key: str,
    source_type: str,
    source_id: str,
    target_type: str,
    target_id: str,
    scores: Dict[str, Optional[str]],
) -> ProjectEdge:
    """
    Create or update a single matrix cell score.
    scores dict may contain: impact, impact_note, current_level, current_note,
    target_level, target_note, fulfillment, fulfillment_note.
    """
    matrix_def = MATRICES.get(matrix_key)
    if not matrix_def:
        raise ValueError(f"Unknown matrix key: {matrix_key}")

    edge = get_edge(db, project_id, source_type, source_id, target_type, target_id)

    if not edge:
        edge = ProjectEdge(
            project_id=project_id,
            source_type=source_type,
            source_id=source_id,
            target_type=target_type,
            target_id=target_id,
            matrix_type=matrix_def["matrix_type"],
        )
        db.add(edge)

    _apply_scores(edge, scores)
    return edge


def batch_score(
    db: Session,
    project_id: int,
    matrix_key: str,
    cells: Dict[str, Dict[str, Any]],
) -> int:
    """
    Batch save multiple matrix cells.
    cells: { "source_type:source_id|target_type:target_id": {scores...} }
    Returns count of cells processed.
    """
    matrix_def = MATRICES.get(matrix_key)
    if not matrix_def:
        raise ValueError(f"Unknown matrix key: {matrix_key}")

    count = 0
    for cell_key, scores in cells.items():
        parts = cell_key.split("|")
        if len(parts) != 2:
            continue
        src_type, src_id = parts[0].split(":", 1)
        tgt_type, tgt_id = parts[1].split(":", 1)

        edge = get_edge(db, project_id, src_type, src_id, tgt_type, tgt_id)

        if not edge:
            if not scores.get("impact"):
                continue  # skip empty cells
            edge = ProjectEdge(
                project_id=project_id,
                source_type=src_type,
                source_id=src_id,
                target_type=tgt_type,
                target_id=tgt_id,
                matrix_type=matrix_def["matrix_type"],
            )
            db.add(edge)

        _apply_scores(edge, scores)
        count += 1

    return count


def _apply_scores(edge: ProjectEdge, scores: Dict[str, Optional[str]]):
    """Apply score values to an edge, converting empty strings to None."""
    for field in (
        "impact", "impact_note", "current_level", "current_note",
        "target_level", "target_note", "fulfillment", "fulfillment_note",
    ):
        if field in scores:
            setattr(edge, field, scores[field] or None)
