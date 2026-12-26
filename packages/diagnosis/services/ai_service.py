"""
ai_service — X-7: the three AI uses of the expert diagnosis (SPEC §10). Proposals only, never verdicts.

1. Evidence search for an open hypothesis: does the corpus support or contradict "capability X is
   typically weak / solid here"? A proposal needs a literal quote found in one of the passages given.
2. Pattern suggestion: which patterns of the project catalogue the corpus describes. Same quote rule.
3. Narrative of the diagnosis for the ExCom, drafted from the computed findings, waves and risks only.
   It quotes their ids ([F12], [W2], [R3]) and adds no fact; ids that do not exist are reported.

Every call goes through llm_call() (core.pipeline._anthropic), so an on-premise backend keeps the corpus
on-premise. Provenance (backend, model, prompt version, passages) is stored with every suggestion.
Confidence is capped by the evidence: one passage → low, two or more distinct documents → medium; never high.
The AI never sets a level, a verdict, a probability, an impact, a wave or a date.
"""
from __future__ import annotations

import json
import re
from typing import Optional

from sqlalchemy.orm import Session

from core.models import (
    DiagAISuggestion, DiagHypothesis, DiagPattern, DiagRisk, DocumentPassage, DOMNode,
    ProjectDocument,
)
from packages.diagnosis.services import diagnosis_service as dsv
from core.ai_json import JSON_INVALID, safe_json_field

PROMPT_VERSION = "diag-ai-1"
MAX_PASSAGES = 8
MAX_CHARS = 6000
_RANK = {"low": 0, "medium": 1, "high": 2}

_SYSTEM = ("You assist a Chief Data Officer. You only use the text you are given. You answer with JSON only. "
           "Every claim carries a literal quote copied character for character from one passage. "
           "If the text does not say it, return no item.")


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


def _provenance(db: Session, **extra) -> str:
    from core.pipeline._anthropic import _get_backend_config, active_model
    cfg = _get_backend_config(db)
    name = cfg.get("backend", "anthropic")
    model = active_model(cfg)
    return json.dumps({"backend": name, "model": model, "prompt_version": PROMPT_VERSION, **extra})


def _parse(raw: str) -> dict:
    raw = (raw or "").strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    data = safe_json_field(raw, default=JSON_INVALID)
    if data is JSON_INVALID:
        m = re.search(r"\{.*\}", raw, re.S)
        data = safe_json_field(m.group(0), default={}) if m else {}
    return data if isinstance(data, dict) else {}


def _norm(t: str) -> str:
    return re.sub(r"\s+", " ", (t or "").strip()).lower()


# ── evidence ─────────────────────────────────────────────────────────────────

def _passages(db: Session, project_id: int, terms: list, limit: int = MAX_PASSAGES) -> list:
    """Passages of the project's documents that name one of the terms (case-insensitive)."""
    out, seen = [], set()
    for term in terms:
        term = (term or "").strip()
        if len(term) < 4:
            continue
        like = "%" + term.replace("%", "").replace("_", r"\_") + "%"
        rows = (db.query(DocumentPassage, ProjectDocument)
                .join(ProjectDocument, DocumentPassage.document_id == ProjectDocument.id)
                .filter(ProjectDocument.project_id == project_id, DocumentPassage.content.ilike(like, escape="\\"))
                .order_by(DocumentPassage.id).limit(limit).all())
        for p, d in rows:
            if p.id not in seen:
                seen.add(p.id)
                out.append((p, d))
        if len(out) >= limit:
            break
    return out[:limit]


def _render(passages: list) -> str:
    text, used = [], 0
    for p, d in passages:
        chunk = f"[P{p.id}] ({d.title or d.filename}) {p.content}"
        if used + len(chunk) > MAX_CHARS:
            break
        text.append(chunk)
        used += len(chunk)
    return "\n".join(text)


def _find_quote(quote: str, passages: list):
    q = _norm(quote)
    if len(q) < 12:
        return None
    for p, d in passages:
        if q in _norm(p.content):
            return p, d
    return None


def _cap(conf: Optional[str], docs: int) -> str:
    conf = conf if conf in _RANK else "low"
    cap = "medium" if docs >= 2 else "low"
    return conf if _RANK[conf] <= _RANK[cap] else cap


# ── 1. evidence for a hypothesis ─────────────────────────────────────────────

def evidence_for(db: Session, project_id: int, hypothesis_id: int, *, user_id=None) -> list:
    h = db.get(DiagHypothesis, hypothesis_id)
    if h is None or h.project_id != project_id:
        raise LookupError("Hypothesis not found")
    node = db.get(DOMNode, h.dc_anchor_id)
    label = node.label_en if node else h.dc_anchor_id
    terms = [label] + [w for w in re.split(r"[&,/]| and ", label) if len(w.strip()) >= 5]
    ps = _passages(db, project_id, terms)
    if not ps:
        raise ValueError(f"No passage of the corpus names “{label}”: nothing to search.")
    prompt = (f"Hypothesis: the capability “{label}” is typically {h.expected} in this organisation.\n"
              "Which passages support it or contradict it? Return "
              '{"items":[{"stance":"supports|contradicts","quote":"<literal excerpt>","rationale":"...",'
              '"confidence":"low|medium|high"}]}.\n\n' + _render(ps))
    data = _parse(_call_llm(_SYSTEM, prompt, db))
    docs = len({d.id for _p, d in ps})
    out = []
    for it in (data.get("items") or [])[:6]:
        if not isinstance(it, dict) or it.get("stance") not in ("supports", "contradicts"):
            continue
        hit = _find_quote(it.get("quote", ""), ps)
        if hit is None:
            continue                                   # no literal quote, no proposal
        p, d = hit
        s = DiagAISuggestion(project_id=project_id, kind="hypothesis_evidence", hypothesis_id=h.id,
                             stance=it["stance"], content=str(it.get("rationale") or "")[:2000],
                             quote=it["quote"][:2000], document_id=d.id, passage_id=p.id,
                             confidence=_cap(it.get("confidence"), docs),
                             provenance=_provenance(db, passages=[x.id for x, _ in ps]), created_by=user_id)
        db.add(s)
        out.append(s)
    db.commit()
    return out


