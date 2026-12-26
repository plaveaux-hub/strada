"""
core/models/citizenship/__init__.py

Re-exports all symbols from the 4 thematic sub-modules so that all
existing "from core.models.citizenship import ..." statements continue
to work unchanged.

Sub-modules:
    stakeholders   — Stakeholder, CitizenshipRaci, DCMapping, DCDOMEdge,
                     SignalStakeholderLink, DataCitizenshipRole,
                     get_data_roles_from_taxonomy
    org_units      — OrgUnit, OrgUnitRelation, OrgUnitDCLink,
                     ORG_UNIT_TYPES, ORG_RELATION_TYPES
    dc_state       — DCStateIndicator, DCStateHistory, DCAccountability,
                     SDRISnapshot, DC_PPSD_DIMENSIONS, DC_COMMITMENT_LEVELS, DC_COMMITMENT_STATUSES, DC_COMMITMENT_RANK, DC_STATUS_SCORE, DC_STATUS_RANK, commitment_status_for,
                     DC_BUDGET_STATES, DC_ROADMAP_STATES, DC_DO_CYCLE_STATES,
                     DC_ACCOUNTABILITY_ROLES, GOVERNANCE_MODELS
    collaboration  — ProjectNotification, WorkAnnotation,
                     PROJECT_NOTIFICATION_TYPES, ANNOTATION_TYPES
"""

# fmt: off
from core.models.citizenship.stakeholders import (
    get_data_roles_from_taxonomy,
    Stakeholder,
    DataCitizenshipRole,
    CitizenshipRaci,
    DCMapping,
    DCDOMEdge,
    SignalStakeholderLink,
    RACI_VALUES,                       # noqa: F401 — re-exported for legacy imports
)
from core.models.citizenship.org_units import (
    ORG_UNIT_TYPES,
    ORG_RELATION_TYPES,
    OrgUnit,
    OrgUnitRelation,
    OrgUnitDCLink,
)
from core.models.citizenship.dc_state import (
    DC_PPSD_DIMENSIONS,
    DC_COMMITMENT_LEVELS, DC_COMMITMENT_STATUSES, DC_COMMITMENT_RANK, DC_STATUS_SCORE, DC_STATUS_RANK, commitment_status_for,
    DC_BUDGET_STATES,
    DC_ROADMAP_STATES,
    DC_DO_CYCLE_STATES,
    DC_ACCOUNTABILITY_ROLES,
    GOVERNANCE_MODELS,
    SDRISnapshot,
    DCStateIndicator,
    DCStateHistory,
    DCAccountability,
)
# Decision-domain constants — defined in decisions.py, re-exported here
# for backward compat (core/models/__init__.py imports from citizenship).
from core.models.decisions import (
    DECISION_CASE_STATES,
    DECISION_TRIGGER_TYPES,
    DECISION_SEVERITY_LEVELS,
    CAUSAL_NODE_TYPES,
    BRIEF_STATUSES,
    IMPACT_AUTHORITY_LEVELS,
)
from core.models.citizenship.collaboration import (
    PROJECT_NOTIFICATION_TYPES,
    ProjectNotification,
    ANNOTATION_TYPES,
    WorkAnnotation,
)
# fmt: on

__all__ = [
    # stakeholders
    "get_data_roles_from_taxonomy",
    "Stakeholder", "DataCitizenshipRole",
    "CitizenshipRaci", "DCMapping", "DCDOMEdge", "SignalStakeholderLink",
    "RACI_VALUES",
    # org_units
    "ORG_UNIT_TYPES", "ORG_RELATION_TYPES",
    "OrgUnit", "OrgUnitRelation", "OrgUnitDCLink",
    # dc_state
    "DC_PPSD_DIMENSIONS", "DC_COMMITMENT_LEVELS", "DC_COMMITMENT_STATUSES", "DC_COMMITMENT_RANK", "DC_STATUS_SCORE", "DC_STATUS_RANK", "commitment_status_for", "DC_BUDGET_STATES",
    "DC_ROADMAP_STATES", "DC_DO_CYCLE_STATES", "DC_ACCOUNTABILITY_ROLES",
    "GOVERNANCE_MODELS",
    "SDRISnapshot", "DCStateIndicator", "DCStateHistory", "DCAccountability",
    # collaboration
    "PROJECT_NOTIFICATION_TYPES", "ProjectNotification",
    "ANNOTATION_TYPES", "WorkAnnotation",
    # decision constants (re-exported from decisions.py)
    "DECISION_CASE_STATES", "DECISION_TRIGGER_TYPES", "DECISION_SEVERITY_LEVELS",
    "CAUSAL_NODE_TYPES", "BRIEF_STATUSES", "IMPACT_AUTHORITY_LEVELS",
]
