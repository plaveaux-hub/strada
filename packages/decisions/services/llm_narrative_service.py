"""
packages/decisions/services/llm_narrative_service.py
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

STRADA Automation — Improvements 3 & 6
LLM drafting of the Decision Brief and the ExCom summary
===================================================

Improvement 3 — Decision Brief auto-drafted by LLM
    Produces a genuine narrative draft (CDO context, causal synthesis,
    constraints, recommendation level) from the case's structured
    context: source signal, DC, commitment status, tensions, causal tree, severity.
    Endpoint : POST /decisions/{case_id}/brief/generate-with-ai

Improvement 6 — Narrative ExCom summary
    Transforme le JSON du Decision Pack (CadencedReview) en texte de
    ExCom presentation readable in 90 seconds: portfolio, critical cases,
    trade-offs, reversibility flags, recommendation.
    Endpoint : POST /reviews/{review_id}/generate-narrative

Both functions use the LLM backend configured in AppSettings
(llm.backend = anthropic | ollama | mock) via l'infrastructure existante
_anthropic_post_with_retry + build_cached_payload.

Garde-fous :
  - Generated brief flagged ai_generated=True in analyst_notes
  - Initial status always 'draft' (never 'reviewed' automatically)
  - If LLM backend not configured (api_key absent) → explicit ValueError
  - Timeout : 60s brief, 45s ExCom narrative
  - LLM response truncated to 3000 chars for brief, 2000 for ExCom

Public API
----------
  generate_brief_with_llm(db, case_id, user_id)       → DecisionBrief
  generate_excom_narrative(db, review_id, user_id)     → str   (texte narratif)
"""

from __future__ import annotations
from core.timeutil import utcnow

import json
import logging
from typing import Optional

from sqlalchemy.orm import Session
from core.ai_json import JSON_INVALID, safe_json_field

from core.models import (
    DecisionCase,
    DecisionBrief,
    CausalTree,
    DCStateIndicator,
    DOMNode,
    get_setting,
)

logger = logging.getLogger("strada.decisions.llm_narrative")

# ── Constants ──────────────────────────────────────────────────────────────────
_BRIEF_MAX_CHARS    = 3000
_EXCOM_MAX_CHARS    = 2000
_BRIEF_MAX_TOKENS   = 1200
_EXCOM_MAX_TOKENS   = 900


# ══════════════════════════════════════════════════════════════════════════════
# Shared LLM call helper
# ══════════════════════════════════════════════════════════════════════════════

def _call_llm(
    db: Session,
    system_prompt: str,
    user_content: str,
    max_tokens: int = 1000,
    timeout: float = 60.0,
) -> str:
    """
    Call the configured LLM backend and return the text response.

    Reuses the existing _anthropic_post_with_retry infrastructure so all
    backend switching (anthropic / ollama / mock) is transparent.

    Raises:
        ValueError  — if anthropic backend selected but api_key not configured
        RuntimeError — if LLM call fails after retries
    """
    from core.pipeline._anthropic import (
        _anthropic_post_with_retry,
        build_cached_payload,
        _get_backend_config,
    )

    api_key = get_setting(db, "anthropic_api_key", "")
    config  = _get_backend_config(db)
    backend = config.get("backend", "anthropic")

    if backend == "anthropic" and not api_key:
        raise ValueError(
            "LLM narrative generation requires an Anthropic API key. "
            "Configure it in Admin → Settings → API Key."
        )

    payload = build_cached_payload(
        system_prompt = system_prompt,
        user_content  = user_content,
        max_tokens    = max_tokens,
        use_cache     = True,
    )

    try:
        response = _anthropic_post_with_retry(
            api_key, payload, timeout=timeout, max_retries=2
        )
        content = response.get("content", [])
        if isinstance(content, list) and content:
            text = content[0].get("text", "")
        else:
            text = str(content)
        return text.strip()
    except Exception as exc:
        logger.error("LLM call failed: %s", exc)
        raise RuntimeError(f"LLM generation failed: {exc}") from exc


