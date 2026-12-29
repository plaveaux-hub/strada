"""
Data Citizenship discovery — find the people and teams named in a project's corpus.

Pipeline (runs in a background thread; the page polls ``get_job``):

  1. Recognition — every passage of every document of the project goes through the NER service
     (GLiNER / spaCy / patterns, see ner_service.py). Each mention keeps its passage and offsets.
     Recognition is local: no LLM call, no data leaves the machine.
  2. Qualification — only the passages where something was recognised are sent to the LLM, in
     batches sized for a local model, with the names detected in each passage. The LLM decides
     internal vs external, and proposes title, department and DOM data role. Without an LLM
     configured, the recognised people are returned unqualified (role "Other").
  3. Resolution — names identical once case, accents, civilities, punctuation and word order are
     neutralised are merged automatically. Probable duplicates (initial + surname, a name that
     contains another) are NOT merged: they are flagged for the analyst, because two different
     people can share a surname and an initial.

All LLM calls go through ``llm_call`` (P0 routing invariant).
"""

from __future__ import annotations
from core.errors import LLMBackendUnavailable
from core.timeutil import utcnow

import logging
import re
import threading
import unicodedata
import uuid
from typing import Optional

logger = logging.getLogger("strada.citizenship_discovery")

BATCH_CHARS = 6000          # fits an 8k-token local context with the prompt and the answer
MAX_BATCHES = 80            # safety net on very large corpora
MAX_PER_BATCH = 15
PERSONISH = {"person", "team", "function", "email"}

_PROMPT = """You read passages of internal documents of ONE organisation and list the people and teams they name.

## Data roles you may assign (pick the closest, else "Other")
{roles}

## Passages (each with the names an entity recogniser found in it — it may have missed some or be wrong)
---
{text}
---

## Task
For every person or team named in the passages, say whether it is internal to the organisation
(employee, internal team, executive, board member) or external (supplier, consultant, customer,
regulator, other company). Business executives are internal: they are accountable for the data of
their domain. Never invent a name; ignore recogniser hits that are not people or teams.
At most {max_items} entries.

Return ONLY a JSON array, no prose:
[{{"name": "...", "kind": "person|team", "internal": true, "job_title": "... or null",
   "department": "... or null", "data_role": "one of the roles above or Other",
   "quote": "short quote from the passage", "confidence": 0.0-1.0}}]
Return [] when nobody is named."""

# ── In-memory job registry (single-process deployment) ──────────────────────
_JOBS: dict[str, dict] = {}
_LOCK = threading.Lock()


def get_job(job_id: str) -> Optional[dict]:
    with _LOCK:
        job = _JOBS.get(job_id)
        return dict(job) if job else None


def _update(job_id: str, **kw) -> None:
    with _LOCK:
        if job_id in _JOBS:
            _JOBS[job_id].update(kw)


# ── 1. Recognition ───────────────────────────────────────────────────────────

def load_passages(db, project_id: int) -> list[dict]:
    from core.models import DocumentPassage, ProjectDocument
    rows = (
        db.query(DocumentPassage.id, DocumentPassage.content, DocumentPassage.section_title,
                 ProjectDocument.title, ProjectDocument.filename)
        .join(ProjectDocument, DocumentPassage.document_id == ProjectDocument.id)
        .filter(ProjectDocument.project_id == project_id)
        .order_by(ProjectDocument.id, DocumentPassage.id)
        .all()
    )
    return [{"id": pid, "text": (c or "").strip(), "section": s or "", "doc": t or f or "Document"}
            for pid, c, s, t, f in rows if (c or "").strip()]


def recognise(passages: list[dict], progress=None) -> list[dict]:
    """Attach the recognised mentions; keep the passages naming someone."""
    from packages.stakeholders.services.ner_service import detect_mentions, detect_language
    kept, lang_by_doc = [], {}
    for i, p in enumerate(passages, 1):
        lang = lang_by_doc.setdefault(p["doc"], detect_language(p["text"]))
        mentions = [m for m in detect_mentions(p["text"], lang) if m.kind in PERSONISH]
        if mentions:
            kept.append(dict(p, mentions=mentions))
        if progress and (i % 25 == 0 or i == len(passages)):
            progress(i)
    return kept


