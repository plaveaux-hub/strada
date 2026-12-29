"""
signal_service — Phase 3a: Structural signal detection with glossary grounding.

Responsibilities:
    - build_glossary_index()    : compile multilingual glossary per project
    - build_glossary_collection(): single-language convenience wrapper
    - route_glossary()          : route to best language for a document
    - detect_node_signals()     : call AI to detect structural DOM signals in a passage
"""

import json
import logging
import re

from sqlalchemy.orm import Session

from core.ai_json import safe_json_field
from core.pipeline._utils import _clean_json, extract_json_value, salvage_truncated_array
from core.pipeline._anthropic import build_cached_payload, llm_call
from core.errors import LLMBackendUnavailable

# R-LLM-8: short hash of the current NODE_DETECTION_SYSTEM_PROMPT.
# Updated whenever the prompt changes — lets callers trace exactly which
# prompt version produced each signal without storing the full text.
import hashlib as _hashlib

def _compute_prompt_version(prompt_text: str) -> str:
    """Return the first 8 hex chars of SHA-256 of the raw prompt text."""
    return _hashlib.sha256(prompt_text.encode()).hexdigest()[:8]


# R-LLM-7: Challenger prompt for A/B shadow testing.
# When AppSetting 'llm.shadow_prompt_enabled' = 'true' AND
# random() < float(AppSetting 'llm.shadow_prompt_rate', default=0.1),
# detect_node_signals runs BOTH the champion and challenger prompts
# and logs the divergence to the shadow_prompt_log table.
#
# To activate: set AppSettings llm.shadow_prompt_enabled = true
# To set rate : set AppSettings llm.shadow_prompt_rate   = 0.1  (10%)
# Edit NODE_DETECTION_SYSTEM_PROMPT_B below to test a new prompt variant.
NODE_DETECTION_SYSTEM_PROMPT_B: str = ""  # Empty = disabled; fill in to activate

logger = logging.getLogger("strada.inference")


# ── Prompt (unchanged from v0.19.5 — preserved verbatim) ─────────────────────

NODE_DETECTION_PROMPT = """\
You are a strategic signal detector for STRADA, an enterprise Data Operating Model (DOM) assessment tool.

## STRADA structural model

STRADA maps the organisation across 5 levels of the strategic alignment chain:
- BT: Business Targets — the strategic objectives the organisation must achieve
- CC: Critical Capabilities — organisational capabilities required to reach BTs
- BP: Business Processes — operational processes that exercise CCs
- DC: Data Capabilities — data management capabilities from the DOM taxonomy that support BPs
- RE: Realizations — concrete initiatives, tools or deliverables that implement DCs

The analyst's focus is the **Data Office's contribution to Business Targets** — specifically how Data Capabilities (DC) enable or constrain the achievement of BTs through the CC→BP chain.

---

## Reading grid — what counts as a signal

A signal is ONLY relevant if it indicates a perturbation (positive or negative) in the Data Operating Model's ability to contribute to Business Targets. The analyst reads through three lenses simultaneously:

**A DC is a specialised sub-system made of four components — People, Process, System and Data — and two levers act on it: Budget and Roadmap. A signal concerns one of these six:**
- **People**: changes in data roles, responsibilities, skills, data citizenship, or organisational structure that affect the Data Office's ability to operate a DC. IMPORTANT: do NOT flag headcount or HR data as a "data" signal — instead assess the impact on *who owns, operates or consumes* a data capability.
- **Process**: changes in governance frameworks, decision-making processes, compliance requirements, or operational workflows that affect how data is managed, used or controlled.
- **System**: changes in technology architecture, platform choices, integration patterns, or tool decommissions that affect data infrastructure or data flow.
- **Data**: changes in the **structure, ownership, governance, quality or usage patterns** of data itself — NOT data values or business metrics. A signal is "data" if it reveals that a data asset is being redefined, reclassified, newly governed, or used in a new way that has structural consequences for the DOM. Revenue figures, volumes or financial performance numbers are NOT data signals unless they reveal a structural change in how data is managed.
- **Budget** (lever): budget or cost allocated to data capabilities by the **Data Office** — CAPEX/OPEX for DC operation or evolution. NOT general business budgets or project budgets that have no link to a DC.
- **Roadmap** (lever): the realizations linked to a DC — both those that build or evolve the DC (milestones, schedule, replanning) and those, in progress or planned, that rely on the DC to deliver. NOT general IT or business roadmaps unless a Realization in them is linked to a DC.

**IMPORTANT — Budget and Roadmap scope:**
Budget and Roadmap signals concern only the **Data Office perimeter** (DCs under its responsibility).
A budget cut on a business project is NOT a Budget signal unless that project is linked to a DC via the DC-RE matrix.
A general IT roadmap is NOT a Roadmap signal unless a Realization in that roadmap feeds a DC.

**Perturbation lens:**
For every signal candidate, ask: does this passage reveal something that *directly or indirectly* affects:
- The **strategic priorities** of the Data Office (PPSD axis)?
- The **budget or cost** allocated to data capabilities (Data Office scope)?
- The **roadmap** of DC implementation or improvement (Data Office scope)?

If none of the three above are affected, do NOT generate a signal.

**Anti-patterns to suppress:**
- Raw business metrics unless they directly motivate a change in a DC
- Technology inventory lists with no governance or architectural implication
- Repetitive confirmation of already-known facts in existing_nodes
- Vague improvement intentions without a named DC or structural consequence

---

## ASSERTION vs INFERENCE — classify every signal

For each signal you detect, evaluate whether the passage STATES or DEDUCES:

**`declarative`** — the document DECLARES that something IS or WILL BE.
The passage can be cited as direct proof of an organisational fact, without interpretation.
Examples: named appointment/departure confirmed, COMEX decision recorded, system migration
decided, tool in production, DQ rule formalised, budget approved, SLA signed.

**`inferential`** — the document ALLOWS DEDUCTION of a probable impact.
The passage requires interpretation to link it to a DC. When in doubt → inferential.
Examples: concern expressed, trend observed, risk identified without formal decision,
difficulty reported without named resolution, implicit consequence of a broader context.

**Per-dimension classification criteria:**
| Dimension | declarative if… | inferential if… |
|---|---|---|
| People | Named nomination/departure, official role transfer, new reporting line | Probable departure, skill concern, turnover without formal announcement |
| Process | Governance decision enacted, budget approved, SLA signed, new formal cycle | Process judged insufficient, informal practice observed, need identified |
| System | Migration decided, decommission planned, architecture validated, tool in production | Technical difficulty reported, ageing tool mentioned, fragile integration |
| Data | New data model adopted, DQ rule formalised, ownership re-assigned | Quality problem observed, inconsistency signalled, non-compliant usage |

---

## MANDATORY REJECTION GATE

Before proposing any signal, apply this two-step test:

**Step 1 — DOM perturbation test**
Ask: "Does this passage describe something that changes HOW the Data Office operates, is structured, or delivers value — rather than WHAT results were achieved?"
- If the answer is NO → return [] immediately.

**Step 2 — Dimension-specific rejection rules**

For `ppsd_dimension = "data"`:
- MUST describe a structural change: redefined data asset, new governance rule, quality standard, dataset decommission, new data ownership model, or new usage pattern with governance consequences.
- REDACTION TEST: Replace all numbers with [REDACTED]. If the signal disappears → REJECT.
- REJECT if only contains: figures, KPIs, time series, volumes, financial results, percentages, trends.

For `ppsd_dimension = "people"`: REJECT headcount/salary data with no named impact on data role ownership.
For `ppsd_dimension = "process"`: REJECT purely operational processes with no data governance consequence.
For `ppsd_dimension = "system"`: REJECT generic IT infrastructure with no data flow or platform consequence.
For `ppsd_dimension = "budget"`: REJECT general business budgets with no link to a DC (Data Office scope only).
For `ppsd_dimension = "roadmap"`: REJECT general IT/business roadmaps not linked to a DC via a Realization.

---

## Context injected for this passage

**Project glossary** (validated vocabulary — use by preference when applicable; free inference as fallback when no glossary term applies):
{glossary_json}

**Existing project nodes** (already modelled — do NOT propose these again):
{existing_nodes_json}

**Active DOM Data Capabilities** (DC already activated in this project):
{active_dc_json}

**Available DOM Data Capabilities** (DC in taxonomy, not yet activated):
{available_dc_json}

---

**Document passage** (from "{doc_title}", page {page}):
---
{passage_text}
---

{enriched_context}## Signal detection instructions

**Type 1 — CREATE**: entity does NOT exist in existing_nodes → propose adding it.
**Type 2 — ENRICH**: entity ALREADY EXISTS → propose enriching its description.

For DC level: CREATE = activate a DOM DC not yet in this project; ENRICH = add structural context to an active DC.
A DC signal MUST name a DC of the Active or Available lists: existing_node_id = its id, proposed_name = its label.
Never invent a DC. When no listed DC fits, propose the signal at the BT, CC, BP or RE level instead.
A DC is a specialised sub-system made of people, processes, systems and data. A risk, a role, a person, a
staffing or retention issue, an event or a project is never a DC: it is a perturbation of one component of
an existing DC — report it as a signal on that DC with the matching dimension (staffing, skills, retention →
people).

Rules:
- Only propose if the passage contains specific, actionable information
- proposed_name: concise, max 10 words, professional
- proposed_desc: 2-4 sentences, specific, grounded in the passage
- ai_confidence: "high" if explicit and named, "medium" if implied, "low" if speculative
- Assessment of a BT, CC or BP (fill ONLY when the passage itself states it; otherwise null —
  never infer, estimate or complete it; these fields stay null for DC and RE):
  - current_level: where the organisation SAYS it stands today: "leading" | "on_par" | "basic"
  - target_level_wanted: the level the organisation SAYS it wants: "leading" | "on_par" | "basic"
  - current_level_why / target_level_why: one sentence from the passage explaining that level
  - carried_by: full name of the person the passage names as carrying this element (not a team,
    not a job title alone)

Return a JSON array of signal objects. Empty array [] if no relevant signals detected.
Each object:
{{
  "action_type": "create" | "enrich",
  "target_level": "BT" | "CC" | "BP" | "DC" | "RE",
  "existing_node_id": null or string,
  "existing_node_type": null | "project_node" | "dom_node",
  "proposed_name": string or null,
  "proposed_desc": string,
  "parent_node_id": null or string,
  "raw_excerpt": string (exact quote, max 200 chars),
  "signal_class": "contextual" | "operational" | "decision" | "risk",
  "temporality": "past" | "present" | "planned" | "uncertain",
  "ppsd_dimension": "people" | "process" | "system" | "data" | "budget" | "roadmap",
  "motivation": "risk" | "lost_value" | "value_capture" | "constraint" | "opportunity",
  "direction": "reinforcement" | "degradation" | "uncertain",
  "ai_confidence": "high" | "medium" | "low",
  "assertion_type": "declarative" | "inferential",
  "glossary_terms_matched": [],
  "current_level": null | "leading" | "on_par" | "basic",
  "current_level_why": string or null,
  "target_level_wanted": null | "leading" | "on_par" | "basic",
  "target_level_why": string or null,
  "carried_by": string or null
}}

signal_class definitions:
- "contextual"  : establishes DOM context or baseline — does NOT trigger propagation on its own
- "operational" : ongoing situation, gap or constraint affecting a DC
- "decision"    : formal decision, budget commitment or roadmap choice confirmed in the document
- "risk"        : specific risk, delay or threat to a DC

assertion_type rules:
- "declarative" ONLY when the passage can be cited as direct proof without interpretation
- "inferential" when interpretation is required to link the passage to a DC impact
- When in doubt → "inferential"

Return ONLY valid JSON array, no markdown, no preamble."""

