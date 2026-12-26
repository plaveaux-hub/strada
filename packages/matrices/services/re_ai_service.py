"""
re_ai_service — AI proposals about a Realization: DC links, effects, dates, slippage signals.

Principles (DOM-DL P1/P4, AI pipeline P1-P5):
  * The AI PROPOSES, an analyst ARBITRATES. Nothing is written to a link, an effect or a plan until a
    proposal is accepted; acceptance goes through the same services as manual entry
    (source = ai_proposal) and may carry the analyst's edits.
  * Every LLM call goes through ``llm_call()`` (core.pipeline._anthropic) — never a provider SDK.
  * Traceability: a proposal is kept only if its quote appears literally in the evidence it was
    drawn from; the LLM provenance (backend, model, prompt version) is recorded.
  * Confidence is capped by the evidence tier: the RE name alone caps at low, a written description
    at medium, document passages at high. The model cannot claim more than its evidence justifies.
  * Scheduling is NOT delegated to the AI: it only reads text and suggests; dates and tolerance
    arithmetic stay deterministic.
  * Cost is bounded: candidate lists are capped, one call per kind, nothing is generated twice for
    the same pending suggestion.
"""
from __future__ import annotations
from core.timeutil import utcnow

import json
import logging
import re
from typing import Optional

from sqlalchemy.orm import Session

from core.models import (
    DCRELink, DOMActivation, DOMNode, DocumentPassage, ProjectDocument, ProjectNode, REAIProposal, RE_AI_KINDS, RE_ACTOR_ROLES, RealizationActor, RE_EFFECT_DIMENSIONS, RE_EFFECT_LEVELS,
    DC_RE_ACTION_TYPES, DC_RE_CRITICALITY_TYPES, DC_RE_OWNERSHIP_TYPES, DC_RE_RELIANCE_TYPES,
)
from . import dc_re_link_service, re_actor_service, re_effect_service, re_plan_service
from core.ai_json import JSON_INVALID, safe_json_field

logger = logging.getLogger("strada.re_ai")

PROMPT_VERSION = "re-plan-v1"
MAX_CANDIDATES = 150
MAX_EVIDENCE_CHARS = 6000
TIER_CAP = {"name_only": "low", "description": "medium", "documents": "high"}
_RANK = {"low": 0, "medium": 1, "high": 2}

_SYSTEM = (
    "You assist a Chief Data Officer with a data-capability transformation portfolio. You read the text of a "
    "Realization (a change programme or project) and PROPOSE structured facts. You never decide. "
    "Rules: use only the evidence given; every item MUST include a short 'quote' copied literally from the evidence; "
    "if the evidence does not support an item, omit it; never invent dates, amounts or capabilities. "
    "Answer with one JSON object and nothing else."
)

_SCHEMAS = {
    "links": (
        "Propose links between this Realization and Data Capabilities from the candidate list. "
        'Return {"items":[{"dc_node_id":"<id from candidates>","reliance":"required|helpful|null",'
        '"criticality":"critical_path|standard|null","dc_action":"creation|rescoping|evolution|decommission|null",'
        '"ownership":"data_office|shared|null","rationale":"...","quote":"...","confidence":"low|medium|high"}]}. '
        "reliance = what the RE needs from the DC as it is today; dc_action = what the RE does to the DC; "
        "criticality only with reliance=required. Each item needs at least one of reliance, dc_action, ownership."
    ),
    "effects": (
        "Propose the effects this Realization has on capabilities, on the PPSD dimensions. "
        'Return {"items":[{"dom_node_id":"<id from candidates>","dimension":"people|process|system|data",'
        '"to_level":"absent|basic|on_par|leading","when":"<label at the plan grain or null>","rationale":"...",'
        '"quote":"...","confidence":"low|medium|high"}]}. Choose the level (L1, L2 or L3) the evidence actually supports.'
    ),
    "dates": (
        "Extract the planned start and end of this Realization if the evidence states them. "
        'Return {"items":[{"grain":"month|quarter|year|strategic","start":"<label>","end":"<label>",'
        '"rationale":"...","quote":"...","confidence":"low|medium|high"}]} with labels like 2026-03, 2026-Q3, 2026, SP1.'
    ),
    "actors": (
        "Identify the NAMED PEOPLE who carry this Realization, from the evidence only. "
        'Return {"items":[{"full_name":"<person as written>","role":"project_manager|architect|business_owner|sponsor",'
        '"job_title":"<as written or null>","rationale":"...","quote":"...","confidence":"low|medium|high"}]}. '
        "Only a person explicitly attributed to THIS Realization in the evidence; never a team, a department or an "
        "unnamed role; never guess a role the text does not state."
    ),
    "slippage": (
        "Does the evidence (a recent status text) say that this Realization will finish later or earlier than planned? "
        'Return {"items":[{"new_end":"<label at the plan grain>","rationale":"...","quote":"...",'
        '"confidence":"low|medium|high"}]} or {"items":[]} when nothing is stated.'
    ),
}