# ══════════════════════════════════════════════════════════════════════════════
# Context builders
# ══════════════════════════════════════════════════════════════════════════════

def _dc_label(db: Session, dc_id: Optional[str]) -> str:
    if not dc_id:
        return "unknown"
    node = db.query(DOMNode).filter(DOMNode.id == dc_id).first()
    return (node.label_en or node.label_fr or dc_id)[:100] if node else dc_id


def _build_brief_context(db: Session, case: DecisionCase) -> str:
    """Assemble structured context for the brief LLM prompt."""
    lines: list[str] = []

    lines.append(f"=== DECISION CASE #{case.id} ===")
    lines.append(f"Title: {case.title}")
    lines.append(f"Severity: {case.severity or 'not specified'}")
    lines.append(f"Trigger: {case.trigger_type}")
    if case.description:
        lines.append(f"Description: {case.description}")

    # Signal source
    if case.signal:
        sig = case.signal
        lines.append(f"\n=== SOURCE SIGNAL #{sig.id} ===")
        lines.append(f"Description: {sig.description or '—'}")
        lines.append(f"Dimension: {sig.ppsd_dimension or '—'} | "
                     f"Direction: {sig.direction or '—'} | "
                     f"Intensity: {sig.intensity or '—'} | "
                     f"Motivation: {sig.motivation or '—'}")
        if sig.dc_anchor_id:
            lines.append(f"Primary DC: {_dc_label(db, sig.dc_anchor_id)} ({sig.dc_anchor_id})")

    # DC state
    dc_ids: list[str] = []
    if case.signal and case.signal.dc_anchor_id:
        dc_ids.append(case.signal.dc_anchor_id)
    if case.tension and case.tension.dc_anchor_id and case.tension.dc_anchor_id not in dc_ids:
        dc_ids.append(case.tension.dc_anchor_id)

    if dc_ids:
        indicators = (
            db.query(DCStateIndicator)
            .filter(
                DCStateIndicator.project_id == case.project_id,
                DCStateIndicator.dc_anchor_id.in_(dc_ids),
                DCStateIndicator.dimension.in_(["budget", "roadmap", "ppsd"]),
            )
            .all()
        )
        if indicators:
            lines.append("\n=== DC INDICATORS ===")
            for ind in indicators:
                label = _dc_label(db, ind.dc_anchor_id)
                lines.append(f"  {label} | {ind.dimension}: {ind.current_value}")

    # Causal tree
    tree = (
        db.query(CausalTree)
        .filter(CausalTree.case_id == case.id, CausalTree.is_current.is_(True))
        .first()
    )
    if tree:
        lines.append("\n=== CAUSAL TREE ===")
        if tree.root_cause_summary:
            lines.append(f"Root cause: {tree.root_cause_summary}")
        if tree.cascade_summary:
            lines.append(f"Cascade: {tree.cascade_summary}")
        cap_nodes = [n for n in tree.nodes if n.node_type == "capability_impact"]
        if cap_nodes:
            lines.append(f"Affected capabilities ({len(cap_nodes)}): " +
                         ", ".join(n.label[:60] for n in cap_nodes[:5]))
        constraint_nodes = [n for n in tree.nodes if n.node_type in ("constraint", "resource_change")]
        if constraint_nodes:
            lines.append(f"Constraints ({len(constraint_nodes)}): " +
                         ", ".join(n.label[:60] for n in constraint_nodes[:4]))

    # Impact triage
    if case.impact_triage:
        t = case.impact_triage
        lines.append("\n=== IMPACT TRIAGE ===")
        lines.append(f"Authority level required: {t.authority_level or 'not computed'}")
        flags = []
        if t.has_budget_consequence:   flags.append("budget consequence")
        if t.has_roadmap_impact:       flags.append("roadmap impact")
        if t.has_regulatory_implication: flags.append("regulatory implication")
        if not t.reversibility_flag:   flags.append("irreversible commitment")
        if flags:
            lines.append("Escalating factors: " + ", ".join(flags))

    # Active tension
    if case.tension:
        tension = case.tension
        lines.append(f"\n=== ACTIVE TENSION #{tension.id} ===")
        lines.append(f"Severity: {tension.severity} | Status: {tension.status}")
        if tension.reason:
            lines.append(f"Reason: {tension.reason[:200]}")

    return "\n".join(lines)