# ── FR-03-01: split constants for prompt caching ──────────────────────────────
# SYSTEM part: invariant across all passages in a corpus run (cacheable)
# Contains: all instructions + REJECTION GATE + ASSERTION/INFERENCE section
#           + context placeholders for glossary, existing nodes, active/available DC
# NOTE: {glossary_json}, {existing_nodes_json}, {active_dc_json}, {available_dc_json}
#       are injected at run start and identical for every passage — cache stays warm.

NODE_DETECTION_SYSTEM_PROMPT = """You are a strategic signal detector for STRADA, an enterprise Data Operating Model (DOM) assessment tool.

## STRADA structural model

STRADA maps the organisation across 5 levels of the strategic alignment chain:
- BT: Business Targets — the strategic objectives the organisation must achieve
- CC: Critical Capabilities — organisational capabilities required to reach BTs
- BP: Business Processes — operational processes that exercise CCs
- DC: Data Capabilities — data management capabilities from the DOM taxonomy that support BPs
- RE: Realizations — concrete initiatives, tools or deliverables that implement DCs

The analyst's focus is the **Data Office's contribution to Business Targets** — specifically how Data Capabilities (DC) enable or constrain the achievement of BTs through the CC→BP chain.

---

## Reading grid — what counts as a signal

A signal is ONLY relevant if it indicates a perturbation (positive or negative) in the Data Operating Model's ability to contribute to Business Targets. The analyst reads through three lenses simultaneously:

**A DC is a specialised sub-system made of four components — People, Process, System and Data — and two levers act on it: Budget and Roadmap. A signal concerns one of these six:**
- **People**: changes in data roles, responsibilities, skills, data citizenship, or organisational structure that affect the Data Office's ability to operate a DC. IMPORTANT: do NOT flag headcount or HR data as a "data" signal — instead assess the impact on *who owns, operates or consumes* a data capability.
- **Process**: changes in governance frameworks, decision-making processes, compliance requirements, or operational workflows that affect how data is managed, used or controlled.
- **System**: changes in technology architecture, platform choices, integration patterns, or tool decommissions that affect data infrastructure or data flow.
- **Data**: changes in the **structure, ownership, governance, quality or usage patterns** of data itself — NOT data values or business metrics. A signal is "data" if it reveals that a data asset is being redefined, reclassified, newly governed, or used in a new way that has structural consequences for the DOM. Revenue figures, volumes or financial performance numbers are NOT data signals unless they reveal a structural change in how data is managed.
- **Budget** (lever): budget or cost allocated to data capabilities by the **Data Office** — CAPEX/OPEX for DC operation or evolution. NOT general business budgets or project budgets that have no link to a DC.
- **Roadmap** (lever): the realizations linked to a DC — both those that build or evolve the DC (milestones, schedule, replanning) and those, in progress or planned, that rely on the DC to deliver. NOT general IT or business roadmaps unless a Realization in them is linked to a DC.

**IMPORTANT — Budget and Roadmap scope:**
Budget and Roadmap signals concern only the **Data Office perimeter** (DCs under its responsibility).
A budget cut on a business project is NOT a Budget signal unless that project is linked to a DC via the DC-RE matrix.
A general IT roadmap is NOT a Roadmap signal unless a Realization in that roadmap feeds a DC.

**Perturbation lens:**
For every signal candidate, ask: does this passage reveal something that *directly or indirectly* affects:
- The **strategic priorities** of the Data Office (PPSD axis)?
- The **budget or cost** allocated to data capabilities (Data Office scope)?
- The **roadmap** of DC implementation or improvement (Data Office scope)?

If none of the three above are affected, do NOT generate a signal.

**Anti-patterns to suppress:**
- Raw business metrics unless they directly motivate a change in a DC
- Technology inventory lists with no governance or architectural implication
- Repetitive confirmation of already-known facts in existing_nodes
- Vague improvement intentions without a named DC or structural consequence

---

## ASSERTION vs INFERENCE — classify every signal

For each signal you detect, evaluate whether the passage STATES or DEDUCES:

**`declarative`** — the document DECLARES that something IS or WILL BE.
The passage can be cited as direct proof of an organisational fact, without interpretation.
Examples: named appointment/departure confirmed, COMEX decision recorded, system migration
decided, tool in production, DQ rule formalised, budget approved, SLA signed.

**`inferential`** — the document ALLOWS DEDUCTION of a probable impact.
The passage requires interpretation to link it to a DC. When in doubt → inferential.
Examples: concern expressed, trend observed, risk identified without formal decision,
difficulty reported without named resolution, implicit consequence of a broader context.

**Per-dimension classification criteria:**
| Dimension | declarative if… | inferential if… |
|---|---|---|
| People | Named nomination/departure, official role transfer, new reporting line | Probable departure, skill concern, turnover without formal announcement |
| Process | Governance decision enacted, budget approved, SLA signed, new formal cycle | Process judged insufficient, informal practice observed, need identified |
| System | Migration decided, decommission planned, architecture validated, tool in production | Technical difficulty reported, ageing tool mentioned, fragile integration |
| Data | New data model adopted, DQ rule formalised, ownership re-assigned | Quality problem observed, inconsistency signalled, non-compliant usage |

---

## MANDATORY REJECTION GATE

Before proposing any signal, apply this two-step test:

**Step 1 — DOM perturbation test**
Ask: "Does this passage describe something that changes HOW the Data Office operates, is structured, or delivers value — rather than WHAT results were achieved?"
- If the answer is NO → return [] immediately.

**Step 2 — Dimension-specific rejection rules**

For `ppsd_dimension = "data"`:
- MUST describe a structural change: redefined data asset, new governance rule, quality standard, dataset decommission, new data ownership model, or new usage pattern with governance consequences.
- REDACTION TEST: Replace all numbers with [REDACTED]. If the signal disappears → REJECT.
- REJECT if only contains: figures, KPIs, time series, volumes, financial results, percentages, trends.

For `ppsd_dimension = "people"`: REJECT headcount/salary data with no named impact on data role ownership.
For `ppsd_dimension = "process"`: REJECT purely operational processes with no data governance consequence.
For `ppsd_dimension = "system"`: REJECT generic IT infrastructure with no data flow or platform consequence.
For `ppsd_dimension = "budget"`: REJECT general business budgets with no link to a DC (Data Office scope only).
For `ppsd_dimension = "roadmap"`: REJECT general IT/business roadmaps not linked to a DC via a Realization.

---

## Context injected for this corpus run

**Project glossary** (validated vocabulary — use by preference when applicable; free inference as fallback when no glossary term applies):
{glossary_json}

{skos_intermap_section}
**Existing project nodes** (already modelled — do NOT propose these again):
{existing_nodes_json}

**Active DOM Data Capabilities** (DC already activated in this project):
{active_dc_json}

**Available DOM Data Capabilities** (DC in taxonomy, not yet activated):
{available_dc_json}

---"""


