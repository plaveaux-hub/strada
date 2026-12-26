"""
Decision Core routes — WP2 / DOM-DL Decision Layer

Endpoints:

  Decision Cases
  ──────────────
  GET    /projects/{project_id}/decisions                      list_cases
  POST   /projects/{project_id}/decisions                      create_case
  GET    /projects/{project_id}/decisions/{case_id}            get_case
  PATCH  /projects/{project_id}/decisions/{case_id}            update_case
  POST   /projects/{project_id}/decisions/{case_id}/transition transition_case
  DELETE /projects/{project_id}/decisions/{case_id}            delete_case

  Causal Tree
  ───────────
  GET    /projects/{project_id}/decisions/{case_id}/causal-tree          get_causal_tree
  POST   /projects/{project_id}/decisions/{case_id}/causal-tree/nodes    add_causal_node
  PATCH  /projects/{project_id}/decisions/{case_id}/causal-tree/nodes/{node_id}  update_causal_node
  DELETE /projects/{project_id}/decisions/{case_id}/causal-tree/nodes/{node_id}  delete_causal_node
  POST   /projects/{project_id}/decisions/{case_id}/causal-tree/edges    add_causal_edge
  DELETE /projects/{project_id}/decisions/{case_id}/causal-tree/edges/{edge_id}  delete_causal_edge
  POST   /projects/{project_id}/decisions/{case_id}/causal-tree/snapshot snapshot_causal_tree

  Decision Brief
  ──────────────
  GET    /projects/{project_id}/decisions/{case_id}/brief                get_brief
  POST   /projects/{project_id}/decisions/{case_id}/brief/generate       generate_brief
  PATCH  /projects/{project_id}/decisions/{case_id}/brief                update_brief
  POST   /projects/{project_id}/decisions/{case_id}/brief/snapshot       freeze_brief

  Impact Triage
  ─────────────
  GET    /projects/{project_id}/decisions/{case_id}/impact-triage        get_impact_triage
  POST   /projects/{project_id}/decisions/{case_id}/impact-triage        compute_impact_triage
  PATCH  /projects/{project_id}/decisions/{case_id}/impact-triage        override_impact_triage

Router prefix: none (project_id is in path).
Registered in api/main.py via api/routes/decisions/ package.
"""

import json
import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from core.auth import get_current_user, get_project_role
from core.database import get_db
from core.ai_json import safe_json_field
from core.models import (
    Project,
    DecisionCase,
    CausalTree,
    CausalNode,
    CausalEdge,
    DecisionBrief,
    DecisionOption,
    ImpactTriage,
)

logger = logging.getLogger("strada.decisions")


def _same_project(request: Request, db: Session = Depends(get_db)) -> None:
    """Every address under /decisions/{case_id} (and its options) speaks of a case of the project it names: an id of
    another project is not found, whatever the endpoint."""
    path = request.path_params
    case_id, option_id = (str(path.get(k) or "") for k in ("case_id", "option_id"))
    if not case_id.isdigit():
        return
    q = db.query(DecisionCase.id).filter(DecisionCase.id == int(case_id),
                                         DecisionCase.project_id == int(path["project_id"]))
    if option_id.isdigit():
        q = q.join(DecisionOption, DecisionOption.case_id == DecisionCase.id).filter(DecisionOption.id == int(option_id))
    if q.first() is None:
        raise HTTPException(status_code=404, detail="Decision Case not found" if not option_id else "Option not found")


router = APIRouter(tags=["decisions"], dependencies=[Depends(_same_project)])

# ── Valid state transitions (DOM-DL lifecycle) ────────────────────────────────
# Maps each state to the set of states it may transition to.
VALID_TRANSITIONS: dict[str, set[str]] = {
    "draft":         {"qualified", "abandoned"},
    "qualified":     {"options_ready", "abandoned"},
    "options_ready": {"qualified", "abandoned"},     # validated: only by a signature (POST /validate)
    "validated":     {"executing"},                  # sent back: POST /validate (reject, request_rework)
    "executing":     {"monitoring", "validated"},
    "monitoring":    {"closed", "executing"},
    "closed":        set(),                             # terminal
    "abandoned":     set(),                             # terminal
}

# ── Minimum role required per verb ───────────────────────────────────────────
# "analyst" covers analyst + admin_projet + admin_strada
_WRITE_ROLES = {"analyst", "admin_projet", "admin_strada", "admin"}


# ═══════════════════════════════════════════════════════════════════════════════
# Helpers
# ═══════════════════════════════════════════════════════════════════════════════

def _auth(request: Request, db: Session):
    """Return current user or None."""
    return get_current_user(request, db)


def _require_project(db: Session, project_id: int) -> Optional[Project]:
    return db.query(Project).filter(Project.id == project_id).first()


def _require_case(db: Session, project_id: int, case_id: int) -> Optional[DecisionCase]:
    return (
        db.query(DecisionCase)
        .filter(DecisionCase.id == case_id, DecisionCase.project_id == project_id)
        .first()
    )


def _can_write(db: Session, user, project_id: int) -> bool:
    role = get_project_role(db, user, project_id)
    return role in _WRITE_ROLES