def _build_excom_context(decision_pack: dict) -> str:
    """Assemble ExCom Decision Pack JSON into a readable prompt context."""
    lines: list[str] = []

    review = decision_pack.get("review", {})
    lines.append(f"=== GOVERNANCE REVIEW: {review.get('label', '—')} ===")
    lines.append(f"Period: {review.get('period_start', '?')} → {review.get('period_end', '?')}")
    lines.append(f"Frequency: {review.get('frequency', '—')}")

    portfolio = decision_pack.get("portfolio", {})
    if portfolio:
        lines.append("\n=== PORTFOLIO STATUS ===")
        if portfolio.get("sdri_current") is not None:
            delta = portfolio.get("sdri_delta")
            delta_str = f" ({'+' if delta and delta > 0 else ''}{delta})" if delta is not None else ""
            lines.append(f"SDRI: {portfolio['sdri_current']}{delta_str}")
        if portfolio.get("tensions_count"):
            lines.append(f"Active tensions: {portfolio['tensions_count']}")
        if portfolio.get("roadmap_exposed"):
            lines.append(f"Roadmap exposed: {portfolio['roadmap_exposed']} capabilities")

    critical = decision_pack.get("critical_cases", [])
    if critical:
        lines.append(f"\n=== CRITICAL CASES ({len(critical)}) ===")
        for c in critical[:5]:
            lines.append(f"  Case #{c.get('case_id')}: {c.get('title', '—')[:80]}"
                         f" [{c.get('status', '?')}] — {c.get('authority_level', '?')}")

    trade_offs = decision_pack.get("trade_offs", [])
    if trade_offs:
        lines.append(f"\n=== OPTION TRADE-OFFS ({len(trade_offs)}) ===")
        for t in trade_offs[:4]:
            u = t.get("usability") or "?"
            f_ = t.get("feasibility") or "?"
            r = t.get("reversibility") or "?"
            lines.append(f"  Case #{t.get('case_id')} [{t.get('variant', '?')}]: "
                         f"U={u} F={f_} R={r} — rank #{t.get('pareto_rank', '?')}")

    rev_flags = decision_pack.get("reversibility_flags", [])
    if rev_flags:
        lines.append(f"\n=== IRREVERSIBILITY FLAGS ({len(rev_flags)}) ===")
        for f in rev_flags[:3]:
            lines.append(f"  ⚠ {f.get('case_title', '?')[:60]}: "
                         f"reversibility={f.get('reversibility', '?')}")

    no_opt = decision_pack.get("no_option_cases", [])
    if no_opt:
        lines.append(f"\n=== NO-OPTION CASES ({len(no_opt)}) ===")
        for c in no_opt[:3]:
            lines.append(f"  Case #{c.get('case_id')}: {c.get('title', '—')[:60]}")

    budget = decision_pack.get("budget_envelope", {})
    if budget:
        lines.append("\n=== BUDGET ENVELOPE ===")
        lines.append(f"Cases with budget impact: {budget.get('cases_with_budget_impact', 0)}")
        lines.append(f"Level-3 cases (ExCom authority): {budget.get('level_3_cases', 0)}")

    return "\n".join(lines)


# ══════════════════════════════════════════════════════════════════════════════
# Improvement 3 — Decision Brief LLM
# ══════════════════════════════════════════════════════════════════════════════

_BRIEF_SYSTEM = """You are a senior data governance analyst at the Data Office.
You write Decision Briefs for the CDO and ExCom. Your briefs are:
- Factual and structured, written from the Data Office perspective
- Clear enough that a CDO can read them in 3 minutes and make a decision
- In the same language as the case data provided (French or English)
- Never speculative — only what the data shows

You must output ONLY the following JSON structure, no preamble, no markdown:
{
  "context": "3-4 sentences explaining the situation at CDO level",
  "causal_tree_summary": "2-3 sentences on root cause and cascade",
  "constraints": ["constraint 1", "constraint 2"],
  "authority_level": "level_1|level_2|level_3",
  "recommendation_status": "pending|recommended|no_option"
}"""