# USER part: variable per passage (passage text + enriched context + detection instructions)
# {doc_title}, {page}, {passage_text}, {enriched_context} vary per passage.

NODE_DETECTION_USER_PROMPT = """**Document passage** (from "{doc_title}", page {page}; {doc_dating}):
---
{passage_text}
---

{enriched_context}## Signal detection instructions

**Type 1 — CREATE**: entity does NOT exist in existing_nodes → propose adding it.
**Type 2 — ENRICH**: entity ALREADY EXISTS → propose enriching its description.

For DC level: CREATE = activate a DOM DC not yet in this project; ENRICH = add structural context to an active DC.
A DC signal MUST name a DC of the Active or Available lists: existing_node_id = its id, proposed_name = its label.
Never invent a DC. When no listed DC fits, propose the signal at the BT, CC, BP or RE level instead.
A DC is a specialised sub-system made of people, processes, systems and data. A risk, a role, a person, a
staffing or retention issue, an event or a project is never a DC: it is a perturbation of one component of
an existing DC — report it as a signal on that DC with the matching dimension (staffing, skills, retention →
people).

Rules:
- Only propose if the passage contains specific, actionable information
- proposed_name: concise, max 10 words, professional
- proposed_desc: 2-4 sentences, specific, grounded in the passage
- ai_confidence: "high" if explicit and named, "medium" if implied, "low" if speculative
- Assessment of a BT, CC or BP (fill ONLY when the passage itself states it; otherwise null —
  never infer, estimate or complete it; these fields stay null for DC and RE):
  - current_level: where the organisation SAYS it stands today: "leading" | "on_par" | "basic"
  - target_level_wanted: the level the organisation SAYS it wants: "leading" | "on_par" | "basic"
  - current_level_why / target_level_why: one sentence from the passage explaining that level
  - carried_by: full name of the person the passage names as carrying this element (not a team,
    not a job title alone)
- Time of the signal:
  - temporality: past / present / planned AS SEEN BY THE AUTHOR on the document's date (not today)
  - valid_from / valid_to: the date or period the signal is ABOUT, only when the passage itself
    states it (a year, a quarter, a month, a deadline, "by end of 2025", "since March 2024").
    Format "YYYY", "YYYY-QN", "YYYY-HN", "YYYY-MM" or "YYYY-MM-DD". A single event: the same value
    in both. Open-ended: null on the open side. Nothing stated: both null — never copy the
    document's own date or period into these fields, it is applied afterwards.

Return a JSON array of signal objects. Empty array [] if no relevant signals detected.
Each object:
{{
  "action_type": "create" | "enrich",
  "target_level": "BT" | "CC" | "BP" | "DC" | "RE",
  "existing_node_id": null or string,
  "existing_node_type": null | "project_node" | "dom_node",
  "proposed_name": string or null,
  "proposed_desc": string,
  "parent_node_id": null or string,
  "raw_excerpt": string (exact quote, max 200 chars),
  "signal_class": "contextual" | "operational" | "decision" | "risk",
  "temporality": "past" | "present" | "planned" | "uncertain",
  "ppsd_dimension": "people" | "process" | "system" | "data" | "budget" | "roadmap",
  "motivation": "risk" | "lost_value" | "value_capture" | "constraint" | "opportunity",
  "direction": "reinforcement" | "degradation" | "uncertain",
  "ai_confidence": "high" | "medium" | "low",
  "assertion_type": "declarative" | "inferential",
  "glossary_terms_matched": [],
  "current_level": null | "leading" | "on_par" | "basic",
  "current_level_why": string or null,
  "target_level_wanted": null | "leading" | "on_par" | "basic",
  "target_level_why": string or null,
  "carried_by": string or null,
  "valid_from": string or null,
  "valid_to": string or null
}}

signal_class definitions:
- "contextual"  : establishes DOM context or baseline — does NOT trigger propagation on its own
- "operational" : ongoing situation, gap or constraint affecting a DC
- "decision"    : formal decision, budget commitment or roadmap choice confirmed in the document
- "risk"        : specific risk, delay or threat to a DC

assertion_type rules:
- "declarative" ONLY when the passage can be cited as direct proof without interpretation
- "inferential" when interpretation is required to link the passage to a DC impact
- When in doubt → "inferential"

Return ONLY valid JSON array, no markdown, no preamble."""




# ── DOM metadata classification prompt (v0.32) ───────────────────────────────

METADATA_CLASSIFICATION_PROMPT = """\
You are a DOM metadata classifier for STRADA, an enterprise Data Operating Model assessment tool.

For each passage below, classify it along 8 dimensions to help the signal detection pipeline
focus on structurally relevant content.

## Classification schema (apply to every passage)

- dom_dimension   : which DOM dimension does this passage primarily relate to?
                    strategy | governance | data | people | process | system | finance | roadmap | null
- dom_subdomain   : specific sub-topic, max 80 chars, e.g. "data quality", "master data",
                    "data catalog", "data stewardship", "platform architecture" — null if unclear
- signal_class    : nature of potential DOM signal
                    structural  — changes governance, ownership, architecture, or data asset definition
                    operational — ongoing situation, gap, or constraint affecting a DC
                    financial   — budget or investment dimension affecting a DC
                    contextual  — establishes baseline context without structural implication
                    null        — no DOM signal detectable
- evidence_type   : quantitative | qualitative | anecdotal | declarative
- maturity_relevance : integer
                    0 = no DOM relevance (business metric, operational detail, pure narrative)
                    1 = weak relevance (contextual mention only)
                    2 = moderate relevance (implies a DC state or gap)
                    3 = strong structural relevance (directly addresses DOM capability governance)
                    IMPORTANT: assign 0 to any passage that only contains numbers, KPIs,
                    financial results, HR data, or operational statistics with no governance consequence.
- doc_section_type : executive_summary | methodology | findings | appendix | financial_data | roadmap | unknown
- metadata_confidence : float 0.0–1.0 — your confidence in this classification
- rejection_gate_passed : true if this passage would likely pass the MANDATORY REJECTION GATE
                          (i.e. describes a structural DOM perturbation, not just a business result)
                          false otherwise

## Passages to classify

{passages_json}

Return ONLY a JSON array, one object per passage, no markdown, no preamble:
[
  {{
    "passage_id": <int>,
    "dom_dimension": "...",
    "dom_subdomain": "..." | null,
    "signal_class": "..." | null,
    "evidence_type": "...",
    "maturity_relevance": 0|1|2|3,
    "doc_section_type": "...",
    "metadata_confidence": 0.0-1.0,
    "rejection_gate_passed": true|false
  }}
]
"""


# ── Public API ────────────────────────────────────────────────────────────────

