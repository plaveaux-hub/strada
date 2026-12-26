"""
tif_analytics_service.py — TIF Phase 2: Pattern matching + EWMA analytics.

Provides algorithmic signal chain analysis and trajectory smoothing
as pre-processing before the LLM projection step.

Public API:
    compute_ewma_trajectory(history)  → smoothed series per PPSD sub-dimension
    detect_pattern(history)           → pattern label + confidence
    detect_changepoints(history)      → list of changepoint dicts
    build_signal_chain_summary(signals) → chain description for prompt injection
    enrich_trajectory_context(ctx)    → add analytics fields to TIF context dict
"""

import logging
from typing import Optional

logger = logging.getLogger("strada.tif.analytics")

# ── Commitment status → numeric ───────────────────────────────────────────────
_MAT = {"met": 3, "partially_met": 2, "not_met": 1, "unknown": 0}
_MAT_INV = {v: k for k, v in _MAT.items()}
_PPSD_SUBS = ("people", "process", "system", "data")


# ── EWMA ──────────────────────────────────────────────────────────────────────

def compute_ewma_trajectory(
    history: list[dict],
    alpha: float = 0.4,
) -> dict[str, list[dict]]:
    """
    Compute Exponentially Weighted Moving Average for each PPSD sub-dimension.

    Args:
        history: list of {date, dimension, from, to, ...} from build_dc_trajectory_context
        alpha:   smoothing factor (0 < α ≤ 1). Higher = more weight on recent values.
                 Default 0.4 — balanced between stability and responsiveness.

    Returns:
        {dim: [{date, raw, ewma, smoothed_label}, ...]}
    """
    by_dim: dict[str, list[dict]] = {d: [] for d in _PPSD_SUBS}
    for h in history:
        dim = h.get("dimension")
        if dim not in _PPSD_SUBS or h.get("to") not in _MAT:
            continue          # other dimension, or a journal row from before m094 (level words)
        raw_val = _MAT[h["to"]]
        by_dim[dim].append({"date": h["date"], "raw": raw_val})

    result: dict[str, list[dict]] = {}
    for dim, points in by_dim.items():
        if not points:
            continue
        ewma_val = float(points[0]["raw"])
        series = []
        for p in points:
            ewma_val = alpha * p["raw"] + (1 - alpha) * ewma_val
            series.append({
                "date":           p["date"],
                "raw":            p["raw"],
                "ewma":           round(ewma_val, 3),
                "smoothed_label": _MAT_INV.get(round(ewma_val), "partially_met"),
            })
        result[dim] = series

    return result


def ewma_trend(series: list[dict]) -> str:
    """
    Classify the EWMA trend from a single-dim series.
    Returns: 'improving' | 'stable' | 'degrading' | 'insufficient'
    """
    if len(series) < 2:
        return "insufficient"
    first = series[0]["ewma"]
    last  = series[-1]["ewma"]
    delta = last - first
    if delta > 0.3:
        return "improving"
    if delta < -0.3:
        return "degrading"
    # Check recent slope (last 3 points)
    recent = series[-3:]
    if len(recent) >= 2:
        recent_delta = recent[-1]["ewma"] - recent[0]["ewma"]
        if recent_delta > 0.2:
            return "improving"
        if recent_delta < -0.2:
            return "degrading"
    return "stable"


# ── Changepoint detection ─────────────────────────────────────────────────────

def detect_changepoints(
    ewma_by_dim: dict[str, list[dict]],
    threshold: float = 0.8,
) -> list[dict]:
    """
    Detect changepoints in EWMA series — points where the smoothed value
    shifts by more than `threshold` commitment-status steps.

    Returns list of {date, dimension, from_ewma, to_ewma, delta, type}
    sorted by date.
    """
    changepoints = []
    for dim, series in ewma_by_dim.items():
        for i in range(1, len(series)):
            delta = series[i]["ewma"] - series[i - 1]["ewma"]
            if abs(delta) >= threshold:
                changepoints.append({
                    "date":       series[i]["date"],
                    "dimension":  dim,
                    "from_ewma":  round(series[i - 1]["ewma"], 2),
                    "to_ewma":    round(series[i]["ewma"], 2),
                    "delta":      round(delta, 2),
                    "type":       "acceleration" if delta > 0 else "inflection",
                })
    changepoints.sort(key=lambda c: c["date"])
    return changepoints


