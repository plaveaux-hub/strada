"""
packages/decisions/services/traceability_service.py
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

DOM-DL WP12 — Explainability & Traceability Graph
===================================================
Implements the end-to-end traceability chain from §5 (Artefact Utility)
of the DOM-DL paper:

  document passage → signal → tension → decision case
    → decision option → validation record
    → consequence projection → drift events

Two query modes:
  get_forward_chain(db, case_id)
      Starting from a DecisionCase, follow all downstream artefacts
      (options, validations, projections, drift). Answers: "what happened
      after this case was created?"

  get_reverse_chain(db, case_id)
      Starting from a DecisionCase, trace back upstream artefacts
      (source signal → source passages → source documents). Answers:
      "what evidence produced this decision?"

  get_full_chain(db, case_id)
      Both directions combined into a single graph dict.

  get_artefact_consumption_report(db, project_id)
      "Which artefacts were actually consumed?" — cross-project view
      showing which passages → signals → cases are connected vs orphaned.

Public API
----------
  get_forward_chain(db, case_id)        → dict
  get_reverse_chain(db, case_id)        → dict
  get_full_chain(db, case_id)           → dict
  get_artefact_consumption_report(db, project_id) → dict
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from sqlalchemy.orm import Session

from core.models import (
    DecisionCase,
    DecisionOption,
    ValidationRecord,
    ConsequenceProjection,
    DriftEvent,
    Signal,
    SignalTension,
    DocumentPassage,
)

logger = logging.getLogger("strada.decisions.traceability")


# ── Node type labels ───────────────────────────────────────────────────────────

_NODE_TYPES = {
    "passage":    {"label": "Document Passage",      "color": "#94a3b8"},
    "signal":     {"label": "Signal",                "color": "#3b82f6"},
    "tension":    {"label": "Signal Tension",        "color": "#f59e0b"},
    "case":       {"label": "Decision Case",         "color": "#8b5cf6"},
    "option":     {"label": "Decision Option",       "color": "#06b6d4"},
    "validation": {"label": "Validation Record",     "color": "#10b981"},
    "projection": {"label": "Consequence Projection","color": "#6366f1"},
    "drift":      {"label": "Drift Event",           "color": "#ef4444"},
}


# ── Forward chain (case → downstream) ─────────────────────────────────────────

def get_forward_chain(db: Session, case_id: int) -> dict[str, Any]:
    """
    Trace forward from a DecisionCase through all downstream artefacts.

    Returns a graph dict:
    {
      "nodes": [{id, type, label, status, metadata}],
      "edges": [{source, target, label}],
      "case_id": int,
    }
    """
    case = db.query(DecisionCase).filter(DecisionCase.id == case_id).first()
    if not case:
        raise ValueError(f"DecisionCase #{case_id} not found")

    nodes: list[dict] = []
    edges: list[dict] = []
    seen:  set[str]   = set()

    def _add_node(nid: str, ntype: str, label: str,
                  status: Optional[str] = None, meta: Optional[dict] = None):
        if nid not in seen:
            seen.add(nid)
            nodes.append({
                "id":       nid,
                "type":     ntype,
                "label":    label[:80],
                "status":   status,
                "color":    _NODE_TYPES.get(ntype, {}).get("color", "#888"),
                "metadata": meta or {},
            })

    def _add_edge(src: str, tgt: str, label: str = ""):
        edges.append({"source": src, "target": tgt, "label": label})

    # ── Case node ──────────────────────────────────────────────────────────
    case_nid = f"case:{case.id}"
    _add_node(case_nid, "case", case.title, case.status, {
        "severity": case.severity,
        "trigger":  case.trigger_type,
    })

    # ── Options ────────────────────────────────────────────────────────────
    options = (
        db.query(DecisionOption)
        .filter(DecisionOption.case_id == case_id)
        .order_by(DecisionOption.id)
        .all()
    )
    for opt in options:
        opt_nid = f"option:{opt.id}"
        _add_node(opt_nid, "option", opt.title, opt.status, {
            "variant":      opt.variant,
            "pareto_rank":  opt.pareto_rank,
            "reversibility": opt.reversibility_score,
        })
        _add_edge(case_nid, opt_nid, "generated")

    # ── Validation records ─────────────────────────────────────────────────
    val_records = (
        db.query(ValidationRecord)
        .filter(ValidationRecord.case_id == case_id)
        .order_by(ValidationRecord.snapshot_at)
        .all()
    )
    for rec in val_records:
        rec_nid = f"validation:{rec.id}"
        label   = f"{rec.authority_level} → {rec.action}"
        _add_node(rec_nid, "validation", label, rec.action, {
            "validator":  rec.validator_name,
            "reason":     (rec.reason or "")[:80],
            "snapshot":   rec.snapshot_at.isoformat() if rec.snapshot_at else None,
        })
        _add_edge(case_nid, rec_nid, "validated_by")
        # Link to selected option
        if rec.selected_option_id:
            _add_edge(f"option:{rec.selected_option_id}", rec_nid, "selected")

    # ── Consequence projection ─────────────────────────────────────────────
    proj = (
        db.query(ConsequenceProjection)
        .filter(ConsequenceProjection.case_id == case_id)
        .first()
    )
    if proj:
        proj_nid = f"projection:{proj.id}"
        _add_node(proj_nid, "projection",
                  f"Projection (active={proj.is_active})", None, {
                      "horizon":  proj.horizon_date.isoformat() if proj.horizon_date else None,
                      "freq":     proj.monitoring_frequency,
                  })
        _add_edge(case_nid, proj_nid, "projects")

        # ── Drift events ───────────────────────────────────────────────────
        drift_events = (
            db.query(DriftEvent)
            .filter(DriftEvent.projection_id == proj.id)
            .order_by(DriftEvent.detected_at)
            .all()
        )
        for ev in drift_events:
            ev_nid = f"drift:{ev.id}"
            _add_node(ev_nid, "drift",
                      f"{ev.drift_type} drift — {ev.affected_dimension or '?'}",
                      ev.status, {
                          "severity":  ev.severity,
                          "dimension": ev.affected_dimension,
                          "detected":  ev.detected_at.isoformat() if ev.detected_at else None,
                          "re_eval":   ev.re_evaluation_triggered,
                      })
            _add_edge(proj_nid, ev_nid, "drift_detected")

    return {"case_id": case_id, "nodes": nodes, "edges": edges,
            "direction": "forward"}


# ── Reverse chain (case → upstream) ───────────────────────────────────────────

def get_reverse_chain(db: Session, case_id: int) -> dict[str, Any]:
    """
    Trace backward from a DecisionCase to source signals and document passages.

    Returns the same graph dict structure as get_forward_chain.
    """
    case = db.query(DecisionCase).filter(DecisionCase.id == case_id).first()
    if not case:
        raise ValueError(f"DecisionCase #{case_id} not found")

    nodes: list[dict] = []
    edges: list[dict] = []
    seen:  set[str]   = set()

    def _add_node(nid, ntype, label, status=None, meta=None):
        if nid not in seen:
            seen.add(nid)
            nodes.append({
                "id":       nid,
                "type":     ntype,
                "label":    label[:80],
                "status":   status,
                "color":    _NODE_TYPES.get(ntype, {}).get("color", "#888"),
                "metadata": meta or {},
            })

    def _add_edge(src, tgt, label=""):
        edges.append({"source": src, "target": tgt, "label": label})

    # ── Case node ──────────────────────────────────────────────────────────
    case_nid = f"case:{case.id}"
    _add_node(case_nid, "case", case.title, case.status)

    # ── Source signal ──────────────────────────────────────────────────────
    if case.signal_id:
        sig = db.query(Signal).filter(Signal.id == case.signal_id).first()
        if sig:
            sig_nid = f"signal:{sig.id}"
            _add_node(sig_nid, "signal",
                      (sig.final_desc or sig.proposed_desc or f"Signal #{sig.id}")[:80],
                      sig.status, {
                          "dc_anchor":     sig.dc_anchor_id,
                          "direction":     sig.direction,
                          "intensity":     sig.intensity,
                          "class":         sig.signal_class,
                          # R-LLM-8: LLM provenance
                          "llm_backend":   getattr(sig, "llm_backend",    None),
                          "llm_model_id":  getattr(sig, "llm_model_id",   None),
                          "llm_prompt_ver":getattr(sig, "llm_prompt_ver", None),
                      })
            _add_edge(sig_nid, case_nid, "triggered")

            # ── Source passages ────────────────────────────────────────────
            if sig.source_passage_id:
                passage = db.query(DocumentPassage).filter(
                    DocumentPassage.id == sig.source_passage_id
                ).first()
                if passage:
                    pass_nid = f"passage:{passage.id}"
                    doc_title = (passage.document.title or passage.document.filename
                                 if passage.document else f"doc:{passage.document_id}")
                    _add_node(pass_nid, "passage",
                              f"{(doc_title or '')[:50]} §{(passage.paragraph_index or 0) + 1}",
                              None, {
                                  "document_id": passage.document_id,
                                  "text":        (passage.content or "")[:120],
                              })
                    _add_edge(pass_nid, sig_nid, "evidence_for")

    # ── Source tension ─────────────────────────────────────────────────────
    if case.tension_id:
        tension = db.query(SignalTension).filter(
            SignalTension.id == case.tension_id
        ).first()
        if tension:
            t_nid = f"tension:{tension.id}"
            _add_node(t_nid, "tension",
                      f"Tension on {getattr(tension, 'dc_anchor_id', '?')}",
                      "active" if not getattr(tension, "resolved_at", None) else "resolved",
                      {"dc_anchor": getattr(tension, "dc_anchor_id", None)})
            _add_edge(t_nid, case_nid, "triggered")

            # Trace back to each signal in the tension pair
            for attr in ("signal_a_id", "signal_b_id"):
                sig_id = getattr(tension, attr, None)
                if sig_id:
                    sig = db.query(Signal).filter(Signal.id == sig_id).first()
                    if sig:
                        sig_nid = f"signal:{sig.id}"
                        _add_node(sig_nid, "signal",
                                  (sig.final_desc or sig.proposed_desc or
                                   f"Signal #{sig.id}")[:80],
                                  sig.status)
                        _add_edge(sig_nid, t_nid, "in_tension")

    return {"case_id": case_id, "nodes": nodes, "edges": edges,
            "direction": "reverse"}


# ── Full chain ─────────────────────────────────────────────────────────────────

def get_full_chain(db: Session, case_id: int) -> dict[str, Any]:
    """
    Combine forward and reverse chains into a single unified graph.
    Nodes and edges are deduplicated.
    """
    fwd = get_forward_chain(db, case_id)
    rev = get_reverse_chain(db, case_id)

    seen_nodes: dict[str, dict] = {}
    for n in rev["nodes"] + fwd["nodes"]:
        seen_nodes[n["id"]] = n  # fwd overwrites rev for same id (more metadata)

    # Surface signal LLM provenance at top level for JS consumption (R-LLM-8)
    for nid, n in seen_nodes.items():
        if n.get("type") == "signal" and n.get("metadata"):
            m = n["metadata"]
            for key in ("llm_backend", "llm_model_id", "llm_prompt_ver"):
                if key in m and key not in n:
                    n[key] = m[key]

    seen_edges: set[tuple] = set()
    all_edges: list[dict] = []
    for e in rev["edges"] + fwd["edges"]:
        key = (e["source"], e["target"])
        if key not in seen_edges:
            seen_edges.add(key)
            all_edges.append(e)

    return {
        "case_id":   case_id,
        "nodes":     list(seen_nodes.values()),
        "edges":     all_edges,
        "direction": "full",
        "stats": {
            "total_nodes": len(seen_nodes),
            "total_edges": len(all_edges),
            "node_types":  _count_by_type(list(seen_nodes.values())),
        },
    }


def _count_by_type(nodes: list[dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for n in nodes:
        counts[n["type"]] = counts.get(n["type"], 0) + 1
    return counts


# ── Artefact consumption report ────────────────────────────────────────────────

def get_artefact_consumption_report(db: Session, project_id: int) -> dict[str, Any]:
    """
    Cross-project view: which artefacts are connected to decision cases
    vs. orphaned (produced but never consumed by a decision).

    Answers DOM-DL Artefact Utility principle:
    "Every artefact must have a consumer."
    """
    # All validated signals in project
    all_signals = (
        db.query(Signal)
        .filter(
            Signal.project_id == project_id,
            Signal.status.in_(["validated", "reformulated"]),
        )
        .all()
    )
    total_signals = len(all_signals)

    # Signals linked to a decision case
    linked_signal_ids = {
        c.signal_id
        for c in db.query(DecisionCase).filter(
            DecisionCase.project_id == project_id,
            DecisionCase.signal_id.isnot(None),
        ).all()
    }

    # All active tensions
    all_tensions = (
        db.query(SignalTension)
        .filter(SignalTension.project_id == project_id)
        .all()
    )
    total_tensions = len(all_tensions)
    linked_tension_ids = {
        c.tension_id
        for c in db.query(DecisionCase).filter(
            DecisionCase.project_id == project_id,
            DecisionCase.tension_id.isnot(None),
        ).all()
    }

    # All decision cases
    all_cases = (
        db.query(DecisionCase)
        .filter(DecisionCase.project_id == project_id)
        .all()
    )
    cases_with_options = sum(
        1 for c in all_cases
        if db.query(DecisionOption).filter(
            DecisionOption.case_id == c.id,
            DecisionOption.status.notin_(["rejected", "no_option"]),
        ).first()
    )
    cases_validated = sum(1 for c in all_cases if c.status == "validated")
    cases_with_projection = (
        db.query(ConsequenceProjection)
        .filter(ConsequenceProjection.case_id.in_([c.id for c in all_cases]))
        .count()
    )

    # Drift events
    total_drift = (
        db.query(DriftEvent)
        .filter(DriftEvent.case_id.in_([c.id for c in all_cases]))
        .count()
    )
    resolved_drift = (
        db.query(DriftEvent)
        .filter(
            DriftEvent.case_id.in_([c.id for c in all_cases]),
            DriftEvent.status == "resolved",
        )
        .count()
    )

    return {
        "project_id": project_id,
        "generated_at": __import__("core.timeutil", fromlist=["utcnow"]).utcnow().isoformat(),
        "signals": {
            "total_validated":  total_signals,
            "linked_to_case":   len(linked_signal_ids),
            "orphaned":         total_signals - len(linked_signal_ids),
            "consumption_rate": round(len(linked_signal_ids) / max(total_signals, 1), 3),
        },
        "tensions": {
            "total":          total_tensions,
            "linked_to_case": len(linked_tension_ids),
            "orphaned":       total_tensions - len(linked_tension_ids),
            "consumption_rate": round(len(linked_tension_ids) / max(total_tensions, 1), 3),
        },
        "cases": {
            "total":            len(all_cases),
            "with_options":     cases_with_options,
            "validated":        cases_validated,
            "with_projection":  cases_with_projection,
            "completion_rate":  round(cases_validated / max(len(all_cases), 1), 3),
        },
        "drift": {
            "total_events":   total_drift,
            "resolved":       resolved_drift,
            "unresolved":     total_drift - resolved_drift,
            "resolution_rate": round(resolved_drift / max(total_drift, 1), 3),
        },
        # Convenience aggregates for the quality dashboard template
        "totals": {
            "cases":            len(all_cases),
            "signals_linked":   len(linked_signal_ids),
            "signals_orphaned": total_signals - len(linked_signal_ids),
            "passages_linked":  len(linked_signal_ids),  # proxy: signals ≈ passages consumed
        },
        "summary": (
            f"{len(linked_signal_ids)}/{total_signals} signals and "
            f"{len(linked_tension_ids)}/{total_tensions} tensions consumed by decision cases."
        ),
    }
