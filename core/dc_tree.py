"""
dc_tree.py — Shared DC Anchor hierarchy builder.  ORG-05 fix: native_label populated from DCMapping.

get_dc_anchor_tree() now includes native_label (DC Native = business label from DCMapping.ou_name)
alongside label (DOM canonical = DC Anchor). All toggle views use this to show real business names.
"""

from __future__ import annotations
import logging
from sqlalchemy.orm import Session

logger = logging.getLogger("strada.dc_tree")


def _build_native_label_map(db: Session, project_id: int) -> dict[str, str]:
    """Map dom_dc_id → business label (ou_name) from validated DCMappings."""
    from core.models import DCMapping
    try:
        mappings = (
            db.query(DCMapping)
            .filter(
                DCMapping.project_id == project_id,
                DCMapping.status.in_(["validated", "proposed"]),
                DCMapping.ou_name.isnot(None),
            )
            .order_by(DCMapping.status.desc(), DCMapping.created_at.asc())
            .all()
        )
        label_map: dict[str, str] = {}
        for m in mappings:
            if m.dom_dc_id and m.dom_dc_id not in label_map:
                label = m.ou_name.strip()
                if m.osu_name:
                    label = f"{label} — {m.osu_name.strip()}"
                label_map[m.dom_dc_id] = label
        return label_map
    except Exception as exc:
        logger.debug("Native label map build failed: %s", exc)
        return {}


def get_dc_anchor_tree(
    db: Session,
    *,
    project_id: int,
    active_only: bool = True,
) -> list[dict]:
    """
    Build the full DC anchor tree for a project.

    Each node includes:
      label        — DOM canonical EN label  (DC Anchor mode)
      native_label — Business label from DCMapping.ou_name  (DC Native mode)
                     Empty string when no mapping exists (fallback: show label)

    ORG-05: native_label is now populated from validated/proposed DCMappings so
    the DC Native toggle shows real business terminology instead of a generic badge.
    """
    from core.models import DOMNode, DOMActivation

    all_nodes: dict[str, DOMNode] = {
        n.id: n
        for n in db.query(DOMNode).order_by(DOMNode.sort_order).all()
    }

    activations: dict[str, bool] = {}
    if project_id:
        for act in db.query(DOMActivation).filter(
            DOMActivation.project_id == project_id
        ).all():
            activations[act.dom_node_id] = bool(act.active)

    native_labels = _build_native_label_map(db, project_id) if project_id else {}

    macros: list[dict] = []

    for node in sorted(all_nodes.values(), key=lambda n: n.sort_order or 0):
        if node.level != "macro_process":
            continue

        macro_dict: dict = {
            "id":         node.id,
            "label":      node.label_en.replace("Data ", "").upper() if node.label_en else node.id,
            "label_full": node.label_en or node.id,
            "native_label": native_labels.get(node.id, ""),
            "definition": node.definition_en or "",
            "l1s": [],
        }

        l1_nodes = sorted(
            [n for n in all_nodes.values()
             if n.parent_id == node.id and n.level == "l2_capability"],
            key=lambda n: n.sort_order or 0,
        )

        for l1 in l1_nodes:
            l1_active = activations.get(l1.id, False)
            l2_nodes = sorted(
                [n for n in all_nodes.values()
                 if n.parent_id == l1.id and n.level == "l3_sub_capability"],
                key=lambda n: n.sort_order or 0,
            )
            l2_list = []
            for l2 in l2_nodes:
                l2_active = activations.get(l2.id, False)
                l2_list.append({
                    "id":           l2.id,
                    "label":        l2.label_en or l2.id,
                    "native_label": native_labels.get(l2.id, ""),
                    "definition":   l2.definition_en or "",
                    "active":       l2_active,
                })

            if active_only and not l1_active and not l2_list:
                continue

            macro_dict["l1s"].append({
                "id":           l1.id,
                "label":        l1.label_en or l1.id,
                "native_label": native_labels.get(l1.id, ""),
                "definition":   l1.definition_en or "",
                "active":       l1_active,
                "l2s":          l2_list,
            })

        if active_only and not macro_dict["l1s"]:
            continue
        macros.append(macro_dict)

    return macros
