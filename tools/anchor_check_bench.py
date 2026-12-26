"""Bench for V75-4 (anchor check): does the nature and intent of a signal match its DC anchor?

Compares each signal (name, description, excerpt, component) with the S1-S15 specification sections of every
specified DOM capability (dom_sections / dom_section_items), and reports where the current anchor ranks and which
capabilities fit better. Read-only: the database is only queried, nothing is written.

    python tools\\anchor_check_bench.py 764 775 779
    python tools\\anchor_check_bench.py 764 775 779 --expect 779=MANAGE.L2.4.L3.1 --judge

Retrieval uses the active embedding model (sentence-transformers); without it, a BM25 lexical score is used and the
report says so. --judge also asks the configured LLM (through llm_call, so a local Ollama backend keeps the corpus
on the machine) to compare the signal with the S1 Definition and S7 Scope & Boundaries of the top candidates.
"""
import argparse
import math
import os
import re
import sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text

from core.ai_json import safe_json_field
from core.database import SessionLocal

INTENT_SECTIONS = (1, 3, 4, 7, 10, 12)          # nature and intent
COMPONENT_SECTIONS = {"people": (8, 9, 13), "process": (10,), "system": (11,), "data": (12,)}
TOP = 5
_FALLBACK_NOTED: list = []


# ── Data ─────────────────────────────────────────────────────────────────────────────────────────────────

def load_capabilities(db) -> dict:
    """{dom_id: {label, sections: {number: text}}} for every L2 / L3 capability that has a specification."""
    caps = {r.id: {"label": r.label_en, "definition": r.definition_en or "", "sections": {}}
            for r in db.execute(text("SELECT id, label_en, definition_en FROM dom_nodes "
                                     "WHERE level IN ('l2_capability', 'l3_sub_capability')"))}
    rows = db.execute(text(
        "SELECT s.dom_node_id, s.section_number, i.item_text FROM dom_sections s "
        "JOIN dom_section_items i ON i.section_id = s.id ORDER BY s.dom_node_id, s.section_number, i.item_order"))
    for node_id, number, item in rows:
        if node_id in caps:
            sec = caps[node_id]["sections"]
            sec[number] = (sec.get(number, "") + " " + (item or "")).strip()
    return {k: v for k, v in caps.items() if v["sections"]}


def load_signal(db, signal_id: int):
    r = db.execute(text(
        "SELECT id, proposed_name, description, raw_excerpt, ppsd_dimension, dc_anchor_id, existing_node_id "
        "FROM signals WHERE id = :i"), {"i": signal_id}).first()
    return r


def section_documents(caps: dict, dimension) -> list:
    """(dom_id, section number, text) for the intent sections and the sections of the affected component."""
    wanted = set(INTENT_SECTIONS) | set(COMPONENT_SECTIONS.get(dimension or "", ()))
    docs = []
    for dom_id, cap in caps.items():
        for number, body in cap["sections"].items():
            if number in wanted and body:
                docs.append((dom_id, number, f"{cap['label']}. {body}"[:2000]))
    return docs


# ── Scoring ──────────────────────────────────────────────────────────────────────────────────────────────

_STOP = {
    "the", "a", "an", "of", "and", "or", "to", "in", "for", "on", "by", "with", "as", "is", "are", "be",
    "from", "that", "this", "at", "its", "it", "into", "across", "all", "their", "within", "than", "not", "no", "via", "per",
}


def _tokens(t: str) -> list:
    return [w for w in re.findall(r"[a-z][a-z0-9\-]+", (t or "").lower()) if w not in _STOP and len(w) > 2]


def bm25_scores(query: str, docs: list) -> list:
    toks = [_tokens(d[2]) for d in docs]
    n, avg = len(toks), (sum(map(len, toks)) / max(len(toks), 1)) or 1
    df = Counter(w for t in toks for w in set(t))
    q = set(_tokens(query))
    out = []
    for t in toks:
        tf, length, s = Counter(t), len(t), 0.0
        for w in q & tf.keys():
            idf = math.log(1 + (n - df[w] + .5) / (df[w] + .5))
            s += idf * tf[w] * 2.4 / (tf[w] + 1.4 * (0.25 + 0.75 * length / avg))
        out.append(s)
    return out


def embedding_scores(db, query: str, docs: list):
    """Cosine scores with the active embedding model, or None when it is not available."""
    try:
        from packages.settings.services import embedding_service as es
        model = es.get_active_model_id(db)
        qv = es.encode_queries(model, [query])[0]
        dv = es.encode_documents(model, [d[2] for d in docs])
    except (ImportError, OSError, RuntimeError, ValueError) as exc:   # model missing: lexical fallback
        if not _FALLBACK_NOTED:
            print(f"(embedding model not available: {exc}; lexical BM25 used instead)")
            _FALLBACK_NOTED.append(True)
        return None
    def cos(a, b):
        na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(x * x for x in b))
        return sum(x * y for x, y in zip(a, b)) / (na * nb or 1)
    return [cos(qv, v) for v in dv]


def rank_capabilities(docs: list, scores: list) -> list:
    """[(score, dom_id, best section)] — best section plus half the second, so one lucky section is not enough."""
    per = defaultdict(list)
    for (dom_id, number, _), s in zip(docs, scores):
        per[dom_id].append((s, number))
    ranked = []
    for dom_id, lst in per.items():
        lst.sort(reverse=True)
        ranked.append((lst[0][0] + 0.5 * (lst[1][0] if len(lst) > 1 else 0), dom_id, lst[0][1]))
    return sorted(ranked, reverse=True)


# ── Optional LLM judge ───────────────────────────────────────────────────────────────────────────────────

