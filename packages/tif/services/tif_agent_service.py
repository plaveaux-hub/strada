"""
tif_agent_service.py — AI-02: TIF Agent chain-of-thought projection.

Generates forward projections for a DC anchor using a structured
chain-of-thought LLM prompt. Replaces the one-shot projection approach
with a 5-step reasoning chain that is explicit and auditable.

Minimum: 2 points of DCStateHistory (not 6) — confidence is degraded
automatically when data is sparse:
  < 3 points → confidence = "low"
  3–5 points → confidence = "medium"
  ≥ 6 points → confidence = "high"

Public API:
    build_dc_trajectory_context(db, project_id, dc_anchor_id) -> dict
    generate_tif_projection(db, project_id, dc_anchor_id, api_key,
                            horizon_periods, analyst_id) -> dict
"""

import logging
from sqlalchemy.orm import Session

from core.errors import LLMBackendUnavailable

logger = logging.getLogger("strada.tif_agent")

# Minimum data points required to generate a projection
MIN_HISTORY_POINTS = 2


def build_dc_trajectory_context(
    db: Session,
    *,
    project_id: int,
    dc_anchor_id: str,
) -> dict:
    """
    Serialize the full trajectory context for a DC anchor.

    Collects:
      - DCStateHistory (PPSD dimension, chronological)
      - Strong signals that drove state changes
      - Active tensions on this DC
      - Past FutureProjection records + accuracy scores
      - CollectionRun metadata

    Returns:
      {
        "dc_anchor_id":     str,
        "history_points":   int,         # total PPSD history records
        "confidence_tier":  "low"|"medium"|"high",
        "history":          [...],       # DCStateHistory records
        "strong_signals":   [...],       # declarative signals linked to history
        "tensions":         [...],       # active tensions
        "past_projections": [...],       # FutureProjection records (realized)
        "accuracy_avg":     float|None,  # average accuracy_score of past proj
        "collection_runs":  [...],       # CollectionRun metadata
      }
    """
    from core.models import (
        DCStateHistory, DCStateIndicator, Signal, FutureProjection,
        CollectionRun,
    )
    from core.ai_json import safe_json_field
    from core.temporal import label as period_label, position as period_position

    # V75-7b: the key may name a native DC (n:<id>) — its own history, signals, tensions and projections
    unit = _resolve_unit(db, project_id, dc_anchor_id)
    nid = unit["native_id"]

    # ── 1. PPSD history ───────────────────────────────────────────────────────
    history_rows = (
        db.query(DCStateHistory)
        .filter(
            DCStateHistory.project_id   == project_id,
            (DCStateHistory.native_id == nid) if nid is not None else (DCStateHistory.dc_anchor_id == dc_anchor_id),
            DCStateHistory.dimension    == "ppsd",
            DCStateHistory.ppsd_sub.isnot(None),
        )
        .order_by(DCStateHistory.changed_at.asc())
        .all()
    )
    # On the organisation's timeline: when each change is true (effective_on), not when recorded
    from packages.dc_dashboard.services.state_service import history_day
    history_rows.sort(key=history_day)

    history_points = len(history_rows)

    if history_points < MIN_HISTORY_POINTS:
        return {
            "dc_anchor_id":    dc_anchor_id,
            "history_points":  history_points,
            "insufficient":    True,
            "min_required":    MIN_HISTORY_POINTS,
            "error":           (
                f"Not enough history to project: {history_points} point(s) found, "
                f"minimum {MIN_HISTORY_POINTS} required."
            ),
        }

    # Confidence tier based on data density
    if history_points < 3:
        confidence_tier = "low"
    elif history_points < 6:
        confidence_tier = "medium"
    else:
        confidence_tier = "high"

    # ── 2. Collect strong signals linked to history ───────────────────────────
    all_sig_ids: set = set()
    for h in history_rows:
        if h.signal_ids:
            ids = safe_json_field(h.signal_ids, default=[], expect_type=list)
            for sid in ids:
                if isinstance(sid, int):
                    all_sig_ids.add(sid)

    strong_signals = []
    if all_sig_ids:
        sigs = (
            db.query(Signal)
            .filter(
                Signal.id.in_(list(all_sig_ids)),
                Signal.assertion_type == "declarative",
            )
            .all()
        )
        for s in sigs:
            strong_signals.append({
                "signal_id":     s.id,
                "description":   s.description or "",
                "direction":     s.direction or "",
                "ppsd_dimension": s.ppsd_dimension or "",
                "temporality":   s.temporality or "",       # as seen by the author, when written
                "about":         period_label(s.valid_from, s.valid_to),   # the event or period
                "written":       s.stated_on or "",
                "position_today": period_position(s.valid_from, s.valid_to) or "",
            })

    # ── 3. Active tensions ────────────────────────────────────────────────────
    tensions = []
    try:
        from packages.documents.services.tension_service import get_tensions_for_project
        tensions = get_tensions_for_project(
            db, project_id=project_id,
            dc_anchor_id=dc_anchor_id, status="active",
            native_id=nid, native_anchor_ids=unit["anchor_ids"] if nid is not None else None,
        )
    except Exception as e:
        logger.debug("Could not load tensions for %s: %s", dc_anchor_id, e)

    # ── 4. Past projections + accuracy ───────────────────────────────────────
    past_projs = (
        db.query(FutureProjection)
        .filter(
            FutureProjection.project_id  == project_id,
            (FutureProjection.native_id == nid) if nid is not None else (
                (FutureProjection.dc_anchor_id == dc_anchor_id) & FutureProjection.native_id.is_(None)),
            FutureProjection.realized_state.isnot(None),
        )
        .order_by(FutureProjection.projected_at.desc())
        .limit(5)
        .all()
    )

    past_projections = []
    accuracy_scores = []
    for p in past_projs:
        if p.accuracy_score is not None:
            accuracy_scores.append(p.accuracy_score)
        past_projections.append({
            "projected_at":   p.projected_at.isoformat() if p.projected_at else None,
            "horizon_periods": p.horizon_periods,
            "projected_state": safe_json_field(p.projected_state, default={}, expect_type=dict),
            "realized_state":  safe_json_field(p.realized_state,  default={}, expect_type=dict),
            "accuracy_score":  p.accuracy_score,
        })

    accuracy_avg = (
        round(sum(accuracy_scores) / len(accuracy_scores), 2)
        if accuracy_scores else None
    )

    # ── 5. CollectionRun metadata ─────────────────────────────────────────────
    collection_runs_raw = (
        db.query(CollectionRun)
        .filter(CollectionRun.project_id == project_id)
        .order_by(CollectionRun.created_at.asc())
        .all()
    )
    collection_runs = [
        {
            "id":          r.id,
            "label":       r.period_label,
            "is_baseline": r.is_baseline,
            "run_type":    r.run_type,
            "closed_at":   r.closed_at.isoformat() if r.closed_at else None,
        }
        for r in collection_runs_raw
    ]

    # ── 6. Format history for prompt ─────────────────────────────────────────
    history_formatted = []
    for h in history_rows:
        history_formatted.append({
            "date":      history_day(h).strftime("%Y-%m-%d") if history_day(h) else "?",
            "dimension": h.ppsd_sub,
            "from":      h.previous_value,
            "to":        h.new_value,
            "version":   h.version,
            "reason":    (h.change_reason or "")[:200],
            "has_strong_signal": any(
                sid in all_sig_ids
                for sid in safe_json_field(h.signal_ids or "[]", default=[], expect_type=list)
            ),
        })

    dc_label, dc_desc = unit["label"], unit["description"]

    ctx = {
        "dc_anchor_id":    dc_anchor_id,
        "dc_label":        dc_label,
        "dc_description":  dc_desc,
        "native_id":       nid,
        "anchor_ids":      unit["anchor_ids"],
        "history_points":  history_points,
        "confidence_tier": confidence_tier,
        "insufficient":    False,
        "commitment_levels": {
            i.ppsd_sub: f"{i.current_level or 'not set'} → {i.commitment_level or 'not set'}"
            for i in db.query(DCStateIndicator).filter(
                DCStateIndicator.project_id == project_id,
                (DCStateIndicator.native_id == nid) if nid is not None else (
                    DCStateIndicator.dc_anchor_id == dc_anchor_id),
                DCStateIndicator.dimension == "ppsd",
            ).all() if i.ppsd_sub
        },
        "history":         history_formatted,
        "strong_signals":  strong_signals,
        "tensions":        tensions,
        "past_projections": past_projections,
        "accuracy_avg":    accuracy_avg,
        "collection_runs": collection_runs,
    }

    # TIF Phase 2: enrich with EWMA + pattern matching + changepoints
    try:
        from packages.tif.services.tif_analytics_service import enrich_trajectory_context
        ctx = enrich_trajectory_context(ctx)
    except Exception as _ana_err:
        logger.debug("TIF analytics enrichment skipped: %s", _ana_err)

    return ctx


