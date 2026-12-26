"""
inter_cycle_learning_service.py — DOM-DL Ph5: Inter-cycle Learning.

DOM-DL §7.5 requires that each completed decision loop produce:

  1. A decision record — documented causal tree + evaluated options +
     validated choice + consequence projection + drift monitoring outcomes.
     Answers "why was this decision made, and did it produce what was expected?"

  2. A model update — revisions to the portfolio dependency graph (newly
     discovered dependencies from Type 3 drift events) + recalibration of
     EUF sufficiency thresholds based on organisational learning.

Trigger contract:
    When a DriftEvent of type 'discovery' is set to status='accepted',
    call record_discovery_learning(db, drift_event_id, user_id).

    When a DecisionCase reaches status='closed',
    call generate_decision_record(db, case_id) to produce the exportable record.

Public API:
    record_discovery_learning(db, drift_id, user_id)  → dict
    generate_decision_record(db, case_id)              → dict
    get_decision_record(db, case_id)                   → dict | None
    recalibrate_thresholds(db, project_id)             → dict
"""
from core.timeutil import utcnow
import json
import logging
from typing import Any, Optional

from sqlalchemy.orm import Session

logger = logging.getLogger("strada.decisions.learning")


# ── Public API ────────────────────────────────────────────────────────────────

_EDGE_RELATIONS = ("depends_on", "feeds", "conditions", "substitutes_partial", "improves", "governs")


def propose_discovered_edge(
    db: Session,
    drift_id: int,
    case_id: int,
    dependency: dict,
) -> dict:
    """DF §6 (Type 3 drift): turn a discovered dependency into a PROPOSED relation of the case's project.

    It is never accepted here: an analyst accepts or rejects it in the DC matrix (human-in-the-loop).
    A relation already in force, already proposed or rejected before is left untouched.
    """
    from core.models import DOMNode

    src = (dependency or {}).get("source_dc_id")
    tgt = (dependency or {}).get("target_dc_id")
    rel = (dependency or {}).get("relation_type") or "depends_on"
    try:
        weight = int((dependency or {}).get("weight", 3))
    except (TypeError, ValueError):
        weight = 3
    if not src or not tgt or src == tgt:
        return {"proposed": False, "reason": "source_dc_id and target_dc_id must be two different DCs"}
    if rel not in _EDGE_RELATIONS:
        return {"proposed": False, "reason": f"unknown relation_type '{rel}'"}
    weight = max(1, min(5, weight))
    known = {n.id for n in db.query(DOMNode).filter(DOMNode.id.in_([src, tgt])).all()}
    if src not in known or tgt not in known:
        return {"proposed": False, "reason": "unknown DC id"}
    from core.models import DecisionCase
    from packages.readiness.services import relations_service as rs
    case = db.get(DecisionCase, case_id) if case_id else None
    if case is None or not getattr(case, "project_id", None):
        return {"proposed": False, "reason": "unknown decision case"}
    # A discovered dependency becomes a PROPOSED relation of the case's project (the reference
    # relations come from the DOM OWL and are never written here).
    row = rs.propose(db, case.project_id, source=src, target=tgt, relation_type=rel, weight=weight,
                     excerpt=(dependency or {}).get("excerpt") or "", origin="drift",
                     why=f"Proposed from Type 3 discovery drift #{drift_id} (case #{case_id}); awaits analyst review.")
    if row is None:
        return {"proposed": False, "reason": "relation already known in this project"}
    db.flush()
    return {"proposed": True, "edge_id": row.id, "status": "proposed"}


