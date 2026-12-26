"""
Taxonomy service — DOM hierarchy browsing, activation management, section details.

Pure functions: Session in, data out. No HTTP concerns.
"""

from typing import Optional
from sqlalchemy.orm import Session

from core.models import DOMNode, DOMSection, DOMSectionItem, DOMActivation


# ── Hierarchy Browsing ───────────────────────────

def get_taxonomy_tree(db: Session) -> list:
    """
    Build the full DOM taxonomy table: L0 (macro) → L1 (l2_capability) → L2 (l3_sub_capability).
    Returns list of row dicts for table rendering.
    v0.41 — 1 query (was N_macros × N_l2s + 1 queries).
    """
    # Load all DOMNodes in one query
    all_nodes = db.query(DOMNode).order_by(DOMNode.sort_order).all()
    macros = [n for n in all_nodes if n.level == "macro_process"]
    l2_by_macro: dict = {}
    l3_by_l2: dict = {}
    for n in all_nodes:
        if n.level == "l2_capability" and n.parent_id:
            l2_by_macro.setdefault(n.parent_id, []).append(n)
        elif n.level == "l3_sub_capability" and n.parent_id:
            l3_by_l2.setdefault(n.parent_id, []).append(n)

    rows = []
    for macro in macros:
        macro_name = macro.label_en.replace("Data ", "").upper()
        for l2 in l2_by_macro.get(macro.id, []):
            l3s = l3_by_l2.get(l2.id, [])
            rows.append({
                "type": "L1",
                "macro": macro_name,
                "macro_id": macro.id,
                "l1_name": l2.label_en,
                "l1_id": l2.id,
                "definition": l2.definition_en or "",
                "node_id": l2.id,
                "l3_count": len(l3s),
                "is_first_l1_in_macro": (l2 == l2_by_macro.get(macro.id, [l2])[0]),
            })
            for l3 in l3s:
                rows.append({
                    "type": "L2",
                    "macro": "",
                    "macro_id": macro.id,
                    "l1_name": "",
                    "l1_id": l2.id,
                    "l2_name": l3.label_en,
                    "l2_id": l3.id,
                    "definition": l3.definition_en or "",
                    "node_id": l3.id,
                    "l3_count": 0,
                    "is_first_l1_in_macro": False,
                })
    return rows


def get_project_capabilities(db: Session, *, project_id: int) -> list:
    """
    Build the capabilities table for a project with activation status.
    Returns list of row dicts with 'active' field.
    v0.41 — 2 queries (was N_macros × N_l2s + 1 queries).
    """
    activations = {
        a.dom_node_id: a
        for a in db.query(DOMActivation).filter(DOMActivation.project_id == project_id).all()
    }

    # Batch-load all taxonomy nodes
    all_nodes = db.query(DOMNode).order_by(DOMNode.sort_order).all()
    macros_pc = [n for n in all_nodes if n.level == "macro_process"]
    l2_by_macro_pc: dict = {}
    l3_by_l2_pc: dict = {}
    for n in all_nodes:
        if n.level == "l2_capability" and n.parent_id:
            l2_by_macro_pc.setdefault(n.parent_id, []).append(n)
        elif n.level == "l3_sub_capability" and n.parent_id:
            l3_by_l2_pc.setdefault(n.parent_id, []).append(n)

    rows = []
    for macro in macros_pc:
        macro_name = macro.label_en.replace("Data ", "").upper()
        l2s = l2_by_macro_pc.get(macro.id, [])

        for l2 in l2s:
            act_l2 = activations.get(l2.id)
            is_active = act_l2 and act_l2.active if act_l2 else False
            drill_down = act_l2.drill_down if act_l2 else False
            l3s = l3_by_l2_pc.get(l2.id, [])

            rows.append({
                "type": "L1",
                "macro": macro_name,
                "macro_id": macro.id,
                "l1_name": l2.label_en,
                "l1_id": l2.id,
                "definition": l2.definition_en or "",
                "node_id": l2.id,
                "active": is_active,
                "drill_down": drill_down,
                "l3_count": len(l3s),
                "is_first_l1_in_macro": (l2 == l2_by_macro_pc.get(macro.id, [l2])[0]),
            })

            for l3 in l3s:
                act_l3 = activations.get(l3.id)
                is_l3_active = act_l3 and act_l3.active if act_l3 else False
                rows.append({
                    "type": "L2",
                    "macro": "",
                    "macro_id": macro.id,
                    "l1_name": "",
                    "l1_id": l2.id,
                    "l2_name": l3.label_en,
                    "l2_id": l3.id,
                    "definition": l3.definition_en or "",
                    "node_id": l3.id,
                    "active": is_l3_active,
                    "l3_count": 0,
                    "is_first_l1_in_macro": False,
                })
    return rows


# ── Activation Management ────────────────────────

