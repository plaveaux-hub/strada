"""
excom_service — EXCOM Dashboard data aggregation (GAP-04, v0.21)

Produces the four EXCOM views from existing STRADA data:
  1. bt_alignment       — BT → CC → BP → DC chain with DC state
  2. roadmap_exposure   — DCs flagged on in-progress nodes
  3. budget_risk        — DC portfolio with budget + risk indicators
  4. tensions_excom     — Active tensions re-framed in business language

All queries are read-only. No mutations.
"""
from core.timeutil import utcnow

import logging
from typing import Optional

from sqlalchemy.orm import Session
from core.ai_json import JSON_INVALID, safe_json_field

from core.models import (
    ProjectNode, ProjectEdge, DOMNode, DOMActivation,
    DCStateIndicator, SignalTension,
    Signal,
)

logger = logging.getLogger("strada.excom")

# Impact score numeric mapping (higher = more important)
_IMPACT_SCORE = {
    "critical":           5,
    "highly_significant": 4,
    "significant":        3,
    "some_value":         2,
    "no_value":           1,
    None:                 0,
}

# Commitment status score: 1 = the commitment wanted by management is met, 0 = it is not.
# A commitment that has not been assessed counts as not met.
_COMMITMENT_SCORE = {"met": 1.0, "partially_met": 0.5, "not_met": 0.0, "unknown": 0.0}

# Risk = impact × (1 − commitment met)
def _risk_score(impact: Optional[str], status: Optional[str]) -> float:
    imp = _IMPACT_SCORE.get(impact, 0)
    return round(imp * (1 - _COMMITMENT_SCORE.get(status, 0.0)), 2)


# ── View 1: BT Alignment ─────────────────────────────────────────────────────

def get_bt_alignment(db: Session, *, project_id: int) -> list[dict]:
    """
    For each Business Target, traverse BT → CC → BP → DC via matrix edges,
    and enrich each DC with its current state indicators.

    Returns list of BT dicts:
    {
        bt_id, bt_name, bt_status, cc_count, bp_count, dc_count,
        alignment_score,   # 0-100 — impact-weighted share of DC commitments met
        critical_dcs: [...]  # DCs with impact=critical or highly_significant
    }
    """
    bts = (
        db.query(ProjectNode)
        .filter(
            ProjectNode.project_id == project_id,
            ProjectNode.level == "business_target",
        )
        .order_by(ProjectNode.sort_order, ProjectNode.name)
        .all()
    )

    # Everything the per-target traversal needs is read once for the project (4 queries),
    # instead of 3 to 5 queries per Business Target.
    ctx = _alignment_context(db, project_id) if bts else None
    # F-07: targets reached through a dummy CC / BP are a coarse attachment
    from packages.matrices.services.structure_service import coarse_map
    coarse_bt = coarse_map(db, project_id)["bt"] if bts else {}

    result = []
    for bt in bts:
        chain = _trace_bt_chain(db, project_id=project_id, bt=bt, ctx=ctx)
        alignment_score, critical_dcs = _compute_alignment(db, project_id, chain, ctx=ctx)
        result.append({
            "bt_id":            bt.id,
            "bt_name":          bt.name,
            "bt_description":   bt.description or "",
            "bt_status":        bt.status or "draft",
            "bt_roadmap_status": bt.roadmap_status,
            "cc_count":         len(chain["ccs"]),
            "bp_count":         len(chain["bps"]),
            "dc_count":         len(chain["dcs"]),
            "alignment_score":  alignment_score,
            "critical_dcs":     critical_dcs,
            "chain":            chain,
            "coarse":           coarse_bt.get(str(bt.id)),
        })

    return result


def _alignment_context(db: Session, project_id: int) -> dict:
    """Preload, for one project, the edges, PPSD indicators and DC labels used to trace
    every Business Target down to its Data Capabilities."""
    edges = (
        db.query(ProjectEdge)
        .filter(ProjectEdge.project_id == project_id, ProjectEdge.matrix_type.in_(("IMP", "ICT")))
        .order_by(ProjectEdge.id)
        .all()
    )
    imp_by_src: dict = {}       # BT → CC
    ict_by_src: dict = {}       # CC → BP (source is a project node)
    dc_by_src: dict = {}        # BP → DC (target is a DOM node)
    for e in edges:
        if e.matrix_type == "IMP":
            if e.source_type == "project_node":
                imp_by_src.setdefault(e.source_id, []).append(e)
            continue
        if e.source_type == "project_node":
            ict_by_src.setdefault(e.source_id, []).append(e)
        if e.target_type == "dom_node":
            dc_by_src.setdefault(e.source_id, []).append(e)

    from packages.dc_dashboard.services.unit_service import indicator_key, natives_by_anchor
    ppsd_by_dc: dict = {}       # by analysis unit: an anchor, or a native under n:<id> (V75-7)
    for ind in (
        db.query(DCStateIndicator)
        .filter(DCStateIndicator.project_id == project_id, DCStateIndicator.dimension == "ppsd")
        .all()
    ):
        ppsd_by_dc.setdefault(indicator_key(ind), []).append(ind)

    critical_ids = {
        e.target_id for lst in dc_by_src.values() for e in lst
        if e.impact in ("critical", "highly_significant")
    }
    labels = {}
    if critical_ids:
        labels = {n.id: n.label_en for n in db.query(DOMNode).filter(DOMNode.id.in_(critical_ids)).all()}
    return {"imp_by_src": imp_by_src, "ict_by_src": ict_by_src, "dc_by_src": dc_by_src,
            "ppsd_by_dc": ppsd_by_dc, "labels": labels, "nba": natives_by_anchor(db, project_id)}


def _unit_edges(dc_edges: list, nba: dict, labels: dict) -> list:
    """V75-7 (per native, no aggregate): a BP → DC edge on an anchor with natives becomes one edge per native,
    with the anchor's impact; the native is labelled with its own name and its anchor's."""
    from packages.dc_dashboard.services.unit_service import native_key
    out = []
    for e in dc_edges:
        if e["dc_id"] not in nba:
            out.append(e)
            continue
        for n in nba[e["dc_id"]]:
            k = native_key(n.id)
            labels.setdefault(k, f"{n.name} ({labels.get(e['dc_id'], e['dc_id'])})")
            out.append({**e, "dc_id": k, "anchor_id": e["dc_id"]})
    return out