# ── LLM access (single seam: tests replace this) ─────────────────────────────

def _call_llm(system: str, prompt: str, db: Session, max_tokens: int = 1500) -> str:
    from core.api_helpers import get_api_key
    from core.pipeline._anthropic import BACKEND_ANTHROPIC, _get_backend_config, active_model, llm_call
    cfg = _get_backend_config(db)
    api_key = get_api_key(db)
    if cfg.get("backend") == BACKEND_ANTHROPIC and not api_key:
        raise ValueError("No LLM configured: set an Anthropic key or a local Ollama backend.")
    payload = {"model": active_model(), "max_tokens": max_tokens, "system": system,
               "messages": [{"role": "user", "content": prompt}]}
    resp = llm_call(payload, api_key=api_key, db=db)
    return (resp.get("content") or [{}])[0].get("text", "")


def _provenance(db: Session) -> tuple:
    from core.pipeline._anthropic import _get_backend_config, active_model
    cfg = _get_backend_config(db)
    name = cfg.get("backend", "anthropic")
    return name, active_model(cfg)


def _parse_json(raw: str) -> dict:
    raw = (raw or "").strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    data = safe_json_field(raw, default=JSON_INVALID)
    if data is JSON_INVALID:
        m = re.search(r"\{.*\}", raw, re.S)
        data = safe_json_field(m.group(0), default={}) if m else {}
    return data if isinstance(data, dict) else {}


# ── evidence ─────────────────────────────────────────────────────────────────

def _norm(t: str) -> str:
    return re.sub(r"\s+", " ", (t or "").strip()).lower()


def gather_evidence(db: Session, *, project_id: int, node: ProjectNode, passage_ids: Optional[list] = None,
                    evidence_text: str = "") -> dict:
    """The text the AI may rely on, and its tier. Returns {text, tier, passage_ids}."""
    parts = [f"Realization: {node.name}"]
    tier = "name_only"
    if (node.description or "").strip():
        parts.append(f"Description: {node.description.strip()}")
        tier = "description" if len(node.description.strip()) >= 80 else tier
    if (node.roadmap_notes or "").strip():
        parts.append(f"Roadmap notes: {node.roadmap_notes.strip()}")
    used = []
    if passage_ids:
        rows = (db.query(DocumentPassage).join(ProjectDocument, DocumentPassage.document_id == ProjectDocument.id)
                .filter(DocumentPassage.id.in_([int(i) for i in passage_ids]), ProjectDocument.project_id == project_id).all())
        for p in rows:
            parts.append(f"[Passage {p.id}] {p.content}")
            used.append(p.id)
        if rows:
            tier = "documents"
    if (evidence_text or "").strip():
        parts.append(f"[Analyst-supplied text] {evidence_text.strip()}")
        tier = "documents" if len(evidence_text.strip()) >= 80 else tier
    text = "\n".join(parts)[:MAX_EVIDENCE_CHARS]
    return {"text": text, "tier": tier, "passage_ids": used}