# ── Pattern detection ─────────────────────────────────────────────────────────

def detect_pattern(
    history: list[dict],
    ewma_by_dim: Optional[dict] = None,
) -> dict:
    """
    Identify dominant trajectory pattern from history + EWMA.

    Pattern vocabulary (mirrors TIF prompt Step 1):
      improvement_continuous, improvement_volatile,
      stagnation, degradation_continuous, degradation_volatile,
      recovery, first_assessment, mixed

    Returns {pattern, confidence, evidence, dim_trends}
    """
    if len(history) < 2:
        return {
            "pattern":    "first_assessment",
            "confidence": "low",
            "evidence":   "Insufficient history for pattern detection.",
            "dim_trends": {},
        }

    if ewma_by_dim is None:
        ewma_by_dim = compute_ewma_trajectory(history)

    dim_trends: dict[str, str] = {}
    for dim, series in ewma_by_dim.items():
        dim_trends[dim] = ewma_trend(series)

    trends = list(dim_trends.values())
    n = len(trends)
    if n == 0:
        return {
            "pattern":    "first_assessment",
            "confidence": "low",
            "evidence":   "No PPSD sub-dimensions with data.",
            "dim_trends": dim_trends,
        }

    n_improving  = trends.count("improving")
    n_degrading  = trends.count("degrading")
    n_stable     = trends.count("stable")
    n_insuff     = trends.count("insufficient")

    # Volatility: count direction reversals in raw history
    raw_by_dim: dict[str, list[int]] = {}
    for h in history:
        dim = h.get("dimension")
        if dim in _PPSD_SUBS:
            raw_by_dim.setdefault(dim, []).append(_MAT.get(h.get("to", "unknown"), 0))

    reversals = 0
    for vals in raw_by_dim.values():
        for i in range(2, len(vals)):
            if (vals[i] - vals[i-1]) * (vals[i-1] - vals[i-2]) < 0:
                reversals += 1

    volatility_flag = reversals >= 2

    # Pattern decision
    if n_insuff == n:
        pattern, conf = "first_assessment", "low"
        evidence = "All dimensions have insufficient history."

    elif n_improving >= n // 2 + 1:
        if volatility_flag:
            pattern, conf = "improvement_volatile", "medium"
            evidence = f"{n_improving}/{n} dims improving but {reversals} reversals detected."
        else:
            pattern, conf = "improvement_continuous", "high" if len(history) >= 4 else "medium"
            evidence = f"{n_improving}/{n} dims showing consistent improvement."

    elif n_degrading >= n // 2 + 1:
        if volatility_flag:
            pattern, conf = "degradation_volatile", "medium"
            evidence = f"{n_degrading}/{n} dims degrading with {reversals} reversals."
        else:
            pattern, conf = "degradation_continuous", "high" if len(history) >= 4 else "medium"
            evidence = f"{n_degrading}/{n} dims showing consistent degradation."

    elif n_stable >= n // 2 + 1:
        # Check if previously degraded then recovered
        all_vals = [_MAT.get(h.get("to", "unknown"), 0) for h in history]
        if all_vals:
            early_avg = sum(all_vals[:len(all_vals)//2]) / (len(all_vals)//2) if len(all_vals) >= 4 else 0
            late_avg  = sum(all_vals[len(all_vals)//2:]) / (len(all_vals) - len(all_vals)//2)
            if early_avg < late_avg - 0.4:
                pattern, conf = "recovery", "medium"
                evidence = f"Stable now but improved from earlier lower state (Δ={late_avg - early_avg:.1f})."
            else:
                pattern, conf = "stagnation", "medium"
                evidence = f"{n_stable}/{n} dims stable with no clear movement."
        else:
            pattern, conf = "stagnation", "low"
            evidence = "Stable trajectory with minimal data."

    else:
        pattern, conf = "mixed", "low"
        evidence = (
            f"Mixed signals: {n_improving} improving, {n_degrading} degrading, "
            f"{n_stable} stable across {n} dims."
        )

    return {
        "pattern":    pattern,
        "confidence": conf,
        "evidence":   evidence,
        "dim_trends": dim_trends,
    }


# ── Signal chain summary ──────────────────────────────────────────────────────

def build_signal_chain_summary(signals: list[dict]) -> str:
    """
    Build a compact signal chain description for prompt injection.

    Groups signals by (ppsd_dimension, direction), counts consecutive
    same-direction signals per dimension to identify momentum chains.

    Returns multi-line string for insertion into LLM prompt.
    """
    if not signals:
        return "No strong signals found."

    # Group by dimension
    by_dim: dict[str, list[str]] = {}
    for s in signals:
        dim = s.get("ppsd_dimension") or "unknown"
        dir_ = s.get("direction") or "uncertain"
        by_dim.setdefault(dim, []).append(dir_)

    lines = []
    for dim, directions in sorted(by_dim.items()):
        if not directions:
            continue
        # Count momentum: consecutive same directions
        chains = []
        current, count = directions[0], 1
        for d in directions[1:]:
            if d == current:
                count += 1
            else:
                chains.append((current, count))
                current, count = d, 1
        chains.append((current, count))

        chain_desc = " → ".join(
            f"{c[1]}× {c[0]}" for c in chains
        )
        dominant = max(set(directions), key=directions.count)
        momentum = (
            "↑ momentum" if chains[-1][0] == "reinforcement" and chains[-1][1] >= 2
            else "↓ momentum" if chains[-1][0] == "degradation" and chains[-1][1] >= 2
            else "mixed"
        )
        lines.append(f"  {dim}: {chain_desc} [{momentum}]")

    return "\n".join(lines) if lines else "No structured chains detected."


# ── Context enrichment ────────────────────────────────────────────────────────

def enrich_trajectory_context(ctx: dict) -> dict:
    """
    Add EWMA + pattern + changepoint analytics to a TIF trajectory context dict.

    Mutates ctx in place (adds keys) and returns it.
    Called by build_dc_trajectory_context after basic data collection.
    """
    if ctx.get("insufficient"):
        return ctx

    history     = ctx.get("history", [])
    strong_sigs = ctx.get("strong_signals", [])

    # Compute analytics
    ewma_by_dim  = compute_ewma_trajectory(history)
    pattern_info = detect_pattern(history, ewma_by_dim)
    changepoints = detect_changepoints(ewma_by_dim)
    chain_summary = build_signal_chain_summary(strong_sigs)

    # EWMA trend summary per dim (compact for prompt)
    ewma_summary = {}
    for dim, series in ewma_by_dim.items():
        if series:
            ewma_summary[dim] = {
                "trend":       pattern_info["dim_trends"].get(dim, "insufficient"),
                "latest_ewma": series[-1]["ewma"],
                "smoothed":    series[-1]["smoothed_label"],
                "n_points":    len(series),
            }

    ctx["analytics"] = {
        "ewma_by_dim":   ewma_by_dim,
        "ewma_summary":  ewma_summary,
        "pattern":       pattern_info,
        "changepoints":  changepoints,
        "chain_summary": chain_summary,
    }

    logger.debug(
        "TIF analytics for %s: pattern=%s conf=%s changepoints=%d",
        ctx.get("dc_anchor_id"), pattern_info["pattern"],
        pattern_info["confidence"], len(changepoints),
    )
    return ctx
