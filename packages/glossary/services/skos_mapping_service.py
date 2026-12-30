"""
skos_mapping_service — SKOS Inter-Schema Mapping (v0.32)

Responsibilities:
    generate_scaffold()         : LLM-assisted Phase 1 / Phase 2 scaffold generation
    arbitrate_mapping()         : accept | reject | amend a single mapping
    compute_discount()          : pure discount_factor computation from mapping state
    get_coverage()              : per-DC coverage summary
    get_mappings()              : filtered list with pagination
    bulk_arbitrate()            : bulk accept / reject by confidence threshold
    get_spotlight_candidates()  : DCs eligible for Phase 2 Spotlight
"""
from core.timeutil import utcnow

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # annotations only
    from core.models import SKOSInterMapping

import json
import logging
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from core.pipeline._anthropic import llm_call
from core.errors import LLMBackendUnavailable

logger = logging.getLogger("strada.skos_mapping")

# ── Scaffold prompt ───────────────────────────────────────────────────────────

SCAFFOLD_DCS_PER_CLICK = 10    # DCs proposed for per click (unmapped first)
SCAFFOLD_BATCH = 5             # DCs per LLM call: their answer fits the local model's output budget

SKOS_SCAFFOLD_PROMPT = """\
You are a knowledge architect for STRADA, an enterprise Data Operating Model (DOM) assessment tool.

Your task: propose SKOS cross-schema alignment mappings between DOM Data Capabilities (the reference \
vocabulary) and enterprise-model concepts (the organisation's own vocabulary).

## Relation types (use EXACTLY these strings)
- closeMatch    : strong alignment, minor scope differences — USE BY DEFAULT for Phase 1
- exactMatch    : fully interchangeable — only when 100% certain (Phase 2 only)
- broadMatch    : DOM DC covers broader scope than the enterprise concept
- narrowMatch   : DOM DC is a specialisation of the enterprise concept
- relatedMatch  : associated but not hierarchically related — use when connection is meaningful but indirect

## DOM Data Capabilities (canonical reference)
{dom_dcs_json}

## Enterprise DC labels (from project mappings)
{dc_mappings_json}

## Organisation units (for People-dimension mappings)
{org_units_json}

## Validated glossary terms
{glossary_json}

## Instructions
For each DOM DC, propose 1–3 mappings to enterprise concepts. Prefer closeMatch unless you have \
strong evidence of exactMatch. Phase is {phase}.

Rules:
- confidence: float 0.0–1.0 (be conservative — prefer 0.65–0.85 range for Phase 1)
- Only propose mappings where there is genuine semantic alignment
- Do NOT hallucinate enterprise concepts not in the lists above
- For Phase 2: prefer exactMatch and narrowMatch; improve on Phase 1 scaffolds where possible

Return ONLY a JSON array, no markdown, no preamble:
[
  {{
    "dom_dc_id": "DC-x.y",
    "dom_dc_label": "...",
    "mappings": [
      {{
        "target_type": "dc_mapping" | "org_unit" | "free_concept",
        "target_label": "...",
        "relation_type": "closeMatch" | "exactMatch" | "broadMatch" | "narrowMatch" | "relatedMatch",
        "confidence": 0.0-1.0,
        "ai_rationale": "one sentence explaining the alignment"
      }}
    ]
  }}
]
"""


# ── discount_factor computation ───────────────────────────────────────────────

def compute_discount(mapping: "SKOSInterMapping") -> float:
    """
    Pure function. Computes discount_factor from mapping state.

    Safe for both persisted ORM objects and transient instances
    (reads via __dict__ to avoid SQLAlchemy descriptor issues on unbound objects).
    """
    d = mapping.__dict__
    status        = d.get("status", "active")
    validated     = d.get("validated", False)
    relation_type = d.get("relation_type", "relatedMatch")
    confidence    = float(d.get("confidence") or 0.0)
    phase         = int(d.get("phase") or 1)

    if status == "rejected":
        return 0.5

    if validated:
        if relation_type in ("exactMatch", "closeMatch"):
            return 1.0
        if relation_type in ("broadMatch", "narrowMatch"):
            return 0.9
        return 0.85  # relatedMatch validated

    # Unvalidated scaffold
    if phase >= 2:
        return round(confidence * 0.8, 4)
    return round(confidence * 0.6, 4)