def passages_mentioning(db: Session, *, project_id: int, node: ProjectNode, limit: int = 8) -> list:
    """Ids of document passages that name the Realization (case-insensitive), most relevant evidence for actors."""
    name = (node.name or "").strip()
    if len(name) < 4:
        return []
    like = "%" + name.replace("%", "").replace("_", r"\_") + "%"
    rows = (db.query(DocumentPassage.id).join(ProjectDocument, DocumentPassage.document_id == ProjectDocument.id)
            .filter(ProjectDocument.project_id == project_id, DocumentPassage.content.ilike(like, escape="\\"))
            .order_by(DocumentPassage.id).limit(limit).all())
    return [r[0] for r in rows]


def _candidates(db: Session, project_id: int) -> list:
    """Active capabilities (and their L1 macro processes) the AI may point at — capped for cost."""
    act = [a.dom_node_id for a in db.query(DOMActivation).filter(DOMActivation.project_id == project_id,
                                                                  DOMActivation.active == True)]  # noqa: E712
    nodes = db.query(DOMNode).filter(DOMNode.id.in_(act)).order_by(DOMNode.sort_order, DOMNode.id).all() if act else []
    macros = db.query(DOMNode).filter(DOMNode.level == "macro_process").order_by(DOMNode.sort_order).all()
    return [{"id": n.id, "label": n.label_en, "level": n.level} for n in (macros + nodes)][:MAX_CANDIDATES]


# ── validation of what the model returned ────────────────────────────────────

def _cap(conf, tier: str) -> str:
    conf = conf if conf in _RANK else "low"
    cap = TIER_CAP[tier]
    return conf if _RANK[conf] <= _RANK[cap] else cap


def _validate(kind: str, item: dict, *, cand_ids: set, plan, strategic) -> Optional[dict]:
    """Return the clean payload or None. Deterministic: the model is not trusted on shape."""
    def enum(v, allowed):
        return v if v in allowed else None
    if kind == "links":
        if item.get("dc_node_id") not in cand_ids:
            return None
        p = {"dc_node_id": item["dc_node_id"], "reliance": enum(item.get("reliance"), DC_RE_RELIANCE_TYPES),
             "criticality": enum(item.get("criticality"), DC_RE_CRITICALITY_TYPES),
             "dc_action": enum(item.get("dc_action"), DC_RE_ACTION_TYPES),
             "ownership": enum(item.get("ownership"), DC_RE_OWNERSHIP_TYPES)}
        if not (p["reliance"] or p["dc_action"] or p["ownership"]):
            return None
        if p["reliance"] != "required":
            p["criticality"] = None
        return p
    if kind == "effects":
        if item.get("dom_node_id") not in cand_ids or item.get("dimension") not in RE_EFFECT_DIMENSIONS \
                or item.get("to_level") not in RE_EFFECT_LEVELS:
            return None
        when = item.get("when") or None
        if when:
            if plan is None or not plan.grain:
                when = None
            else:
                try:
                    re_plan_service.parse_period(when, plan.grain, end=True, strategic=strategic)
                except ValueError:
                    when = None
        return {"dom_node_id": item["dom_node_id"], "dimension": item["dimension"], "to_level": item["to_level"],
                "when": when}
    if kind == "dates":
        grain = item.get("grain")
        try:
            a = re_plan_service.parse_period(item.get("start"), grain, end=False, strategic=strategic)
            b = re_plan_service.parse_period(item.get("end"), grain, end=True, strategic=strategic)
        except (ValueError, TypeError):
            return None
        return {"grain": grain, "start": item["start"], "end": item["end"]} if b >= a else None
    if kind == "slippage":
        if plan is None or not plan.grain or plan.lifecycle in ("cancelled", "effect_verified"):
            return None
        try:
            new_end = re_plan_service.parse_period(item.get("new_end"), plan.grain, end=True, strategic=strategic)
        except (ValueError, TypeError):
            return None
        return {"new_end": item["new_end"], "new_end_date": new_end.isoformat(),
                "current_forecast_end": plan.forecast_end.isoformat() if plan.forecast_end else None}
    return None




