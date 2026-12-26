from core.timeutil import utcnow
import logging
from typing import Optional

from fastapi import Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from core.auth import log_action
from core.database import get_db
from core.models import (
    CausalTree,
    CausalNode,
    CausalEdge,
    CAUSAL_NODE_TYPES,
)

logger = logging.getLogger("strada.decisions")

from api.routes.decisions._shared import (
    router,
    _auth, _require_case, _can_write,
    _serialize_tree, _serialize_node,
    _serialize_edge,
)


# ═══════════════════════════════════════════════════════════════════════════════
# Causal Tree
# ═══════════════════════════════════════════════════════════════════════════════

@router.get("/{project_id}/decisions/{case_id}/causal-tree")
def get_causal_tree(
    request: Request,
    project_id: int,
    case_id: int,
    version: Optional[int] = None,
    db: Session = Depends(get_db),
):
    """
    Return the causal tree for a case.

    By default returns the current version (is_current=True).
    Pass ?version=N to retrieve a specific historical version.
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Decision Case not found"}, status_code=404)

    q = db.query(CausalTree).filter(CausalTree.case_id == case_id)
    if version is not None:
        tree = q.filter(CausalTree.version == version).first()
    else:
        tree = q.filter(CausalTree.is_current == True).first()  # noqa: E712

    if not tree:
        return JSONResponse({"error": "Causal tree not found"}, status_code=404)

    return JSONResponse(_serialize_tree(tree))


@router.post("/{project_id}/decisions/{case_id}/causal-tree/nodes")
async def add_causal_node(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """
    Add a node to the current causal tree.

    Required body fields:
      node_type  (str) — one of CAUSAL_NODE_TYPES
      label      (str)

    Optional body fields:
      description       (str)
      is_root_cause     (bool, default false)
      ref_signal_id     (int)
      ref_tension_id    (int)
      ref_dc_anchor_id  (str)
      severity_estimate low | medium | high | critical
      analyst_note      (str)

    Adding a node marks the tree as no longer auto_generated.
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)

    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Decision Case not found"}, status_code=404)

    tree = db.query(CausalTree).filter(
        CausalTree.case_id == case_id, CausalTree.is_current == True  # noqa: E712
    ).first()
    if not tree:
        return JSONResponse({"error": "No current causal tree found"}, status_code=404)

    body = await request.json()
    node_type = (body.get("node_type") or "").strip()
    label     = (body.get("label")     or "").strip()

    if node_type not in CAUSAL_NODE_TYPES:
        return JSONResponse({"error": f"Invalid node_type '{node_type}'"}, status_code=400)
    if not label:
        return JSONResponse({"error": "label is required"}, status_code=400)

    is_root = bool(body.get("is_root_cause", False))

    # Enforce single root-cause node
    if is_root:
        existing_roots = [n for n in tree.nodes if n.is_root_cause]
        if existing_roots:
            return JSONResponse(
                {"error": "A root cause node already exists. Unset the existing one first."},
                status_code=409,
            )

    node = CausalNode(
        tree_id           = tree.id,
        node_type         = node_type,
        label             = label,
        description       = (body.get("description") or "").strip() or None,
        is_root_cause     = is_root,
        ref_signal_id     = body.get("ref_signal_id"),
        ref_tension_id    = body.get("ref_tension_id"),
        ref_dc_anchor_id  = body.get("ref_dc_anchor_id"),
        severity_estimate = body.get("severity_estimate"),
        analyst_note      = (body.get("analyst_note") or "").strip() or None,
        created_at        = utcnow(),
        updated_at        = utcnow(),
    )
    db.add(node)

    # Mark tree as analyst-edited
    tree.auto_generated = False
    case.updated_at     = utcnow()

    log_action(
        db, user, "created",
        f"Causal node '{label}' [{node_type}] added to Case #{case_id}",
        entity_type="causal_node", entity_id=None, project_id=project_id,
    )
    db.commit()
    db.refresh(node)
    return JSONResponse(_serialize_node(node), status_code=201)