def make_batches(passages: list[dict], max_chars: int = BATCH_CHARS) -> list[str]:
    batches, cur = [], ""
    for p in passages:
        names = sorted({m.text for m in p.get("mentions", [])})
        head = f"[{p['doc']}" + (f" — {p['section']}" if p.get("section") else "") + "]"
        block = f"{head}\nDetected: {', '.join(names) or '—'}\n{p['text'][:max_chars]}\n\n"
        if cur and len(cur) + len(block) > max_chars:
            batches.append(cur)
            cur = ""
        cur += block
    if cur:
        batches.append(cur)
    return batches


# ── 2. Qualification ─────────────────────────────────────────────────────────

def _as_list(parsed) -> list[dict]:
    if isinstance(parsed, list):
        return [x for x in parsed if isinstance(x, dict)]
    if isinstance(parsed, dict):
        if "name" in parsed or "full_name" in parsed:
            return [parsed]
        for value in parsed.values():
            if isinstance(value, list):
                return [x for x in value if isinstance(x, dict)]
    return []


def _qualify(batch: str, roles: list[str], api_key: str) -> list[dict]:
    from core.pipeline._anthropic import llm_call
    from core.ai_json import safe_parse_ai_json
    prompt = _PROMPT.format(roles=", ".join(roles), text=batch, max_items=MAX_PER_BATCH)
    data = llm_call({"max_tokens": 2048, "messages": [{"role": "user", "content": prompt}]},
                    api_key=api_key, timeout=180.0)
    raw = ((data.get("content") or [{}])[0].get("text") or "").strip()
    return _as_list(safe_parse_ai_json(raw))


def _is_internal(v) -> bool:
    return not (v is False or str(v).strip().lower() in ("false", "no", "non", "external", "0"))


def unqualified(passages: list[dict]) -> list[dict]:
    """Recognised people when no LLM is configured: listed as they are, role 'Other'."""
    out = []
    for p in passages:
        for m in p["mentions"]:
            if m.kind == "person":
                q = p["text"][max(0, m.start - 60): m.end + 60].replace("\n", " ")
                out.append({"name": m.text, "kind": "person", "data_role": "Other", "quote": q, "confidence": 0.5,
                            "doc": p["doc"]})
    return out


# ── 3. Resolution ────────────────────────────────────────────────────────────

_CIV = re.compile(r"^(m|mme|mlle|mr|mrs|ms|dr|pr|me|sr|sra|herr|frau|dhr|mevr|monsieur|madame)\b\.?\s*", re.I)