def _resolve_unit(db: Session, project_id: int, key: str) -> dict:
    """The DC a TIF key names: an anchor id, or n:<native id> (V75-7b). A native keeps its anchors' place in the
    chain; its label is its own name with its anchor(s), its description its anchor's definition."""
    from core.models import DCNative, DOMNode
    from packages.dc_dashboard.services.unit_service import native_id_of
    nid = native_id_of(key)
    if nid is None:
        node = db.query(DOMNode).filter(DOMNode.id == key).first()
        return {"native_id": None, "anchor_ids": [key],
                "label": (node.label_en or key) if node else key,
                "description": (node.definition_en or "")[:300] if node else ""}
    native = db.query(DCNative).filter(DCNative.id == nid, DCNative.project_id == project_id).first()
    if native is None:
        raise ValueError(f"Native DC {nid} does not exist in project {project_id}.")
    from packages.dc_dashboard.services.unit_service import natives_by_anchor
    anchors = sorted(a for a, lst in natives_by_anchor(db, project_id).items() if any(n.id == nid for n in lst))
    if not anchors:
        raise ValueError(f"Native DC {nid} is not mapped to a DC anchor: it has no place in the chain to project.")
    nodes = {n.id: n for n in db.query(DOMNode).filter(DOMNode.id.in_(anchors)).all()}
    first = nodes.get(anchors[0])
    label = f"{native.name} ({', '.join((nodes[a].label_en if a in nodes else a) or a for a in anchors)})"
    desc = (getattr(native, "description", None) or (first.definition_en if first else "") or "")[:300]
    return {"native_id": nid, "anchor_ids": anchors, "label": label, "description": desc}