def _trace_bt_chain(db: Session, *, project_id: int, bt: ProjectNode, ctx: dict | None = None) -> dict:
    """Trace BT → CC → BP → DC using ProjectEdge records (from ``ctx`` when preloaded)."""
    bt_id_str = str(bt.id)

    if ctx is not None:
        cc_ids = {e.target_id for e in ctx["imp_by_src"].get(bt_id_str, [])}
        bp_ids = {e.target_id for cc in cc_ids for e in ctx["ict_by_src"].get(cc, [])}
        dc_edges = sorted(
            {e.id: e for bp in bp_ids for e in ctx["dc_by_src"].get(bp, [])}.values(),
            key=lambda e: e.id,
        )
        return {
            "bt": {"id": bt.id, "name": bt.name},
            "ccs": list(cc_ids),
            "bps": list(bp_ids),
            "dcs": list({e.target_id for e in dc_edges}),
            "dc_edges": [
                {"dc_id": e.target_id, "bp_id": e.source_id, "impact": e.impact}
                for e in dc_edges
            ],
        }

    # BT → CC (IMP edges)
    cc_edges = (
        db.query(ProjectEdge)
        .filter(
            ProjectEdge.project_id == project_id,
            ProjectEdge.matrix_type == "IMP",
            ProjectEdge.source_id == bt_id_str,
            ProjectEdge.source_type == "project_node",
        )
        .all()
    )
    cc_ids = {e.target_id for e in cc_edges}

    # CC → BP (ICT edges)
    bp_edges = []
    if cc_ids:
        bp_edges = (
            db.query(ProjectEdge)
            .filter(
                ProjectEdge.project_id == project_id,
                ProjectEdge.matrix_type == "ICT",
                ProjectEdge.source_id.in_(cc_ids),
                ProjectEdge.source_type == "project_node",
            )
            .all()
        )
    bp_ids = {e.target_id for e in bp_edges}

    # BP → DC (ICT edges — target is dom_node)
    dc_edges = []
    if bp_ids:
        dc_edges = (
            db.query(ProjectEdge)
            .filter(
                ProjectEdge.project_id == project_id,
                ProjectEdge.matrix_type == "ICT",
                ProjectEdge.source_id.in_(bp_ids),
                ProjectEdge.target_type == "dom_node",
            )
            .all()
        )
    dc_ids = {e.target_id for e in dc_edges}

    return {
        "bt": {"id": bt.id, "name": bt.name},
        "ccs": list(cc_ids),
        "bps": list(bp_ids),
        "dcs": list(dc_ids),
        "dc_edges": [
            {"dc_id": e.target_id, "bp_id": e.source_id, "impact": e.impact}
            for e in dc_edges
        ],
    }


def _compute_alignment(db: Session, project_id: int, chain: dict, ctx: dict | None = None) -> tuple[float, list]:
    """Compute alignment score and identify critical DCs for a BT chain.

    v0.41 — 2 batch queries (was 2N queries per call).
    """
    dc_edges = chain.get("dc_edges", [])
    if not dc_edges:
        return 0.0, []

    dc_ids = list({edge["dc_id"] for edge in dc_edges})

    if ctx is not None:
        ppsd_by_dc, dom_node_map = ctx["ppsd_by_dc"], dict(ctx["labels"])
        dc_edges = _unit_edges(dc_edges, ctx["nba"], dom_node_map)
    else:
        # ── Batch 1: all PPSD indicators for these DCs ───────────────────────────
        ppsd_all = (
            db.query(DCStateIndicator)
            .filter(
                DCStateIndicator.project_id == project_id,
                DCStateIndicator.dc_anchor_id.in_(dc_ids),
                DCStateIndicator.dimension == "ppsd",
            )
            .all()
        )
        ppsd_by_dc: dict = {}
        for ind in ppsd_all:
            ppsd_by_dc.setdefault(ind.dc_anchor_id, []).append(ind)

        # ── Batch 2: DOMNode labels for critical DCs ─────────────────────────────
        critical_dc_ids = [e["dc_id"] for e in dc_edges
                           if e.get("impact") in ("critical", "highly_significant")]
        dom_node_map = {}
        if critical_dc_ids:
            dom_node_map = {
                n.id: n.label_en
                for n in db.query(DOMNode).filter(DOMNode.id.in_(critical_dc_ids)).all()
            }
        # V75-7: an anchor with natives is replaced by its natives, each read on its own levels
        from packages.dc_dashboard.services.unit_service import indicator_key, natives_by_anchor
        nba = natives_by_anchor(db, project_id, dc_ids)
        dc_edges = _unit_edges(dc_edges, nba, dom_node_map)
        nat_ids = [n.id for lst in nba.values() for n in lst]
        if nat_ids:
            for ind in (db.query(DCStateIndicator)
                        .filter(DCStateIndicator.native_id.in_(nat_ids), DCStateIndicator.dimension == "ppsd").all()):
                ppsd_by_dc.setdefault(indicator_key(ind), []).append(ind)

    total_weight = 0.0
    weighted_met = 0.0
    critical_dcs = []

    for edge in dc_edges:
        dc_id  = edge["dc_id"]
        impact = edge["impact"]
        imp_score = _IMPACT_SCORE.get(impact, 0)

        indicators = ppsd_by_dc.get(dc_id, [])
        avg_mat = (
            sum(_COMMITMENT_SCORE.get(i.current_value, 0.0) for i in indicators) / len(indicators)
            if indicators else 0.0
        )

        weighted_met += imp_score * avg_mat
        total_weight += imp_score

        if impact in ("critical", "highly_significant"):
            dc_name = dom_node_map.get(dc_id, dc_id)
            critical_dcs.append({
                "dc_id":        dc_id,
                "anchor_id":    edge.get("anchor_id", dc_id),
                "dc_name":      dc_name,
                "impact":       impact,
                "commitment_met_pct": round(avg_mat * 100),
                "risk_score":   _risk_score(impact, None),
            })

    alignment_score = (
        round((weighted_met / total_weight) * 100, 1)
        if total_weight > 0 else 0.0
    )
    critical_dcs.sort(key=lambda d: -d["risk_score"])
    return alignment_score, critical_dcs


# ── View 2: Roadmap Exposure ──────────────────────────────────────────────────