# ── 2. pattern suggestion ────────────────────────────────────────────────────

def suggest_patterns(db: Session, project_id: int, *, user_id=None) -> list:
    pats = db.query(DiagPattern).filter(DiagPattern.project_id == project_id,
                                        DiagPattern.archived == False).all()  # noqa: E712
    if not pats:
        raise ValueError("The pattern catalogue is empty: add the patterns the Data Office recognises first.")
    terms = [p.name for p in pats] + [w for p in pats for w in re.split(r"\W+", p.name or "") if len(w) >= 5]
    ps = _passages(db, project_id, terms)
    if not ps:
        raise ValueError("No passage of the corpus names a pattern of the catalogue.")
    cat = "\n".join(f"- id {p.id}: {p.name} ({p.kind})" for p in pats)
    prompt = ("Patterns of the catalogue:\n" + cat + "\n\nWhich of these patterns do the passages describe? Return "
              '{"items":[{"pattern_id":<id>,"quote":"<literal excerpt>","rationale":"...","confidence":"low|medium|high"}]}.'
              "\n\n" + _render(ps))
    data = _parse(_call_llm(_SYSTEM, prompt, db))
    ids = {p.id for p in pats}
    docs = len({d.id for _p, d in ps})
    out = []
    for it in (data.get("items") or [])[:10]:
        if not isinstance(it, dict):
            continue
        try:
            pid = int(it.get("pattern_id"))
        except (TypeError, ValueError):
            continue
        hit = _find_quote(it.get("quote", ""), ps)
        if pid not in ids or hit is None:
            continue
        p, d = hit
        s = DiagAISuggestion(project_id=project_id, kind="pattern", pattern_id=pid, stance="suggests",
                             content=str(it.get("rationale") or "")[:2000], quote=it["quote"][:2000],
                             document_id=d.id, passage_id=p.id, confidence=_cap(it.get("confidence"), docs),
                             provenance=_provenance(db, passages=[x.id for x, _ in ps]), created_by=user_id)
        db.add(s)
        out.append(s)
    db.commit()
    return out


# ── 3. ExCom narrative ───────────────────────────────────────────────────────

def narrative(db: Session, project_id: int, *, user_id=None) -> DiagAISuggestion:
    from packages.diagnosis.services import risk_service as rk
    from packages.diagnosis.services import sequence_service as seq
    run = dsv.latest_run(db, project_id)
    if run is None:
        raise ValueError("Run the diagnosis first.")
    facts, known = [], set()
    for f in dsv.findings(db, run.id):
        if f.status == "open":
            known.add(f"F{f.id}")
            facts.append(f"[F{f.id}] {f.rule_id} {f.severity}: {f.message}")
    s = seq.latest(db, project_id)
    for w in (seq.waves(db, s.id) if s else []):
        known.add(f"W{w['number']}")
        facts.append(f"[W{w['number']}] " + "; ".join(f"{i['label']} {i['from']}→{i['to']}" for i in w["increments"]))
    for r in db.query(DiagRisk).filter(DiagRisk.project_id == project_id, DiagRisk.status == "open"):
        P, I, score = rk.effective(r)
        known.add(f"R{r.id}")
        facts.append(f"[R{r.id}] score {score} (P{P} × I{I}): {r.statement}")
    if not facts:
        raise ValueError("Nothing to narrate: no open finding, wave or risk.")
    prompt = ("Write a short narrative (at most 250 words) of this diagnosis for an Executive Committee. "
              "Use only the facts below. Cite the id in brackets after every statement, e.g. [F12]. "
              "Add no fact, no number and no date that is not below. "
              'Return {"text":"..."}.\n\n' + "\n".join(facts)[:MAX_CHARS])
    data = _parse(_call_llm(_SYSTEM, prompt, db, max_tokens=900))
    text = str(data.get("text") or "").strip()
    if not text:
        raise ValueError("The model returned no narrative.")
    cited = set(re.findall(r"\[([FWR]\d+)\]", text))
    unknown = sorted(cited - known)
    sug = DiagAISuggestion(project_id=project_id, kind="narrative", content=text[:8000],
                           confidence="low" if unknown or not cited else "medium",
                           provenance=_provenance(db, run_id=run.id, cited=sorted(cited), unknown_ids=unknown),
                           created_by=user_id)
    db.add(sug)
    db.commit()
    return sug


# ── arbitration ──────────────────────────────────────────────────────────────

def suggestions(db: Session, project_id: int, kind: Optional[str] = None) -> list:
    q = db.query(DiagAISuggestion).filter(DiagAISuggestion.project_id == project_id)
    if kind:
        q = q.filter(DiagAISuggestion.kind == kind)
    return q.order_by(DiagAISuggestion.id.desc()).all()


def set_status(db: Session, project_id: int, suggestion_id: int, status: str) -> DiagAISuggestion:
    """The analyst marks a proposal used or ignored. Using it changes nothing by itself: the verdict, the
    selection or the text stays the analyst's act on its own page."""
    s = db.get(DiagAISuggestion, suggestion_id)
    if s is None or s.project_id != project_id:
        raise LookupError("Suggestion not found")
    if status not in ("open", "used", "ignored"):
        raise ValueError("Unknown status.")
    s.status = status
    db.commit()
    return s