# ── Scaffold generation ───────────────────────────────────────────────────────


# ── Scaffold helpers (P5 decomposition) ───────────────────────────────────────

def _build_scaffold_inputs(
    db,
    *,
    project_id: int,
    phase: int,
    dc_ids: Optional[list],
) -> dict:
    """
    Query all data needed to build the scaffold prompt.

    Returns a dict with keys:
      dom_dcs, dc_mapping_labels, org_unit_labels, glossary_labels,
      dc_label_map, dc_mappings_raw, org_units_raw
    or raises ValueError with an error message if inputs are insufficient.
    """
    from core.models import (
        DOMNode, DOMActivation, DCMapping, OrgUnit, GlossaryTerm,
    )

    activations = (
        db.query(DOMActivation)
        .filter(DOMActivation.project_id == project_id, DOMActivation.active == True)
        .all()
    )
    active_dc_ids = {a.dom_node_id for a in activations}
    if dc_ids:
        active_dc_ids = active_dc_ids & set(dc_ids)
    if not active_dc_ids:
        raise ValueError("No active DC activations found")

    dom_nodes = (
        db.query(DOMNode)
        .filter(DOMNode.id.in_(active_dc_ids), DOMNode.level.in_(("l2_capability", "l3_sub_capability")))
        .all()
    )
    dom_dcs = [
        {"id": n.id, "label": n.label_en or n.id, "definition": (n.definition_en or "")[:200]}
        for n in dom_nodes
    ]
    if not dom_dcs:
        raise ValueError("No active Data Capability (L2 / L3) to map")
    dc_label_map = {n["id"]: n["label"] for n in dom_dcs}
    # One click proposes for a bounded number of DCs, those still without any mapping first: a local model
    # answers one batch in minutes, and its output budget never holds the whole taxonomy (15 Dec 2026: 89 DCs in
    # one call, the answer cut at 1,536 tokens, nothing created).
    from core.models import SKOSInterMapping
    mapped = {i for (i,) in db.query(SKOSInterMapping.source_id)
              .filter(SKOSInterMapping.project_id == project_id).distinct().all()}
    dom_dcs.sort(key=lambda d: (d["id"] in mapped, d["id"]))
    unmapped_total = sum(1 for d in dom_dcs if d["id"] not in mapped)
    dom_dcs = dom_dcs[:SCAFFOLD_DCS_PER_CLICK]
    remaining = max(unmapped_total - sum(1 for d in dom_dcs if d["id"] not in mapped), 0)

    dc_mappings_raw = (
        db.query(DCMapping)
        .filter(DCMapping.project_id == project_id)
        .all()
    )
    dc_mapping_labels = list({m.ou_name for m in dc_mappings_raw if m.ou_name})

    org_units_raw = (
        db.query(OrgUnit)
        .filter(OrgUnit.project_id == project_id)
        .limit(50)
        .all()
    )
    org_unit_labels = [{"id": str(u.id), "name": u.name, "type": u.type} for u in org_units_raw]

    if not dc_mapping_labels and not org_unit_labels:
        raise ValueError("No DCMapping or OrgUnit records found — populate the DC-DC matrix first")

    from .priority_service import prioritise, project_terms
    glossary_terms = (project_terms(db, project_id).filter(GlossaryTerm.status == "validated")
                      .order_by(GlossaryTerm.term).all())
    glossary_labels = [e.term.term for e in prioritise(db, glossary_terms, 80)]

    return {
        "dom_dcs": dom_dcs,
        "remaining": remaining,
        "dc_mapping_labels": dc_mapping_labels,
        "org_unit_labels": org_unit_labels,
        "glossary_labels": glossary_labels,
        "dc_label_map": dc_label_map,
        "dc_mappings_raw": dc_mappings_raw,
        "org_units_raw": org_units_raw,
    }