def _validate_actor(db: Session, project_id: int, item: dict) -> Optional[dict]:
    name = (item.get("full_name") or "").strip()
    role = item.get("role")
    if len(name) < 3 or role not in RE_ACTOR_ROLES or len(name.split()) > 6:
        return None
    if re_actor_service._NOT_A_PERSON.search(name) or not name[0].isupper():   # a team or a department is not a person
        return None
    sk = re_actor_service.match_stakeholder(db, project_id, name)
    if sk is None:
        from core import ner                       # F-08: a local NER model, when installed, can veto
        if ner.is_person(name, item.get("quote") or "") is False:
            return None
    title = (item.get("job_title") or "").strip() or None
    return {"full_name": sk.full_name if sk else name, "role": role, "stakeholder_id": sk.id if sk else None,
            "job_title": (sk.job_title if sk and sk.job_title else title)}


def _key(kind: str, payload: dict) -> str:
    if kind == "actors":
        who = payload["stakeholder_id"] if payload.get("stakeholder_id") else _norm(payload["full_name"])
        return f"{payload['role']}|{who}"
    if kind == "links":
        return f"{payload['dc_node_id']}"
    if kind == "effects":
        return f"{payload['dom_node_id']}|{payload['dimension']}"
    return kind


# ── generation ───────────────────────────────────────────────────────────────

def propose(db: Session, *, project_id: int, re_node_id: int, kinds: Optional[list] = None,
            passage_ids: Optional[list] = None, evidence_text: str = "", user_id: Optional[int] = None) -> dict:
    """Ask the LLM, validate, store pending proposals. Returns the created rows and what was dropped."""
    node = db.get(ProjectNode, re_node_id)
    if node is None or node.project_id != project_id or node.level != "realization":
        raise ValueError("Realization not found in this project.")
    kinds = list(kinds or [k for k in RE_AI_KINDS if k != "actors"])
    bad = [k for k in kinds if k not in RE_AI_KINDS]
    if bad:
        raise ValueError(f"Unknown proposal kind(s): {bad}. Allowed: {RE_AI_KINDS}")
    if "slippage" in kinds and not (passage_ids or (evidence_text or "").strip()):
        raise ValueError("A slippage signal needs a recent status text or passage to read.")

    plan = re_plan_service.get_plan(db, project_id=project_id, re_node_id=re_node_id)
    strategic = re_plan_service.get_strategic_period(db)
    ev = gather_evidence(db, project_id=project_id, node=node, passage_ids=passage_ids, evidence_text=evidence_text)
    evidence_norm = _norm(ev["text"])
    candidates = _candidates(db, project_id)
    cand_ids = {c["id"] for c in candidates}
    backend, model = _provenance(db)

    pending = {(p.kind, _key(p.kind, safe_json_field(p.payload, default={}))) for p in
               db.query(REAIProposal).filter(REAIProposal.project_id == project_id, REAIProposal.re_node_id == re_node_id,
                                             REAIProposal.status == "pending")}
    existing_links = {(l.dc_node_id) for l in db.query(DCRELink).filter(DCRELink.project_id == project_id, DCRELink.dc_node_id.isnot(None),
                                                                         DCRELink.re_node_id == re_node_id)}
    created, dropped = [], {"unverifiable_quote": 0, "invalid": 0, "duplicate": 0}
    last_tier = ev["tier"]
    for kind in kinds:
        ev_k, evn_k = ev, evidence_norm
        if kind == "actors" and not passage_ids:
            found = passages_mentioning(db, project_id=project_id, node=node)
            if found:
                ev_k = gather_evidence(db, project_id=project_id, node=node, passage_ids=found,
                                       evidence_text=evidence_text)
                evn_k = _norm(ev_k["text"])
        last_tier = ev_k["tier"]
        prompt = [f"Task: {_SCHEMAS[kind]}", "", "EVIDENCE:", ev_k["text"]]
        if kind in ("links", "effects"):
            prompt += ["", "CANDIDATES (id | level | label):"] + [f"{c['id']} | {c['level']} | {c['label']}" for c in candidates]
        if kind in ("effects", "slippage", "dates") and plan is not None and plan.grain:
            prompt += ["", f"Plan grain: {plan.grain} (labels must follow it)."]
        data = _parse_json(_call_llm(_SYSTEM, "\n".join(prompt), db))
        for item in (data.get("items") or [])[:10]:
            if not isinstance(item, dict):
                dropped["invalid"] += 1
                continue
            if kind == "actors":
                payload = _validate_actor(db, project_id, item)
            else:
                payload = _validate(kind, item, cand_ids=cand_ids, plan=plan, strategic=strategic)
            if payload is None:
                dropped["invalid"] += 1
                continue
            quote = (item.get("quote") or "").strip()
            if len(_norm(quote)) < 8 or _norm(quote) not in evn_k:
                dropped["unverifiable_quote"] += 1
                continue
            key = (kind, _key(kind, payload))
            held = kind == "actors" and payload["stakeholder_id"] is not None and db.query(RealizationActor).filter(
                RealizationActor.re_node_id == re_node_id, RealizationActor.role == payload["role"],
                RealizationActor.stakeholder_id == payload["stakeholder_id"]).first() is not None
            if key in pending or held or (kind == "links" and payload["dc_node_id"] in existing_links):
                dropped["duplicate"] += 1
                continue
            row = REAIProposal(project_id=project_id, re_node_id=re_node_id, kind=kind, payload=json.dumps(payload),
                               rationale=(item.get("rationale") or "")[:1000], quote=quote[:1000],
                               evidence_ref=json.dumps({"tier": ev_k["tier"], "passage_ids": ev_k["passage_ids"]}),
                               confidence=_cap(item.get("confidence"), ev_k["tier"]), status="pending",
                               llm_backend=backend, llm_model=model, prompt_version=PROMPT_VERSION, created_by=user_id)
            db.add(row)
            pending.add(key)
            created.append(row)
    db.commit()
    return {"created": [serialize(r) for r in created], "dropped": dropped, "evidence_tier": last_tier}


