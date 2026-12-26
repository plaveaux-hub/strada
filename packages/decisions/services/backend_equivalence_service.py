"""
packages/decisions/services/backend_equivalence_service.py
───────────────────────────────────────────────────────────
R-LLM-4 — Backend Equivalence Audit

Computes the signal divergence between the Anthropic and Ollama backends
by comparing signals produced by each backend on the same validated signals.

Because we can't re-run the full corpus on demand, we use the stored
llm_backend column on existing signals to compare backend outputs:
  - For each (passage_id, dc_anchor_id) pair, check if it was produced
    by both backends, one, or neither.
  - Compute agreement rate, intensity divergence, and anchor divergence.

Public API
----------
  compute_backend_equivalence(db, project_id)  → dict
  get_backend_signal_counts(db, project_id)    → dict
"""

from __future__ import annotations

import logging
from collections import defaultdict
from sqlalchemy.orm import Session

logger = logging.getLogger("strada.backend_equivalence")


def get_backend_signal_counts(db: Session, project_id: int) -> dict:
    """
    Return count of signals per backend for this project.
    Used to check if enough data exists for equivalence analysis.
    """
    from core.models import Signal
    from sqlalchemy import func

    rows = (
        db.query(Signal.llm_backend, func.count(Signal.id))
        .filter(
            Signal.project_id == project_id,
            Signal.llm_backend != None,
        )
        .group_by(Signal.llm_backend)
        .all()
    )
    return {r[0] or "unknown": r[1] for r in rows}


def compute_backend_equivalence(db: Session, project_id: int) -> dict:
    """
    Compare signal distributions between Anthropic and Ollama backends.

    Methodology:
    1. Fetch all validated signals with llm_backend set.
    2. Group by (source_passage_id, dc_anchor_id).
    3. For pairs produced by BOTH backends:
       - Compute intensity agreement rate
       - Compute direction agreement rate
       - Compute DC anchor overlap (same pair = full agreement)
    4. For pairs produced by only ONE backend:
       - Record as divergence

    Returns a report suitable for display in the quality dashboard.
    """
    from core.models import Signal

    counts = get_backend_signal_counts(db, project_id)
    anthropic_count = counts.get("anthropic", 0)
    ollama_count    = counts.get("ollama",    0)

    if anthropic_count == 0 or ollama_count == 0:
        return {
            "ok": False,
            "error": (
                f"Equivalence audit requires signals from both backends. "
                f"Found: anthropic={anthropic_count}, ollama={ollama_count}. "
                f"Run corpus analysis with both backends to enable this report."
            ),
            "counts": counts,
        }

    signals = (
        db.query(Signal)
        .filter(
            Signal.project_id == project_id,
            Signal.llm_backend.in_(["anthropic", "ollama"]),
            Signal.source_passage_id != None,
            Signal.dc_anchor_id != None,
        )
        .all()
    )

    # Group by passage → backend → list of (dc_anchor, intensity, direction)
    by_passage: dict = defaultdict(lambda: {"anthropic": [], "ollama": []})
    for s in signals:
        backend = s.llm_backend or "anthropic"
        if backend in ("anthropic", "ollama"):
            by_passage[s.source_passage_id][backend].append({
                "dc_anchor_id": s.dc_anchor_id,
                "intensity":    s.intensity,
                "direction":    s.direction,
            })

    # Compute agreement on passages where BOTH backends produced signals
    both_passages   = [pid for pid, d in by_passage.items()
                       if d["anthropic"] and d["ollama"]]
    only_anthropic  = [pid for pid, d in by_passage.items()
                       if d["anthropic"] and not d["ollama"]]
    only_ollama     = [pid for pid, d in by_passage.items()
                       if d["ollama"] and not d["anthropic"]]

    # For passages with both, compute DC overlap
    dc_agreements   = []
    int_agreements  = []
    dir_agreements  = []

    for pid in both_passages:
        a_dcs = {s["dc_anchor_id"] for s in by_passage[pid]["anthropic"]}
        o_dcs = {s["dc_anchor_id"] for s in by_passage[pid]["ollama"]}

        overlap = len(a_dcs & o_dcs)
        union   = len(a_dcs | o_dcs)
        dc_agreements.append(overlap / union if union > 0 else 1.0)

        # Intensity agreement: compare first signals only (simplification)
        a_first = by_passage[pid]["anthropic"][0]
        o_first = by_passage[pid]["ollama"][0]
        int_agreements.append(1.0 if a_first["intensity"] == o_first["intensity"] else 0.0)
        dir_agreements.append(1.0 if a_first["direction"] == o_first["direction"] else 0.0)

    def _avg(lst): return round(sum(lst) / len(lst), 3) if lst else None

    dc_agreement  = _avg(dc_agreements)
    int_agreement = _avg(int_agreements)
    dir_agreement = _avg(dir_agreements)

    overall_agreement = _avg([
        v for v in [dc_agreement, int_agreement, dir_agreement]
        if v is not None
    ])

    # Verdict
    if overall_agreement is None:
        verdict = "insufficient_data"
    elif overall_agreement >= 0.85:
        verdict = "equivalent"          # backends are interchangeable
    elif overall_agreement >= 0.65:
        verdict = "partial"             # usable but quality loss expected
    else:
        verdict = "divergent"           # ollama not recommended for production

    recommendations = []
    if verdict == "divergent":
        recommendations.append(
            "Ollama backend diverges significantly from Anthropic. "
            "Use Anthropic for production runs; restrict Ollama to CI/development."
        )
    elif verdict == "partial":
        recommendations.append(
            "Ollama backend shows partial agreement. "
            "Acceptable for draft analysis; validate key signals with Anthropic before publication."
        )
    elif verdict == "equivalent":
        recommendations.append(
            "Backends are equivalent (≥85% agreement). "
            "Ollama can be used for production runs safely."
        )

    if dc_agreement is not None and dc_agreement < 0.70:
        recommendations.append(
            f"DC anchor agreement is only {dc_agreement:.0%}. "
            "The two backends anchor signals to different DCs frequently — "
            "improve SKOS InterMappings to reduce ambiguity."
        )

    return {
        "ok":                True,
        "counts":            counts,
        "passages_both":     len(both_passages),
        "passages_only_anthropic": len(only_anthropic),
        "passages_only_ollama":    len(only_ollama),
        "dc_agreement":      dc_agreement,
        "intensity_agreement": int_agreement,
        "direction_agreement": dir_agreement,
        "overall_agreement": overall_agreement,
        "verdict":           verdict,
        "recommendations":   recommendations,
    }