def classify_chunk_metadata(
    passages: list,
    *,
    doc_type: str = "",
    api_key: str,
    batch_size: int = 10,
) -> list[dict]:
    """
    DOM metadata classification pass (Step 1.4 — parse-time artefact).

    Takes a list of DocumentPassage ORM objects, sends batched LLM calls
    (up to batch_size passages per call), returns a list of metadata dicts
    keyed by passage.id.

    Safe contract:
    - Never raises — returns {} for any passage where classification fails.
    - Passages that arrive without an id are skipped.
    - Empty or whitespace-only passages are skipped (return maturity_relevance=0).

    Returns:
        list of dicts, each: {passage_id, dom_dimension, dom_subdomain,
        signal_class, evidence_type, maturity_relevance, doc_section_type,
        metadata_confidence, rejection_gate_passed}
    """
    import json as _json

    results: dict[int, dict] = {}

    # Split into batches
    batches = [passages[i:i + batch_size] for i in range(0, len(passages), batch_size)]

    for batch in batches:
        # Build input — truncate content to 400 chars to keep prompt manageable
        batch_input = []
        for p in batch:
            pid = getattr(p, "id", None)
            if pid is None:
                continue
            content = (getattr(p, "content", "") or "").strip()
            if not content:
                results[pid] = {
                    "passage_id": pid, "dom_dimension": None,
                    "dom_subdomain": None, "signal_class": None,
                    "evidence_type": "declarative", "maturity_relevance": 0,
                    "doc_section_type": "unknown", "metadata_confidence": 0.0,
                    "rejection_gate_passed": False,
                }
                continue
            batch_input.append({"passage_id": pid, "content": content[:400]})

        if not batch_input:
            continue

        prompt = METADATA_CLASSIFICATION_PROMPT.format(
            passages_json=_json.dumps(batch_input, ensure_ascii=False)
        )

        # Route through the configured backend (Ollama or Anthropic)
        # — never force Anthropic when local backend is configured.
        # (llm_call is imported at module level for clean patching.)
        try:
            response = llm_call(
                {"max_tokens": 2048, "messages": [{"role": "user", "content": prompt}]},
                api_key=api_key,
                timeout=60.0,
            )
            raw = response.get("content", [{}])[0].get("text", "")
        except LLMBackendUnavailable:
            raise                     # an uncertain engine is not an empty answer
        except Exception as exc:
            logger.warning("classify_chunk_metadata batch failed: %s", exc)
            for item in batch_input:
                pid = item["passage_id"]
                if pid not in results:
                    results[pid] = {
                        "passage_id": pid, "dom_dimension": None,
                        "dom_subdomain": None, "signal_class": None,
                        "evidence_type": "declarative", "maturity_relevance": 0,
                        "doc_section_type": "unknown", "metadata_confidence": 0.0,
                        "rejection_gate_passed": False,
                    }
            continue

        # Parse response — tolerant of small local models (Ollama phi3)
        # wrapping their JSON in commentary, returning a lone object
        # instead of the expected array, or getting cut off mid-element
        # by the token limit. Each fallback only kicks in if the previous,
        # stricter attempt failed, so well-formed responses take the fast
        # path unchanged.
        cleaned = _clean_json(raw)
        items = None
        parse_note = ""

        candidate = extract_json_value(cleaned) or cleaned
        try:
            items = _json.loads(candidate)
        except Exception as _exc:
            logging.getLogger(__name__).debug("ignored: %s", _exc)

        if items is None:
            salvaged = salvage_truncated_array(cleaned)
            if salvaged is not None:
                try:
                    items = _json.loads(salvaged)
                    parse_note = " (recovered from truncated response)"
                except Exception as _exc:
                    logging.getLogger(__name__).debug("ignored: %s", _exc)

        if isinstance(items, dict):
            # Model returned one object instead of wrapping it in a list —
            # only plausible in this API when the batch has exactly one
            # passage, but even then, coerce rather than discard.
            items = [items]

        if not isinstance(items, list):
            logger.warning(
                "classify_chunk_metadata: could not parse LLM response "
                "(%d passage(s) in this batch skipped)",
                len(batch_input),
            )
            continue
        elif parse_note:
            logger.info(
                "classify_chunk_metadata: salvaged %d/%d passage(s)%s",
                len(items), len(batch_input), parse_note,
            )

        for item in items:
            if not isinstance(item, dict):
                continue
            pid = item.get("passage_id")
            if pid is None:
                continue
            # Clamp maturity_relevance to 0–3
            mr = item.get("maturity_relevance", 0)
            try:
                mr = max(0, min(3, int(mr)))
            except (TypeError, ValueError):
                mr = 0
            # Clamp confidence to 0.0–1.0
            conf = item.get("metadata_confidence", 0.0)
            try:
                conf = max(0.0, min(1.0, float(conf)))
            except (TypeError, ValueError):
                conf = 0.0

            results[pid] = {
                "passage_id":           pid,
                "dom_dimension":        item.get("dom_dimension"),
                "dom_subdomain":        (item.get("dom_subdomain") or "")[:80] or None,
                "signal_class":         item.get("signal_class"),
                "evidence_type":        item.get("evidence_type", "declarative"),
                "maturity_relevance":   mr,
                "doc_section_type":     item.get("doc_section_type", "unknown"),
                "metadata_confidence":  round(conf, 4),
                "rejection_gate_passed": bool(item.get("rejection_gate_passed", False)),
            }

    # Return as list ordered by passage position
    return [results[getattr(p, "id")] for p in passages
            if getattr(p, "id", None) is not None and getattr(p, "id") in results]


def _prefix_fuse(passage) -> str:
    """
    Build the prefix-fused passage text for signal detection.

    Prepends DOM metadata tags to the passage content so the REJECTION GATE
    has explicit structural context. Returns plain content if no metadata present.

    The prefix is NEVER stored on Signal.raw_excerpt — only the original
    passage.content is stored there.
    """

    meta = {}
    raw = getattr(passage, "chunk_metadata", None)
    if raw:
        meta = safe_json_field(raw, default={}, expect_type=dict)

    if not meta:
        return getattr(passage, "content", "") or ""

    dom_dim  = meta.get("dom_dimension") or "null"
    sig_cls  = meta.get("signal_class")  or "null"
    maturity = meta.get("maturity_relevance", "?")
    evidence = meta.get("evidence_type")  or "?"
    section  = meta.get("doc_section_type") or "unknown"
    conf     = meta.get("metadata_confidence")
    conf_str = f"{conf:.2f}" if conf is not None else "?"

    prefix = (
        f"[DOM:{dom_dim}][SIGNAL_CLASS:{sig_cls}]"
        f"[MATURITY:{maturity}][EVIDENCE:{evidence}]"
        f"[SECTION:{section}][META_CONF:{conf_str}]"
    )
    content = getattr(passage, "content", "") or ""
    return f"{prefix}\n{content}"


def build_skos_intermap_index(db: Session, *, project_id: int) -> dict:
    """
    R-SEM-3: Build a SKOS InterMapping index for the corpus run.

    Returns a dict keyed by DOM DC anchor ID, where each value is a list of
    enterprise vocabulary mappings for that DC:

        {
            "DC-3.1": [
                {"enterprise_term": "Référentiel client unique",
                 "relation": "closeMatch", "confidence": 0.82},
                ...
            ],
            ...
        }

    Only includes:
        - active (non-rejected) mappings
        - confidence >= 0.50 (below this threshold the mapping is noise)
        - at most 3 mappings per DC (token budget)

    Built once per corpus run and passed to detect_node_signals as
    `skos_intermap_index`. Gracefully returns {} on any error.
    """
    try:
        from core.models import SKOSInterMapping
        rows = (
            db.query(SKOSInterMapping)
            .filter(
                SKOSInterMapping.project_id == project_id,
                SKOSInterMapping.status != "rejected",
                SKOSInterMapping.confidence >= 0.50,
            )
            .order_by(
                SKOSInterMapping.source_id,
                SKOSInterMapping.confidence.desc(),
            )
            .all()
        )

        index: dict = {}
        seen: dict = {}  # track count per source_id to enforce cap
        for m in rows:
            dc_id = m.source_id
            if not dc_id:
                continue
            seen[dc_id] = seen.get(dc_id, 0) + 1
            if seen[dc_id] > 3:
                continue
            index.setdefault(dc_id, []).append({
                "enterprise_term": m.target_label or "",
                "relation":        m.relation_type or "relatedMatch",
                "confidence":      round(float(m.confidence or 0.0), 2),
            })

        logger.debug("R-SEM-3: SKOS intermap index built — %d DCs with mappings", len(index))
        return index

    except Exception as _e:
        logger.debug("build_skos_intermap_index skipped: %s", _e)
        return {}


def _build_skos_section(skos_intermap_index: dict, active_dc: list) -> str:
    """
    R-SEM-3: Format the SKOS InterMapping context section for the LLM prompt.

    Filters to active DCs only (the ones relevant to this passage's project context).
    Returns empty string when no mappings exist — the prompt placeholder is then
    suppressed by the surrounding conditional block.

    Format injected into the system prompt:
        Enterprise vocabulary bridge (SKOS inter-mappings):
        - DC-3.1 "Customer Master Data Management" ← enterprise term: "Référentiel client unique" (closeMatch, 0.82)
        ...

    The LLM is instructed to use these translations when anchoring signals from
    passages that use enterprise vocabulary rather than DOM canonical terms.
    """
    if not skos_intermap_index or not active_dc:
        return ""

    active_dc_ids = {dc["id"] for dc in active_dc if "id" in dc}
    dc_label_map  = {dc["id"]: dc.get("label", dc["id"]) for dc in active_dc}

    lines = []
    for dc_id in sorted(active_dc_ids):
        mappings = skos_intermap_index.get(dc_id)
        if not mappings:
            continue
        dom_label = dc_label_map.get(dc_id, dc_id)
        for m in mappings:
            rel  = m["relation"]
            conf = m["confidence"]
            term = m["enterprise_term"]
            lines.append(
                f'- {dc_id} "{dom_label}" ← enterprise term: "{term}" ({rel}, {conf})'
            )

    if not lines:
        return ""

    return (
        "**Enterprise vocabulary bridge (SKOS inter-mappings — validated by Semantic Engineer):**\n"
        + "\n".join(lines)
        + "\n\n"
        "When a passage uses one of the enterprise terms above, treat it as referring to "
        "the corresponding DOM DC and use that DC's anchor ID. "
        "Do NOT invent a DC anchor — only use anchors listed in active_dc or available_dc."
    )