def toggle_activation(
    db: Session,
    *,
    project_id: int,
    dom_node_id: str,
    active: bool = None,
) -> dict:
    """
    Toggle or set a capability activation.
    If active is None, toggles. If bool, sets explicitly.
    Returns {"node_id", "active", "label"}.
    """
    activation = (
        db.query(DOMActivation)
        .filter(DOMActivation.project_id == project_id, DOMActivation.dom_node_id == dom_node_id)
        .first()
    )

    if activation:
        activation.active = (not activation.active) if active is None else active
    else:
        new_active = True if active is None else active
        activation = DOMActivation(
            project_id=project_id,
            dom_node_id=dom_node_id,
            active=new_active,
            driver="baseline",
        )
        db.add(activation)

    node = db.get(DOMNode, dom_node_id)
    label = node.label_en if node else dom_node_id

    db.flush()
    return {
        "node_id": dom_node_id,
        "active": activation.active,
        "label": label,
    }


def toggle_drilldown(
    db: Session,
    *,
    project_id: int,
    dom_node_id: str,
    driver: str = "baseline",
    driver_note: str = "",
) -> dict:
    """Toggle L3 drill-down for a capability."""
    activation = (
        db.query(DOMActivation)
        .filter(DOMActivation.project_id == project_id, DOMActivation.dom_node_id == dom_node_id)
        .first()
    )

    if not activation:
        return {"error": "Activation not found"}

    activation.drill_down = not activation.drill_down
    if activation.drill_down:
        activation.driver = driver
        activation.driver_note = driver_note

    node = db.get(DOMNode, dom_node_id)
    label = node.label_en if node else dom_node_id

    db.flush()
    return {
        "node_id": dom_node_id,
        "drill_down": activation.drill_down,
        "label": label,
    }


# ── Section Detail ───────────────────────────────

def get_node_sections(db: Session, *, node_id: str) -> Optional[dict]:
    """
    Get the 15-section detail card for a DOM node.
    Used by the info modal across all views.
    """
    node = db.get(DOMNode, node_id)
    if not node:
        return None

    parent = db.get(DOMNode, node.parent_id) if node.parent_id else None
    macro = None
    if parent and parent.parent_id:
        macro = db.get(DOMNode, parent.parent_id)
    elif parent and parent.level == "macro_process":
        macro = parent

    sections = (
        db.query(DOMSection)
        .filter(DOMSection.dom_node_id == node_id)
        .order_by(DOMSection.section_number)
        .all()
    )

    sections_data = []
    for sec in sections:
        items = (
            db.query(DOMSectionItem)
            .filter(DOMSectionItem.section_id == sec.id)
            .order_by(DOMSectionItem.item_order)
            .all()
        )
        items_data = []
        for item in items:
            item_dict = {"order": item.item_order, "text": item.item_text}
            if item.tool_category:
                item_dict["tool_category"] = item.tool_category
            if item.tool_example:
                item_dict["tool_example"] = item.tool_example
            if item.kpi_target:
                item_dict["kpi_target"] = item.kpi_target
            if item.related_dimension:
                item_dict["dimension"] = item.related_dimension
            if item.ref_stakeholder:
                item_dict["ref_stakeholder"] = item.ref_stakeholder
            if item.ref_capability:
                item_dict["ref_capability"] = item.ref_capability
            items_data.append(item_dict)

        sections_data.append({
            "number": sec.section_number,
            "label": sec.section_label,
            "category": sec.section_category,
            "dimension": sec.primary_dimension,
            "items": items_data,
        })

    return {
        "node": {
            "id": node.id,
            "level": node.level,
            "label_en": node.label_en,
            "definition_en": node.definition_en,
            "primary_focus": node.primary_focus,
            "book_chapter": node.book_chapter,
        },
        "parent": {"id": parent.id, "label_en": parent.label_en} if parent else None,
        "macro": {"id": macro.id, "label_en": macro.label_en} if macro else None,
        "sections": sections_data,
    }


# ── Statistics ───────────────────────────────────

def get_taxonomy_stats(db: Session) -> dict:
    """Get taxonomy node counts by level."""
    macros = db.query(DOMNode).filter(DOMNode.level == "macro_process").count()
    l2 = db.query(DOMNode).filter(DOMNode.level == "l2_capability").count()
    l3 = db.query(DOMNode).filter(DOMNode.level == "l3_sub_capability").count()
    return {"macro_processes": macros, "l2_capabilities": l2, "l3_sub_capabilities": l3, "total": macros + l2 + l3}


def get_activation_stats(db: Session, *, project_id: int) -> dict:
    """Get activation counts for a project."""
    total = db.query(DOMActivation).filter(DOMActivation.project_id == project_id).count()
    active = db.query(DOMActivation).filter(
        DOMActivation.project_id == project_id, DOMActivation.active == True
    ).count()
    return {"total_activations": total, "active": active, "inactive": total - active}