# ── decisions ────────────────────────────────────────────────────────────────

def serialize(p: REAIProposal) -> dict:
    return {"id": p.id, "re_node_id": p.re_node_id, "kind": p.kind, "payload": safe_json_field(p.payload, default={}),
            "rationale": p.rationale, "quote": p.quote, "confidence": p.confidence,
            "evidence": safe_json_field(p.evidence_ref, default={}) if p.evidence_ref else None, "status": p.status,
            "edited": bool(p.edited), "decision_note": p.decision_note,
            "decided_at": p.decided_at.isoformat() if p.decided_at else None,
            "llm": {"backend": p.llm_backend, "model": p.llm_model, "prompt_version": p.prompt_version}}


def list_proposals(db: Session, *, project_id: int, re_node_id: Optional[int] = None, status: Optional[str] = None) -> list:
    q = db.query(REAIProposal).filter(REAIProposal.project_id == project_id)
    if re_node_id:
        q = q.filter(REAIProposal.re_node_id == re_node_id)
    if status:
        q = q.filter(REAIProposal.status == status)
    return [serialize(p) for p in q.order_by(REAIProposal.id)]


def accept(db: Session, *, project_id: int, proposal_id: int, user_id: Optional[int], edits: Optional[dict] = None,
           note: Optional[str] = None) -> REAIProposal:
    """Apply a proposal through the manual-entry services. ``edits`` overrides payload fields."""
    p = db.get(REAIProposal, proposal_id)
    if p is None or p.project_id != project_id:
        raise ValueError("Proposal not found.")
    if p.status != "pending":
        raise ValueError(f"This proposal is already {p.status}.")
    payload = safe_json_field(p.payload, default={})
    edited = False
    for k, v in (edits or {}).items():
        if k in payload and payload[k] != v:
            payload[k] = v
            edited = True
    reason = (f"IDF matrix proposal #{p.id}" if p.llm_backend == "rules" else f"AI proposal #{p.id}") + (" (edited)" if edited else "")
    if p.kind == "links":
        link = dc_re_link_service.upsert_link(
            db, project_id=project_id, dc_node_id=payload["dc_node_id"], re_node_id=p.re_node_id,
            reliance=payload.get("reliance"), criticality=payload.get("criticality"),
            dc_action=payload.get("dc_action"), ownership=payload.get("ownership"),
            notes=f"{reason}: {p.rationale or ''}"[:500], user_id=user_id,
            **({"required_level": payload["required_level"]} if "required_level" in payload else {}))
        applied = {"dc_re_link_id": link.id}
    elif p.kind == "effects":
        row = re_effect_service.set_effect(
            db, project_id=project_id, re_node_id=p.re_node_id, dom_node_id=payload["dom_node_id"],
            dimension=payload["dimension"], to_level=payload["to_level"], when=payload.get("when"),
            source="ai_proposal", reason=reason, user_id=user_id)
        applied = {"re_effect_id": row.id}
    elif p.kind == "actors":
        sid = payload.get("stakeholder_id")
        if sid is None:
            sk = re_actor_service.create_stakeholder(
                db, project_id, full_name=payload["full_name"], job_title=payload.get("job_title"),
                source="ai", confidence={"low": 0.4, "medium": 0.65, "high": 0.85}.get(p.confidence, 0.4), user_id=user_id)
            sid = sk.id
        actor = re_actor_service.add_actor(db, project_id, p.re_node_id, payload["role"], stakeholder_id=sid,
                                           source="ai_proposal", created_by=user_id)
        applied = {"re_actor_id": actor.id, "stakeholder_id": sid}
    elif p.kind == "dates":
        plan = re_plan_service.upsert_plan(db, project_id=project_id, re_node_id=p.re_node_id, user_id=user_id,
                                           source="ai_proposal", reason=reason, grain=payload["grain"],
                                           start=payload["start"], end=payload["end"])
        applied = {"re_plan_id": plan.id}
    else:   # slippage: moves the FORECAST end only; the baseline is never touched
        plan = re_plan_service.get_plan(db, project_id=project_id, re_node_id=p.re_node_id)
        if plan is None or plan.approved_at is None:
            raise ValueError("A slippage signal applies to an approved realization (it moves the forecast).")
        plan = re_plan_service.upsert_plan(db, project_id=project_id, re_node_id=p.re_node_id, user_id=user_id,
                                           source="ai_proposal", reason=reason, end=payload["new_end"])
        applied = {"re_plan_id": plan.id}
    p.status, p.edited = "accepted", edited
    p.payload = json.dumps(payload)
    p.decided_by, p.decided_at, p.decision_note = user_id, utcnow(), (note or None)
    p.applied_ref = json.dumps(applied)
    db.commit()
    return p


