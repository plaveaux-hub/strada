"""
DOM node hierarchy and activation service.

Handles the DOM taxonomy traversal for matrix column rendering
and capability activation management.
"""

from typing import Dict, List, Tuple

from sqlalchemy.orm import Session

from ..models import DOMNode, DOMActivation, MACRO_ORDER


def _load_all_dom_nodes(db: Session) -> Tuple[Dict, Dict, List]:
    """Load all DOMNodes in one query, return indexed structures.

    Returns (node_map, l3_by_l2, macros).
    v0.41 — shared helper for batch loading.
    """
    all_nodes = db.query(DOMNode).order_by(DOMNode.sort_order).all()
    node_map = {n.id: n for n in all_nodes}
    l2_by_macro: Dict = {}
    l3_by_l2: Dict = {}
    macros = []
    for n in all_nodes:
        if n.level == "macro_process":
            macros.append(n)
        elif n.level == "l2_capability" and n.parent_id:
            l2_by_macro.setdefault(n.parent_id, []).append(n)
        elif n.level == "l3_sub_capability" and n.parent_id:
            l3_by_l2.setdefault(n.parent_id, []).append(n)
    return node_map, l2_by_macro, l3_by_l2, macros


def get_dom_targets(db: Session, project_id: int) -> List[Dict]:
    """
    Get active DOM nodes for matrix columns, respecting drill-down settings.
    Returns flat list sorted by macro → L2 → L3 order.
    v0.41 — 2 queries for N activations (was N+1).
    """
    activations = (
        db.query(DOMActivation)
        .filter(DOMActivation.project_id == project_id, DOMActivation.active == True)
        .all()
    )

    act_node_ids = [a.dom_node_id for a in activations]
    if not act_node_ids:
        return []

    # Batch: load L2 nodes + their L3 children
    relevant = (
        db.query(DOMNode)
        .filter(
            (DOMNode.id.in_(act_node_ids)) |
            (DOMNode.parent_id.in_(act_node_ids))
        )
        .all()
    )
    node_map = {n.id: n for n in relevant}
    l3_by_parent: Dict = {}
    for n in relevant:
        if n.level == "l3_sub_capability" and n.parent_id:
            l3_by_parent.setdefault(n.parent_id, []).append(n)
    for v in l3_by_parent.values():
        v.sort(key=lambda n: n.sort_order or 0)

    targets = []
    for act in activations:
        node = node_map.get(act.dom_node_id)
        if not node or node.level != "l2_capability":
            continue

        macro_order = MACRO_ORDER.get(node.parent_id, 99)

        if act.drill_down:
            for l3 in l3_by_parent.get(node.id, []):
                targets.append({
                    "id": l3.id, "name": l3.label_en, "type": "dom_node",
                    "parent": node.label_en, "parent_id": node.id,
                    "level": "L3",
                    "sort_key": (macro_order, node.sort_order, l3.sort_order),
                    "macro": node.parent_id,
                })
        else:
            targets.append({
                "id": node.id, "name": node.label_en, "type": "dom_node",
                "parent": None, "parent_id": node.parent_id,
                "level": "L2",
                "sort_key": (macro_order, node.sort_order, 0),
                "macro": node.parent_id,
            })

    targets.sort(key=lambda t: t.get("sort_key", (99, 0, 0)))
    return targets


def get_dom_hierarchy(
    db: Session, project_id: int
) -> Tuple[List[Dict], List[Dict]]:
    """
    Build full collapsible DOM hierarchy for matrix header rendering.

    Returns:
        (hierarchy, flat_cols) where:
        - hierarchy: L1 macro → L2 → L3 tree structure
        - flat_cols: ordered flat list for matrix column rendering

    v0.41 — 2 queries (was N_macros × N_l2s + 1 queries).
    """
    activation_map = _load_activation_map(db, project_id)

    # Batch-load all taxonomy nodes
    _, l2_by_macro, l3_by_l2, macros = _load_all_dom_nodes(db)

    hierarchy = []
    flat_cols = []

    for macro in macros:
        l2_nodes = l2_by_macro.get(macro.id, [])
        if not l2_nodes:
            continue

        macro_entry = {
            "id": macro.id,
            "name": macro.label_en,
            "level": "L1",
            "order": MACRO_ORDER.get(macro.id, 99),
            "l2s": [],
        }

        for l2 in l2_nodes:
            l2_active = activation_map.get(l2.id, False)
            l3_nodes = l3_by_l2.get(l2.id, [])

            l2_entry = {
                "id": l2.id, "name": l2.label_en, "level": "L2",
                "order": l2.sort_order, "drill_down": False,
                "macro_id": macro.id, "active": l2_active,
                "l3s": [
                    {"id": l3.id, "name": l3.label_en, "level": "L3",
                     "type": "dom_node", "active": activation_map.get(l3.id, False)}
                    for l3 in l3_nodes
                ],
            }
            macro_entry["l2s"].append(l2_entry)

            flat_cols.append({
                "id": l2.id, "name": l2.label_en, "type": "dom_node",
                "level": "L2", "l2_id": l2.id, "l2_name": l2.label_en,
                "macro_id": macro.id, "macro_name": macro.label_en,
                "l3_count": len(l3_nodes), "active": l2_active,
            })
            for l3 in l3_nodes:
                flat_cols.append({
                    "id": l3.id, "name": l3.label_en, "type": "dom_node",
                    "level": "L3", "l2_id": l2.id, "l2_name": l2.label_en,
                    "macro_id": macro.id, "macro_name": macro.label_en,
                    "l3_count": 0, "active": activation_map.get(l3.id, False),
                })

        hierarchy.append(macro_entry)

    hierarchy.sort(key=lambda m: m["order"])
    return hierarchy, flat_cols


def batch_update_activations(
    db: Session, project_id: int, activations: Dict[str, bool]
) -> int:
    """
    Batch update DOM activation states from matrix header checkboxes.
    Returns count of changes.
    """
    count = 0
    for dom_node_id, is_active in activations.items():
        act = (
            db.query(DOMActivation)
            .filter(
                DOMActivation.project_id == project_id,
                DOMActivation.dom_node_id == dom_node_id,
            )
            .first()
        )
        if act:
            if act.active != is_active:
                act.active = is_active
                count += 1
        elif is_active:
            db.add(DOMActivation(
                project_id=project_id,
                dom_node_id=dom_node_id,
                active=True,
                drill_down=False,
                driver="matrix",
            ))
            count += 1
    return count


def _load_activation_map(db: Session, project_id: int) -> Dict[str, bool]:
    """Load all activation states for a project as {dom_node_id: active}."""
    activations = (
        db.query(DOMActivation)
        .filter(DOMActivation.project_id == project_id)
        .all()
    )
    return {a.dom_node_id: a.active for a in activations}
