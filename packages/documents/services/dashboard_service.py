"""
Signal Intelligence Dashboard Service.

Computes per-BT PPSD curve data from validated Signals,
aggregated up through the DOM hierarchy with IMP-weighted averages.

Spec: SPEC-signal-intelligence-dashboard.md
"""
from __future__ import annotations
from core.timeutil import utcnow

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session


# ── Intensity weights ─────────────────────────────────────────────────────────
_INTENSITY = {"strong": 3, "moderate": 2, "weak": 1}
_DIRECTION_MULT = {"reinforcement": 1, "degradation": -1, "uncertain": 0}
_PPSD = ("People", "Process", "System", "Data")
_PPSD_MAP = {"people": "People", "process": "Process", "system": "System", "data": "Data"}


def _month_label(dt: datetime) -> str:
    return dt.strftime("%b %Y")


def get_dashboard_data(
    db: Session,
    *,
    project_id: int,
    tenant_id: str = "default",
    months: int = 12,
    imp_threshold: int = 4,
) -> dict:
    """
    Compute the Signal Intelligence Dashboard payload.

    Returns a DashboardPayload dict compatible with the TypeScript interface
    defined in SPEC-signal-intelligence-dashboard.md §3.4.
    """
    from core.models import Signal, ProjectEdge, ProjectNode, DOMActivation

    # ── 1. Time window ────────────────────────────────────────────────────────
    now = utcnow()
    period_start = (now - timedelta(days=months * 30)).replace(
        day=1, hour=0, minute=0, second=0, microsecond=0
    )

    # ── 2. Load validated signals in window ───────────────────────────────────
    signals = (
        db.query(Signal)
        .filter(
            Signal.project_id == project_id,
            Signal.status == "validated",
            Signal.dc_anchor_id.isnot(None),
            Signal.ppsd_dimension.isnot(None),
            Signal.created_at >= period_start,
        )
        .all()
    )

    # ── 3. Group signals by (dc_anchor_id, ppsd_dim, month) ──────────────────
    # dc_scores[dc_id][dim][month_label] = list of weighted scores
    dc_scores: dict = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))

    for sig in signals:
        dim = _PPSD_MAP.get((sig.ppsd_dimension or "").lower())
        if not dim:
            continue
        intensity = _INTENSITY.get((sig.intensity or "").lower(), 1)
        direction = _DIRECTION_MULT.get((sig.direction or "").lower(), 0)
        score = intensity * (1 if direction >= 0 else -1) * abs(direction if direction != 0 else 1)
        month = _month_label(sig.created_at or now)
        dc_scores[sig.dc_anchor_id][dim][month].append(score)

    # ── 4. Build month axis ──────────────────────────────────────────────────
    month_axis: list[str] = []
    cur = period_start
    for _ in range(months):
        month_axis.append(_month_label(cur))
        # advance one month
        if cur.month == 12:
            cur = cur.replace(year=cur.year + 1, month=1)
        else:
            cur = cur.replace(month=cur.month + 1)

    # ── 6. Load BT→CC→BP→DC structure from project edges ────────────────────
    # Collect BT nodes
    bt_nodes = (
        db.query(ProjectNode)
        .filter(
            ProjectNode.project_id == project_id,
            ProjectNode.level == "business_target",
        )
        .all()
    )

    # Edges keyed by source_id
    all_edges = (
        db.query(ProjectEdge)
        .filter(
            ProjectEdge.project_id == project_id,
            ProjectEdge.impact.isnot(None),
        )
        .all()
    )

    # Impact label → numeric
    _IMP_NUM = {
        "critical": 5, "highly_significant": 4,
        "significant": 3, "some_value": 2, "no_value": 1,
    }

    by_node, by_source = defaultdict(list), defaultdict(list)
    for e in all_edges:
        by_source[e.source_id].append(e)
        if e.source_type == "project_node":
            by_node[e.source_id].append(e)

    # ── 7. Activated DC dom_node_ids ─────────────────────────────────────────
    activated_dc_ids = {
        a.dom_node_id
        for a in db.query(DOMActivation)
        .filter(DOMActivation.project_id == project_id)
        .all()
    }

    # ── 8. Build per-BT dashboard items ──────────────────────────────────────
    items = []

    for bt in bt_nodes:
        bt_str_id = str(bt.id)
        cc_edges = by_node[bt_str_id]

        # Collect CC → BP → DC chains
        dc_imp_list: list[tuple[str, float]] = []  # (dc_anchor_id, imp_weight)
        cc_count = len(cc_edges)
        bp_ids: set[str] = set()

        for cc_edge in cc_edges:
            cc_id = cc_edge.target_id
            bp_edges = by_node[cc_id]
            for bp_edge in bp_edges:
                bp_id = bp_edge.target_id
                bp_ids.add(bp_id)
                dc_edges = by_source[bp_id]
                for dc_edge in dc_edges:
                    dc_id = dc_edge.target_id  # this is a dom_node id
                    imp = _IMP_NUM.get(dc_edge.impact or "", 1)
                    if imp >= imp_threshold:
                        dc_imp_list.append((dc_id, imp))

        if not dc_imp_list:
            continue

        # Weighted average PPSD series across eligible DCs
        total_weight = sum(w for _, w in dc_imp_list)
        weights: dict = defaultdict(float)          # a DC reached by several paths weighs the sum of them
        for dc_id, weight in dc_imp_list:
            weights[dc_id] += weight
        agg_series: list[dict] = []
        for i, month in enumerate(month_axis):
            row: dict[str, Any] = {"month": month}
            for dim in _PPSD:
                weighted_sum = 0.0
                for dc_id, weight in weights.items():
                    dc_val = dc_scores[dc_id][dim].get(month, [])
                    val = sum(dc_val) / len(dc_val) if dc_val else 0
                    normalized = min(100, max(0, (val + 3) / 6 * 100))
                    weighted_sum += normalized * weight
                row[dim] = round(weighted_sum / total_weight) if total_weight else 0
            agg_series.append(row)

        # Direction classification per PPSD dim
        def _classify(series_key: str, rows=agg_series) -> str:
            vals = [r[series_key] for r in rows]
            if len(vals) < 2:
                return "flat"
            delta = vals[-1] - vals[0]
            if delta > 3:
                return "up"
            if delta < -3:
                return "down"
            return "flat"

        directions = {dim: _classify(dim) for dim in _PPSD}

        items.append({
            "bt_id": str(bt.id),
            "bt_label": bt.name,
            "cc_count": cc_count,
            "bp_count": len(bp_ids),
            "dc_eligible_count": len(set(dc_id for dc_id, _ in dc_imp_list)),
            "series": agg_series,
            "directions": directions,
        })

    return {
        "data": items,
        "meta": {
            "project_id": project_id,
            "period_start": period_start.isoformat(),
            "period_end": now.isoformat(),
            "signal_count": len(signals),
            "last_updated": now.isoformat(),
            "months": months,
            "imp_threshold": imp_threshold,
        },
    }