def build_glossary_index(
    db: Session,
    *,
    project_id: int,
    max_terms: int = 500,   # R-SEM-5: raised cap; actual selection driven by relevance score
) -> dict:
    """
    Build a multilingual glossary index for the project's active collection.

    Returns dict keyed by ISO language code:
        {
            "en": [{term, domain, term_type, definition, abbreviation}, ...],
            "fr": [...],
            ...
        }

    R-SEM-5: Term selection is now driven by a relevance score rather than a
    simple positional limit.  Terms are ranked by:
        1. has_definition (boolean +1)
        2. has_skos_relation (boolean +1)
        3. has_dc_mapping (SKOS InterMapping, boolean +1)
        4. has_abbreviation (boolean +0.5)
    Terms scoring 0 are still included (max_terms allows up to 500), but
    higher-quality terms are always included first. The hard cap exists purely
    as a token-budget safeguard — set to 500 to effectively remove the 150/200
    barrier for well-maintained glossaries.

    Per-language fallback chain: requested lang → EN → first available.
    Built once per analysis run and routed per-passage via route_glossary().
    """
    from sqlalchemy.orm import joinedload
    from packages.core.config.languages import SUPPORTED_LANGUAGES
    from core.models import ProjectGlossaryDomain, GlossaryTerm

    domain_rows = (
        db.query(ProjectGlossaryDomain.domain)
        .filter(ProjectGlossaryDomain.project_id == project_id)
        .all()
    )
    domains = [r[0] for r in domain_rows]
    if not domains:
        return {}

    # Fetch all validated terms — no hard limit yet; we rank and then cap
    terms = (
        db.query(GlossaryTerm)
        .options(joinedload(GlossaryTerm.definitions))
        .filter(
            GlossaryTerm.domain.in_(domains),
            GlossaryTerm.status == "validated",
            GlossaryTerm.principal_term_id == None,
        )
        .order_by(GlossaryTerm.domain, GlossaryTerm.term)
        .limit(max_terms * 3)   # fetch 3× to allow relevance re-ranking
        .all()
    )

    if not terms:
        return {}

    # R-SEM-5: build a set of term IDs with SKOS relations or InterMappings
    try:
        from core.models.glossary import GlossaryRelation
        skos_ids = {
            row[0] for row in
            db.query(GlossaryRelation.source_term_id).distinct().all()
        }
    except Exception:
        skos_ids = set()

    try:
        from sqlalchemy import String, cast
        from core.models import SKOSInterMapping
        mapped_ids = {
            row[0] for row in
            db.query(GlossaryTerm.id)
            .join(SKOSInterMapping, SKOSInterMapping.source_id == cast(GlossaryTerm.id, String))
            .filter(SKOSInterMapping.project_id == project_id, SKOSInterMapping.source_type == "glossary_term",
                    SKOSInterMapping.status != "rejected")
            .distinct()
            .all()
        }
    except Exception:
        mapped_ids = set()

    def _relevance(t: GlossaryTerm) -> float:
        score  = 1.0 if t.definitions else 0.0
        score += 1.0 if t.id in skos_ids   else 0.0
        score += 1.0 if t.id in mapped_ids else 0.0
        score += 0.5 if t.abbreviation      else 0.0
        return score

    # Sort by relevance desc, then alphabetically for stability
    terms.sort(key=lambda t: (-_relevance(t), t.term))
    terms = terms[:max_terms]

    index: dict = {}
    for lang in SUPPORTED_LANGUAGES:
        lang_list = []
        for t in terms:
            defn = (
                next((d for d in t.definitions if d.language == lang), None)
                or next((d for d in t.definitions if d.language == "en"), None)
                or (t.definitions[0] if t.definitions else None)
            )
            lang_list.append({
                "term":            t.term,
                "domain":          t.domain or "",
                "term_type":       t.term_type or "vocabulary",
                "definition":      defn.definition[:300] if defn else "",
                "abbreviation":    t.abbreviation or "",
                "definition_lang": defn.language if defn else "",
            })
        index[lang] = lang_list

    logger.debug(
        "build_glossary_index: %d terms selected (project=%d, skos=%d mapped=%d)",
        len(terms), project_id, len(skos_ids), len(mapped_ids),
    )
    return index


def build_glossary_collection(
    db: Session,
    *,
    project_id: int,
    lang: str = "en",
    max_terms: int = 150,
) -> list:
    """
    Convenience wrapper — returns glossary list for a single language.
    Preserved for backward compatibility.
    """
    index = build_glossary_index(db, project_id=project_id, max_terms=max_terms)
    return index.get(lang) or index.get("en") or []


def route_glossary(index: dict, doc_lang: str) -> list:
    """
    Route to the best available glossary list for a document's language.

    Resolution chain:
        1. index[doc_lang]           — exact match
        2. index["en"]               — standard fallback
        3. first available language  — last resort
        4. []                        — no glossary (run continues without it)
    """
    from packages.core.config.languages import SUPPORTED_LANGUAGES

    if doc_lang in SUPPORTED_LANGUAGES and doc_lang in index:
        logger.debug("Glossary routing: %s → exact match (%d terms)", doc_lang, len(index[doc_lang]))
        return index[doc_lang]

    if "en" in index:
        if doc_lang and doc_lang not in SUPPORTED_LANGUAGES:
            logger.info(
                "Glossary routing: '%s' not in supported languages %s → fallback EN",
                doc_lang, SUPPORTED_LANGUAGES,
            )
        return index["en"]

    for available_lang, glossary in index.items():
        if glossary:
            logger.warning("Glossary routing: EN not available, using '%s'", available_lang)
            return glossary

    logger.warning("Glossary routing: no glossary available for any language")
    return []


def _build_tensions_context(tensions_index: dict | None, active_dc: list) -> str:
    """
    AI-04: Build a tensions context section for the detection prompt.

    For each active DC in the passage's active_dc list that has active tensions,
    summarize the contradictions so the LLM can:
      1. Detect whether the current passage contributes to or resolves a tension
      2. Qualify its signal intensity knowing a contradiction already exists
      3. Flag the signal as potentially tension-related

    Returns empty string if no tensions exist or tensions_index is empty.
    """
    if not tensions_index or not active_dc:
        return ""

    active_dc_ids = {dc["id"] for dc in active_dc if "id" in dc}
    relevant: list = []

    for dc_id in active_dc_ids:
        tensions = tensions_index.get(dc_id, [])
        for t in tensions[:3]:  # max 3 tensions per DC to keep prompt concise
            dim_a = t.get("dimension_a", "?")
            dir_a = t.get("direction_a", "?")
            dim_b = t.get("dimension_b", "?")
            dir_b = t.get("direction_b", "?")
            sev   = t.get("severity", "medium")
            reason = t.get("reason", "")
            relevant.append(
                f"  - DC {dc_id} [{sev.upper()}]: "
                f"{dim_a}/{dir_a} ↔ {dim_b}/{dir_b}"
                + (f" — {reason[:120]}" if reason else "")
            )

    if not relevant:
        return ""

    lines = ["\n".join(relevant)]
    return (
        "**Active tensions on project DCs (unresolved contradictions):**\n"
        + "\n".join(relevant)
        + "\n\nInstructions:"
        + "\n- If this passage provides evidence that SUPPORTS one side of a tension, "
          "note it in your signal reasoning."
        + "\n- If this passage RESOLVES or EXPLAINS the contradiction, flag it explicitly."
        + "\n- Do NOT create a new signal solely because a tension exists — "
          "only if the passage contains genuine structural evidence."
        + "\n- A signal that directly contradicts an existing validated signal "
          "is likely a tension contributor — qualify your confidence accordingly."
    )


def _prepare_signal_json_context(
    passage, doc, existing_nodes, active_dc, available_dc,
    glossary_collection, dc_index, glossary_index, passage_text_override,
) -> tuple:
    """
    Build the four JSON strings injected into the signal detection prompt:
    existing_json, active_dc_json, available_dc_json, glossary_json.
    Also returns _passage_raw (used by RAG retrieval).

    Extracted from detect_node_signals for readability — all logic unchanged.
    """
    _passage_raw = (passage_text_override or passage.content or "")[:2000]

    existing_json = json.dumps([
        {"id": str(n["id"]), "level": n["level"], "name": n["name"]}
        for n in existing_nodes[:40]
    ])

    active_dc_json = json.dumps([
        {"id": dc["id"], "label": dc["label"]}
        for dc in active_dc
    ])

    # AI-03: dynamic DC retrieval via RAG index
    _available_dc_filtered = available_dc
    if dc_index is not None and dc_index.item_count > 0 and _passage_raw.strip():
        try:
            from packages.documents.services.vector_index_service import retrieve_relevant_dcs
            _retrieved = retrieve_relevant_dcs(dc_index, _passage_raw, k=10)
            if _retrieved:
                _available_dc_filtered = _retrieved
                logger.debug("AI-03 RAG: retrieved %d/%d DCs for passage %s",
                             len(_retrieved), dc_index.item_count, passage.id)
        except Exception as _e:
            logger.debug("AI-03 DC retrieval failed: %s", _e)

    available_dc_json = json.dumps([
        {"id": dc["id"], "label": dc["label"],
         "desc": dc.get("desc", dc.get("description", ""))[:80]}
        for dc in _available_dc_filtered
    ])

    # AI-03: dynamic glossary retrieval via SKOS-hybrid RAG
    glossary = glossary_collection or []
    if glossary_index is not None and glossary_index.item_count > 0 and _passage_raw.strip():
        try:
            from packages.documents.services.vector_index_service import (
                retrieve_relevant_terms_skos, retrieve_relevant_terms,
            )
            _retrieved = retrieve_relevant_terms_skos(
                glossary_index, _passage_raw,
                db=None, project_id=doc.project_id, k=15,
            )
            if not _retrieved:
                _retrieved = retrieve_relevant_terms(glossary_index, _passage_raw, k=15)
            if _retrieved:
                glossary = _retrieved
                logger.debug("RAG (SKOS-hybrid): retrieved %d/%d terms for passage %s",
                             len(_retrieved), glossary_index.item_count, passage.id)
        except Exception as _e:
            logger.debug("AI-03 glossary retrieval failed: %s", _e)

    def _enrich_term(g: dict) -> dict:
        entry: dict = {"term": g["term"]}
        if g.get("domain"):     entry["domain"]  = g["domain"]
        if g.get("abbreviation"): entry["abbr"]  = g["abbreviation"]
        if g.get("definition"): entry["def"]     = g["definition"][:120]
        if g.get("broader"):
            entry["broader"] = g["broader"] if isinstance(g["broader"], list) else [g["broader"]]
        return entry

    glossary_json = json.dumps(
        [_enrich_term(g) for g in glossary], ensure_ascii=False,
    ) if glossary else "[]"

    return existing_json, active_dc_json, available_dc_json, glossary_json, _passage_raw