_BRIEF_USER_TEMPLATE = """{context}

Based on the above data, write the Decision Brief JSON now."""


def generate_brief_with_llm(
    db: Session,
    case_id: int,
    user_id: int,
) -> DecisionBrief:
    """
    Generate (or regenerate) a Decision Brief using the configured LLM backend.

    - Assembles full case context (signal, DC state, causal tree, triage)
    - Calls LLM with a structured prompt
    - Parses JSON response into brief sections
    - Marks the brief ai_generated=True in analyst_notes
    - Status always starts as 'draft' — analyst must review before 'reviewed'

    If a brief already exists and is not frozen, it is overwritten.
    Frozen briefs cannot be regenerated.

    Raises:
        ValueError  — case not found, or brief is frozen
        RuntimeError — LLM call failed or API key missing
    """
    case = db.query(DecisionCase).filter(DecisionCase.id == case_id).first()
    if not case:
        raise ValueError(f"DecisionCase #{case_id} not found")

    if case.brief and case.brief.status == "frozen":
        raise ValueError(
            "Brief is frozen (validated). Cannot regenerate after validation."
        )

    # Build context
    context_text = _build_brief_context(db, case)

    # WP-D: inject rationale and constraint annotations on this Decision Case
    # Board reports must reflect human-verified governance decisions.
    try:
        from core.pipeline.annotation_prompt_injector import get_annotation_injection
        _ann_inj = get_annotation_injection(
            project_id  = case.project_id,
            object_type = "decision",
            object_id   = str(case_id),
            db          = db,
            max_tokens  = 500,
        )
        if not _ann_inj.is_empty:
            context_text = context_text.rstrip() + "\n" + _ann_inj.section
    except Exception as _exc:
        logger.debug("generate_brief_with_llm: annotation injection skipped — %s", _exc)

    user_content = _BRIEF_USER_TEMPLATE.format(context=context_text)

    # Call LLM
    raw_text = _call_llm(
        db,
        system_prompt = _BRIEF_SYSTEM,
        user_content  = user_content,
        max_tokens    = _BRIEF_MAX_TOKENS,
        timeout       = 60.0,
    )

    # Parse JSON response
    sections: dict = {}
    try:
        # Strip possible markdown code fences
        clean = raw_text.strip()
        if clean.startswith("```"):
            clean = clean.split("```")[1]
            if clean.startswith("json"):
                clean = clean[4:]
        sections = safe_json_field(clean, default=JSON_INVALID)
        if not isinstance(sections, dict):
            raise ValueError("LLM brief is not a JSON object")
    except (ValueError, IndexError):
        logger.warning("LLM returned non-JSON brief — using raw text as context")
        sections = {
            "context":             raw_text[:_BRIEF_MAX_CHARS],
            "causal_tree_summary": "",
            "constraints":         [],
            "authority_level":     case.impact_triage.authority_level
                                   if case.impact_triage else "",
            "recommendation_status": "pending",
        }

    # Merge with triage data if available
    if case.impact_triage and case.impact_triage.authority_level:
        sections["authority_level"] = case.impact_triage.authority_level

    # Source artefacts
    source_artefacts: list[dict] = []
    if case.signal_id:
        source_artefacts.append({"type": "signal", "id": case.signal_id,
                                  "label": f"Signal #{case.signal_id}"})
    if case.tension_id:
        source_artefacts.append({"type": "tension", "id": case.tension_id,
                                  "label": f"Tension #{case.tension_id}"})

    now = utcnow()
    ai_note = (
        f"[AI-GENERATED — {now.strftime('%Y-%m-%d %H:%M')} UTC] "
        "Review and edit before validation."
    )

    tenant_id = getattr(case, "tenant_id", "default") or "default"

    if case.brief:
        brief = case.brief
        brief.title            = f"Decision Brief — {case.title}"
        brief.sections         = json.dumps(sections, ensure_ascii=False)
        brief.source_artefacts = json.dumps(source_artefacts, ensure_ascii=False)
        brief.status           = "draft"
        brief.analyst_notes    = ai_note
        brief.updated_by       = user_id
        brief.updated_at       = now
    else:
        brief = DecisionBrief(
            case_id          = case_id,
            title            = f"Decision Brief — {case.title}",
            sections         = json.dumps(sections, ensure_ascii=False),
            source_artefacts = json.dumps(source_artefacts, ensure_ascii=False),
            status           = "draft",
            analyst_notes    = ai_note,
            tenant_id        = tenant_id,
            created_by       = user_id,
            updated_by       = user_id,
            created_at       = now,
            updated_at       = now,
        )
        db.add(brief)

    db.flush()
    logger.info("LLM brief generated for case #%d (%d chars)", case_id, len(raw_text))
    return brief