JUDGE_SYSTEM = (
    "You check whether a signal is attached to the right Data Capability (DC) of the DOM taxonomy. A DC is a "
    "specialised sub-system made of People, Process, System and Data. Judge on the nature and intent of the "
    "signal against each DC's Definition (S1) and Scope & Boundaries (S7, IN-SCOPE and OUT-OF-SCOPE) — never on "
    "shared words. A homonym is not a match: staff retention is not data retention, a data team is not a data "
    "asset. A People signal (hiring, departures, skills, workload) belongs to the DC whose work those people do; "
    "when the signal does not say which work that is, answer \"none\": the analyst will decide. "
    'Return JSON only: {"best": "<dom id>" or "none", "section": "S1|S7", '
    '"reason": "<one sentence quoting the decisive scope or definition element>"}'
)


WORK_SYSTEM = (
    "A signal concerns the people of a data organisation. Say which data work those people do, using only the "
    "words of the signal and its excerpt (for example: data quality controls, master data, data platform "
    "operations). Never infer it from a word such as 'retention' or 'data team'. "
    'Return JSON only: {"work": "<the work, as stated>" or "unknown", "quote": "<the words that say it>"}'
)


def _ask(db, system: str, prompt: str, max_tokens: int = 400) -> dict:
    from core.api_helpers import get_api_key
    from core.pipeline._anthropic import active_model, llm_call
    payload = {"model": active_model(), "max_tokens": max_tokens, "system": system,
               "messages": [{"role": "user", "content": prompt}]}
    raw = (llm_call(payload, api_key=get_api_key(db), db=db, timeout=240.0).get("content") or [{}])[0].get("text", "")
    m = re.search(r"\{.*\}", raw, re.DOTALL)
    return safe_json_field(m.group(0) if m else "", default={}, expect_type=dict)


def judge(db, sig, candidates: list, caps: dict) -> dict:
    """The LLM's choice among the candidates, or best='none'. A People signal first states the work its people do:
    when the signal does not say it, no DC is proposed (the analyst decides). An id outside the candidates counts
    as no proposal."""
    signal_text = (f"Signal ({sig.ppsd_dimension}): {sig.proposed_name}\n{sig.description}\n"
                   f"Excerpt: {(sig.raw_excerpt or '')[:400]}")
    work = None
    if (sig.ppsd_dimension or "") == "people":
        w = _ask(db, WORK_SYSTEM, signal_text, 200)
        work = (w.get("work") or "unknown").strip()
        if work.lower() in ("", "unknown", "none", "null"):
            return {"best": "none", "section": "-", "reason": "the signal does not say which work its people do"}
    lines = []
    for dom_id in candidates:
        c = caps[dom_id]["sections"]
        lines.append(f"- {dom_id} {caps[dom_id]['label']}\n  S1: {c.get(1, '')[:500]}\n  S7: {c.get(7, '')[:700]}")
    prompt = (signal_text + (f"\nWork of the people concerned: {work}" if work else "")
              + f"\nCurrent anchor: {sig.dc_anchor_id or sig.existing_node_id}\n\nCandidates:\n" + "\n".join(lines))
    verdict = _ask(db, JUDGE_SYSTEM, prompt)
    if verdict.get("best") not in candidates:          # malformed or invented id: no proposal
        verdict = dict(verdict, best="none", reason=f"no valid candidate returned ({verdict.get('best')!r})")
    return verdict


# ── Report ───────────────────────────────────────────────────────────────────────────────────────────────

def report(db, caps: dict, signal_id: int, expected, use_judge: bool) -> None:
    sig = load_signal(db, signal_id)
    if sig is None:
        print(f"\n#{signal_id}: not found")
        return
    anchor = sig.dc_anchor_id or sig.existing_node_id
    docs = section_documents(caps, sig.ppsd_dimension)
    query = f"{sig.proposed_name or ''}. {sig.description or ''} {(sig.raw_excerpt or '')[:300]}"
    scores = embedding_scores(db, query, docs) or bm25_scores(query, docs)
    ranked = rank_capabilities(docs, scores)
    pos = {dom_id: i + 1 for i, (_, dom_id, _) in enumerate(ranked)}

    def label(d):
        return caps.get(d, {}).get("label", "?")
    print(f"\n#{sig.id} [{sig.ppsd_dimension}] {sig.proposed_name}")
    print(f"   current  {anchor} ({label(anchor)}) — rank {pos.get(anchor, '-')}")
    if expected:
        print(f"   expected {expected} ({label(expected)}) — rank {pos.get(expected, '-')}")
    for s, dom_id, number in ranked[:TOP]:
        print(f"   {s:7.3f}  {dom_id:18s} S{number:<2}  {label(dom_id)}")
    if use_judge:
        cands = [d for _, d, _ in ranked[:TOP]]
        if anchor in caps and anchor not in cands:
            cands.append(anchor)
        verdict = judge(db, sig, cands, caps)
        best = verdict.get("best")
        flag = "anchor to check" if best != anchor else "anchor confirmed"
        print(f"   judge: {flag} | best {best} | {verdict.get('section')} — {verdict.get('reason')}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("signal_ids", nargs="+", type=int)
    ap.add_argument("--expect", default="", help="comma list id=DOM_ID of the anchor the author expects")
    ap.add_argument("--judge", action="store_true", help="also ask the configured LLM (through llm_call)")
    args = ap.parse_args()
    expected = dict(e.split("=", 1) for e in args.expect.split(",") if "=" in e)
    db = SessionLocal()
    try:
        caps = load_capabilities(db)
        print(f"{len(caps)} specified capabilities")
        for sid in args.signal_ids:
            report(db, caps, sid, expected.get(str(sid)), args.judge)
    finally:
        db.rollback()
        db.close()


if __name__ == "__main__":
    main()
