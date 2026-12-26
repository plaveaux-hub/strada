"""
STRADA structural constants — single source of truth.

These values describe the STRADA navigation model and assessment framework.
They are NOT derived from the DOM OWL taxonomy (which lives in the DB).

DOM taxonomy values (stakeholders, section labels, tools, KPIs…) must always
be queried from the database via dedicated helpers (e.g. get_data_roles_from_taxonomy).
"""

# Project node levels — the 5-level STRADA alignment chain
# (business_target, critical_capability, business_process, data_capability=dom_node, realization)
LEVEL_LABELS = {
    "business_target":    "Business Targets",
    "critical_capability": "Critical Capabilities",
    "business_process":   "Business Processes",
    "realization":        "Realizations",
}

LEVEL_SINGULAR = {
    "business_target":    "Business Target",
    "critical_capability": "Critical Capability",
    "business_process":   "Business Process",
    "realization":        "Realization",
}

LEVEL_SHORT = {
    "business_target":    "BT",
    "critical_capability": "CC",
    "business_process":   "BP",
    "realization":        "RE",
}

# Signal target levels (used in document analysis)
SIGNAL_LEVEL_MAP = {
    "BT": "business_target",
    "CC": "critical_capability",
    "BP": "business_process",
    "RE": "realization",
}

# Commitment level options: the level of commitment on a Data Capability wanted by management.
# (Not a maturity scale: there is no 1-to-5 scale in DOM.)
COMMITMENT_OPTIONS = [
    ("leading", "Leading", "L"),
    ("on_par",  "On Par",  "P"),
    ("basic",   "Basic",   "B"),
]

# Fulfillment percentage options — STRADA scoring framework
FULFILLMENT_OPTIONS = [
    ("100", "100%", 5),
    ("75",  "75%",  4),
    ("50",  "50%",  3),
    ("25",  "25%",  2),
    ("0",   "0%",   1),
]

# PPSD signal dimensions — invariant of the DOM framework
SIGNAL_PPSD = ("people", "process", "system", "data")

# Strong / weak signal (v0.39) — signal_class values eligible for is_strong
# when combined with assertion_type='declarative'
SIGNAL_STRONG_CLASSES = ("decision", "contextual", "operational")

# RACI values — universal standard
RACI_VALUES = ("R", "A", "C", "I", "\u2014")