def _call_scaffold_llm(inputs: dict, *, api_key: str, phase: int, db=None) -> list:
    """
    Build the scaffold prompt for each batch of SCAFFOLD_BATCH DCs and call the LLM (through llm_call).

    Returns the parsed list of DC result objects of every batch. An answer cut at the output limit keeps the
    objects it completed. Raises RuntimeError when the LLM fails, or when no batch returned a readable answer.
    """
    results, unreadable = [], 0
    dcs = inputs["dom_dcs"]
    for start in range(0, len(dcs), SCAFFOLD_BATCH):
        raw_text = _scaffold_batch(inputs, dcs[start:start + SCAFFOLD_BATCH], api_key=api_key, phase=phase, db=db)
        batch = _parse_dc_results(raw_text)
        if batch is None:
            unreadable += 1
            logger.warning("SKOS scaffold: unreadable answer for batch starting at %s", dcs[start]["id"])
            continue
        results.extend(batch)
    if dcs and unreadable and not results:
        raise RuntimeError("The model's answers could not be read (cut off or not JSON): "
                           "raise the output budget in Settings → LLM tuning, or retry")
    return results


def _scaffold_batch(inputs: dict, batch: list, *, api_key: str, phase: int, db=None) -> str:
    prompt = SKOS_SCAFFOLD_PROMPT.format(
        dom_dcs_json=json.dumps(batch, ensure_ascii=False, indent=2),
        dc_mappings_json=json.dumps(inputs["dc_mapping_labels"], ensure_ascii=False),
        org_units_json=json.dumps(inputs["org_unit_labels"], ensure_ascii=False),
        glossary_json=json.dumps(inputs["glossary_labels"], ensure_ascii=False),
        phase=phase,
    )
    payload = {
        "max_tokens": 4096,
        "messages":   [{"role": "user", "content": prompt}],
    }
    try:
        response = llm_call(payload, api_key=api_key, timeout=300.0, db=db)
        return response.get("content", [{}])[0].get("text", "")
    except LLMBackendUnavailable as e:
        raise RuntimeError(str(e)) from e
    except Exception as e:
        logger.error("SKOS scaffold LLM call failed: %s", e)
        raise RuntimeError("LLM call failed — check API key and connectivity")


def _parse_dc_results(raw_text: str):
    """The list of DC objects of an answer, or None when nothing can be read. Markdown fences are stripped; an
    answer cut at the output limit keeps its complete top-level objects."""
    cleaned = (raw_text or "").strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    if not cleaned:
        return None
    decoder = json.JSONDecoder()
    try:
        data, _ = decoder.raw_decode(cleaned)
        if isinstance(data, list):
            return data
    except ValueError:
        pass
    out, i = [], cleaned.find("{")
    while i != -1:
        try:
            obj, end = decoder.raw_decode(cleaned, i)
        except ValueError:
            break                       # the cut object: stop
        if isinstance(obj, dict):
            out.append(obj)
        i = cleaned.find("{", end)
    return out or None