# ══════════════════════════════════════════════════════════════════════════════
# Improvement 6 — ExCom narrative LLM
# ══════════════════════════════════════════════════════════════════════════════

_EXCOM_SYSTEM = """You are the Chief Data Officer writing an executive summary
for the board and ExCom governance review. Your summaries are:
- Written at strategic level, not technical level
- Concise: 3-5 sentences maximum
- Action-oriented: what needs a decision, what is under control
- In the same language as the data provided (French or English)
- Never longer than 250 words

Output ONLY the narrative text. No JSON, no headers, no bullet points.
Write in flowing prose that an executive can read in 60 seconds."""

_EXCOM_USER_TEMPLATE = """{context}

Write the executive summary for this governance review now."""


def generate_excom_narrative(
    db: Session,
    review_id: int,
    user_id: int,
) -> str:
    """
    Generate an ExCom narrative summary for a CadencedReview using LLM.

    Assembles the full Decision Pack (portfolio + cases + trade-offs +
    reversibility flags) and prompts the LLM to produce a 3-5 sentence
    executive summary suitable for board presentation.

    WP-C: rationale and constraint annotations on Decision Cases in this
    review are injected into the prompt to anchor the narrative in
    human-verified governance decisions.

    Returns the generated narrative text (NOT written to DB here —
    caller decides whether to store it in review.executive_notes).

    Raises:
        ValueError  — review not found
        RuntimeError — LLM call failed
    """
    from core.models import CadencedReview
    from packages.decisions.services.cadenced_review_service import get_decision_pack

    review = db.query(CadencedReview).filter(CadencedReview.id == review_id).first()
    if not review:
        raise ValueError(f"CadencedReview #{review_id} not found")

    decision_pack = get_decision_pack(db, review_id)
    context_text  = _build_excom_context(decision_pack)

    # WP-C: inject rationale/constraint annotations for this review's project
    try:
        from core.pipeline.annotation_prompt_injector import get_annotation_injection
        _ann_inj = get_annotation_injection(
            project_id  = review.project_id,
            object_type = "excom",
            object_id   = str(review_id),
            db          = db,
            max_tokens  = 600,
        )
        if not _ann_inj.is_empty:
            context_text = context_text.rstrip() + "\n" + _ann_inj.section
    except Exception as _exc:
        logger.debug("generate_excom_narrative: annotation injection skipped — %s", _exc)

    user_content = _EXCOM_USER_TEMPLATE.format(context=context_text)

    narrative = _call_llm(
        db,
        system_prompt = _EXCOM_SYSTEM,
        user_content  = user_content,
        max_tokens    = _EXCOM_MAX_TOKENS,
        timeout       = 45.0,
    )

    # Cap length for storage safety
    narrative = narrative[:_EXCOM_MAX_CHARS]
    logger.info(
        "LLM ExCom narrative generated for review #%d (%d chars)",
        review_id, len(narrative),
    )
    return narrative