def detect_node_signals(
    passage,
    doc,
    existing_nodes: list,
    active_dc: list,
    available_dc: list,
    api_key: str,
    glossary_collection: list = None,
    doc_context_header: str = "",
    passage_text_override: str = None,
    ou_index=None,
    tensions_index=None,
    glossary_index=None,
    dc_index=None,
    rejected_signals: list = None,    # ANA-03: negative examples
    skos_intermap_index: dict = None,  # R-SEM-3: SKOS enterprise vocabulary bridge
    annotation_injection=None,         # WP-C: AnnotationInjection | None
) -> list:
    """
    Analyze a passage for structural DOM signals.

    The project's glossary collection is injected as semantic context.
    The prompt instructs Claude to use glossary terms by preference when
    applicable, and fall back to free inference when no term applies.

    annotation_injection (WP-C): when provided, validation and context
    annotations for the passage's anchor DC are appended to the prompt,
    calibrating signal detection with human-verified knowledge.

    Returns list of Signal-ready dicts.
    """
    _doc_header = (
        f"\n**Document context:**\n{doc_context_header}\n"
        if doc_context_header else ""
    )

    existing_json, active_dc_json, available_dc_json, glossary_json, _passage_raw = \
        _prepare_signal_json_context(
            passage=passage, doc=doc,
            existing_nodes=existing_nodes, active_dc=active_dc,
            available_dc=available_dc, glossary_collection=glossary_collection,
            dc_index=dc_index, glossary_index=glossary_index,
            passage_text_override=passage_text_override,
        )

    # v0.32: use prefix-fused text when provided, else fall back to raw content.
    # Strip raw_excerpt from the fused prefix before storing on Signal — done
    # at signal creation time in corpus_service (Signal.raw_excerpt = passage.content).
    passage_text = (passage_text_override or passage.content or "")[:2000]
    if _doc_header:
        passage_text = _doc_header + "\n" + passage_text

    system_prompt, user_prompt, _prompt_ver = _build_signal_prompt_pair(
        passage=passage, doc=doc,
        passage_text=passage_text,
        existing_json=existing_json, active_dc_json=active_dc_json,
        available_dc_json=available_dc_json, glossary_json=glossary_json,
        existing_json_raw=existing_json,
        active_dc=active_dc, available_dc=available_dc,
        glossary=glossary_collection or [],
        ou_index=ou_index, tensions_index=tensions_index,
        rejected_signals=rejected_signals,
        skos_intermap_index=skos_intermap_index,
        annotation_injection=annotation_injection,
    )

    payload = build_cached_payload(
        system_prompt = system_prompt,
        user_content  = user_prompt,
        max_tokens    = 4096,
        use_cache     = True,
    )

    try:
        data = llm_call(payload=payload, api_key=api_key)
        raw  = _clean_json(data.get("content", [{}])[0].get("text", ""))

        signals = safe_json_field(raw, default=None, expect_type=list)
        if signals is None and raw.strip().startswith("["):
            from core.ai_json import complete_objects
            signals = complete_objects(raw)
            if signals:
                logger.info("detect_node_signals: recovered %d signals from truncated JSON "
                            "(passage %s — original len %d chars)", len(signals), passage.id, len(raw))
        if signals is None:
            signals = []

        _stamp_llm_provenance(signals, _prompt_ver)
        signals = keep_traceable(signals, (passage_text_override or "") + "\n" + (passage.content or ""),
                                 passage_id=passage.id)
        signals = anchor_dc_proposals(signals, (active_dc or []) + (available_dc or []))

        # R-LLM-7: fire shadow run asynchronously (non-blocking)
        _run_shadow_prompt(
            passage=passage, doc=doc,
            active_dc=active_dc, available_dc=available_dc,
            glossary_collection=glossary_collection,
            api_key=api_key,
            doc_context_header=doc_context_header,
            passage_text_override=passage_text_override,
            champion_signals=signals,
            champion_prompt_ver=_prompt_ver,
            db=None,  # shadow runner opens its own session
        )

        return signals if isinstance(signals, list) else []

    except LLMBackendUnavailable:
        raise                         # an uncertain engine is not an empty answer
    except Exception as e:
        logger.warning("Node signal detection failed for passage %s: %s", passage.id, e)
        return []


def _run_shadow_prompt(
    passage,
    doc,
    active_dc,
    available_dc,
    glossary_collection,
    api_key: str,
    doc_context_header: str,
    passage_text_override: str,
    champion_signals: list,
    champion_prompt_ver: str,
    db=None,
) -> None:
    """
    R-LLM-7: Run the challenger prompt on the same passage and log divergence.

    Executed in a background thread so it never blocks the main pipeline.
    Only runs when:
      1. NODE_DETECTION_SYSTEM_PROMPT_B is non-empty
      2. AppSetting llm.shadow_prompt_enabled = 'true'
      3. random() < AppSetting llm.shadow_prompt_rate (default 0.10)
    """
    import random
    import json
    import threading

    # Guard: challenger must be defined
    if not NODE_DETECTION_SYSTEM_PROMPT_B:
        return

    # Guard: feature enabled in AppSettings
    try:
        if db is not None:
            from core.models import get_setting
            if get_setting(db, "llm.shadow_prompt_enabled", "false").lower() != "true":
                return
            rate = float(get_setting(db, "llm.shadow_prompt_rate", "0.1"))
        else:
            return
    except Exception:
        return

    if random.random() >= rate:
        return

    def _shadow_thread():
        try:
            # Run challenger
            _challenger_ver = _compute_prompt_version(NODE_DETECTION_SYSTEM_PROMPT_B)
            # Build a minimal payload reusing same structure
            _chall_system  = NODE_DETECTION_SYSTEM_PROMPT_B.format(
                glossary_json="[]",
                skos_intermap_section="",
                existing_nodes_json="[]",
                active_dc_json=json.dumps(active_dc[:10]),
                available_dc_json=json.dumps(available_dc[:10]),
            )
            _passage_text = (passage_text_override or passage.content or "")[:2000]
            if doc_context_header:
                _passage_text = doc_context_header + "\n" + _passage_text

            _user_msg = f"Passage to analyse:\n\n{_passage_text}"
            from core.pipeline._anthropic import build_cached_payload
            _payload = build_cached_payload(system_prompt=_chall_system, user_content=_user_msg)
            _resp = llm_call(payload=_payload, api_key=api_key, timeout=60.0)
            _raw  = _clean_json(_resp.get("content", [{}])[0].get("text", ""))
            from core.ai_json import safe_json_field
            _chall_sigs = safe_json_field(_raw, default=[], expect_type=list) or []

            # Compute divergence
            _a_dcs = [s.get("dc_anchor_id") for s in champion_signals if isinstance(s, dict) and s.get("dc_anchor_id")]
            _b_dcs = [s.get("dc_anchor_id") for s in _chall_sigs    if isinstance(s, dict) and s.get("dc_anchor_id")]
            _union = len(set(_a_dcs) | set(_b_dcs))
            _inter = len(set(_a_dcs) & set(_b_dcs))
            _overlap = round(_inter / _union, 3) if _union > 0 else 1.0

            # Log to shadow_prompt_log
            from core.database import SessionLocal
            _db2 = SessionLocal()
            try:
                _db2.execute(
                    __import__("sqlalchemy").text("""
                        INSERT INTO shadow_prompt_log (
                            project_id, analysis_run_id, passage_id,
                            champion_prompt_ver, champion_signals, champion_dc_anchors,
                            challenger_prompt_ver, challenger_signals, challenger_dc_anchors,
                            dc_overlap_pct, signal_count_delta
                        ) VALUES (
                            :pid, :run_id, :passage_id,
                            :cpv, :cs, :ca,
                            :chpv, :chs, :cha,
                            :overlap, :delta
                        )
                    """),
                    {
                        "pid":     doc.project_id,
                        "run_id":  getattr(passage, "analysis_run_id", None),
                        "passage_id": passage.id,
                        "cpv": champion_prompt_ver, "cs": len(champion_signals),
                        "ca":  json.dumps(_a_dcs),
                        "chpv": _challenger_ver, "chs": len(_chall_sigs),
                        "cha": json.dumps(_b_dcs),
                        "overlap": _overlap, "delta": len(_chall_sigs) - len(champion_signals),
                    }
                )
                _db2.commit()
                logger.debug(
                    "Shadow prompt: passage %s — champion=%d signals, challenger=%d signals, overlap=%.0f%%",
                    passage.id, len(champion_signals), len(_chall_sigs), _overlap * 100,
                )
            finally:
                _db2.close()

        except Exception as _e:
            logger.debug("Shadow prompt thread failed: %s", _e)

    threading.Thread(target=_shadow_thread, daemon=True, name=f"shadow-p{passage.id}").start()


