"""
Project ORM models — migration shim.

Re-exports from core.models during the monolith-to-modular migration.
"""

from core.models import (
    Project,
    ProjectNode,
    ProjectEdge,
    DOMActivation,
    DOMNode,
    ImportBatch,
    AuditLog,
    STRADA_LEVELS,
    ACTIVATION_DRIVERS,
    IMPACT_VALUES,
    COMMITMENT_LEVELS,
    FULFILLMENT_LEVELS,
)

MATRIX_DEFS = {
    "bt_cc": {"src": "business_target", "tgt": "critical_capability", "type": "IMP", "label": "BT→CC Impact"},
    "cc_bp": {"src": "critical_capability", "tgt": "business_process", "type": "ICT", "label": "CC→BP ICT"},
    "bp_dc": {"src": "business_process", "tgt": "dom_node", "type": "ICT", "label": "BP→DC ICT"},
    "dc_re": {"src": "dom_node", "tgt": "realization", "type": "IDF", "label": "DC→RE IDF"},
}

# Names re-exported by this package.
__all__ = [
    "Project",
    "ProjectNode",
    "ProjectEdge",
    "DOMActivation",
    "DOMNode",
    "ImportBatch",
    "AuditLog",
    "STRADA_LEVELS",
    "ACTIVATION_DRIVERS",
    "IMPACT_VALUES",
    "COMMITMENT_LEVELS",
    "FULFILLMENT_LEVELS",
]
