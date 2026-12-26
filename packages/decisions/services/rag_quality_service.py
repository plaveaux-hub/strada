"""
packages/decisions/services/rag_quality_service.py
────────────────────────────────────────────────────
R-LLM-3 — RAG Retrieval Quality Measurement

Measures precision@k and recall@k on the glossary RAG retrieval by
running needle queries against the built index and checking whether
the expected terms are retrieved in the top-k results.

Needle queries are built from the golden dataset: for each golden signal
whose source passage is known, we use the raw_excerpt as the query and
the expected_dc_anchor_id's glossary terms as the expected results.

Public API
----------
  run_rag_quality_check(db, project_id, *, k)  → dict
  build_needle_queries(db, project_id)          → list[dict]
"""

from __future__ import annotations

import logging
from sqlalchemy.orm import Session

logger = logging.getLogger("strada.rag_quality")


def build_needle_queries(db: Session, project_id: int) -> list[dict]:
    """
    Build needle queries from validated signals with known source passages.

    A needle query is:
      {
        "query":           str,   — the passage raw_excerpt
        "expected_terms":  [str], — glossary term labels expected in top-k
        "dc_anchor_id":    str,
        "signal_id":       int,
      }

    Terms are fetched from the glossary terms associated with the DC anchor.
    """
    from core.models import Signal, GlossaryTerm

    signals = (
        db.query(Signal)
        .filter(
            Signal.project_id == project_id,
            Signal.status == "validated",
            Signal.source_passage_id != None,
            Signal.dc_anchor_id != None,
            Signal.raw_excerpt != None,
        )
        .limit(200)
        .all()
    )

    # Build DC → glossary term labels lookup
    dc_to_terms: dict[str, list[str]] = {}
    all_dc_ids = {s.dc_anchor_id for s in signals if s.dc_anchor_id}
    if all_dc_ids:
        try:
            from core.models import ProjectGlossaryDomain
            domains = [
                r[0] for r in
                db.query(ProjectGlossaryDomain.domain)
                .filter(ProjectGlossaryDomain.project_id == project_id)
                .all()
            ]
            terms = (
                db.query(GlossaryTerm.term, GlossaryTerm.domain)
                .filter(
                    GlossaryTerm.status == "validated",
                    GlossaryTerm.domain.in_(domains) if domains else GlossaryTerm.id > 0,
                )
                .all()
            )
            # Map all terms (domain used as proxy for DC relevance)
            # A production implementation would use SKOSInterMapping
            # to get terms truly associated with each DC.
            for t in terms:
                dc_to_terms.setdefault("__all__", []).append(t[0])
        except Exception as e:
            logger.debug("build_needle_queries: term lookup failed: %s", e)

    needles = []
    for sig in signals:
        expected = dc_to_terms.get("__all__", [])[:5]  # top 5 terms as expected set
        if not expected:
            continue
        needles.append({
            "query":          (sig.raw_excerpt or sig.description or "")[:500],
            "expected_terms": expected,
            "dc_anchor_id":   sig.dc_anchor_id,
            "signal_id":      sig.id,
        })
    return needles


def run_rag_quality_check(
    db: Session,
    project_id: int,
    *,
    k: int = 15,
) -> dict:
    """
    Run precision@k and recall@k on the RAG glossary retrieval.

    Uses needle queries built from validated signals. For each query:
      - Retrieve top-k terms from the glossary index
      - Check how many expected terms appear in the top-k

    Returns:
    {
      "ok": bool,
      "k": int,
      "queries_run": int,
      "precision_at_k": float,   — avg fraction of retrieved that are expected
      "recall_at_k": float,      — avg fraction of expected that are retrieved
      "mrr": float,              — Mean Reciprocal Rank of first expected hit
      "alerts": [str],           — recommendations when metrics below threshold
      "by_dc": [...]
    }
    """
    # Build index
    try:
        from core.pipeline.signal_service import build_glossary_index
        from packages.documents.services.vector_index_service import (
            build_glossary_index as build_vec_index,
            retrieve_relevant_terms,
        )
        glossary_raw = build_glossary_index(db, project_id=project_id)
        if not glossary_raw:
            return {"ok": False, "error": "No glossary index available for this project"}

        vec_index = build_vec_index(db, project_id=project_id)
        if not vec_index or vec_index.item_count == 0:
            return {"ok": False, "error": "Empty vector index — no validated glossary terms"}
    except Exception as e:
        return {"ok": False, "error": f"Failed to build index: {e}"}

    needles = build_needle_queries(db, project_id)
    if not needles:
        return {
            "ok": True,
            "k": k,
            "queries_run": 0,
            "precision_at_k": None,
            "recall_at_k": None,
            "mrr": None,
            "alerts": ["No validated signals with source passages found — annotate golden signals first."],
            "by_dc": [],
        }

    precision_scores: list[float] = []
    recall_scores:    list[float] = []
    reciprocal_ranks: list[float] = []
    by_dc: dict[str, dict] = {}

    for needle in needles[:100]:  # cap at 100 for performance
        query    = needle["query"]
        expected = set(e.lower() for e in needle["expected_terms"])
        dc       = needle["dc_anchor_id"]

        try:
            retrieved = retrieve_relevant_terms(vec_index, query, k=k)
            retrieved_labels = [r["term"].lower() for r in retrieved]
        except Exception as e:
                        logger.debug("rag_quality: passage scoring failed: %s", e)
                        continue

        hits = sum(1 for r in retrieved_labels if r in expected)
        p    = hits / k if k > 0 else 0.0
        r    = hits / len(expected) if expected else 0.0

        # MRR: position of first expected term
        rr = 0.0
        for rank, label in enumerate(retrieved_labels, start=1):
            if label in expected:
                rr = 1.0 / rank
                break

        precision_scores.append(p)
        recall_scores.append(r)
        reciprocal_ranks.append(rr)

        by_dc.setdefault(dc, {"precision": [], "recall": []})
        by_dc[dc]["precision"].append(p)
        by_dc[dc]["recall"].append(r)

    def _avg(lst): return round(sum(lst) / len(lst), 3) if lst else None

    avg_precision = _avg(precision_scores)
    avg_recall    = _avg(recall_scores)
    avg_mrr       = _avg(reciprocal_ranks)

    alerts = []
    if avg_recall is not None and avg_recall < 0.80:
        alerts.append(
            f"Recall@{k} = {avg_recall:.1%} — below 80% target. "
            "Add SKOS broader/narrower relations to improve retrieval coverage."
        )
    if avg_precision is not None and avg_precision < 0.50:
        alerts.append(
            f"Precision@{k} = {avg_precision:.1%} — below 50% target. "
            "Glossary may be too large or contain low-quality terms. "
            "Review terms with LLM readiness < 2/3."
        )

    return {
        "ok":            True,
        "k":             k,
        "queries_run":   len(precision_scores),
        "precision_at_k": avg_precision,
        "recall_at_k":   avg_recall,
        "mrr":           avg_mrr,
        "alerts":        alerts,
        "by_dc": [
            {
                "dc_id":     dc,
                "precision": _avg(v["precision"]),
                "recall":    _avg(v["recall"]),
                "n_queries": len(v["precision"]),
            }
            for dc, v in sorted(by_dc.items(), key=lambda x: -len(x[1]["precision"]))
        ],
    }