# ── Private helpers ───────────────────────────────────────────────────────────


_ASSESS_LEVELS = ("leading", "on_par", "basic")


def extract_node_assessment(s: dict) -> dict:
    """Assessment fields of a raw LLM signal, validated, as Signal column values.

    Only for BT / CC / BP: a level outside leading / on_par / basic is dropped, a "why" without its
    level is dropped, texts are trimmed, and a carried_by that is empty, too long or not a name is
    dropped. Returns {} when nothing usable is stated."""
    if not isinstance(s, dict) or s.get("target_level") not in ("BT", "CC", "BP"):
        return {}

    def _text(v, limit):
        v = " ".join(str(v).split()) if isinstance(v, str) else ""
        return v[:limit] or None

    out = {}
    for level_key, why_key, col_level, col_note in (
        ("current_level", "current_level_why", "assess_current_level", "assess_current_note"),
        ("target_level_wanted", "target_level_why", "assess_target_level", "assess_target_note"),
    ):
        lvl = s.get(level_key)
        lvl = lvl.strip().lower().replace(" ", "_") if isinstance(lvl, str) else None
        if lvl in _ASSESS_LEVELS:
            out[col_level] = lvl
            note = _text(s.get(why_key), 600)
            if note:
                out[col_note] = note
    who = _text(s.get("carried_by"), 160)
    from packages.matrices.services.re_actor_service import looks_like_person_name
    if who and looks_like_person_name(who):
        out["assess_carried_by"] = who
    return out


def extract_validity(s: dict) -> dict:
    """Validity a raw LLM signal STATES (valid_from / valid_to), normalised, as Signal column
    values; {} when the passage states no usable date (the document's period applies then)."""
    from core.temporal import normalize
    if not isinstance(s, dict):
        return {}
    vf, vt = normalize(s.get("valid_from")), normalize(s.get("valid_to"))
    if not (vf or vt):
        return {}
    return {"valid_from": vf, "valid_to": vt, "valid_source": "stated"}


def signal_times(s: dict, doc) -> dict:
    """All the times of a new signal, as Signal column values: the validity the passage states,
    else the document's period (or date); stated_on is the document's date. A signal whose
    passage and document give no date gets no validity: it is undated (see core/temporal.py)."""
    from core.temporal import inherited_validity, normalize
    out = extract_validity(s)
    if not out:
        vf, vt, src = inherited_validity(doc)
        if src:
            out = {"valid_from": vf, "valid_to": vt, "valid_source": src}
    stated = normalize(getattr(doc, "document_date", None))
    if stated:
        out["stated_on"] = stated
    return out


def _doc_dating(doc) -> str:
    """How the document is dated, for the prompt: "written 2025-03, covers 2023 → 2026"."""
    from core.temporal import label, normalize
    parts = []
    written = normalize(getattr(doc, "document_date", None))
    if written:
        parts.append(f"written {written}")
    covers = label(getattr(doc, "coverage_start", None), getattr(doc, "coverage_end", None))
    if covers:
        parts.append(f"covers {covers}")
    return ", ".join(parts) or "date unknown"


def _stamp_llm_provenance(signals: list, prompt_ver: str) -> None:
    """
    R-LLM-8: stamp every signal dict with LLM backend provenance in-place.
    Allows corpus_service to write provenance to Signal row without extra DB reads.
    """
    _backend_cfg = {}
    try:
        from core.pipeline._anthropic import _get_backend_config, active_model
        _backend_cfg = _get_backend_config()
        _backend_name = _backend_cfg.get("backend") or None
        _model_id = active_model(_backend_cfg) or None
    except Exception:  # noqa: silent — unknown is recorded as unknown, never guessed
        _backend_name = None
        _model_id     = None

    for _s in signals:
        if isinstance(_s, dict):
            _s.setdefault("_llm_backend",   _backend_name)
            _s.setdefault("_llm_model_id",  _model_id)
            _s.setdefault("_llm_prompt_ver", prompt_ver)


def _build_signal_prompt_pair(
    passage, doc, passage_text,
    existing_json, active_dc_json, available_dc_json, glossary_json,
    existing_json_raw, active_dc, available_dc, glossary,
    ou_index, tensions_index, rejected_signals, skos_intermap_index,
    annotation_injection,
) -> tuple:
    """
    Build (system_prompt, user_prompt, prompt_version) for detect_node_signals.

    Handles:
    - Passage semantic enrichment (OU/DC injection, tensions)
    - ANA-03 rejected signals negative examples
    - R-SEM-3 SKOS intermap section
    - WP-C annotation corpus injection
    - Prompt size diagnostic logging
    """
    # v0.44: semantic enrichment — anchor context, signal hints, OU/DC candidates
    _enriched_context = ""
    try:
        from core.pipeline.passage_enrichment_service import (
            enrich_passage as _enrich_passage,
            build_passage_prompt_context as _build_prompt_context,
            OUIndex as _OUIndex,
        )
        _idx = ou_index if ou_index is not None else _OUIndex(
            ou_by_name={}, osu_by_name={},
            dc_mappings_by_ou={}, dom_dc_by_mapping={}, dc_neighbors={},
        )
        _passage_dict = {
            "content":          passage.content or "",
            "context_before":   getattr(passage, "_context_before", ""),
            "ou_mentions":      [],
            "anchor_annotation": None,
        }
        if hasattr(passage, "anchor_annotation") and passage.anchor_annotation:
            try:
                _passage_dict["anchor_annotation"] = json.loads(passage.anchor_annotation)
            except Exception as _exc:  # noqa: silent — intentional fallback
                logging.getLogger(__name__).debug("ignored: %s", _exc)
        _pctx = _enrich_passage(_passage_dict, _idx, glossary)
        _enriched_context = _build_prompt_context(
            _passage_dict, _pctx, active_dc, available_dc, glossary_json, existing_json
        )
        if _enriched_context:
            _enriched_context += "\n\n---\n\n"
        _tensions = _build_tensions_context(tensions_index, active_dc)
        if _tensions:
            _enriched_context += _tensions + "\n\n---\n\n"
    except Exception as _e:
        logger.debug("enrich_passage skipped: %s", _e)

    # ANA-03: negative example injection
    _rejected_section = ""
    if rejected_signals:
        _items = "\n".join(
            f"- [{s.get('ppsd_dimension','?')}] {s.get('description','')[:120]}"
            + (f" (analyst note: {s['rejection_note'][:60]})" if s.get("rejection_note") else "")
            for s in rejected_signals
        )
        _rejected_section = (
            "## Recently rejected signals (negative examples)\n"
            "The analyst rejected the following signals in previous sessions. "
            "Do NOT propose similar signals for this passage:\n"
            f"{_items}\n\n---\n\n"
        )

    # The version covers both templates: the output schema lives in the user part.
    _prompt_ver = _compute_prompt_version(NODE_DETECTION_SYSTEM_PROMPT + NODE_DETECTION_USER_PROMPT)

    # R-SEM-3: SKOS intermap section
    _skos_section = _build_skos_section(skos_intermap_index or {}, active_dc)
    if _skos_section:
        _skos_section += "\n"

    system_prompt = NODE_DETECTION_SYSTEM_PROMPT.format(
        glossary_json         = glossary_json,
        skos_intermap_section = _skos_section,
        existing_nodes_json   = existing_json,
        active_dc_json        = active_dc_json,
        available_dc_json     = available_dc_json,
    )
    user_prompt = NODE_DETECTION_USER_PROMPT.format(
        doc_title        = doc.title or doc.filename,
        doc_dating       = _doc_dating(doc),
        page             = passage.page_number or "?",
        passage_text     = passage_text,
        enriched_context = _rejected_section + _enriched_context,
    )

    # Prompt size diagnostic
    _total_tokens = (len(system_prompt) + len(user_prompt)) // 4
    if _total_tokens > 12000:
        logger.warning("Large prompt for passage %s: ~%d tokens", passage.id, _total_tokens)
    else:
        logger.debug("Prompt size for passage %s: ~%d tokens", passage.id, _total_tokens)

    # WP-C: annotation corpus injection
    if annotation_injection and not annotation_injection.is_empty:
        from core.pipeline.annotation_prompt_injector import inject_into_prompt
        user_prompt = inject_into_prompt(user_prompt, annotation_injection)

    return system_prompt, user_prompt, _prompt_ver

