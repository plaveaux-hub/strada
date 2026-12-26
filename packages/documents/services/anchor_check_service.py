"""
Anchor check (V75-4, SPEC-native-dc-review §7): does the nature and intent of a signal match its DC anchor?

The match is never judged on names. The signal (name, description, excerpt, component) is compared with the S1-S15
specification sections of every specified DOM capability (``dom_sections`` / ``dom_section_items``): the sections
that carry a DC's nature and intent (S1 Definition, S3 Key Aspects, S4 Strategic Objectives, S7 Scope & Boundaries,
S10 Activities, S12 Primary Deliverables) and those of the component the signal affects (S8, S9, S13 for People,
S11 for System...). Decision of the author (13 December 2026, bench ``tools/anchor_check_bench.py``):

- **Data / Process / System signals** — section retrieval with the active embedding model (BM25 when the model is
  not loaded; the review says so). When the current anchor ranks first, it is confirmed without an LLM call. Else
  the configured LLM (through ``llm_call``) judges the top candidates and the anchor on S1 and S7; when its choice
  differs from the anchor, the signal is flagged "anchor to check" with the better-fitting candidates and a
  one-line reason quoting the section. An id outside the candidates counts as no proposal.
- **People signals** — the LLM does not choose (it rationalises a DC for workforce signals that name no work: staff
  retention taken for data retention). The anchor is confirmed when the text names one of its S8 / S9 / S13 roles,
  its label or a word pair specific to its S10 Activities. Otherwise a role few DCs share, another DC's label, or a
  team that owns a native points to those DCs ("anchor to check"); with none of these the signal is flagged "DC to
  identify".

Nothing is re-anchored automatically (R4): the analyst re-anchors the signal or keeps its anchor. Anchors whose
specification is missing fall back to their definition; the reason says so. Each run checks the proposed signals of
that run; the number of LLM calls per run is capped (P5, cost is controlled).

For a proposed "new DC outside the taxonomy" (no anchor), the same retrieval supplies the candidate anchors offered
in the review dialogs, merged with the label-similarity candidates already stored (§7, first point).
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import re
from collections import Counter, defaultdict
from typing import Optional

from sqlalchemy.orm import Session

from core.ai_json import safe_json_field
from core.timeutil import utcnow

logger = logging.getLogger(__name__)

INTENT_SECTIONS = (1, 3, 4, 7, 10, 12)
COMPONENT_SECTIONS = {"people": (8, 9, 13), "process": (10,), "system": (11,), "data": (12,)}
ROLE_SECTIONS = (8, 9, 13)
COMPONENTS = ("people", "process", "system", "data")
TOP = 5
MAX_JUDGED_PER_RUN = 40          # P5: LLM calls per run
MAX_ROLE_DCS = 3                 # a role cited by more DCs does not point to one of them
MAX_CONFIRM_DCS = 15             # ... but still confirms an anchor that cites it, unless nearly every DC does
CANDIDATES_KEPT = 5

_DOM_ID = re.compile(r"^[A-Z]+\.L\d")
_STOP = {
    "the", "a", "an", "of", "and", "or", "to", "in", "for", "on", "by", "with", "as", "is", "are", "be",
    "from", "that", "this", "at", "its", "it", "into", "across", "all", "their", "within", "than", "not", "no",
    "via", "per",
}
_VECTORS: dict = {}               # (model id, text hash) -> vector: section texts are encoded once per process


# ── Specifications ───────────────────────────────────────────────────────────────────────────────────────

def load_capabilities(db: Session) -> dict:
    """{dom_id: {label, definition, sections: {number: text}, partial}} for every L2 / L3 capability. A capability
    without specification keeps its definition as S1 and is marked partial (C-03 drafts)."""
    from core.models import DOMNode
    from core.models.dom import DOMSection, DOMSectionItem
    caps = {n.id: {"label": n.label_en or n.id, "definition": n.definition_en or "", "sections": {}, "partial": False}
            for n in db.query(DOMNode).filter(DOMNode.level.in_(("l2_capability", "l3_sub_capability"))).all()}
    rows = (db.query(DOMSection.dom_node_id, DOMSection.section_number, DOMSectionItem.item_text)
            .join(DOMSectionItem, DOMSectionItem.section_id == DOMSection.id)
            .order_by(DOMSection.dom_node_id, DOMSection.section_number, DOMSectionItem.item_order).all())
    for node_id, number, item in rows:
        cap = caps.get(node_id)
        if cap is not None:
            cap["sections"][number] = (cap["sections"].get(number, "") + " " + (item or "")).strip()
    for cap in caps.values():
        if not cap["sections"] and cap["definition"]:
            cap["sections"] = {1: cap["definition"]}
            cap["partial"] = True
    return {k: v for k, v in caps.items() if v["sections"]}


def role_index(db: Session, caps: dict) -> dict:
    """{normalised role or party name: {dom_id}} from the S8 / S9 / S13 items of the capabilities ("Data Stewards —
    ..."). A name cited by many DCs (the CDO, HR) says little about the work: see MAX_ROLE_DCS / MAX_CONFIRM_DCS."""
    from core.models.dom import DOMSection, DOMSectionItem
    out: dict = defaultdict(set)
    rows = (db.query(DOMSection.dom_node_id, DOMSectionItem.item_text)
            .join(DOMSectionItem, DOMSectionItem.section_id == DOMSection.id)
            .filter(DOMSection.section_number.in_(ROLE_SECTIONS)).all())
    for node_id, item in rows:
        name = re.split(r"\s+[—–-]\s+", item or "", maxsplit=1)[0].strip()
        if node_id not in caps or not name or _DOM_ID.match(name) or name.lower().startswith("all ") \
                or len(name) < 8:
            continue
        out[_normalise(name)].add(node_id)
    return {k: v for k, v in out.items() if len(v) <= MAX_CONFIRM_DCS and len(k.split()) >= 2}


def _role_pattern(role: str):
    """The role's words in order, one other word allowed between two of them ("data domain owner" names the
    data owner)."""
    return re.compile(r" " + r"(?: [a-z0-9]+)? ".join(re.escape(w) for w in role.split()) + r" ")


def _normalise(t: str) -> str:
    words = re.findall(r"[a-z0-9]+", (t or "").lower())
    return " ".join(w[:-1] if len(w) > 3 and w.endswith("s") else w for w in words)


# ── Retrieval ────────────────────────────────────────────────────────────────────────────────────────────

def _tokens(t: str) -> list:
    return [w for w in re.findall(r"[a-z][a-z0-9\-]+", (t or "").lower()) if w not in _STOP and len(w) > 2]


class Corpus:
    """The section documents of one check, with their tokens and (when the model is loaded) their vectors."""

    def __init__(self, db: Session, caps: dict):
        self.db, self.caps = db, caps
        self.docs = [(dom_id, number, f"{cap['label']}. {body}"[:2000])
                     for dom_id, cap in caps.items() for number, body in cap["sections"].items() if body]
        self.toks = [_tokens(d[2]) for d in self.docs]
        self.avg = (sum(map(len, self.toks)) / max(len(self.toks), 1)) or 1
        self.df = Counter(w for t in self.toks for w in set(t))
        self.model = _active_model(db)
        self.vectors = self._encode_documents() if self.model else None
        self.method = "sections" if self.vectors is not None else "lexical"

    def _encode_documents(self):
        from packages.settings.services import embedding_service as es
        keys = [(self.model, hashlib.sha1(d[2].encode("utf-8")).hexdigest()) for d in self.docs]
        missing = [i for i, k in enumerate(keys) if k not in _VECTORS]
        try:
            if missing:
                for i, v in zip(missing, es.encode_documents(self.model, [self.docs[i][2] for i in missing])):
                    _VECTORS[keys[i]] = v
        except (ImportError, OSError, RuntimeError, ValueError) as exc:     # model missing: lexical retrieval
            logger.info("anchor check: embedding model not available (%s); lexical retrieval used", exc)
            return None
        return [_VECTORS[k] for k in keys]

    def scores(self, query: str, wanted: set) -> list:
        """[(score, dom_id, section)] for the documents of the wanted sections."""
        idx = [i for i, d in enumerate(self.docs) if d[1] in wanted]
        if self.vectors is not None:
            vals = self._cosines(query, idx)
            if vals is not None:
                return [(v, self.docs[i][0], self.docs[i][1]) for i, v in zip(idx, vals)]
        return [(self._bm25(query, i), self.docs[i][0], self.docs[i][1]) for i in idx]

    def _cosines(self, query: str, idx: list):
        from packages.settings.services import embedding_service as es
        try:
            qv = es.encode_queries(self.model, [query])[0]
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            logger.info("anchor check: query encoding failed (%s); lexical retrieval used", exc)
            return None
        nq = math.sqrt(sum(x * x for x in qv)) or 1
        out = []
        for i in idx:
            v = self.vectors[i]
            out.append(sum(a * b for a, b in zip(qv, v)) / (nq * (math.sqrt(sum(x * x for x in v)) or 1)))
        return out

    def _bm25(self, query: str, i: int) -> float:
        n, tf, length = len(self.toks), Counter(self.toks[i]), len(self.toks[i])
        s = 0.0
        for w in set(_tokens(query)) & tf.keys():
            idf = math.log(1 + (n - self.df[w] + .5) / (self.df[w] + .5))
            s += idf * tf[w] * 2.4 / (tf[w] + 1.4 * (0.25 + 0.75 * length / self.avg))
        return s

    def rank(self, sig) -> list:
        """[(score, dom_id, best section)] for the signal — best section plus half the second, so that one lucky
        section is not enough."""
        wanted = set(INTENT_SECTIONS) | set(COMPONENT_SECTIONS.get(sig.ppsd_dimension or "", ()))
        per = defaultdict(list)
        for s, dom_id, number in self.scores(signal_text(sig, 300), wanted):
            per[dom_id].append((s, number))
        ranked = []
        for dom_id, lst in per.items():
            lst.sort(reverse=True)
            ranked.append((lst[0][0] + 0.5 * (lst[1][0] if len(lst) > 1 else 0), dom_id, lst[0][1]))
        return sorted(ranked, key=lambda r: (-r[0], r[1]))


def _active_model(db: Session) -> Optional[str]:
    """The active embedding model, or None when sentence-transformers is not installed."""
    try:
        import sentence_transformers  # noqa: F401
    except ImportError:
        return None
    from packages.settings.services.embedding_service import get_active_model_id
    return get_active_model_id(db)


def signal_text(sig, excerpt: int = 400) -> str:
    return f"{sig.proposed_name or ''}. {sig.description or ''} {(sig.raw_excerpt or '')[:excerpt]}".strip()


# ── LLM judge (Data / Process / System) ──────────────────────────────────────────────────────────────────

JUDGE_SYSTEM = (
    "You check whether a signal is attached to the right Data Capability (DC) of the DOM taxonomy. A DC is a "
    "specialised sub-system made of People, Process, System and Data. Judge on the nature and intent of the "
    "signal against each DC's Definition (S1) and Scope & Boundaries (S7, IN-SCOPE and OUT-OF-SCOPE) — never on "
    "shared words. A homonym is not a match: staff retention is not data retention, a data team is not a data "
    "asset. "
    'Return JSON only: {"best": "<dom id>" or "none", "section": "S1|S7", '
    '"reason": "<one sentence quoting the decisive scope or definition element>"}'
)


def provenance(db: Session) -> str:
    """backend:model of the judge (P2: every LLM output stays traceable)."""
    from core.pipeline._anthropic import _get_backend_config, active_model
    cfg = _get_backend_config(db)
    name = cfg.get("backend", "anthropic")
    return f"{name}:{active_model(cfg)}"[:120]


def _ask(db: Session, system: str, prompt: str, max_tokens: int = 400) -> dict:
    """The one LLM seam (tests replace it): through llm_call, so a local Ollama backend keeps the corpus on the
    machine."""
    from core.api_helpers import get_api_key
    from core.pipeline._anthropic import BACKEND_ANTHROPIC, _get_backend_config, active_model, llm_call
    api_key = get_api_key(db)
    if _get_backend_config(db).get("backend") == BACKEND_ANTHROPIC and not api_key:
        raise ValueError("No LLM configured: set an Anthropic key or a local Ollama backend.")
    payload = {"model": active_model(), "max_tokens": max_tokens, "system": system,
               "messages": [{"role": "user", "content": prompt}]}
    raw = (llm_call(payload, api_key=api_key, db=db, timeout=240.0).get("content") or [{}])[0].get("text", "")
    m = re.search(r"\{.*\}", raw or "", re.DOTALL)
    return safe_json_field(m.group(0) if m else "", default={}, expect_type=dict)


def judge(db: Session, sig, candidates: list, caps: dict) -> dict:
    """The LLM's choice among the candidates on S1 and S7, or best='none'."""
    lines = []
    for dom_id in candidates:
        c = caps[dom_id]["sections"]
        lines.append(f"- {dom_id} {caps[dom_id]['label']}\n  S1: {c.get(1, '')[:500]}\n  S7: {c.get(7, '')[:700]}")
    prompt = (f"Signal ({sig.ppsd_dimension}): {sig.proposed_name or ''}\n{sig.description or ''}\n"
              f"Excerpt: {(sig.raw_excerpt or '')[:400]}\nCurrent anchor: {sig.dc_anchor_id}\n\n"
              "Candidates:\n" + "\n".join(lines))
    verdict = _ask(db, JUDGE_SYSTEM, prompt)
    if verdict.get("best") not in candidates:
        return {"best": "none", "section": "", "reason": ""}
    return verdict


# ── Checks ───────────────────────────────────────────────────────────────────────────────────────────────

class Context:
    """What a run's checks share: specifications, sections, role index, the project's teams and the LLM budget."""

    def __init__(self, db: Session, project_id: int):
        self.db, self.project_id = db, project_id
        self.caps = load_capabilities(db)
        self.corpus = Corpus(db, self.caps)
        self.roles = {role: (dcs, _role_pattern(role)) for role, dcs in role_index(db, self.caps).items()}
        self.teams = _teams(db, project_id)
        self.judged = 0
        self.judge_provenance = ""
        self._work = None
        self._labels = None

    def work_terms(self, dom_id: str) -> list:
        """[(phrase, pattern)] that name the work of a DC: its label, and the word pairs of its S10 Activities that
        few other DCs use. The word pairs only confirm an anchor; they never point to another one."""
        if self._work is None:
            pairs: dict = defaultdict(set)
            for d, cap in self.caps.items():
                words = _normalise(" ".join(_tokens(cap["sections"].get(10, "")))).split()
                for a, b in zip(words, words[1:]):
                    pairs[f"{a} {b}"].add(d)
            self._work = defaultdict(list)
            for pair, dcs in pairs.items():
                if len(dcs) <= MAX_ROLE_DCS:
                    for d in dcs:
                        self._work[d].append(pair)
        cap = self.caps.get(dom_id)
        if cap is None:
            return []
        phrases = [_normalise(re.sub(r"\(.*?\)", "", cap["label"]))] + self._work.get(dom_id, [])
        return [(p, _role_pattern(p)) for p in phrases if len(p.split()) >= 2]

    def label_patterns(self) -> list:
        """[(dom_id, phrase, pattern)] for the DC labels of two words or more: a label stated in the text points
        to its DC."""
        if self._labels is None:
            self._labels = []
            for d, cap in self.caps.items():
                p = _normalise(re.sub(r"\(.*?\)", "", cap["label"]))
                if len(p.split()) >= 2:
                    self._labels.append((d, p, _role_pattern(p)))
        return self._labels

    def label(self, dom_id: str) -> str:
        return self.caps.get(dom_id, {}).get("label", dom_id)

    def cand(self, dom_id: str, section=None) -> dict:
        sec = f"S{section}" if isinstance(section, int) else (section or "")
        return {"id": dom_id, "label": self.label(dom_id), "section": sec}


def _teams(db: Session, project_id: int) -> list:
    """[(normalised team name, native id, native name, [anchor ids])] for the natives owned by an org unit."""
    from core.models import DCMapping, DCNative
    from core.models.citizenship.org_units import OrgUnit
    rows = (db.query(DCNative, OrgUnit.name).join(OrgUnit, DCNative.owner_ou_id == OrgUnit.id)
            .filter(DCNative.project_id == project_id).all())
    out = []
    for native, ou_name in rows:
        anchors = [m.dom_dc_id for m in db.query(DCMapping).filter(DCMapping.native_id == native.id,
                                                                   DCMapping.dom_dc_id.isnot(None)).all()]
        if ou_name and len(ou_name) >= 4:
            out.append((_normalise(ou_name), native.id, native.name, anchors))
    return out


def _result(verdict: str, candidates=(), reason: str = "", method: str = "") -> dict:
    return {"verdict": verdict, "candidates": list(candidates), "reason": reason, "method": method}


def check_people(ctx: Context, sig) -> dict:
    """A role or a team named in the text points to its DC; otherwise the DC is to identify. No LLM."""
    text = f" {_normalise(signal_text(sig, 600))} "
    named = [(role, dcs) for role, (dcs, pattern) in ctx.roles.items() if pattern.search(text)]
    for role, dcs in named:
        if sig.dc_anchor_id in dcs:
            return _result("confirmed", reason=f"names the role “{role}” of its S8 / S9 / S13",
                           method="roles")
    stated = f" {_normalise((sig.description or '') + ' ' + (sig.raw_excerpt or '')[:600])} "
    for phrase, pattern in ctx.work_terms(sig.dc_anchor_id):
        if pattern.search(stated):
            return _result("confirmed", reason=f"names its work: “{phrase}”", method="roles")
    votes: Counter = Counter()
    why: dict = {}
    for role, dcs in named:
        if len(dcs) <= MAX_ROLE_DCS:
            for d in dcs:
                votes[d] += 1
                why.setdefault(d, f"names the role “{role}” (S8 / S9 / S13 of {ctx.label(d)})")
    for dom_id, phrase, pattern in ctx.label_patterns():
        if dom_id != sig.dc_anchor_id and pattern.search(stated):
            votes[dom_id] += 1
            why.setdefault(dom_id, f"names the work of {ctx.label(dom_id)}: “{phrase}”")
    natives = []
    for team, native_id, native_name, anchors in ctx.teams:
        if f" {team} " in text:
            natives.append({"id": f"n:{native_id}", "label": native_name, "section": ""})
            for d in anchors:
                votes[d] += 1
                why.setdefault(d, f"names the team that runs the native “{native_name}”")
    if not votes:
        return _result("to_identify", reason="The signal does not say which work its people do: confirm the DC or choose another.",
                       method="roles")
    if sig.dc_anchor_id in votes:
        return _result("confirmed", reason=why[sig.dc_anchor_id], method="roles")
    best = [d for d, _ in votes.most_common(CANDIDATES_KEPT)]
    return _result("to_check", natives + [ctx.cand(d) for d in best], why[best[0]], "roles")


def check_component(ctx: Context, sig) -> dict:
    """Data / Process / System: section retrieval, then the judge when another DC ranks above the anchor."""
    anchor = sig.dc_anchor_id
    ranked = ctx.corpus.rank(sig)
    method = ctx.corpus.method
    partial = " (its specification is incomplete: checked on its definition only)" \
        if ctx.caps.get(anchor, {}).get("partial") else ""
    if ranked and ranked[0][1] == anchor:
        return _result("confirmed", [ctx.cand(anchor, ranked[0][2])],
                       f"ranks first on its S{ranked[0][2]}{partial}", method)
    if ctx.judged >= MAX_JUDGED_PER_RUN:
        return _result("undecided", reason="LLM budget of the run reached", method=method)
    cands = [d for _, d, _ in ranked[:TOP]]
    if anchor in ctx.caps and anchor not in cands:
        cands.append(anchor)
    ctx.judged += 1
    verdict = judge(ctx.db, sig, cands, ctx.caps)
    ctx.judge_provenance = ctx.judge_provenance or _safe_provenance(ctx.db)
    best = verdict.get("best")
    if best == anchor:
        return _result("confirmed", [ctx.cand(anchor)], (verdict.get("reason") or "") + partial, method)
    if best in (None, "none"):
        return _result("undecided", reason="no candidate chosen", method=method)
    section = {d: s for _, d, s in ranked}
    others = [ctx.cand(d, section.get(d)) for d in cands if d not in (best, anchor)][:CANDIDATES_KEPT - 1]
    cited = (re.findall(r"S\d+", str(verdict.get("section") or "")) or ["S1"])[0]
    reason = f"{cited} of {ctx.label(best)}: {verdict.get('reason') or ''}".strip()
    return _result("to_check", [ctx.cand(best, cited)] + others, reason + partial, method)


def _safe_provenance(db: Session) -> str:
    try:
        return provenance(db)
    except Exception as exc:          # provenance is informative: never fail a check for it
        logger.info("anchor check: no provenance (%s)", exc)
        return ""


def check_signal(ctx: Context, sig) -> Optional[dict]:
    """The check of one anchored signal, or None when it has nothing to check (no anchor, a lever, natives)."""
    if not sig.dc_anchor_id or (sig.ppsd_dimension or "") not in COMPONENTS:
        return None
    if sig.ppsd_dimension == "people":
        return check_people(ctx, sig)
    try:
        return check_component(ctx, sig)
    except Exception as exc:      # the LLM backend failed: the signal stays unchecked, the run goes on
        logger.warning("anchor check of signal #%s failed: %s", sig.id, exc)
        return _result("undecided", reason="the check could not run", method=ctx.corpus.method)


def proposed_candidates(ctx: Context, sig, stored) -> list:
    """Candidate anchors of a "new DC outside the taxonomy": the semantic candidates merged with the stored
    label-similarity ones, top 5 — the first three semantic candidates, then the label ones, then the rest."""
    semantic = [d for _, d, _ in ctx.corpus.rank(sig)[:CANDIDATES_KEPT]]
    labels = [(c.get("id") if isinstance(c, dict) else c) for c in (stored or [])]
    out = []
    for d in semantic[:3] + labels + semantic[3:]:
        if d and d not in out:
            out.append(d)
    return out[:CANDIDATES_KEPT]


def _native_attached(db: Session, signal_ids: list) -> set:
    from core.models import SignalDCTarget
    if not signal_ids:
        return set()
    return {i for (i,) in db.query(SignalDCTarget.signal_id).filter(SignalDCTarget.signal_id.in_(signal_ids),
                                                                     SignalDCTarget.target_type == "native").all()}


def _store(db: Session, sig, res: dict, judge_provenance: str = "") -> None:
    from core.models import SignalAnchorCheck
    row = db.query(SignalAnchorCheck).filter(SignalAnchorCheck.signal_id == sig.id).first()
    if row is None:
        row = SignalAnchorCheck(signal_id=sig.id, project_id=sig.project_id)
        db.add(row)
    row.run_id, row.anchor_id, row.verdict = sig.analysis_run_id, sig.dc_anchor_id, res["verdict"]
    row.candidates = json.dumps(res["candidates"])
    row.reason, row.method, row.checked_at = res["reason"][:1000], res["method"], utcnow()
    row.provenance = judge_provenance if res["method"] in ("sections", "lexical") else "rules"
    row.resolution = row.resolved_by = row.resolved_at = None


def check_run(db: Session, project_id: int, run_id: int) -> dict:
    """Check the proposed signals of a run and refresh the candidates of its "new DC" proposals. Writes are left
    to the caller's commit. Returns the counts per verdict."""
    from core.models import Signal
    sigs = db.query(Signal).filter(Signal.project_id == project_id, Signal.analysis_run_id == run_id,
                                   Signal.status == "proposed").all()
    counts: Counter = Counter()
    if not sigs:
        return dict(counts)
    ctx = Context(db, project_id)
    attached = _native_attached(db, [s.id for s in sigs])
    # Read and judge first, write after: a pending write held across the LLM calls locks SQLite for every other
    # writer of the application for the whole check (15 Dec 2026, "database is locked" on metadata confirmation).
    candidates, results = [], []
    with db.no_autoflush:
        for sig in sigs:
            if not sig.dc_anchor_id and sig.target_level == "DC" and sig.action_type == "create":
                stored = safe_json_field(sig.dc_candidates, default=[], expect_type=list)
                candidates.append((sig, json.dumps(proposed_candidates(ctx, sig, stored))))
                continue
            res = None if sig.id in attached else check_signal(ctx, sig)
            if res:
                results.append((sig, res))
    for sig, value in candidates:
        sig.dc_candidates = value
        counts["candidates"] += 1
    for sig, res in results:
        _store(db, sig, res, ctx.judge_provenance)
        counts[res["verdict"]] += 1
    counts["method_" + ctx.corpus.method] = 1
    return dict(counts)


def check_run_safely(db: Session, project_id: int, run_id: int) -> dict:
    """check_run for the end of a pipeline run: commits, never raises (the run is complete without its check)."""
    try:
        counts = check_run(db, project_id, run_id)
        db.commit()
        logger.info("anchor check of run #%d: %s", run_id, counts)
        return counts
    except Exception as exc:
        db.rollback()
        logger.warning("anchor check of run #%d failed: %s", run_id, exc)
        return {}


# ── Review ───────────────────────────────────────────────────────────────────────────────────────────────

def open_checks(db: Session, signal_ids: list) -> dict:
    """{signal id: {verdict, candidates, reason, method}} — the unresolved flags (to check, to identify)."""
    from core.models import SignalAnchorCheck
    if not signal_ids:
        return {}
    rows = db.query(SignalAnchorCheck).filter(SignalAnchorCheck.signal_id.in_(signal_ids),
                                              SignalAnchorCheck.verdict.in_(("to_check", "to_identify")),
                                              SignalAnchorCheck.resolution.is_(None)).all()
    return {r.signal_id: {"verdict": r.verdict, "reason": r.reason or "", "method": r.method or "",
                          "candidates": safe_json_field(r.candidates, default=[], expect_type=list)}
            for r in rows}


def project_flags(db: Session, project_id: int, limit: int = 50) -> tuple:
    """([row], total) — the open flags of the project's signals still proposed or validated, newest first."""
    from core.models import Signal, SignalAnchorCheck
    q = (db.query(SignalAnchorCheck, Signal).join(Signal, Signal.id == SignalAnchorCheck.signal_id)
         .filter(SignalAnchorCheck.project_id == project_id, SignalAnchorCheck.resolution.is_(None),
                 SignalAnchorCheck.verdict.in_(("to_check", "to_identify")),
                 Signal.status.in_(("proposed", "validated", "reformulated", "deferred")),
                 Signal.dc_anchor_id == SignalAnchorCheck.anchor_id))
    total = q.count()
    rows = [{"id": s.id, "run_id": s.analysis_run_id, "name": s.proposed_name or "", "desc": (s.description or "")[:160],
             "anchor": s.dc_anchor_id, "ppsd": s.ppsd_dimension, "verdict": c.verdict, "reason": c.reason or "",
             "candidates": safe_json_field(c.candidates, default=[], expect_type=list)}
            for c, s in q.order_by(SignalAnchorCheck.checked_at.desc()).limit(limit).all()]
    return rows, total


def resolve(db: Session, signal_id: int, resolution: str, user_id: Optional[int]) -> bool:
    """Close the flag of a signal: ``kept`` (the analyst keeps the anchor) or ``re_anchored``."""
    from core.models import SignalAnchorCheck
    row = db.query(SignalAnchorCheck).filter(SignalAnchorCheck.signal_id == signal_id,
                                             SignalAnchorCheck.resolution.is_(None)).first()
    if row is None:
        return False
    row.resolution, row.resolved_by, row.resolved_at = resolution, user_id, utcnow()
    from core.models import Signal
    from packages.documents.services.run_handover_service import hand_over
    sig = db.get(Signal, signal_id)
    hand_over(db, sig.project_id, sig.analysis_run_id, user_id)          # the last anchor settled: the analysts' turn
    return True


# ── Hand-over between the semantic layer and the arbitration ────────────────────────────────────────────

def alignment_by_run(db: Session, project_id: int, run_ids: Optional[list] = None) -> dict:
    """{run id: {"state", "flags", "new_dc", "left", "waiting", "to_align": {signal ids}}} for the runs with signals
    waiting for arbitration. ``state``: ``to_align`` (open anchor-check flags or "new DC" proposals without anchor —
    the semantic engineer's turn), ``not_checked`` (anchored signals never checked: runs before v0.75), ``aligned``
    (the analyst can arbitrate on settled anchors)."""
    from core.models import Signal, SignalAnchorCheck
    q = db.query(Signal).filter(Signal.project_id == project_id, Signal.status == "proposed",
                                Signal.temporal_status != "superseded")
    if run_ids is not None:
        if not run_ids:
            return {}
        q = q.filter(Signal.analysis_run_id.in_(run_ids))
    sigs = q.all()
    checks = {c.signal_id: c for c in db.query(SignalAnchorCheck).filter(
        SignalAnchorCheck.signal_id.in_([s.id for s in sigs])).all()} if sigs else {}
    out: dict = {}
    for s in sigs:
        r = out.setdefault(s.analysis_run_id, {"flags": 0, "new_dc": 0, "waiting": 0, "unchecked": 0,
                                               "to_align": set()})
        r["waiting"] += 1
        c = checks.get(s.id)
        if not s.dc_anchor_id and s.target_level == "DC" and s.action_type == "create":
            r["new_dc"] += 1
            r["to_align"].add(s.id)
        elif c is not None and c.resolution is None and c.verdict in ("to_check", "to_identify") \
                and c.anchor_id == s.dc_anchor_id:
            r["flags"] += 1
            r["to_align"].add(s.id)
        elif c is None and s.dc_anchor_id and (s.ppsd_dimension or "") in COMPONENTS:
            r["unchecked"] += 1
    for r in out.values():
        r["left"] = r["flags"] + r["new_dc"]
        r["state"] = "to_align" if r["left"] else ("not_checked" if r["unchecked"] else "aligned")
    return out