def generate_tif_projection(
    db: Session,
    *,
    project_id: int,
    dc_anchor_id: str,
    api_key: str,
    horizon_periods: int = 2,
    analyst_id: int = None,
) -> dict:
    """
    Generate a TIF chain-of-thought projection for a DC anchor.

    Minimum: MIN_HISTORY_POINTS (2) points of DCStateHistory.
    Confidence is set automatically based on data density.

    Returns:
      {
        "ok":             bool,
        "projection_id":  int | None,
        "pattern":        str,
        "confidence":     "high"|"medium"|"low",
        "drivers":        [str, ...],
        "narrative":      str,
        "conditions":     [str, ...],
        "horizon":        str,
        "risk_if_no_action": str,
        "data_points_used":  int,
        "error":          str | None,
      }
    """
    # 1. Build trajectory context
    ctx = build_dc_trajectory_context(
        db, project_id=project_id, dc_anchor_id=dc_anchor_id,
    )

    if ctx.get("insufficient"):
        return {"ok": False, "error": ctx["error"]}

    # 2. Build the chain-of-thought prompt
    prompt = _build_tif_prompt(ctx, horizon_periods)

    # 3. Call LLM — routes via configured backend (Ollama or Anthropic)
    try:
        from core.pipeline._anthropic import llm_call
        data = llm_call(
            {"max_tokens": 2048, "messages": [{"role": "user", "content": prompt}]},
            api_key=api_key,
            timeout=90.0,
        )
        raw  = data.get("content", [{}])[0].get("text", "")
    except LLMBackendUnavailable as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:
        logger.warning("TIF agent LLM call failed for %s: %s", dc_anchor_id, e)
        return {"ok": False, "error": f"LLM call failed: {str(e)[:120]}"}

    # 4. Parse response
    try:
        from core.ai_json import safe_parse_ai_json
        result = safe_parse_ai_json(raw, expect_type=dict)
        if not result:
            return {"ok": False, "error": "LLM returned invalid JSON"}
    except Exception as e:
        return {"ok": False, "error": f"JSON parse failed: {str(e)[:120]}"}

    # 5. Override confidence with our data-driven tier if LLM overestimates
    data_confidence = ctx["confidence_tier"]
    llm_confidence  = result.get("confidence", data_confidence)
    # Never allow LLM to claim higher confidence than data supports
    conf_rank = {"low": 0, "medium": 1, "high": 2}
    final_confidence = (
        llm_confidence
        if conf_rank.get(llm_confidence, 0) <= conf_rank.get(data_confidence, 2)
        else data_confidence
    )

    # 6. Persist as FutureProjection
    projection_id = None
    try:
        from packages.tif.services.tif_service import create_projection
        projected_state = {
            "pattern":    result.get("pattern", ""),
            "narrative":  result.get("narrative", ""),
            "confidence": final_confidence,
            "conditions": result.get("conditions", []),
            "risk":       result.get("risk_if_no_action", ""),
        }
        proj = create_projection(
            db,
            project_id        = project_id,
            dc_anchor_id      = ctx["anchor_ids"][0] if ctx.get("native_id") else dc_anchor_id,
            native_id         = ctx.get("native_id"),
            analyst_id        = analyst_id,
            horizon_periods   = horizon_periods,
            projected_state   = projected_state,
            projection_basis  = f"AI chain-of-thought — {ctx['history_points']} history points",
        )
        db.commit()
        projection_id = proj.id
    except Exception as e:
        logger.warning("Failed to persist TIF projection: %s", e)
        db.rollback()

    return {
        "ok":               True,
        "projection_id":    projection_id,
        "dc_anchor_id":     dc_anchor_id,
        "dc_label":         ctx.get("dc_label", dc_anchor_id),
        "pattern":          result.get("pattern", ""),
        "confidence":       final_confidence,
        "data_confidence":  data_confidence,   # tier from data density
        "data_points_used": ctx["history_points"],
        "drivers":          result.get("drivers", []),
        "narrative":        result.get("narrative", ""),
        "conditions":       result.get("conditions", []),
        "horizon":          result.get("horizon", f"T+{horizon_periods}"),
        "risk_if_no_action": result.get("risk_if_no_action", ""),
        "analytics":        ctx.get("analytics", {}),  # TIF Phase 2: EWMA + pattern
        "error":            None,
    }