@router.patch("/{project_id}/decisions/{case_id}/causal-tree/nodes/{node_id}")
async def update_causal_node(
    request: Request,
    project_id: int,
    case_id: int,
    node_id: int,
    db: Session = Depends(get_db),
):
    """Update a causal node. Editable: label, description, is_root_cause,
    severity_estimate, analyst_note, ref_* fields."""
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)

    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Decision Case not found"}, status_code=404)

    node = db.query(CausalNode).filter(CausalNode.id == node_id).first()
    if not node or node.tree.case_id != case_id:
        return JSONResponse({"error": "Node not found"}, status_code=404)

    body = await request.json()

    for field in ("label", "description", "analyst_note"):
        if field in body:
            setattr(node, field, (body[field] or "").strip() or None)

    for field in ("severity_estimate", "ref_signal_id", "ref_tension_id", "ref_dc_anchor_id"):
        if field in body:
            setattr(node, field, body[field] or None)

    if "is_root_cause" in body:
        new_root = bool(body["is_root_cause"])
        if new_root and not node.is_root_cause:
            existing_roots = [
                n for n in node.tree.nodes
                if n.is_root_cause and n.id != node_id
            ]
            if existing_roots:
                return JSONResponse(
                    {"error": "Another root cause node already exists."},
                    status_code=409,
                )
        node.is_root_cause = new_root

    node.updated_at      = utcnow()
    case.updated_at      = utcnow()
    node.tree.auto_generated = False

    log_action(
        db, user, "updated",
        f"Causal node #{node_id} updated in Case #{case_id}",
        entity_type="causal_node", entity_id=str(node_id), project_id=project_id,
    )
    db.commit()
    db.refresh(node)
    return JSONResponse(_serialize_node(node))


@router.delete("/{project_id}/decisions/{case_id}/causal-tree/nodes/{node_id}")
def delete_causal_node(
    request: Request,
    project_id: int,
    case_id: int,
    node_id: int,
    db: Session = Depends(get_db),
):
    """Delete a causal node and all its edges."""
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)

    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Decision Case not found"}, status_code=404)

    node = db.query(CausalNode).filter(CausalNode.id == node_id).first()
    if not node or node.tree.case_id != case_id:
        return JSONResponse({"error": "Node not found"}, status_code=404)

    # Delete all edges involving this node
    db.query(CausalEdge).filter(
        (CausalEdge.source_node_id == node_id) |
        (CausalEdge.target_node_id == node_id)
    ).delete(synchronize_session=False)

    from core.cascade import delete_object
    delete_object(db, node)
    case.updated_at = utcnow()

    log_action(
        db, user, "deleted",
        f"Causal node #{node_id} deleted from Case #{case_id}",
        entity_type="causal_node", entity_id=str(node_id), project_id=project_id,
    )
    db.commit()
    return JSONResponse({"id": node_id, "deleted": True})