def get_roadmap_exposure(db: Session, *, project_id: int) -> list[dict]:
    """
    DCs anchored to in-progress nodes that have active tensions or degradation signals.

    Returns list of exposure items:
    {
        dc_id, dc_name, exposed_nodes, tension_count,
        degradation_signals, risk_level: high|medium|low
    }

    v0.41 — batch DOMNode + ProjectNode lookups.
    """
    # Nodes currently in progress
    in_progress = (
        db.query(ProjectNode)
        .filter(
            ProjectNode.project_id == project_id,
            ProjectNode.roadmap_status == "In Progress",
        )
        .all()
    )
    ip_ids = {str(n.id) for n in in_progress}
    if not ip_ids:
        return []

    # ProjectNode map for fast lookup
    pn_map = {str(n.id): n for n in in_progress}

    bp_in_progress = {str(n.id) for n in in_progress if n.level == "business_process"}
    dc_edges = []
    if bp_in_progress:
        dc_edges = (
            db.query(ProjectEdge)
            .filter(
                ProjectEdge.project_id == project_id,
                ProjectEdge.matrix_type == "ICT",
                ProjectEdge.source_id.in_(bp_in_progress),
                ProjectEdge.target_type == "dom_node",
            )
            .all()
        )

    if not dc_edges:
        return []

    # ── Batch: pre-load DOMNode labels for all DC IDs ────────────────────────
    dc_ids_needed = list({edge.target_id for edge in dc_edges})
    dom_node_map = {
        n.id: n for n in db.query(DOMNode).filter(DOMNode.id.in_(dc_ids_needed)).all()
    }

    # Group by DC
    dc_exposures: dict[str, dict] = {}
    for edge in dc_edges:
        dc_id = edge.target_id
        if dc_id not in dc_exposures:
            dn = dom_node_map.get(dc_id)
            dc_exposures[dc_id] = {
                "dc_id":               dc_id,
                "dc_name":             dn.label_en if dn else dc_id,
                "exposed_nodes":       [],
                "tension_count":       0,
                "degradation_signals": 0,
                "risk_level":          "low",
            }
        # BP node already in pn_map
        bp_node = pn_map.get(str(edge.source_id))
        if bp_node:
            dc_exposures[dc_id]["exposed_nodes"].append({
                "node_id":   bp_node.id,
                "node_name": bp_node.name,
                "level":     bp_node.level,
            })

    # ── Batch: tensions and degradation signals for all DC IDs ───────────────
    from sqlalchemy import func as _func

    tension_counts = dict(
        db.query(SignalTension.dc_anchor_id, _func.count(SignalTension.id))
        .filter(
            SignalTension.project_id == project_id,
            SignalTension.dc_anchor_id.in_(dc_ids_needed),
            SignalTension.status == "active",
        )
        .group_by(SignalTension.dc_anchor_id)
        .all()
    )

    degradation_counts = dict(
        db.query(Signal.dc_anchor_id, _func.count(Signal.id))
        .filter(
            Signal.project_id == project_id,
            Signal.dc_anchor_id.in_(dc_ids_needed),
            Signal.direction == "degradation",
            Signal.status.in_(["validated", "reformulated"]),
            Signal.temporal_status != "superseded",
        )
        .group_by(Signal.dc_anchor_id)
        .all()
    )

    for dc_id, item in dc_exposures.items():
        tensions   = tension_counts.get(dc_id, 0)
        degradation = degradation_counts.get(dc_id, 0)
        item["tension_count"]       = tensions
        item["degradation_signals"] = degradation
        if tensions > 0 or degradation >= 3:
            item["risk_level"] = "high"
        elif degradation >= 1:
            item["risk_level"] = "medium"
        else:
            item["risk_level"] = "low"

    exposed = sorted(dc_exposures.values(),
                     key=lambda d: (d["risk_level"] == "high", d["tension_count"]),
                     reverse=True)
    return exposed