def _plain(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower()


def name_tokens(name: str) -> list[str]:
    """'Mme Marie-Claire DE LA FONTAINE' → ['marie', 'claire', 'de', 'la', 'fontaine']; 'J.-B.' → ['j', 'b']."""
    s = _CIV.sub("", _plain(name).strip())
    return [t for t in re.split(r"[\s.\-'’,]+", s) if t]


def exact_key(name: str, kind: str) -> str:
    return kind + ":" + " ".join(sorted(name_tokens(name)))


def possible_duplicate(a: str, b: str) -> bool:
    """Same person written differently? (never merged automatically)

    - one name abbreviates the other: every token of the shorter name is either a token of the
      longer one or an initial of one of its tokens ('L. Bekkers' / 'Laurent Bekkers',
      'BEKKERS L.' / 'Laurent Bekkers', 'Javier Elorza' / 'Javier Elorza Ibarra');
    - two full first names that differ ('Sébastien Moreau' / 'Stéphane Moreau') are NOT flagged.
    """
    ta, tb = name_tokens(a), name_tokens(b)
    if not ta or not tb or ta == tb:
        return False
    short, long_ = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    pool = list(long_)
    full_shared = 0
    for t in short:
        if t in pool:
            pool.remove(t)
            full_shared += len(t) > 1
        elif len(t) == 1 and any(p.startswith(t) for p in pool):
            pool.remove(next(p for p in pool if p.startswith(t)))
        else:
            return False
    return full_shared >= 1           # at least a surname in common, not only initials


def resolve(items: list[dict]) -> list[dict]:
    merged: dict[str, dict] = {}
    for it in items:
        name = re.sub(r"\s+", " ", (it.get("name") or it.get("full_name") or "")).strip(" ,;:")
        if len(name) < 3 or not _is_internal(it.get("internal", True)):
            continue
        kind = "team" if (it.get("kind") or "person").lower() == "team" else "person"
        key = exact_key(name, kind)
        quote = (it.get("quote") or it.get("source_hint") or "")[:300]
        cur = merged.get(key)
        if cur is None:
            merged[key] = {"full_name": name, "kind": kind, "job_title": it.get("job_title") or None,
                           "department": it.get("department") or None, "data_role": it.get("data_role") or "Other",
                           "source_hint": quote, "confidence": _f(it.get("confidence"), 0.7), "mentions": 1,
                           "possible_duplicates": []}
            continue
        cur["mentions"] += 1
        for f in ("job_title", "department"):
            v = it.get(f)
            if v and (not cur[f] or len(str(v)) > len(str(cur[f]))):
                cur[f] = v
        if cur["data_role"] == "Other" and it.get("data_role") not in (None, "", "Other"):
            cur["data_role"] = it["data_role"]
        cur["confidence"] = max(cur["confidence"], _f(it.get("confidence"), 0))
    people = list(merged.values())
    for a in people:
        if a["kind"] != "person":
            continue
        for b in people:
            if b is not a and b["kind"] == "person" and possible_duplicate(a["full_name"], b["full_name"]):
                a["possible_duplicates"].append(b["full_name"])
        # the less complete spelling is proposed unticked; the analyst decides
        a["_default_unchecked"] = any(len(name_tokens(d)) > len(name_tokens(a["full_name"]))
                                      or (len(d) > len(a["full_name"]) and len(name_tokens(d)) == len(name_tokens(a["full_name"])))
                                      for d in a["possible_duplicates"])
    return sorted(people, key=lambda s: (s["kind"] != "person", -s["mentions"], s["full_name"]))


def _f(v, default: float) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


# ── Background run ───────────────────────────────────────────────────────────

def start_discovery(project_id: int, api_key: Optional[str], user_id: Optional[int]) -> dict:
    """Start the scan in a daemon thread; return the job descriptor."""
    from core.database import SessionLocal
    from core.models import get_data_roles_from_taxonomy
    from packages.stakeholders.services.ner_service import available_backends

    db = SessionLocal()
    try:
        roles = get_data_roles_from_taxonomy(db)
        passages = load_passages(db, project_id)
    finally:
        db.close()
    job_id = uuid.uuid4().hex
    job = {"job_id": job_id, "project_id": project_id, "status": "running", "phase": "recognition",
           "done": 0, "total": len(passages), "passages_read": len(passages), "passages_scanned": 0,
           "failed_batches": 0, "suggestions": [], "dom_roles": roles, "qualified": bool(api_key),
           "ner_backends": [k for k, v in available_backends().items() if v],
           "started_at": utcnow().isoformat(), "error": None}
    with _LOCK:
        _JOBS[job_id] = job

    def _run():
        try:
            kept = recognise(passages, progress=lambda i: _update(job_id, done=i))
            if not api_key:
                _update(job_id, passages_scanned=len(kept), suggestions=resolve(unqualified(kept)), status="done")
                return
            batches = make_batches(kept)[:MAX_BATCHES]
            _update(job_id, phase="qualification", done=0, total=len(batches), passages_scanned=len(kept))
            found, failed = [], 0
            for i, batch in enumerate(batches, 1):
                try:
                    found.extend(_qualify(batch, roles, api_key))
                except LLMBackendUnavailable:     # the next batches would be refused too: stop and say why
                    raise
                except Exception as exc:          # one bad batch never stops the scan
                    failed += 1
                    logger.warning("Citizenship discovery: batch %d/%d failed: %s", i, len(batches), exc)
                _update(job_id, done=i, failed_batches=failed, suggestions=resolve(found))
            ok = failed < len(batches) or not batches
            _update(job_id, status="done" if ok else "failed",
                    error=None if ok else "Every LLM call failed — check the model settings.")
            logger.info("Citizenship discovery project %d: %d passages, %d naming someone, %d batches (%d failed)",
                        project_id, len(passages), len(kept), len(batches), failed)
        except Exception as exc:
            logger.exception("Citizenship discovery failed for project %d", project_id)
            _update(job_id, status="failed", error=f"Discovery failed: {exc}")

    threading.Thread(target=_run, daemon=True, name=f"citizenship-discovery-{project_id}").start()
    return get_job(job_id)