def record_discovery_learning(
    db: Session,
    drift_id: int,
    user_id: int,
    discovered_dependency: Optional[dict] = None,
) -> dict:
    """
    Ph5 — Model update triggered by a Type 3 (Discovery) drift event.

    When execution reveals a capability dependency that was not in the
    portfolio model, this function:
      1. Extracts the newly discovered dependency from the drift event
      2. Records it as a learning entry in the case's brief (source_artefacts)
      3. Updates the dependency graph annotation on the DecisionCase
      4. Logs the learning event for future threshold recalibration

    Called by: api/routes/decisions/cases.py when drift is assessed as 'accepted'
    """
    from core.models.decisions import DriftEvent
    from core.auth import log_action

    ev = db.query(DriftEvent).filter(DriftEvent.id == drift_id).first()
    if not ev:
        raise ValueError(f"DriftEvent #{drift_id} not found")
    if ev.drift_type != "discovery":
        return {
            "ok": False,
            "message": f"DriftEvent #{drift_id} is type '{ev.drift_type}', not 'discovery'",
        }

    case = ev.case
    learning_entry = {
        "type":             "discovery_drift",
        "drift_id":         drift_id,
        "recorded_at":      utcnow().isoformat(),
        "recorded_by":      user_id,
        "dimension":        ev.affected_dimension,
        "entity":           ev.affected_entity_id,
        "entity_label":     ev.affected_entity_label,
        "description":      ev.description,
        "root_cause":       ev.root_cause,
        "corrective_action": ev.corrective_action,
        "observed_value":   ev.observed_value,
        "projected_value":  ev.projected_value,
    }

    # Update DecisionCase.dependencies_discovered (JSON list of learning entries)
    existing_raw = getattr(case, "description", "") or ""
    # Store as annotated tag in case description — avoids schema change
    LEARNING_TAG = "[DISCOVERY_LEARNING]"
    if LEARNING_TAG not in existing_raw:
        # Append learning log JSON block to description
        learning_block = f"\n\n{LEARNING_TAG}\n{json.dumps([learning_entry], indent=2)}"
        case.description = (existing_raw + learning_block).strip()
    else:
        # Parse existing block and append
        pre, post = existing_raw.split(LEARNING_TAG, 1)
        try:
            entries = json.loads(post.strip())
        except (json.JSONDecodeError, ValueError):
            entries = []
        entries.append(learning_entry)
        case.description = pre.strip() + f"\n\n{LEARNING_TAG}\n{json.dumps(entries, indent=2)}"

    case.updated_at = utcnow()

    # Update brief.source_artefacts to include the discovery event
    brief = case.brief
    if brief:
        try:
            artefacts = json.loads(brief.source_artefacts or "[]")
        except (json.JSONDecodeError, TypeError):
            artefacts = []
        artefacts.append({
            "type":      "drift_event",
            "id":        f"drift-{drift_id}",
            "label":     f"Type 3 Discovery Drift #{drift_id}",
            "consumed_at": utcnow().isoformat(),
        })
        brief.source_artefacts = json.dumps(artefacts)
        brief.updated_at = utcnow()

    edge_proposal = None
    if discovered_dependency:
        edge_proposal = propose_discovered_edge(db, drift_id, case.id, discovered_dependency)
        learning_entry["edge_proposal"] = edge_proposal

    db.flush()

    from core.models import User
    log_action(
        db, db.get(User, user_id), "record_discovery_learning",
        entity_type="drift_event", entity_id=str(drift_id),
        project_id=case.project_id,
        description=(
            f"Discovery drift #{drift_id} on '{ev.affected_entity_id}' accepted "
            f"and recorded as portfolio learning for case #{case.id}"
        ),
    )

    logger.info(
        "Ph5 Discovery learning recorded: case #%d, drift #%d, entity=%s",
        case.id, drift_id, ev.affected_entity_id,
    )
    return {
        "ok":           True,
        "case_id":      case.id,
        "drift_id":     drift_id,
        "learning":     learning_entry,
        "artefact_logged": brief is not None,
        "edge_proposal": edge_proposal,
    }