def get_roadmap_exposure_full(db: Session, *, project_id: int) -> list[dict]:
    """
    Full DOM DC hierarchy for Roadmap Exposure tab.

    Returns ALL DOM nodes (macro_process + l2_capability + l3_sub_capability)
    in depth-first order, each carrying:
      - active: bool (DOMActivation)
      - exposed: bool (DC linked to an in-progress BP node)
      - exposed_nodes, tension_count, degradation_signals, risk_level
        → populated only when exposed=True; None otherwise

    Inactive + not exposed → italic label, N/A columns.
    Active + not exposed   → normal label, N/A columns (DC exists but not on roadmap).
    Exposed (always active in practice) → full data.

    v0.46 — DC Table Horizontal Design spec.
    """
    from sqlalchemy import func as _func

    # ── Activation index ──────────────────────────────────────────────────────
    active_ids: set = {
        act.dom_node_id
        for act in db.query(DOMActivation).filter(
            DOMActivation.project_id == project_id,
            DOMActivation.active == True,
        ).all()
    }

    # ── In-progress BP nodes → DC edges ──────────────────────────────────────
    in_progress = (
        db.query(ProjectNode)
        .filter(
            ProjectNode.project_id == project_id,
            ProjectNode.roadmap_status == "In Progress",
            ProjectNode.level == "business_process",
        )
        .all()
    )
    pn_map = {str(n.id): n for n in in_progress}
    bp_ids = set(pn_map.keys())

    exposure_map: dict[str, dict] = {}   # dc_id → exposure data
    if bp_ids:
        dc_edges = (
            db.query(ProjectEdge)
            .filter(
                ProjectEdge.project_id == project_id,
                ProjectEdge.matrix_type == "ICT",
                ProjectEdge.source_id.in_(bp_ids),
                ProjectEdge.target_type == "dom_node",
            )
            .all()
        )
        exposed_dc_ids = list({e.target_id for e in dc_edges})

        # Tensions + degradation signals batch
        tension_counts = dict(
            db.query(SignalTension.dc_anchor_id, _func.count(SignalTension.id))
            .filter(
                SignalTension.project_id == project_id,
                SignalTension.dc_anchor_id.in_(exposed_dc_ids),
                SignalTension.status == "active",
            )
            .group_by(SignalTension.dc_anchor_id)
            .all()
        ) if exposed_dc_ids else {}

        degradation_counts = dict(
            db.query(Signal.dc_anchor_id, _func.count(Signal.id))
            .filter(
                Signal.project_id == project_id,
                Signal.dc_anchor_id.in_(exposed_dc_ids),
                Signal.direction == "degradation",
                Signal.status.in_(["validated", "reformulated"]),
                Signal.temporal_status != "superseded",
            )
            .group_by(Signal.dc_anchor_id)
            .all()
        ) if exposed_dc_ids else {}

        for edge in dc_edges:
            dc_id = edge.target_id
            if dc_id not in exposure_map:
                tensions   = tension_counts.get(dc_id, 0)
                degradation = degradation_counts.get(dc_id, 0)
                if tensions > 0 or degradation >= 3:
                    risk = "high"
                elif degradation >= 1:
                    risk = "medium"
                else:
                    risk = "low"
                exposure_map[dc_id] = {
                    "exposed_nodes":       [],
                    "tension_count":       tensions,
                    "degradation_signals": degradation,
                    "risk_level":          risk,
                }
            bp_node = pn_map.get(str(edge.source_id))
            if bp_node:
                exposure_map[dc_id]["exposed_nodes"].append({
                    "node_id":   bp_node.id,
                    "node_name": bp_node.name,
                })

    # ── Full DOM tree — depth-first ───────────────────────────────────────────
    all_dom_raw = (
        db.query(DOMNode)
        .filter(DOMNode.level.in_(["macro_process", "l2_capability", "l3_sub_capability"]))
        .order_by(DOMNode.sort_order)
        .all()
    )
    children: dict = {}
    macros: list = []
    for n in all_dom_raw:
        if n.level == "macro_process":
            macros.append(n)
        else:
            children.setdefault(n.parent_id, []).append(n)

    ordered: list = []
    for macro in macros:
        ordered.append(macro)
        for l1 in children.get(macro.id, []):
            ordered.append(l1)
            for l2 in children.get(l1.id, []):
                ordered.append(l2)

    result = []
    for node in ordered:
        is_active  = node.id in active_ids
        exp        = exposure_map.get(node.id)
        is_exposed = exp is not None
        result.append({
            "dc_id":               node.id,
            "dc_name":             node.label_en or node.id,
            "dc_level":            node.level,
            "parent_id":           node.parent_id,
            "active":              is_active,
            "exposed":             is_exposed,
            "exposed_nodes":       exp["exposed_nodes"]       if exp else [],
            "tension_count":       exp["tension_count"]       if exp else None,
            "degradation_signals": exp["degradation_signals"] if exp else None,
            "risk_level":          exp["risk_level"]          if exp else None,
        })
    return result


# ── View 3: Budget/Risk Portfolio ────────────────────────────────────────────

def get_budget_risk(db: Session, *, project_id: int) -> dict:
    """
    DC portfolio with budget and risk indicators.

    Returns ALL DOM DC nodes (macro_process + l2_capability + l3_sub_capability),
    each enriched with activation status and — for active ones — budget/commitment/risk.
    Inactive nodes carry active=False and N/A values.

    Returns:
    {
        total_dcs, funded_count, unfunded_count, partial_count, high_risk_count,
        dcs: [{
            dc_id, dc_name, dc_level,   # level: "macro_process"|"l2_capability"|"l3_sub_capability"
            parent_id, sort_order,
            active,                      # bool — from DOMActivation
            budget_status, budget_allocated, commitment_met_pct, risk_score, do_cycle_state,
        }]
    }

    v0.46 — full DOM tree, active flag, N/A for inactive nodes.
    """
    # ── Activation index ──────────────────────────────────────────────────────
    activations = (
        db.query(DOMActivation)
        .filter(
            DOMActivation.project_id == project_id,
            DOMActivation.active == True,
        )
        .all()
    )
    active_ids: set = {act.dom_node_id for act in activations}
    active_id_list = list(active_ids)

    # ── All DOM nodes — indexed by id and parent ─────────────────────────────
    all_dom_raw = (
        db.query(DOMNode)
        .filter(DOMNode.level.in_(["macro_process", "l2_capability", "l3_sub_capability"]))
        .order_by(DOMNode.sort_order)
        .all()
    )
    # Index by id and by parent for tree traversal
    children: dict = {}   # parent_id -> [child nodes sorted by sort_order]
    macros: list = []
    for n in all_dom_raw:
        if n.level == "macro_process":
            macros.append(n)
        else:
            children.setdefault(n.parent_id, []).append(n)

    # Build depth-first ordered list: L0 → L1s → L2s → next L0…
    all_dom: list = []
    for macro in macros:
        all_dom.append(macro)
        for l1 in children.get(macro.id, []):
            all_dom.append(l1)
            for l2 in children.get(l1.id, []):
                all_dom.append(l2)

    # ── Indicators for active DCs only ────────────────────────────────────────
    by_dc: dict = {}
    if active_id_list:
        all_indicators = (
            db.query(DCStateIndicator)
            .filter(
                DCStateIndicator.project_id == project_id,
                DCStateIndicator.dc_anchor_id.in_(active_id_list),
                DCStateIndicator.dimension.in_(["budget", "ppsd", "do_cycle"]),
            )
            .all()
        )
        for ind in all_indicators:
            by_dc.setdefault(ind.dc_anchor_id, {}).setdefault(ind.dimension, []).append(ind)

    dcs = []
    funded_count = unfunded_count = partial_count = high_risk_count = 0
    active_count = 0

    for node in all_dom:
        dc_id   = node.id
        dc_name = node.label_en or dc_id
        is_active = dc_id in active_ids

        if is_active:
            active_count += 1
            dc_inds = by_dc.get(dc_id, {})

            budget_inds      = dc_inds.get("budget", [])
            budget_ind       = budget_inds[0] if budget_inds else None
            budget_status    = budget_ind.current_value if budget_ind else "unknown"
            budget_allocated = budget_ind.budget_allocated if budget_ind else None

            ppsd_inds = dc_inds.get("ppsd", [])
            mat_avg   = (
                sum(_COMMITMENT_SCORE.get(i.current_value, 0.0) for i in ppsd_inds) / len(ppsd_inds)
                if ppsd_inds else 0.0
            )

            do_inds  = dc_inds.get("do_cycle", [])
            do_state = do_inds[0].current_value if do_inds else "not_started"

            budget_risk_factor = {"unfunded": 1.0, "unknown": 0.8,
                                  "partial": 0.5, "funded": 0.0}.get(budget_status, 0.8)
            unmet_factor = 1 - mat_avg
            risk_score = round((budget_risk_factor + unmet_factor) / 2 * 100, 1)

            if budget_status == "funded":
                funded_count += 1
            elif budget_status == "unfunded":
                unfunded_count += 1
            elif budget_status == "partial":
                partial_count += 1
            if risk_score >= 60:
                high_risk_count += 1
        else:
            budget_status    = None
            budget_allocated = None
            mat_avg          = None
            do_state         = None
            risk_score       = None

        dcs.append({
            "dc_id":            dc_id,
            "dc_name":          dc_name,
            "dc_level":         node.level,
            "parent_id":        node.parent_id,
            "sort_order":       node.sort_order or 0,
            "active":           is_active,
            "budget_status":    budget_status,
            "budget_allocated": budget_allocated,
            "commitment_met_pct": round(mat_avg * 100) if mat_avg is not None else None,
            "risk_score":       risk_score,
            "do_cycle_state":   do_state,
        })

    return {
        "total_dcs":       active_count,
        "funded_count":    funded_count,
        "unfunded_count":  unfunded_count,
        "partial_count":   partial_count,
        "high_risk_count": high_risk_count,
        "dcs":             dcs,
    }