# ── Traceability guard: a signal's excerpt must be a quote of its passage ──────────────────────────
# The model sometimes "quotes" a catalogue definition, the enrichment context or a translation instead of
# the document. Such a signal cannot be traced to its source (AI principle P2) and is dropped before it
# reaches the analyst. The comparison ignores case, spacing, quote and dash variants, and accepts an
# excerpt shortened with an ellipsis as long as every part of it is in the passage.

_QUOTE_MAP = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u00ab": '"', "\u00bb": '"',
                            "\u2013": "-", "\u2014": "-", "\u00a0": " ", "\u202f": " "})
_MIN_FRAGMENT = 12          # shorter pieces ("the", "data") prove nothing


def _norm_quote(text: str) -> str:
    import unicodedata
    text = unicodedata.normalize("NFC", text or "").translate(_QUOTE_MAP).lower()
    return re.sub(r"\s+", " ", text).strip()


def excerpt_in_source(excerpt: str, source: str) -> bool:
    """True when every fragment of the excerpt (split on ellipses) occurs in the source text."""
    ex = _norm_quote(excerpt).strip(" \"'.,;:")
    if len(ex) < _MIN_FRAGMENT:
        return False
    src = _norm_quote(source)
    parts = [f.strip(" \"'.,;:") for f in re.split(r"\.\.\.|\u2026|\[\.\.\.\]", ex)]
    parts = [f for f in parts if len(f) >= _MIN_FRAGMENT]
    return bool(parts) and all(f in src for f in parts)


_FUZZY_RATIO = 0.80         # a quote the model corrected (a typo, a word) still points to one span of the passage
_FUZZY_MIN_WORDS = 5


def aligned_excerpt(excerpt: str, source: str):
    """The span of the source that the excerpt quotes with small differences (spelling fixed by the model:
    "decegradation" → "degradation", "scala" → "SCADA"), or None. The signal then carries the source's own words,
    so it stays traceable (P2). Word-level comparison; the window may be two words shorter or longer."""
    import difflib
    words = re.findall(r"\S+", source or "")
    norm = [_norm_quote(w).strip(" \"'.,;:()") for w in words]
    target = [w for w in (_norm_quote(excerpt).strip(" \"'.,;:").split()) if w]
    if len(target) < _FUZZY_MIN_WORDS or not norm:
        return None
    best, span = 0.0, None
    n = len(target)
    for size in range(max(1, n - 2), n + 3):
        for i in range(0, max(len(norm) - size + 1, 1)):
            r = difflib.SequenceMatcher(None, target, norm[i:i + size]).ratio()
            if r > best:
                best, span = r, (i, i + size)
    if best < _FUZZY_RATIO or span is None:
        return None
    return " ".join(words[span[0]:span[1]])


def keep_traceable(signals: list, source: str, *, passage_id=None) -> list:
    """The signals whose raw_excerpt is a quote of the passage; a quote with small differences is replaced by the
    passage's own words; the others are dropped and logged."""
    if not isinstance(signals, list):
        return []
    kept = []
    for s in signals:
        if not isinstance(s, dict):
            continue
        if excerpt_in_source(s.get("raw_excerpt", ""), source):
            kept.append(s)
            continue
        span = aligned_excerpt(s.get("raw_excerpt", ""), source)
        if span:
            logger.info("traceability guard: excerpt aligned on the passage's own words for passage %s", passage_id)
            s["raw_excerpt"] = span
            kept.append(s)
    if len(kept) < len(signals):
        logger.info("traceability guard: %d of %d signals dropped for passage %s (excerpt not in the passage)",
                    len(signals) - len(kept), len(signals), passage_id)
    return kept


# ── DC proposals stay inside the DOM taxonomy (AI principle P1) ─────────────────────────────────────
# A DC signal must point at a capability of the taxonomy. The model is told so; what it still invents is
# matched to the catalogue by label, or left unanchored with its closest candidates for the analyst.

_DC_LABEL_MATCH = 0.82      # a renamed or re-worded label of a real DC
_DC_CANDIDATE = 0.55        # close enough to be offered to the analyst, never applied


def _label_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", _norm_quote(text)).strip()


def _similarity(a: str, b: str) -> float:
    import difflib
    a, b = _label_key(a), _label_key(b)
    if not a or not b:
        return 0.0
    ta, tb = set(a.split()), set(b.split())
    overlap = len(ta & tb) / max(len(ta | tb), 1)
    return max(difflib.SequenceMatcher(None, a, b).ratio(), overlap)


def anchor_dc_proposals(signals: list, dc_catalog: list) -> list:
    """Point every DC signal at a DOM capability: its id when valid, else the DC whose label it repeats;
    otherwise no anchor and up to three label-close candidates for the analyst (dc_candidates)."""
    by_id = {str(d.get("id")): d for d in dc_catalog if d.get("id")}
    for s in signals:
        if not isinstance(s, dict) or s.get("target_level") != "DC":
            continue
        if str(s.get("existing_node_id") or "") in by_id:
            s["existing_node_type"] = "dom_node"
            if str(s.get("dc_anchor_id") or "") not in by_id:
                s["dc_anchor_id"] = str(s["existing_node_id"])
            continue
        name = s.get("proposed_name") or ""
        ranked = sorted(((_similarity(name, d.get("label") or ""), i) for i, d in by_id.items()), reverse=True)
        if ranked and ranked[0][0] >= _DC_LABEL_MATCH:
            s["existing_node_id"], s["existing_node_type"] = ranked[0][1], "dom_node"
            s["dc_anchor_id"] = ranked[0][1]
            s["proposed_name"] = by_id[ranked[0][1]].get("label") or name
            continue
        s["existing_node_id"] = None
        s["dc_anchor_id"] = None
        s["dc_candidates"] = [i for score, i in ranked[:3] if score >= _DC_CANDIDATE]
        s["dc_unanchored"] = True
        logger.info("DC proposal outside the taxonomy left for the analyst: %r (candidates %s)",
                    name, s["dc_candidates"])
    return signals


# ── Duplicates within a run ──────────────────────────────────────────────────────────────────────────
# The same fact found twice in a run (two passages, or the same passage read twice) becomes one signal whose
# frequency counts the occurrences and whose source documents list them all.
# The signal class is not part of the key: two documents often frame the same fact differently (an operational
# report and a decision memo), and the merged signal keeps the most significant class (CLASS_PRIORITY).

LEVERS = ("budget", "roadmap")


def component_and_lever(dimension):
    """(ppsd_dimension, lever) of a detected signal: Budget and Roadmap are levers acting on a DC, not components of
    it (V75-3) — a signal the model files under one of them keeps it as its lever, with no component."""
    return (None, dimension) if dimension in LEVERS else (dimension, None)


CLASS_PRIORITY = {"decision": 0, "risk": 1, "operational": 2, "contextual": 3}


def stronger_class(a, b):
    """The more significant of two signal classes (None when both are empty)."""
    if not a or not b:
        return a or b
    return a if CLASS_PRIORITY.get(a, 9) <= CLASS_PRIORITY.get(b, 9) else b


def _dup_keys(level, anchor, name, dimension, direction, excerpt) -> set:
    target = anchor or _label_key(name or "")
    if not target:
        return set()
    keys = {("facts", level, target, dimension, direction)}
    ex = _label_key(excerpt or "")
    if len(ex) >= _MIN_FRAGMENT:
        keys.add(("quote", level, target, ex[:160]))
    return keys


def find_run_duplicate(db, run_id: int, s: dict):
    """The signal of the run that already carries this proposal, or None."""
    from core.models import Signal
    anchor = s.get("dc_anchor_id") or (s.get("existing_node_id") if s.get("target_level") == "DC" else None)
    keys = _dup_keys(s.get("target_level"), anchor, s.get("proposed_name"), s.get("ppsd_dimension"),
                     s.get("direction"), s.get("raw_excerpt"))
    if not keys or not run_id:
        return None
    for other in db.query(Signal).filter(Signal.analysis_run_id == run_id).all():
        if keys & _dup_keys(other.target_level, other.dc_anchor_id or other.existing_node_id, other.proposed_name,
                            other.ppsd_dimension, other.direction, other.raw_excerpt):
            return other
    return None


def merge_duplicate(existing, source_ids: list, signal_class=None) -> None:
    """Count one more occurrence on the signal already in the run, add its sources, keep the stronger class."""
    import json as _json
    existing.frequency = (existing.frequency or 1) + 1
    existing.signal_class = stronger_class(getattr(existing, "signal_class", None), signal_class)
    try:
        known = _json.loads(existing.source_document_ids or "[]")
    except (TypeError, ValueError):
        known = []
    for i in source_ids or []:
        if i is not None and i not in known:
            known.append(i)
    existing.source_document_ids = _json.dumps(known)