def _persist_scaffold_results(
    db,
    *,
    project_id: int,
    phase: int,
    dc_results: list,
    inputs: dict,
) -> dict:
    """
    Persist validated SKOSInterMapping records.

    Deduplicates against existing (source_id, target_label, relation_type).
    Returns {created, skipped, errors}.
    """
    from core.models import SKOSInterMapping, SKOS_RELATION_TYPES

    dc_label_map    = inputs["dc_label_map"]
    dc_mappings_raw = inputs["dc_mappings_raw"]
    org_units_raw   = inputs["org_units_raw"]

    existing = set()
    for row in db.query(
        SKOSInterMapping.source_id,
        SKOSInterMapping.target_label,
        SKOSInterMapping.relation_type,
    ).filter(SKOSInterMapping.project_id == project_id).all():
        existing.add((row.source_id, row.target_label, row.relation_type))

    created = skipped = 0
    errors = []

    for dc_entry in dc_results:
        if not isinstance(dc_entry, dict):
            continue
        dom_dc_id    = dc_entry.get("dom_dc_id", "")
        source_label = dc_label_map.get(dom_dc_id, dom_dc_id)

        for m in dc_entry.get("mappings", []):
            if not isinstance(m, dict):
                continue
            target_label  = (m.get("target_label") or "").strip()[:300]
            relation_type = (m.get("relation_type") or "closeMatch").strip()
            confidence    = float(m.get("confidence") or 0.5)
            target_type   = (m.get("target_type") or "free_concept").strip()
            ai_rationale  = (m.get("ai_rationale") or "").strip()[:500]

            if not target_label or not dom_dc_id:
                continue
            if relation_type not in SKOS_RELATION_TYPES:
                relation_type = "relatedMatch"

            key = (dom_dc_id, target_label, relation_type)
            if key in existing:
                skipped += 1
                continue

            if target_type == "dc_mapping":
                match = next((x for x in dc_mappings_raw if x.ou_name == target_label), None)
                target_id = str(match.id) if match else target_label[:200]
            elif target_type == "org_unit":
                match = next((u for u in org_units_raw if u.name == target_label), None)
                target_id = str(match.id) if match else target_label[:200]
            else:
                target_id = target_label[:200]

            mapping = SKOSInterMapping(
                tenant_id=    "default",
                project_id=   project_id,
                source_type=  "dom_node",
                source_id=    dom_dc_id,
                source_label= source_label,
                target_type=  target_type,
                target_id=    target_id,
                target_label= target_label,
                relation_type=relation_type,
                confidence=   round(confidence, 4),
                ai_rationale= ai_rationale,
                validated=    False,
                phase=        phase,
                status=       "active",
            )
            mapping.discount_factor = compute_discount(mapping)
            db.add(mapping)
            existing.add(key)
            created += 1

    try:
        db.commit()
    except Exception as e:
        db.rollback()
        logger.error("SKOS scaffold commit failed: %s", e)
        return {"created": 0, "skipped": skipped, "errors": ["Database error — changes rolled back"]}

    logger.info("SKOS scaffold phase=%d: created=%d skipped=%d", phase, created, skipped)
    return {"created": created, "skipped": skipped, "errors": errors}


def generate_scaffold(
    db,
    *,
    project_id: int,
    api_key: str,
    phase: int = 1,
    dc_ids: Optional[list] = None,
) -> dict:
    """
    Generate a Phase 1 (full coverage) or Phase 2 (spotlight) SKOS mapping scaffold.

    Orchestrates three sub-steps:
      1. _build_scaffold_inputs()  — DB queries
      2. _call_scaffold_llm()      — LLM inference
      3. _persist_scaffold_results() — write to DB

    Returns: {created: int, skipped: int, errors: list}
    """
    try:
        inputs = _build_scaffold_inputs(db, project_id=project_id, phase=phase, dc_ids=dc_ids)
    except ValueError as e:
        # ValueError messages from _build_scaffold_inputs are controlled user-facing strings
        return {"created": 0, "skipped": 0, "errors": [str(e)]}

    try:
        dc_results = _call_scaffold_llm(inputs, api_key=api_key, phase=phase, db=db)
    except RuntimeError as e:
        # RuntimeError messages from _call_scaffold_llm are already generic
        return {"created": 0, "skipped": 0, "errors": [str(e)]}

    out = _persist_scaffold_results(db, project_id=project_id, phase=phase,
                                    dc_results=dc_results, inputs=inputs)
    out["processed"] = len(inputs["dom_dcs"])
    out["remaining"] = inputs.get("remaining", 0)
    return out



# ── Arbitration ───────────────────────────────────────────────────────────────