# ── View 4: Tensions EXCOM ────────────────────────────────────────────────────

def get_tensions_excom(db: Session, *, project_id: int) -> list[dict]:
    """
    Active tensions re-framed in business language.
    For each tension, identify which BTs are exposed via the DC chain.

    Returns list:
    {
        tension_id, dc_id, dc_name, direction_a, direction_b,
        reason, detected_at,
        exposed_bts: [{bt_id, bt_name}],
        business_impact: str  — generated description
    }
    """
    tensions = (
        db.query(SignalTension)
        .filter(
            SignalTension.project_id == project_id,
            SignalTension.status == "active",
        )
        .order_by(SignalTension.detected_at.desc())
        .limit(50)
        .all()
    )

    if not tensions:
        return []

    # Batch DOMNode labels
    dc_ids_t = list({t.dc_anchor_id for t in tensions if t.dc_anchor_id})
    dom_node_map_t = {
        n.id: n.label_en
        for n in db.query(DOMNode).filter(DOMNode.id.in_(dc_ids_t)).all()
    }

    result = []
    for t in tensions:
        dc_name = dom_node_map_t.get(t.dc_anchor_id, t.dc_anchor_id)

        # Find BTs exposed via DC chain (reverse: DC → BP → CC → BT)
        exposed_bts = _find_exposed_bts(db, project_id=project_id,
                                        dc_anchor_id=t.dc_anchor_id)

        # Business impact sentence
        dim_a = t.dimension_a or "?"
        dim_b = t.dimension_b or "?"
        re_name = None
        if t.kind == "expired_promise":
            re_node = db.get(ProjectNode, t.re_node_id) if t.re_node_id else None
            re_name = re_node.name if re_node else None
            impact_desc = (
                f"An announced outcome of '{re_name or 'a realization'}', which relies on {dc_name}, "
                f"was due and its period is over. Check what was actually delivered before "
                f"relying on it in roadmap commitments."
            )
        else:
            impact_desc = (
                f"Contradictory signals on {dc_name}: "
                f"one {dim_a}-dimension signal indicates {t.direction_a}, "
                f"another {dim_b}-dimension signal indicates {t.direction_b}. "
                f"Resolution required before roadmap commitments can be confirmed."
            )

        result.append({
            "tension_id":      t.id,
            "dc_id":           t.dc_anchor_id,
            "dc_name":         dc_name,
            "direction_a":     t.direction_a,
            "direction_b":     t.direction_b,
            "signal_a_id":     t.signal_a_id,
            "signal_b_id":     t.signal_b_id,
            "kind":            t.kind or "contradiction",
            "re_node_id":      t.re_node_id,
            "re_node_name":    re_name,
            "status":          t.status,
            "reason":          t.reason,
            "detected_at":     t.detected_at.isoformat() if t.detected_at else None,
            "exposed_bts":     exposed_bts,
            "business_impact": impact_desc,
        })

    return result


def _find_exposed_bts(
    db: Session, *, project_id: int, dc_anchor_id: str
) -> list[dict]:
    """Reverse-traverse DC → BP → CC → BT to find exposed Business Targets."""
    # DC → BP (reverse ICT)
    bp_edges = (
        db.query(ProjectEdge)
        .filter(
            ProjectEdge.project_id == project_id,
            ProjectEdge.matrix_type == "ICT",
            ProjectEdge.target_id == dc_anchor_id,
            ProjectEdge.target_type == "dom_node",
        )
        .all()
    )
    bp_ids = {e.source_id for e in bp_edges}
    if not bp_ids:
        return []

    # BP → CC (reverse ICT)
    cc_edges = (
        db.query(ProjectEdge)
        .filter(
            ProjectEdge.project_id == project_id,
            ProjectEdge.matrix_type == "ICT",
            ProjectEdge.target_id.in_(bp_ids),
        )
        .all()
    )
    cc_ids = {e.source_id for e in cc_edges}
    if not cc_ids:
        return []

    # CC → BT (reverse IMP)
    bt_edges = (
        db.query(ProjectEdge)
        .filter(
            ProjectEdge.project_id == project_id,
            ProjectEdge.matrix_type == "IMP",
            ProjectEdge.target_id.in_(cc_ids),
        )
        .all()
    )
    bt_ids = {e.source_id for e in bt_edges}
    if not bt_ids:
        return []

    bts = (
        db.query(ProjectNode)
        .filter(
            ProjectNode.project_id == project_id,
            ProjectNode.id.in_([int(i) for i in bt_ids if i.isdigit()]),
        )
        .all()
    )
    return [{"bt_id": bt.id, "bt_name": bt.name} for bt in bts]


# ── Full EXCOM payload ────────────────────────────────────────────────────────