def _build_tif_prompt(ctx: dict, horizon_periods: int) -> str:
    """
    Build the 5-step chain-of-thought TIF prompt.

    Steps:
      1. Identify dominant pattern (improvement/degradation/stagnation/volatility)
      2. Qualify driving forces (strong signals, absence of signal)
      3. Evaluate unresolved tensions as risk factors
      4. Consider data density and express appropriate confidence
      5. Formulate projection with explicit conditions
    """
    dc_label    = ctx.get("dc_label", ctx["dc_anchor_id"])
    dc_desc     = ctx.get("dc_description", "")
    n_points    = ctx["history_points"]
    conf_tier   = ctx["confidence_tier"]
    history     = ctx.get("history", [])
    tensions    = ctx.get("tensions", [])
    past_projs  = ctx.get("past_projections", [])
    accuracy    = ctx.get("accuracy_avg")
    strong_sigs = ctx.get("strong_signals", [])
    runs        = ctx.get("collection_runs", [])
    analytics   = ctx.get("analytics", {})  # TIF Phase 2

    # Format history
    commitment_text = ", ".join(
        f"{dim}: {lvl}" for dim, lvl in sorted((ctx.get("commitment_levels") or {}).items())
    ) or "not set"
    history_text = "\n".join(
        f"  [{h['date']}] {h['dimension']}: {h['from'] or 'initial'} → {h['to']}"
        + (" [STRONG SIGNAL]" if h.get("has_strong_signal") else "")
        + (f" — {h['reason'][:100]}" if h.get("reason") else "")
        for h in history
    ) or "  (no history records)"

    # Format tensions
    tensions_text = "\n".join(
        f"  - {t.get('dimension_a','?')}/{t.get('direction_a','?')} ↔ "
        f"{t.get('dimension_b','?')}/{t.get('direction_b','?')} "
        f"[{t.get('severity','medium').upper()}]"
        for t in tensions[:5]
    ) or "  None"

    # Format past projections
    past_text = "\n".join(
        f"  - Projected at {p['projected_at'][:10] if p.get('projected_at') else '?'}: "
        f"accuracy={p['accuracy_score']:.0%}" if p.get("accuracy_score") is not None
        else f"  - Projected at {p['projected_at'][:10] if p.get('projected_at') else '?'}: not yet realized"
        for p in past_projs[:3]
    ) or "  None"

    accuracy_note = (
        f"Average past accuracy: {accuracy:.0%}" if accuracy is not None
        else "No realized projections yet (first projection or none realized)"
    )

    # Confidence note for LLM
    conf_note = {
        "low":    (f"IMPORTANT: Only {n_points} history points available — minimum for projection. "
                   "Express LOW confidence. Be explicit about data sparsity in narrative."),
        "medium": (f"{n_points} history points available. Express MEDIUM confidence. "
                   "Note that the pattern may evolve as more data accumulates."),
        "high":   (f"{n_points} history points available. Sufficient for HIGH confidence "
                   "if pattern is clear and consistent."),
    }[conf_tier]

    strong_sigs_text = "\n".join(
        f"  - [about {s.get('about') or '?'}; written {s.get('written') or '?'}; "
        f"{s.get('temporality') or '?'} when written, {s.get('position_today') or '?'} today] "
        f"{s['ppsd_dimension']}/{s['direction']}: {s['description'][:120]}"
        for s in strong_sigs[:5]
    ) or "  None"

    # TIF Phase 2: inject pre-computed analytics
    analytics_section = ""
    if analytics:
        pat = analytics.get("pattern", {})
        ewma_sum = analytics.get("ewma_summary", {})
        cpts = analytics.get("changepoints", [])
        chain = analytics.get("chain_summary", "")

        ewma_text = "\n".join(
            f"  {dim}: trend={v['trend']}, latest EWMA={v['latest_ewma']:.2f} ({v['smoothed']}), {v['n_points']} pts"
            for dim, v in ewma_sum.items()
        ) or "  (no EWMA data)"

        cpt_text = "\n".join(
            f"  [{c['date']}] {c['dimension']}: {c['from_ewma']} → {c['to_ewma']} (Δ={c['delta']:+.2f}, {c['type']})"
            for c in cpts[:5]
        ) or "  None detected"

        analytics_section = f"""
## Pre-computed trajectory analytics (EWMA α=0.4 — use as supporting evidence)

**Algorithmic pattern detected:** {pat.get('pattern', '?')} (confidence: {pat.get('confidence', '?')})
Evidence: {pat.get('evidence', '')}

**EWMA smoothed trends per PPSD sub-dimension:**
{ewma_text}

**Changepoints (EWMA shift ≥ 0.8 commitment-status steps):**
{cpt_text}

**Signal momentum chains:**
{chain}

NOTE: These analytics are pre-computed from your historical data. Use them to
calibrate Step 1 (pattern) and Step 2 (forces) — but apply your own judgment.
If the algorithmic pattern conflicts with the raw history, explain why in narrative.
"""

    prompt = f"""You are the STRADA TIF (Temporal Intelligence Framework) agent.
Your role is to generate a structured forward projection for a Data Capability (DC)
based on its observed PPSD trajectory and contextual signals.

## DC under analysis
Name: {dc_label}
Description: {dc_desc or "No description available."}
DC Anchor ID: {ctx["dc_anchor_id"]}

## How to read the PPSD values
Each PPSD dimension (people, process, system, data) carries a current level (where the organisation
stands today, as assessed) and a target level wanted by management, each leading, on_par, basic or
absent. The status below is computed from the gap between the two: met (target reached),
partially_met (one step short) or not_met. Signals move the current level; never project a change
of the target level, which is a management decision.
The trajectory below is the status over time. An entry holding a level word predates this
vocabulary and records a former observed level, not a status.
Current → target levels today: {commitment_text}

## How to read the times
Dates in the trajectory are when each change is true of the organisation (the period its signals
speak of), not when it was recorded. Each signal carries what it is about (an event or a period),
when it was written, how the author saw it then (past / present / planned) and where it sits today.
A "planned" signal whose period is now past is an expired promise: do not treat it as still to come.

## Observed PPSD trajectory ({n_points} data points)
{history_text}

## Strong signals (declarative assertions that drove state changes)
{strong_sigs_text}

## Active unresolved tensions
{tensions_text}

## Past projections and accuracy
{past_text}
{accuracy_note}

## Analytical collection runs
{", ".join(r["label"] for r in runs) or "None"}

## Data density note
{conf_note}
{analytics_section}
---

## Your task: 5-step chain-of-thought projection

Work through each step explicitly before forming your conclusion.

**Step 1 — Pattern identification**
What is the dominant trajectory pattern across the {n_points} history points?
Choose: improvement_continuous / improvement_volatile / stagnation / degradation_continuous /
        degradation_volatile / recovery / first_assessment (only 2 points, direction unclear)

**Step 2 — Driving forces**
What are the key forces behind this trajectory?
- Which PPSD dimensions are moving? In which direction?
- Are strong signals present (declarative facts)?
- Which dimensions have NO signal (silent = potentially fragile)?

**Step 3 — Tension risk assessment**
Do active tensions represent a risk to the projected trajectory?
Could they accelerate degradation or create volatility?

**Step 4 — Confidence calibration**
Given the data density ({n_points} points, tier: {conf_tier}):
- What is your honest confidence level? Do not exceed the data tier.
- What conditions would change your projection?

**Step 5 — Projection formulation**
Formulate the projection for horizon T+{horizon_periods} analytical cycles.

---

Return ONLY valid JSON, no markdown, no preamble:

{{
  "pattern":    "one of the patterns listed in Step 1",
  "confidence": "high" | "medium" | "low",
  "drivers": [
    "2-4 specific driving forces, each 1 sentence"
  ],
  "narrative": "3-5 sentence projection narrative in English, grounded in the data",
  "conditions": [
    "2-3 conditions that must hold for the projection to materialize"
  ],
  "horizon": "T+{horizon_periods} cycles",
  "risk_if_no_action": "1-2 sentences on the risk if trajectory continues unaddressed"
}}

Return ONLY valid JSON."""

    return prompt