def arbitrate_mapping(
    db: Session,
    *,
    mapping_id: int,
    action: str,
    user_id: int,
    relation_type: Optional[str] = None,
    notes: Optional[str] = None,
) -> "SKOSInterMapping":
    """
    Accept, reject, amend, or defer a single SKOS mapping.

    action: "accept" | "reject" | "amend" | "defer"

    On accept/amend: sets validated=True, recomputes discount_factor.
    On reject: sets status="rejected", validated=False, discount_factor=0.5.
    On defer: explicit no-op — adds a note, discount stays at Phase 1 level.

    Returns the updated mapping.
    Raises ValueError on invalid action or unknown mapping.
    """
    from core.models import SKOSInterMapping, SKOS_RELATION_TYPES, AuditLog

    mapping = db.query(SKOSInterMapping).filter(
        SKOSInterMapping.id == mapping_id,
    ).first()
    if not mapping:
        raise ValueError(f"SKOSInterMapping id={mapping_id} not found")

    if action not in ("accept", "reject", "amend", "defer"):
        raise ValueError(f"Invalid action: {action!r}. Must be accept|reject|amend|defer")

    # Truncate notes to model limit (defense in depth — Pydantic already validates)
    if notes is not None:
        notes = notes[:1000]

    if action == "accept":
        mapping.validated    = True
        mapping.validated_by = user_id
        mapping.validated_at = utcnow()
        mapping.status       = "active"

    elif action == "amend":
        if relation_type:
            if relation_type not in SKOS_RELATION_TYPES:
                raise ValueError(f"Invalid relation_type: {relation_type!r}")
            mapping.relation_type = relation_type
        mapping.validated    = True
        mapping.validated_by = user_id
        mapping.validated_at = utcnow()
        mapping.status       = "active"

    elif action == "reject":
        mapping.validated    = False
        mapping.status       = "rejected"

    elif action == "defer":
        pass  # explicit no-op — note is added below

    if notes is not None:
        mapping.notes = notes

    # Recompute discount
    mapping.discount_factor = compute_discount(mapping)

    # Audit log
    try:
        log_entry = AuditLog(
            user_id     = user_id,
            action      = f"skos_mapping_{action}",
            description = (
                f"SKOS mapping {action}: {mapping.source_label} "
                f"--{mapping.relation_type}--> {mapping.target_label} "
                f"(project={mapping.project_id})"
            ),
            entity_type = "skos_inter_mapping",
            entity_id   = str(mapping_id),
            project_id  = mapping.project_id,
        )
        db.add(log_entry)
    except Exception as _e:
        logger.warning("arbitrate_mapping: audit log failed (non-blocking): %s", _e)

    db.commit()
    return mapping


# ── Coverage query ────────────────────────────────────────────────────────────

def get_coverage(db: Session, *, project_id: int) -> list:
    """
    Per-active-DC coverage summary.

    Returns list of dicts:
      {dc_id, dc_label, total_mappings, validated_count, coverage_pct, avg_confidence, best_discount}
    """
    from core.models import SKOSInterMapping, DOMNode, DOMActivation

    activations = (
        db.query(DOMActivation)
        .filter(DOMActivation.project_id == project_id, DOMActivation.active == True)
        .all()
    )

    results = []
    for act in activations:
        dc_id = act.dom_node_id
        node  = db.query(DOMNode).filter(DOMNode.id == dc_id).first()
        dc_label = node.label_en if node else dc_id

        mappings = (
            db.query(SKOSInterMapping)
            .filter(
                SKOSInterMapping.project_id == project_id,
                SKOSInterMapping.source_id  == dc_id,
                SKOSInterMapping.status     != "rejected",
            )
            .all()
        )

        validated = [m for m in mappings if m.validated]
        total     = len(mappings)
        val_count = len(validated)
        avg_conf  = round(sum(m.confidence for m in mappings) / total, 3) if total else 0.0
        best_disc = max((m.discount_factor for m in mappings), default=0.5)

        results.append({
            "dc_id":          dc_id,
            "dc_label":       dc_label,
            "total_mappings": total,
            "validated_count":val_count,
            "coverage_pct":   round(val_count / total * 100) if total else 0,
            "avg_confidence": avg_conf,
            "best_discount":  round(best_disc, 3),
        })

    results.sort(key=lambda x: x["best_discount"])
    return results


# ── List with filters ─────────────────────────────────────────────────────────

def get_mappings(
    db: Session,
    *,
    project_id: int,
    phase: Optional[int]  = None,
    validated: Optional[bool] = None,
    source_id: Optional[str] = None,
    status: Optional[str] = None,
    page: int = 1,
    per_page: int = 50,
) -> dict:
    """
    Filtered, paginated list of SKOSInterMapping records.

    Returns: {data: list, meta: {total, page, per_page}}
    """
    from core.models import SKOSInterMapping

    q = db.query(SKOSInterMapping).filter(
        SKOSInterMapping.project_id == project_id
    )
    if phase is not None:
        q = q.filter(SKOSInterMapping.phase == phase)
    if validated is not None:
        q = q.filter(SKOSInterMapping.validated == validated)
    if source_id is not None:
        q = q.filter(SKOSInterMapping.source_id == source_id)
    if status is not None:
        q = q.filter(SKOSInterMapping.status == status)

    total   = q.count()
    records = q.order_by(SKOSInterMapping.source_label, SKOSInterMapping.confidence.desc()) \
               .offset((page - 1) * per_page).limit(per_page).all()

    return {
        "data": records,
        "meta": {"total": total, "page": page, "per_page": per_page},
    }