def get_temporal_summary(db: Session, *, project_id: int) -> dict:
    """
    Temporal enrichment for ExCom — v0.31 (P4).

    Returns:
    {
        baseline_run:       {id, period_label, period_start, period_end}
        active_run:         {id, period_label, ...}
        collection_runs:    [{id, period_label, is_baseline, status}]
        node_evolution:     {new: N, removed: N, unchanged: N}  — baseline vs active
        signal_persistence: [{dc_anchor_id, dc_label, signal_count, oldest_days, description}]
            — validated signals present since the baseline, still unresolved
        score_delta_summary: {new: N, changed: N, removed: N}  — matrix cells changed
        open_projections:   [{dc_anchor_id, dc_label, horizon_periods, horizon_date, projected_state}]
        dm_profile:         {global_score, dimensions: {...}}  — DM radar scores
        tif_overview:       {avg_accuracy, avg_stability, silent_drift_count, open_projections}
    }
    """
    from core.models import (
        Signal, DOMNode, FutureProjection,
    )
    from packages.collection_runs.services.collection_run_service import (
        list_runs as _list_runs,
        get_baseline_run as _get_baseline_run,
        get_active_run as _get_active_run,
        compute_node_deltas,
        get_score_delta,
    )
    from packages.tif.services.tif_service import (
        get_project_tif_overview,
        compute_dm_performance_profile,
    )

    collection_runs = _list_runs(db, project_id=project_id)
    baseline_run    = _get_baseline_run(db, project_id=project_id)
    active_run      = _get_active_run(db, project_id=project_id)

    def _run_dict(r):
        if not r: return None
        return {
            "id":           r.id,
            "period_label": r.period_label,
            "period_start": r.period_start or "",
            "period_end":   r.period_end or "",
            "is_baseline":  r.is_baseline,
            "status":       r.status,
        }

    runs_list = [_run_dict(r) for r in collection_runs]

    # ── Node evolution (baseline vs active) ──────────────────────────────
    node_evolution = {"new": 0, "removed": 0, "unchanged": 0}
    if baseline_run and active_run and baseline_run.id != active_run.id:
        try:
            delta = compute_node_deltas(
                db, project_id=project_id,
                run_a_id=baseline_run.id, run_b_id=active_run.id,
            )
            node_evolution = delta.get("counts", node_evolution)
        except Exception as _e:
            logger.debug("get_temporal_summary: node_evolution failed: %s", _e)

    # ── Score delta summary (baseline vs active) ──────────────────────────
    score_delta_summary = {"new": 0, "changed": 0, "removed": 0}
    if baseline_run and active_run and baseline_run.id != active_run.id:
        try:
            deltas = get_score_delta(
                db, project_id=project_id,
                run_a_id=baseline_run.id, run_b_id=active_run.id,
            )
            for d in deltas:
                s = d.get("delta_status", "")
                if s in score_delta_summary:
                    score_delta_summary[s] += 1
        except Exception as _e:
            logger.debug("get_temporal_summary: score_delta failed: %s", _e)

    # ── Persistent signals (validated since baseline, still open) ─────────
    signal_persistence = []
    try:
        now = utcnow()
        # Signals validated + anchored on a DC + created in baseline period
        persistent_sigs = (
            db.query(Signal)
            .filter(
                Signal.project_id == project_id,
                Signal.status.in_(["validated", "reformulated"]),
                Signal.temporal_status.notin_(["superseded", "resolved"]),
            )
            .order_by(Signal.created_at.asc())
            .all()
        )
        # Group by analysis unit (V75-7: each native its own line), take the oldest signal per unit
        from packages.dc_dashboard.services.unit_service import group_signals
        for _key, dc_id, dc_label, sigs in sorted(group_signals(db, project_id, persistent_sigs),
                                                  key=lambda g: -len(g[3]))[:10]:
            oldest = min(sigs, key=lambda s: s.created_at)
            days = (now - oldest.created_at).days if oldest.created_at else 0
            signal_persistence.append({
                "dc_anchor_id": dc_id,
                "dc_label":     dc_label,
                "signal_count": len(sigs),
                "oldest_days":  days,
                "description":  oldest.description[:120] if oldest.description else "",
                "direction":    oldest.direction or "uncertain",
            })
    except Exception as _e:
        logger.debug("get_temporal_summary: signal_persistence failed: %s", _e)

    # ── Open projections ──────────────────────────────────────────────────
    open_projections = []
    try:
        proj_rows = (
            db.query(FutureProjection)
            .filter(
                FutureProjection.project_id == project_id,
                FutureProjection.realized_state.is_(None),
            )
            .order_by(FutureProjection.horizon_date.asc().nullslast())
            .limit(8)
            .all()
        )
        dc_ids_proj = list({p.dc_anchor_id for p in proj_rows})
        if dc_ids_proj:
            dn_rows = db.query(DOMNode).filter(DOMNode.id.in_(dc_ids_proj)).all()
            dn_map = {n.id: n for n in dn_rows}
        else:
            dn_map = {}

        import json as _j
        for p in proj_rows:
            dn = dn_map.get(p.dc_anchor_id)
            ps = {}
            try: ps = _j.loads(p.projected_state) if p.projected_state else {}
            except Exception as _exc:  # noqa: silent — intentional fallback
                logging.getLogger(__name__).debug("ignored: %s", _exc)
            open_projections.append({
                "dc_anchor_id":   p.dc_anchor_id,
                "dc_label":       dn.label_en if dn else p.dc_anchor_id,
                "horizon_periods": p.horizon_periods,
                "horizon_date":   p.horizon_date.strftime("%Y-%m-%d") if p.horizon_date else "",
                "projected_state": ps,
                "projected_at":   p.projected_at.strftime("%Y-%m-%d") if p.projected_at else "",
            })
    except Exception as _e:
        logger.debug("get_temporal_summary: open_projections failed: %s", _e)

    # ── TIF overview & DM Profile ─────────────────────────────────────────
    try:
        tif_overview = get_project_tif_overview(db, project_id=project_id)
    except Exception:
        tif_overview = {"computed": False}

    try:
        dm_profile = compute_dm_performance_profile(db, project_id=project_id)
    except Exception:
        dm_profile = {"computed": False}

    return {
        "baseline_run":        _run_dict(baseline_run),
        "active_run":          _run_dict(active_run),
        "collection_runs":     runs_list,
        "node_evolution":      node_evolution,
        "score_delta_summary": score_delta_summary,
        "signal_persistence":  signal_persistence,
        "open_projections":    open_projections,
        "tif_overview":        tif_overview,
        "dm_profile":          dm_profile,
    }


