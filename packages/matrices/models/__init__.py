"""
Matrix ORM models and scoring constants — migration shim.
"""

from core.models import (
    Project, ProjectNode, ProjectEdge,
    DOMNode, DOMActivation,
    STRADA_LEVELS, IMPACT_VALUES, COMMITMENT_LEVELS, FULFILLMENT_LEVELS,
)

# Matrix definitions: the 4 scoring matrices in STRADA
MATRICES = {
    "bt_cc": {
        "label": "Business Targets → Critical Capabilities",
        "source_level": "business_target",
        "target_level": "critical_capability",
        "matrix_type": "IMP",
        "fields": ["impact", "current_level", "target_level"],
    },
    "cc_bp": {
        "label": "Critical Capabilities → Business Processes",
        "source_level": "critical_capability",
        "target_level": "business_process",
        "matrix_type": "ICT",
        "fields": ["impact", "current_level", "target_level"],
    },
    "bp_dc": {
        "label": "Business Processes → Data Capabilities",
        "source_level": "business_process",
        "target_level": "dom_node",
        "matrix_type": "ICT",
        "fields": ["impact", "current_level", "target_level"],
    },
    "dc_re": {
        "label": "Data Capabilities → Realizations",
        "source_level": "dom_node",
        "target_level": "realization",
        "matrix_type": "IDF",
        "fields": ["impact", "fulfillment"],
    },
}

# Scoring option tuples: (value, label, numeric_weight)
IMPACT_OPTIONS = [
    ("critical", "Critical", 5),
    ("highly_significant", "Highly Significant", 4),
    ("significant", "Significant", 3),
    ("some_value", "Some Value", 2),
    ("no_value", "No Value", 1),
]

from core.constants import COMMITMENT_OPTIONS, FULFILLMENT_OPTIONS, LEVEL_LABELS, LEVEL_SINGULAR

# DOM macro process ordering
MACRO_ORDER = {"L0.GOVERN": 1, "L0.MANAGE": 2, "L0.BUILD": 3, "L0.RUN": 4}

# Names re-exported by this package.
__all__ = [
    "Project",
    "ProjectNode",
    "ProjectEdge",
    "DOMNode",
    "DOMActivation",
    "STRADA_LEVELS",
    "IMPACT_VALUES",
    "COMMITMENT_LEVELS",
    "FULFILLMENT_LEVELS",
    "COMMITMENT_OPTIONS",
    "FULFILLMENT_OPTIONS",
    "LEVEL_LABELS",
    "LEVEL_SINGULAR",
]