def generate_decision_record(
    db: Session,
    case_id: int,
) -> dict:
    """
    Ph5 — Build the exportable decision record for a completed case.

    Consolidates:
      - DecisionCase metadata
      - CausalTree (current version)
      - DecisionOptions evaluated (all non-rejected)
      - Selected option + lever actions
      - ValidationRecord chain (HITL audit trail)
      - ConsequenceProjection + DriftEvents
      - Discovery learning entries

    Returns a self-contained dict ready for PDF/PPTX export or
    JSON download. Does not persist — pure read operation.
    """
    from core.models.decisions import (
        DecisionCase, CausalTree, DecisionOption,
        ValidationRecord, ConsequenceProjection, DriftEvent,
    )
    from core.ai_json import safe_json_field

    case = db.query(DecisionCase).filter(DecisionCase.id == case_id).first()
    if not case:
        raise ValueError(f"DecisionCase #{case_id} not found")

    # ── 1. Case metadata ──────────────────────────────────────────────────────
    record: dict[str, Any] = {
        "generated_at":  utcnow().isoformat(),
        "record_type":   "decision_record",
        "case": {
            "id":               case.id,
            "title":            case.title,
            "status":           case.status,
            "trigger_type":     case.trigger_type,
            "severity":         case.severity,
            # a case has no anchor of its own: it inherits the one of its source signal
            "dc_anchor_id":     getattr(case.signal, "dc_anchor_id", None) if case.signal else None,
            "no_option_detected": case.no_option_detected,
            "created_at":       case.created_at.isoformat() if case.created_at else None,
            "description":      _strip_learning_tags(case.description or ""),
        },
    }

    # ── 2. Causal tree ────────────────────────────────────────────────────────
    tree = (
        db.query(CausalTree)
        .filter(CausalTree.case_id == case_id, CausalTree.is_current == True)  # noqa
        .first()
    )
    if tree:
        record["causal_tree"] = {
            "version":   tree.version,
            "built_at":  tree.created_at.isoformat() if tree.created_at else None,
            "root_cause": tree.root_cause_summary,
            "nodes": [
                {
                    "id":    n.id, "label": n.label,
                    "node_type": n.node_type, "is_root_cause": n.is_root_cause,
                    "dc_anchor_id": n.ref_dc_anchor_id,
                }
                for n in (tree.nodes or [])
            ],
            "edges": [
                {
                    "source": e.source_node_id, "target": e.target_node_id,
                    "relation_type": e.edge_type, "label": e.label,
                }
                for e in (tree.edges or [])
            ],
        }
    else:
        record["causal_tree"] = None

    # ── 3. Brief ──────────────────────────────────────────────────────────────
    brief = case.brief
    if brief:
        try:
            sections = json.loads(brief.sections or "{}")
        except (json.JSONDecodeError, TypeError):
            sections = {}
        record["brief"] = {
            "authority_level":      sections.get("authority_level"),
            "recommendation_status": sections.get("recommendation_status"),
            "context":              sections.get("context_section"),
            "proposed_action":      sections.get("action_section"),
            "conditions":           sections.get("conditions_section"),
            "source_artefacts":     safe_json_field(brief.source_artefacts, default=[]),
            "frozen_at":            brief.snapshot_at.isoformat() if brief.snapshot_at else None,
        }

    # ── 4. Evaluated options ──────────────────────────────────────────────────
    options_orm = (
        db.query(DecisionOption)
        .filter(DecisionOption.case_id == case_id)
        .order_by(DecisionOption.pareto_rank.asc().nullslast(), DecisionOption.id)
        .all()
    )
    selected_option = None
    record["options"] = []
    for o in options_orm:
        opt_dict = {
            "id":                  o.id,
            "title":               o.title,
            "variant":             o.variant,
            "status":              o.status,
            "pareto_rank":         o.pareto_rank,
            "delta_of_perfection": o.delta_of_perfection,
            "reversibility_score": o.reversibility_score,
            "eligibility":         o.eligibility.result if o.eligibility else None,
            "usability_score":     o.usability.total_score if o.usability else None,
            "feasibility_score":   o.feasibility.total_score if o.feasibility else None,
            "fragility_flags":     safe_json_field(
                o.feasibility.fragility_flags if o.feasibility else None, default=[]
            ),
            "lever_actions": [
                {"lever": la.lever_name, "action": la.action_label,
                 "reversible": getattr(la.template, "reversible", None)}
                for la in (o.lever_actions or [])
            ],
        }
        record["options"].append(opt_dict)
        if o.status in ("selected", "implemented"):
            selected_option = opt_dict
    record["selected_option"] = selected_option

    # ── 5. HITL validation chain ──────────────────────────────────────────────
    val_records = (
        db.query(ValidationRecord)
        .filter(ValidationRecord.case_id == case_id)
        .order_by(ValidationRecord.snapshot_at.asc())
        .all()
    )
    record["validation_chain"] = [
        {
            "authority_level": r.authority_level,
            "action":          r.action,
            "status":          r.status,
            "validator_name":  r.validator_name,
            "reason":          r.reason,
            "snapshot_at":     r.snapshot_at.isoformat() if r.snapshot_at else None,
        }
        for r in val_records
    ]

    # ── 6. Consequence projection + drift ─────────────────────────────────────
    proj = (
        db.query(ConsequenceProjection)
        .filter(ConsequenceProjection.case_id == case_id)
        .first()
    )
    if proj:
        drift_events = (
            db.query(DriftEvent)
            .filter(DriftEvent.case_id == case_id)
            .order_by(DriftEvent.detected_at.asc())
            .all()
        )
        record["consequence_projection"] = {
            "horizon_date":         proj.horizon_date.isoformat() if proj.horizon_date else None,
            "is_active":            proj.is_active,
            "capability_maturity":  safe_json_field(proj.capability_maturity, default={}),
            "tension_resolution":   safe_json_field(proj.tension_resolution, default={}),
            "resource_consumption": safe_json_field(proj.resource_consumption, default={}),
            "feature_unlocks":      safe_json_field(proj.feature_unlocks, default=[]),
            "drift_thresholds":     safe_json_field(proj.drift_thresholds, default={}),
            "drift_events": [
                {
                    "id":                ev.id,
                    "drift_type":        ev.drift_type,
                    "severity":          ev.severity,
                    "status":            ev.status,
                    "affected_dimension": ev.affected_dimension,
                    "affected_entity_id": ev.affected_entity_id,
                    "description":       ev.description,
                    "root_cause":        ev.root_cause,
                    "corrective_action": ev.corrective_action,
                    "detected_at":       ev.detected_at.isoformat() if ev.detected_at else None,
                    "resolved_at":       ev.resolved_at.isoformat() if ev.resolved_at else None,
                }
                for ev in drift_events
            ],
        }
    else:
        record["consequence_projection"] = None

    # ── 7. Discovery learning entries ─────────────────────────────────────────
    record["discovery_learning"] = _extract_learning_entries(case.description or "")

    # ── 8. Summary statistics ─────────────────────────────────────────────────
    drift_ev_list = record.get("consequence_projection", {}) or {}
    drift_evs     = drift_ev_list.get("drift_events", []) if drift_ev_list else []
    record["summary"] = {
        "options_evaluated":   len(record["options"]),
        "option_selected":     selected_option is not None,
        "validation_steps":    len(record["validation_chain"]),
        "drift_events_total":  len(drift_evs),
        "drift_type_1":        sum(1 for d in drift_evs if d["drift_type"] == "execution"),
        "drift_type_2":        sum(1 for d in drift_evs if d["drift_type"] == "contextual"),
        "drift_type_3":        sum(1 for d in drift_evs if d["drift_type"] == "discovery"),
        "discovery_learnings": len(record["discovery_learning"]),
    }

    return record