def get_strong_signals_excom(db: Session, *, project_id: int) -> list:
    """
    v0.40 — Organisational facts for ExCom.

    Returns validated strong signals (assertion_type='declarative', is_strong=True)
    grouped by DC, sorted by DC anchor. Each entry includes the source document
    title so the COMEX can trace the fact to its origin.

    Strong signals are declarative assertions — they represent confirmed
    organisational facts (decisions, nominations, structural changes) as opposed
    to inferred signals which require analytical interpretation.

    Returns list of:
      {dc_anchor_id, dc_label, signals: [{id, description, direction,
       ppsd_dimension, temporality, signal_class, doc_title, validated_at,
       assertion_type}]}
    """
    from core.models import DocumentPassage, ProjectDocument

    try:
        strong = (
            db.query(Signal)
            .filter(
                Signal.project_id     == project_id,
                Signal.assertion_type == "declarative",
                Signal.signal_class.in_(("decision", "contextual", "operational")),
                Signal.status.in_(["validated", "reformulated"]),
                Signal.temporal_status.notin_(["superseded", "resolved"]),
            )
            .order_by(Signal.dc_anchor_id, Signal.created_at.asc())
            .all()
        )
    except Exception:
        return []

    if not strong:
        return []


    # Fetch document titles via passage → document
    passage_ids = [s.source_passage_id for s in strong if s.source_passage_id]
    doc_title_map: dict = {}
    if passage_ids:
        passages = (
            db.query(DocumentPassage.id, ProjectDocument.title, ProjectDocument.filename)
            .join(ProjectDocument, DocumentPassage.document_id == ProjectDocument.id)
            .filter(DocumentPassage.id.in_(passage_ids))
            .all()
        )
        doc_title_map = {
            p[0]: (p[1] or p[2] or "Unknown document")
            for p in passages
        }

    # Group by analysis unit (V75-7: each native its own line)
    from packages.dc_dashboard.services.unit_service import group_signals

    def row(sig):
        return {
            "id":            sig.id,
            "description":   (sig.description or "")[:200],
            "direction":     sig.direction or "uncertain",
            "ppsd_dimension": sig.ppsd_dimension or "",
            "temporality":   sig.temporality or "uncertain",
            "signal_class":  sig.signal_class or "",
            "doc_title":     doc_title_map.get(sig.source_passage_id, ""),
            "validated_at":  sig.reviewed_at.strftime("%Y-%m-%d") if sig.reviewed_at else "",
            "assertion_type": sig.assertion_type or "declarative",
        }
    return [{"dc_anchor_id": anchor, "unit": key, "dc_label": label, "signals": [row(s_) for s_ in sigs]}
            for key, anchor, label, sigs in sorted(group_signals(db, project_id, strong), key=lambda g: g[2])]


def get_excom_payload(db: Session, *, project_id: int) -> dict:
    """Assemble all EXCOM views into one payload, including SDRI trend and temporal summary."""
    from core.models import Project, SDRISnapshot
    project = db.query(Project).filter(Project.id == project_id).first()
    project_name = project.name if project else f"Project {project_id}"

    # SDRI trend — last 8 snapshots ordered chronologically
    snapshots = (
        db.query(SDRISnapshot)
        .filter(SDRISnapshot.project_id == project_id)
        .order_by(SDRISnapshot.snapshot_at.desc(), SDRISnapshot.id.desc())
        .limit(8)
        .all()
    )[::-1]
    sdri_trend = [
        {
            "date":          s.snapshot_at.strftime("%Y-%m-%d") if s.snapshot_at else None,
            "sdri_score":    round(s.sdri_score, 1),
            "ppsd_score":    round(s.ppsd_score, 1),
            "budget_score":  round(s.budget_score, 1),
            "roadmap_score": round(s.roadmap_score, 1),
        }
        for s in snapshots
    ]
    # Delta vs previous snapshot
    sdri_delta = None
    if len(sdri_trend) >= 2:
        sdri_delta = round(sdri_trend[-1]["sdri_score"] - sdri_trend[-2]["sdri_score"], 1)

    # Temporal summary (v0.31 — P4)
    try:
        temporal = get_temporal_summary(db, project_id=project_id)
    except Exception:
        temporal = {}

    return {
        "project_id":          project_id,
        "project_name":        project_name,
        "bt_alignment":        get_bt_alignment(db, project_id=project_id),
        "roadmap_exposure":    get_roadmap_exposure(db, project_id=project_id),
        "budget_risk":         get_budget_risk(db, project_id=project_id),
        "tensions_excom":      get_tensions_excom(db, project_id=project_id),
        "sdri_trend":          sdri_trend,
        "sdri_current":        sdri_trend[-1]["sdri_score"] if sdri_trend else None,
        "sdri_delta":          sdri_delta,
        "temporal":            temporal,
        "strong_signals":      get_strong_signals_excom(db, project_id=project_id),
        "decisions":           _get_decisions_summary(db, project_id=project_id),
        "ppsd_health":         _get_ppsd_health(db, project_id=project_id),
        "hs_weights":          _get_hs_weights(db, project_id=project_id),
        "annotation_context":  _get_excom_annotation_context(db, project_id=project_id),
        "re_portfolio":        _get_re_portfolio(db, project_id=project_id),
        "readiness":           get_readiness_excom(db, project_id=project_id),
    }


def get_readiness_excom(db, *, project_id: int) -> dict:
    """F-06: DCs used under uncovered risk, and accepted risks, regulatory ones shown as such
    (never folded into a score)."""
    try:
        from core.models import Stakeholder
        from packages.readiness.services.readiness_service import compute
        res = compute(db, project_id=project_id)
    except Exception as exc:  # noqa: BLE001 — the ExCom renders without this block
        logger.warning("readiness for ExCom failed for project %s: %s", project_id, exc)
        return {}
    names = {s.id: s.full_name for s in db.query(Stakeholder).filter(Stakeholder.project_id == project_id)}
    accepted = []
    for r in res["dcs"].values():
        if r.get("native"):
            continue                    # an acceptance is recorded on the anchor: listed once, there
        for a in r["valid"]:
            accepted.append({"dc": r["dc"], "label": r["label"], "nature": a.nature, "until": a.valid_until.isoformat(),
                             "by": names.get(a.accepted_by_stakeholder_id, ""), "statement": a.statement,
                             "bts": [b.name for b in r["exposure"]["bt"]]})
    accepted.sort(key=lambda x: (x["nature"] != "regulatory", x["until"]))
    uncovered = sorted(({"dc": r["dc"], "label": r["label"], "required": r["required"], "attained": r["attained"],
                         "inherited": bool(r["inherited"]), "bts": [b.name for b in r["exposure"]["bt"]]}
                        for r in res["dcs"].values() if r["status"] == "uncovered"), key=lambda x: x["dc"])
    return {"summary": res["summary"], "accepted": accepted, "uncovered": uncovered}