# ── Bulk arbitration ──────────────────────────────────────────────────────────

def bulk_arbitrate(
    db: Session,
    *,
    project_id: int,
    action: str,
    min_confidence: float = 0.0,
    max_confidence: float = 1.0,
    user_id: int,
) -> dict:
    """
    Bulk accept or reject unvalidated mappings within a confidence band.

    Typical usage:
      Accept all high-confidence:  action="accept", min_confidence=0.80
      Reject all low-confidence:   action="reject", max_confidence=0.50

    Returns: {affected_count: int}
    """
    from core.models import SKOSInterMapping

    if action not in ("accept", "reject"):
        raise ValueError("bulk_arbitrate action must be 'accept' or 'reject'")

    targets = (
        db.query(SKOSInterMapping)
        .filter(
            SKOSInterMapping.project_id == project_id,
            SKOSInterMapping.validated  == False,
            SKOSInterMapping.status     == "active",
            SKOSInterMapping.confidence >= min_confidence,
            SKOSInterMapping.confidence <= max_confidence,
        )
        .all()
    )

    now = utcnow()
    for m in targets:
        if action == "accept":
            m.validated    = True
            m.validated_by = user_id
            m.validated_at = now
        else:
            m.status = "rejected"
        m.discount_factor = compute_discount(m)

    db.commit()
    logger.info("bulk_arbitrate action=%s: %d records updated", action, len(targets))
    return {"affected_count": len(targets)}


# ── Spotlight candidates ──────────────────────────────────────────────────────

def get_spotlight_candidates(
    db: Session,
    *,
    project_id: int,
    min_signals: int = 2,
    max_discount: float = 0.70,
) -> list:
    """
    Return DCs eligible for Phase 2 Spotlight refinement.

    Criteria: best discount_factor < max_discount AND validated signal count >= min_signals.

    Returns list of dicts: {dc_id, dc_label, signal_count, best_discount, current_phase}
    """
    from core.models import SKOSInterMapping, Signal, DOMNode

    # DCs with at least one active mapping below discount threshold
    low_discount_dcs = (
        db.query(SKOSInterMapping.source_id)
        .filter(
            SKOSInterMapping.project_id    == project_id,
            SKOSInterMapping.discount_factor < max_discount,
            SKOSInterMapping.status         == "active",
        )
        .distinct()
        .all()
    )
    candidate_dc_ids = {row.source_id for row in low_discount_dcs}

    if not candidate_dc_ids:
        return []

    results = []
    for dc_id in candidate_dc_ids:
        sig_count = (
            db.query(func.count(Signal.id))
            .filter(
                Signal.project_id == project_id,
                Signal.dc_anchor_id == dc_id,
                Signal.status.in_(["validated", "reformulated"]),
            )
            .scalar()
        ) or 0

        if sig_count < min_signals:
            continue

        node  = db.query(DOMNode).filter(DOMNode.id == dc_id).first()
        label = node.label_en if node else dc_id

        best_discount = (
            db.query(func.max(SKOSInterMapping.discount_factor))
            .filter(
                SKOSInterMapping.project_id == project_id,
                SKOSInterMapping.source_id  == dc_id,
                SKOSInterMapping.status     == "active",
            )
            .scalar()
        ) or 0.5

        current_phase = (
            db.query(func.max(SKOSInterMapping.phase))
            .filter(
                SKOSInterMapping.project_id == project_id,
                SKOSInterMapping.source_id  == dc_id,
            )
            .scalar()
        ) or 1

        results.append({
            "dc_id":         dc_id,
            "dc_label":      label,
            "signal_count":  sig_count,
            "best_discount": round(float(best_discount), 3),
            "current_phase": current_phase,
        })

    results.sort(key=lambda x: x["best_discount"])
    return results