def reject(db: Session, *, project_id: int, proposal_id: int, user_id: Optional[int], note: Optional[str] = None) -> REAIProposal:
    p = db.get(REAIProposal, proposal_id)
    if p is None or p.project_id != project_id:
        raise ValueError("Proposal not found.")
    if p.status != "pending":
        raise ValueError(f"This proposal is already {p.status}.")
    p.status, p.decided_by, p.decided_at, p.decision_note = "rejected", user_id, utcnow(), (note or None)
    db.commit()
    return p


def stats(db: Session, *, project_id: int) -> dict:
    """Acceptance rate per kind and per confidence — measured before any wider use of the proposals."""
    out = {"by_kind": {}, "by_confidence": {}, "total": {"pending": 0, "accepted": 0, "rejected": 0}}
    for p in db.query(REAIProposal).filter(REAIProposal.project_id == project_id):
        out["total"][p.status] += 1
        for bucket, key in ((out["by_kind"], p.kind), (out["by_confidence"], p.confidence)):
            b = bucket.setdefault(key, {"pending": 0, "accepted": 0, "rejected": 0, "edited": 0})
            b[p.status] += 1
            if p.status == "accepted" and p.edited:
                b["edited"] += 1
    for bucket in (out["by_kind"], out["by_confidence"]):
        for b in bucket.values():
            decided = b["accepted"] + b["rejected"]
            b["acceptance_rate"] = round(b["accepted"] / decided, 3) if decided else None
    d = out["total"]["accepted"] + out["total"]["rejected"]
    out["acceptance_rate"] = round(out["total"]["accepted"] / d, 3) if d else None
    return out