def _get_re_portfolio(db, *, project_id: int) -> dict:
    """Realization portfolio (plans, effects, dependencies, running cost). Never blocks the ExCom page."""
    try:
        from packages.matrices.services import re_followup_service
        return re_followup_service.portfolio(db, project_id=project_id)
    except Exception as e:  # noqa: BLE001 — a missing table on an unmigrated database must not break the dashboard
        import logging
        logging.getLogger("strada.excom").warning("re_portfolio unavailable: %s", e)
        return {}


# ── DOM-DL Decision Layer summary for ExCom (WP11) ───────────────────────────

def _get_decisions_summary(db, *, project_id: int) -> dict:
    """
    Compact decision summary injected into the ExCom payload.
    Non-destructive: returns empty dict if decision tables don't exist yet.
    """
    try:
        from core.models import DecisionCase
        cases = (
            db.query(DecisionCase)
            .filter(
                DecisionCase.project_id == project_id,
                DecisionCase.status.notin_(["closed", "abandoned"]),
            )
            .all()
        )
        return {
            "total_active":    len(cases),
            "validated":       sum(1 for c in cases if c.status == "validated"),
            "options_ready":   sum(1 for c in cases if c.status == "options_ready"),
            "no_option":       sum(1 for c in cases if c.no_option_detected),
            "level_3_pending": sum(
                1 for c in cases
                if c.impact_triage and c.impact_triage.authority_level == "level_3"
                and c.status == "options_ready"
            ),
        }
    except Exception:
        return {}


# ── FR-04-04: PPSD Health Scores for ExCom PDF/PPTX ─────────────────────────

def _get_hs_weights(db, *, project_id: int) -> dict:
    """Load PPSD Health Score weights from AppSettings (FR-04-03)."""
    try:
        from core.models import get_setting
        raw = get_setting(db, f"project:{project_id}:hs_ppsd_weights", "")
        parsed = safe_json_field(raw, default=JSON_INVALID)
        if isinstance(parsed, dict):
            return parsed
    except Exception as _exc:  # noqa: silent — intentional fallback
        logging.getLogger(__name__).debug("ignored: %s", _exc)
    return {"people": 0.25, "process": 0.25, "system": 0.25, "data": 0.25}


def _get_ppsd_health(db, *, project_id: int) -> list:
    """
    Return list of {dc_id, dc_name, ppsd: {people, process, system, data}}
    for all active DCs in the project, ordered by dc_id.

    Preload pattern — 3 queries total regardless of DC count (no N+1).
    """
    try:
        from core.models import DOMActivation, DOMNode

        # Query 1 — active DCs for this project
        activations = (
            db.query(DOMActivation)
            .filter(
                DOMActivation.project_id == project_id,
                DOMActivation.active == True,
            )
            .order_by(DOMActivation.dom_node_id)
            .all()
        )
        if not activations:
            return []

        dc_ids = [a.dom_node_id for a in activations]

        # Query 2 — all DOMNodes for those DCs in one IN()
        nodes_by_id = {
            n.id: n
            for n in db.query(DOMNode).filter(DOMNode.id.in_(dc_ids)).all()
        }

        # Query 3 — PPSD rows per analysis unit (V75-7: an anchor with natives is replaced by its natives)
        from packages.dc_dashboard.services import unit_service as us
        unit_list = us.units(db, project_id, dc_ids)
        rows_of = us.unit_indicators(db, project_id, unit_list, ["ppsd"])

        # Assemble result — pure Python, no DB calls
        result = []
        for u in unit_list:
            anchor = u["anchor_ids"][0]
            node = nodes_by_id.get(anchor)
            anchor_name = node.label_en if node else anchor
            ppsd = {"people": "unknown", "process": "unknown",
                    "system": "unknown", "data": "unknown"}
            for ind in rows_of.get(u["key"], []):
                if ind.ppsd_sub in ppsd:
                    ppsd[ind.ppsd_sub] = ind.current_value or "unknown"
            result.append({
                "dc_id":   u["key"] if u["kind"] == "anchor" else anchor,
                "unit":    u["key"],
                "dc_name": f"{u['label']} ({anchor_name})" if u["kind"] == "native" else anchor_name,
                "ppsd":    ppsd,
            })

        return result
    except Exception:
        return []


# ── WP-D-02: Annotation context for ExCom board report ───────────────────────

def _get_excom_annotation_context(db, *, project_id: int) -> dict:
    """
    Collect the top LLM-eligible annotations for the ExCom board report.

    Returns a dict keyed by object_type with top-3 annotations per type,
    sorted by llm_weight descending. Used to enrich PDF/PPTX cover notes
    and narrative sections with governed insight from analysts.

    Always returns a valid dict — never raises.
    """
    try:
        from core.pipeline.annotation_prompt_injector import get_annotation_injection

        result: dict = {}

        # Enrich strategic-level objects that appear in ExCom
        targets = [
            ("node",    None,   "Strategic Catalogue Context"),
            ("signal",  None,   "Signal Governance Context"),
            ("tension", None,   "Tension Governance Context"),
            ("excom",   str(project_id), "ExCom Board Context"),
        ]

        for obj_type, obj_id, label in targets:
            try:
                inj = get_annotation_injection(
                    project_id  = project_id,
                    object_type = obj_type,
                    object_id   = obj_id or "all",
                    db          = db,
                    max_tokens  = 400,
                )
                if not inj.is_empty:
                    result[obj_type] = {
                        "label":   label,
                        "section": inj.section.strip(),
                        "count":   inj.chunk_count,
                    }
            except Exception as _exc:
                logging.getLogger(__name__).debug("ignored: %s", _exc)  # noqa: silent — intentional fallback

        return result

    except Exception:
        return {}  # noqa: silent — intentional fallback