def _serialize_case(case: DecisionCase) -> dict:
    triage = getattr(case, "impact_triage", None)
    return {
        "id":                  case.id,
        "project_id":          case.project_id,
        "collection_run_id":   case.collection_run_id,
        "signal_id":           case.signal_id,
        "tension_id":          case.tension_id,
        "trigger_type":        case.trigger_type,
        "severity":            case.severity,
        "impact_scope":        case.impact_scope,
        "title":               case.title,
        "description":         case.description,
        "owner_id":            case.owner_id,
        "status":              case.status,
        "status_changed_at":   case.status_changed_at.isoformat() if case.status_changed_at else None,
        "abandoned_reason":    case.abandoned_reason,
        "no_option_detected":  case.no_option_detected,
        "authority_level":     triage.authority_level if triage else None,
        "dc_anchor_id":        case.signal.dc_anchor_id if getattr(case, "signal", None) else None,
        "created_by":          case.created_by,
        "created_at":          case.created_at.isoformat() if case.created_at else None,
        "updated_at":          case.updated_at.isoformat() if case.updated_at else None,
    }


def _serialize_tree(tree: CausalTree) -> dict:
    return {
        "id":                  tree.id,
        "case_id":             tree.case_id,
        "version":             tree.version,
        "is_current":          tree.is_current,
        "auto_generated":      tree.auto_generated,
        "snapshot_label":      tree.snapshot_label,
        "root_cause_summary":  tree.root_cause_summary,
        "cascade_summary":     tree.cascade_summary,
        "created_by":          tree.created_by,
        "created_at":          tree.created_at.isoformat() if tree.created_at else None,
        "nodes": [_serialize_node(n) for n in tree.nodes],
        "edges": [_serialize_edge(e) for e in tree.edges],
    }


def _serialize_node(node: CausalNode) -> dict:
    return {
        "id":                 node.id,
        "tree_id":            node.tree_id,
        "node_type":          node.node_type,
        "label":              node.label,
        "description":        node.description,
        "is_root_cause":      node.is_root_cause,
        "ref_signal_id":      node.ref_signal_id,
        "ref_tension_id":     node.ref_tension_id,
        "ref_dc_anchor_id":   node.ref_dc_anchor_id,
        "severity_estimate":  node.severity_estimate,
        "analyst_note":       node.analyst_note,
        "created_at":         node.created_at.isoformat() if node.created_at else None,
    }


def _serialize_edge(edge: CausalEdge) -> dict:
    return {
        "id":             edge.id,
        "tree_id":        edge.tree_id,
        "source_node_id": edge.source_node_id,
        "target_node_id": edge.target_node_id,
        "edge_type":      edge.edge_type,
        "weight":         edge.weight,
        "label":          edge.label,
        "analyst_note":   edge.analyst_note,
        "created_at":     edge.created_at.isoformat() if edge.created_at else None,
    }


def _serialize_brief(brief: DecisionBrief) -> dict:
    sections = {}
    if brief.sections:
        try:
            sections = safe_json_field(brief.sections, default={})
        except (json.JSONDecodeError, TypeError):
            sections = {}
    source_artefacts = []
    if brief.source_artefacts:
        try:
            source_artefacts = safe_json_field(brief.source_artefacts, default=[])
        except (json.JSONDecodeError, TypeError):
            source_artefacts = []
    return {
        "id":               brief.id,
        "case_id":          brief.case_id,
        "title":            brief.title,
        "sections":         sections,
        "source_artefacts": source_artefacts,
        "analyst_notes":    brief.analyst_notes,
        "status":           brief.status,
        "snapshot_at":      brief.snapshot_at.isoformat() if brief.snapshot_at else None,
        "created_by":       brief.created_by,
        "updated_by":       brief.updated_by,
        "created_at":       brief.created_at.isoformat() if brief.created_at else None,
        "updated_at":       brief.updated_at.isoformat() if brief.updated_at else None,
    }


def _serialize_triage(triage: ImpactTriage) -> dict:
    return {
        "id":                           triage.id,
        "case_id":                      triage.case_id,
        "authority_level":              triage.authority_level,
        "affected_capabilities_count":  triage.affected_capabilities_count,
        "cascade_depth":                triage.cascade_depth,
        "has_regulatory_implication":   triage.has_regulatory_implication,
        "has_budget_consequence":       triage.has_budget_consequence,
        "has_roadmap_impact":           triage.has_roadmap_impact,
        "reversibility_flag":           triage.reversibility_flag,
        "justification":                triage.justification,
        "analyst_override":             triage.analyst_override,
        "override_reason":              triage.override_reason,
        "computed_by":                  triage.computed_by,
        "computed_at":                  triage.computed_at.isoformat() if triage.computed_at else None,
        "updated_at":                   triage.updated_at.isoformat() if triage.updated_at else None,
    }


def _next_tree_version(db: Session, case_id: int) -> int:
    from sqlalchemy import func
    max_v = db.query(func.max(CausalTree.version)).filter(CausalTree.case_id == case_id).scalar()
    return (max_v or 0) + 1