@router.post("/{project_id}/decisions/{case_id}/causal-tree/edges")
async def add_causal_edge(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """
    Add a directed edge between two nodes in the current causal tree.

    Required body fields:
      source_node_id  (int)
      target_node_id  (int)

    Optional body fields:
      edge_type   causes | amplifies | constrains | correlates  (default: causes)
      weight      float 0.0–1.0
      label       (str)
      analyst_note (str)
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)

    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Decision Case not found"}, status_code=404)

    tree = db.query(CausalTree).filter(
        CausalTree.case_id == case_id, CausalTree.is_current == True  # noqa: E712
    ).first()
    if not tree:
        return JSONResponse({"error": "No current causal tree found"}, status_code=404)

    body = await request.json()
    source_id = body.get("source_node_id")
    target_id = body.get("target_node_id")

    if not source_id or not target_id:
        return JSONResponse({"error": "source_node_id and target_node_id are required"}, status_code=400)
    if source_id == target_id:
        return JSONResponse({"error": "Self-loops are not allowed"}, status_code=400)

    # Validate nodes belong to this tree
    src = db.query(CausalNode).filter(CausalNode.id == source_id, CausalNode.tree_id == tree.id).first()
    tgt = db.query(CausalNode).filter(CausalNode.id == target_id, CausalNode.tree_id == tree.id).first()
    if not src:
        return JSONResponse({"error": f"Source node #{source_id} not found in this tree"}, status_code=404)
    if not tgt:
        return JSONResponse({"error": f"Target node #{target_id} not found in this tree"}, status_code=404)

    # Duplicate edge guard
    existing = db.query(CausalEdge).filter(
        CausalEdge.tree_id        == tree.id,
        CausalEdge.source_node_id == source_id,
        CausalEdge.target_node_id == target_id,
    ).first()
    if existing:
        return JSONResponse(
            {"error": "An edge between these two nodes already exists", "edge_id": existing.id},
            status_code=409,
        )

    edge_type = body.get("edge_type", "causes")
    valid_edge_types = {"causes", "amplifies", "constrains", "correlates"}
    if edge_type not in valid_edge_types:
        return JSONResponse({"error": f"Invalid edge_type '{edge_type}'"}, status_code=400)

    weight = body.get("weight")
    if weight is not None:
        try:
            weight = float(weight)
            if not (0.0 <= weight <= 1.0):
                raise ValueError
        except (TypeError, ValueError):
            return JSONResponse({"error": "weight must be a float between 0.0 and 1.0"}, status_code=400)

    edge = CausalEdge(
        tree_id        = tree.id,
        source_node_id = source_id,
        target_node_id = target_id,
        edge_type      = edge_type,
        weight         = weight,
        label          = (body.get("label") or "").strip() or None,
        analyst_note   = (body.get("analyst_note") or "").strip() or None,
        created_at     = utcnow(),
    )
    db.add(edge)
    tree.auto_generated = False
    case.updated_at     = utcnow()

    log_action(
        db, user, "created",
        f"Causal edge {source_id}→{target_id} [{edge_type}] added to Case #{case_id}",
        entity_type="causal_edge", entity_id=None, project_id=project_id,
    )
    db.commit()
    db.refresh(edge)
    return JSONResponse(_serialize_edge(edge), status_code=201)


@router.delete("/{project_id}/decisions/{case_id}/causal-tree/edges/{edge_id}")
def delete_causal_edge(
    request: Request,
    project_id: int,
    case_id: int,
    edge_id: int,
    db: Session = Depends(get_db),
):
    """Delete a causal edge."""
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)

    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Decision Case not found"}, status_code=404)

    edge = db.query(CausalEdge).filter(CausalEdge.id == edge_id).first()
    if not edge or edge.tree.case_id != case_id:
        return JSONResponse({"error": "Edge not found"}, status_code=404)

    db.delete(edge)
    case.updated_at = utcnow()

    log_action(
        db, user, "deleted",
        f"Causal edge #{edge_id} deleted from Case #{case_id}",
        entity_type="causal_edge", entity_id=str(edge_id), project_id=project_id,
    )
    db.commit()
    return JSONResponse({"id": edge_id, "deleted": True})


@router.post("/{project_id}/decisions/{case_id}/causal-tree/snapshot")
async def snapshot_causal_tree(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """
    Save a named snapshot of the current causal tree and create a new
    editable version (bumped by 1) as the new current tree.

    Optional body fields:
      snapshot_label  (str) — human label for the frozen version
                              (e.g. "After initial review", "Pre-validation")

    The old version is frozen (is_current=False, snapshot_label set).
    The new version inherits all nodes and edges from the frozen one.
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)

    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Decision Case not found"}, status_code=404)

    current_tree = db.query(CausalTree).filter(
        CausalTree.case_id == case_id, CausalTree.is_current == True  # noqa: E712
    ).first()
    if not current_tree:
        return JSONResponse({"error": "No current causal tree found"}, status_code=404)

    body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    label = (body.get("snapshot_label") or f"Snapshot v{current_tree.version}").strip()

    # Freeze current tree
    current_tree.is_current     = False
    current_tree.snapshot_label = label
    db.flush()

    # New tree
    new_version = current_tree.version + 1
    new_tree = CausalTree(
        case_id        = case_id,
        version        = new_version,
        is_current     = True,
        auto_generated = False,
        root_cause_summary = current_tree.root_cause_summary,
        cascade_summary    = current_tree.cascade_summary,
        created_by     = user.id,
        created_at     = utcnow(),
    )
    db.add(new_tree)
    db.flush()

    # Clone nodes (preserve IDs map for edge cloning)
    node_id_map: dict[int, int] = {}
    for old_node in current_tree.nodes:
        new_node = CausalNode(
            tree_id           = new_tree.id,
            node_type         = old_node.node_type,
            label             = old_node.label,
            description       = old_node.description,
            is_root_cause     = old_node.is_root_cause,
            ref_signal_id     = old_node.ref_signal_id,
            ref_tension_id    = old_node.ref_tension_id,
            ref_dc_anchor_id  = old_node.ref_dc_anchor_id,
            severity_estimate = old_node.severity_estimate,
            analyst_note      = old_node.analyst_note,
            created_at        = utcnow(),
            updated_at        = utcnow(),
        )
        db.add(new_node)
        db.flush()
        node_id_map[old_node.id] = new_node.id

    # Clone edges using remapped node IDs
    for old_edge in current_tree.edges:
        new_src = node_id_map.get(old_edge.source_node_id)
        new_tgt = node_id_map.get(old_edge.target_node_id)
        if new_src and new_tgt:
            new_edge = CausalEdge(
                tree_id        = new_tree.id,
                source_node_id = new_src,
                target_node_id = new_tgt,
                edge_type      = old_edge.edge_type,
                weight         = old_edge.weight,
                label          = old_edge.label,
                analyst_note   = old_edge.analyst_note,
                created_at     = utcnow(),
            )
            db.add(new_edge)

    case.updated_at = utcnow()

    log_action(
        db, user, "created",
        f"Causal tree v{current_tree.version} frozen as '{label}'; v{new_version} created for Case #{case_id}",
        entity_type="causal_tree", entity_id=str(new_tree.id), project_id=project_id,
    )
    db.commit()
    db.refresh(new_tree)

    return JSONResponse({
        "frozen_version":  current_tree.version,
        "snapshot_label":  label,
        "new_version":     new_version,
        "new_tree_id":     new_tree.id,
    }, status_code=201)