def get_decision_record(db: Session, case_id: int) -> Optional[dict]:
    """Thin wrapper — returns None if case not found."""
    try:
        return generate_decision_record(db, case_id)
    except ValueError:
        return None


def recalibrate_thresholds(db: Session, project_id: int) -> dict:
    """
    Ph5 — Recalibrate EUF sufficiency thresholds based on historical outcomes.

    Algorithm:
      1. Collect all closed cases for this project
      2. For each option that was selected and implemented:
         - Was the consequence projection realized? (projection.is_active = False)
         - What was the actual usability / feasibility score?
      3. If average realized feasibility < current threshold → lower threshold
         If > threshold + 0.15 → raise threshold (options are undervalued)
      4. Store recalibrated values via set_setting (advisory — analyst confirms)

    Returns recommendation dict; does not auto-save.
    """
    from core.models.decisions import (
        DecisionCase, DecisionOption, ConsequenceProjection,
    )
    from core.models import get_setting

    closed_cases = (
        db.query(DecisionCase)
        .filter(
            DecisionCase.project_id == project_id,
            DecisionCase.status.in_(["closed", "monitoring"]),
        )
        .all()
    )

    if not closed_cases:
        return {
            "ok": False,
            "reason": "No closed cases available for threshold recalibration.",
            "project_id": project_id,
        }

    selected_options = []
    for case in closed_cases:
        opts = (
            db.query(DecisionOption)
            .filter(
                DecisionOption.case_id == case.id,
                DecisionOption.status.in_(["selected", "implemented"]),
            )
            .all()
        )
        for o in opts:
            if o.feasibility and o.feasibility.total_score is not None:
                proj = (
                    db.query(ConsequenceProjection)
                    .filter(ConsequenceProjection.case_id == case.id)
                    .first()
                )
                selected_options.append({
                    "option_id":        o.id,
                    "feasibility":      o.feasibility.total_score,
                    "usability":        o.usability.total_score if o.usability else None,
                    "projection_closed": proj is not None and not proj.is_active,
                })

    if not selected_options:
        return {
            "ok": False,
            "reason": "No selected options with EUF scores found.",
            "project_id": project_id,
        }

    feas_scores = [o["feasibility"] for o in selected_options if o["feasibility"] is not None]
    usab_scores = [o["usability"]   for o in selected_options if o["usability"]   is not None]

    avg_feas = sum(feas_scores) / len(feas_scores) if feas_scores else None
    avg_usab = sum(usab_scores) / len(usab_scores) if usab_scores else None

    current_feas_t = float(get_setting(db, "dom_dl.euf.feasibility.threshold", "0.45"))
    current_usab_t = float(get_setting(db, "dom_dl.euf.usability.threshold", "0.45"))

    recommendations = []
    suggested_feas_t = current_feas_t
    suggested_usab_t = current_usab_t

    if avg_feas is not None:
        # If actual selected options average below threshold → threshold is too strict
        if avg_feas < current_feas_t - 0.05:
            suggested_feas_t = round(avg_feas - 0.05, 2)
            recommendations.append(
                f"Feasibility threshold appears too strict "
                f"(avg realized={avg_feas:.2f}, threshold={current_feas_t:.2f}). "
                f"Suggest lowering to {suggested_feas_t:.2f}."
            )
        elif avg_feas > current_feas_t + 0.15:
            suggested_feas_t = round(current_feas_t + 0.05, 2)
            recommendations.append(
                f"Feasibility threshold may be too permissive "
                f"(avg realized={avg_feas:.2f}, threshold={current_feas_t:.2f}). "
                f"Consider raising to {suggested_feas_t:.2f}."
            )

    if avg_usab is not None:
        if avg_usab < current_usab_t - 0.05:
            suggested_usab_t = round(avg_usab - 0.05, 2)
            recommendations.append(
                f"Usability threshold appears too strict "
                f"(avg realized={avg_usab:.2f}, threshold={current_usab_t:.2f}). "
                f"Suggest lowering to {suggested_usab_t:.2f}."
            )

    logger.info(
        "Ph5 threshold recalibration: project=%d, n=%d options, "
        "avg_feas=%.2f, avg_usab=%s",
        project_id, len(selected_options),
        avg_feas or 0,
        f"{avg_usab:.2f}" if avg_usab else "n/a",
    )

    return {
        "ok":                       True,
        "project_id":               project_id,
        "options_analyzed":         len(selected_options),
        "avg_feasibility_realized": round(avg_feas, 3) if avg_feas else None,
        "avg_usability_realized":   round(avg_usab, 3) if avg_usab else None,
        "current_feasibility_threshold": current_feas_t,
        "current_usability_threshold":   current_usab_t,
        "suggested_feasibility_threshold": suggested_feas_t,
        "suggested_usability_threshold":   suggested_usab_t,
        "recommendations": recommendations,
        "advisory": "These are recommendations only. Analyst must validate before applying.",
    }


# ── Private helpers ───────────────────────────────────────────────────────────

LEARNING_TAG = "[DISCOVERY_LEARNING]"

def _strip_learning_tags(text: str) -> str:
    """Remove the [DISCOVERY_LEARNING] block from case description for display."""
    if LEARNING_TAG in text:
        return text.split(LEARNING_TAG)[0].strip()
    return text


def _extract_learning_entries(text: str) -> list:
    """Extract discovery learning entries from case description."""
    if LEARNING_TAG not in text:
        return []
    _, _, post = text.partition(LEARNING_TAG)
    try:
        return json.loads(post.strip())
    except (json.JSONDecodeError, ValueError):
        return []
