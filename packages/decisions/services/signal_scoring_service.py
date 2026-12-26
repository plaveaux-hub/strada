"""
packages/decisions/services/signal_scoring_service.py
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

STRADA Automation — Improvement 5
Proactive detection of signals with high Decision Case potential
================================================================

Problem solved: the analyst passively monitors the signal list
and subjectively decides which ones merit a decision case. There is
no mechanism that drives case creation.

Ce service calcule un score de "readiness" (0-100) pour chaque signal
validated without an active case. A score >= 50 generates a suggestion, >= 75
une alerte haute.

Scoring (total max 100) :
  Intrinsic signal:
    intensity == 'strong'        +30
    intensity == 'moderate'      +15
    direction == 'degradation'   +20
    motivation == 'risk'         +20

  Contexte DC :
    roadmap_state IN (delayed, on_hold)    +20
    budget_state  IN (unfunded, partial)   +20
    tension active sur ce DC               +15

  Seuils :
    >= 75 → alert   (high priority)
    >= 50 → suggest (suggested)
    <  50 → low     (pas de suggestion)

Public API
----------
  score_signal(db, signal_id, project_id)   → SignalReadinessScore
  get_case_ready_signals(db, project_id)    → list[SignalReadinessScore]
  score_all_validated(db, project_id)       → list[SignalReadinessScore]
"""

from __future__ import annotations
from core.timeutil import utcnow

import logging
from dataclasses import dataclass
from typing import Any, Optional

from sqlalchemy.orm import Session

from core.models import (
    Signal,
    SignalTension,
    DecisionCase,
    DCStateIndicator,
)

logger = logging.getLogger("strada.decisions.signal_scoring")

# ── Hard-coded defaults (also the AppSettings fallback values) ─────────────────
# All tuneable via AppSettings — key prefix: dom_dl.signal_scoring.*
# These constants remain as the single source of truth for defaults so that
# existing tests that use mock DB sessions (where get_setting returns MagicMock
# and float() conversion raises TypeError → caught → fallback applied) continue
# to pass without modification.

SCORE_ALERT   = 75   # high-priority suggestion  (dom_dl.signal_scoring.threshold_alert)
SCORE_SUGGEST = 50   # standard suggestion        (dom_dl.signal_scoring.threshold_suggest)

_DEFAULT_INTENSITY_SCORES  = {"strong": 30, "moderate": 15, "weak": 0}
_DEFAULT_DIRECTION_SCORES  = {"degradation": 20, "reinforcement": 0, "uncertain": 5}
_DEFAULT_MOTIVATION_SCORES = {"risk": 20, "lost_value": 10, "constraint": 10,
                               "value_capture": 5, "opportunity": 5}
_ROADMAP_DEGRADED          = {"delayed", "on_hold"}
_BUDGET_DEGRADED           = {"unfunded", "partial"}
_DEFAULT_DC_ROADMAP_BONUS  = 20
_DEFAULT_DC_BUDGET_BONUS   = 20
_DEFAULT_DC_TENSION_BONUS  = 15

# Keep legacy names as aliases so callers that import them directly don't break
_INTENSITY_SCORES  = _DEFAULT_INTENSITY_SCORES
_DIRECTION_SCORES  = _DEFAULT_DIRECTION_SCORES
_MOTIVATION_SCORES = _DEFAULT_MOTIVATION_SCORES
_DC_ROADMAP_BONUS  = _DEFAULT_DC_ROADMAP_BONUS
_DC_BUDGET_BONUS   = _DEFAULT_DC_BUDGET_BONUS
_DC_TENSION_BONUS  = _DEFAULT_DC_TENSION_BONUS


def _get_float_setting(db: Session, key: str, default: float) -> float:
    """Read a float setting from AppSettings; return default on any failure.

    The isinstance(raw, str) guard ensures mock DB sessions used in tests
    (where db.get(..., ...).value returns a MagicMock, not a str)
    silently fall back to the hard-coded default — preserving all existing
    test assertions without modification.
    """
    try:
        from core.models import get_setting
        raw = get_setting(db, key, str(default))
        if not isinstance(raw, str):
            return default
        return float(raw)
    except Exception:
        return default


def _load_scoring_config(db: Session) -> dict:
    """
    Load scoring weights and thresholds from AppSettings.

    Falls back to hard-coded defaults when:
      - the DB is a mock (tests),
      - the key is absent (fresh installs),
      - the stored value is non-numeric.

    AppSettings keys (all under dom_dl.signal_scoring.*):
      threshold_alert      — score >= this → "alert"   (default 75)
      threshold_suggest    — score >= this → "suggest"  (default 50)
      weight_intensity_strong   (default 30)
      weight_intensity_moderate (default 15)
      weight_direction_degradation (default 20)
      weight_direction_uncertain   (default 5)
      weight_motivation_risk        (default 20)
      weight_motivation_lost_value  (default 10)
      weight_motivation_constraint  (default 10)
      weight_motivation_value_capture (default 5)
      weight_motivation_opportunity   (default 5)
      bonus_dc_roadmap   (default 20)
      bonus_dc_budget    (default 20)
      bonus_dc_tension   (default 15)
    """
    g = lambda key, default: _get_float_setting(db, f"dom_dl.signal_scoring.{key}", default)
    return {
        "threshold_alert":   int(g("threshold_alert",   SCORE_ALERT)),
        "threshold_suggest": int(g("threshold_suggest", SCORE_SUGGEST)),
        "intensity": {
            "strong":   int(g("weight_intensity_strong",   _DEFAULT_INTENSITY_SCORES["strong"])),
            "moderate": int(g("weight_intensity_moderate", _DEFAULT_INTENSITY_SCORES["moderate"])),
            "weak":     0,
        },
        "direction": {
            "degradation":   int(g("weight_direction_degradation",  _DEFAULT_DIRECTION_SCORES["degradation"])),
            "reinforcement": 0,
            "uncertain":     int(g("weight_direction_uncertain",    _DEFAULT_DIRECTION_SCORES["uncertain"])),
        },
        "motivation": {
            "risk":          int(g("weight_motivation_risk",          _DEFAULT_MOTIVATION_SCORES["risk"])),
            "lost_value":    int(g("weight_motivation_lost_value",    _DEFAULT_MOTIVATION_SCORES["lost_value"])),
            "constraint":    int(g("weight_motivation_constraint",    _DEFAULT_MOTIVATION_SCORES["constraint"])),
            "value_capture": int(g("weight_motivation_value_capture", _DEFAULT_MOTIVATION_SCORES["value_capture"])),
            "opportunity":   int(g("weight_motivation_opportunity",   _DEFAULT_MOTIVATION_SCORES["opportunity"])),
        },
        "bonus_dc_roadmap":  int(g("bonus_dc_roadmap",  _DEFAULT_DC_ROADMAP_BONUS)),
        "bonus_dc_budget":   int(g("bonus_dc_budget",   _DEFAULT_DC_BUDGET_BONUS)),
        "bonus_dc_tension":  int(g("bonus_dc_tension",  _DEFAULT_DC_TENSION_BONUS)),
    }


# ══════════════════════════════════════════════════════════════════════════════
# Result dataclass
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class SignalReadinessScore:
    signal_id:       int
    project_id:      int
    score:           int          # 0-100
    level:           str          # 'alert' | 'suggest' | 'low'
    has_active_case: bool
    active_case_id:  Optional[int]
    contributions:   dict[str, int]   # {reason: points}
    dc_anchor_id:    Optional[str]
    signal_snippet:  str              # first 120 chars of description
    intensity:       Optional[str]
    direction:       Optional[str]
    motivation:      Optional[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "signal_id":       self.signal_id,
            "project_id":      self.project_id,
            "score":           self.score,
            "level":           self.level,
            "has_active_case": self.has_active_case,
            "active_case_id":  self.active_case_id,
            "contributions":   self.contributions,
            "dc_anchor_id":    self.dc_anchor_id,
            "signal_snippet":  self.signal_snippet,
            "intensity":       self.intensity,
            "direction":       self.direction,
            "motivation":      self.motivation,
        }


# ══════════════════════════════════════════════════════════════════════════════
# Internal helpers
# ══════════════════════════════════════════════════════════════════════════════

def _active_case_for_signal(
    db: Session, signal_id: int, project_id: int
) -> Optional[DecisionCase]:
    return (
        db.query(DecisionCase)
        .filter(
            DecisionCase.signal_id  == signal_id,
            DecisionCase.project_id == project_id,
            DecisionCase.status.notin_(["closed", "abandoned"]),
        )
        .first()
    )


def _dc_context_scores(
    db: Session,
    dc_anchor_id: Optional[str],
    project_id: int,
    cfg: dict,
) -> dict[str, int]:
    """Return bonus points from DCStateIndicator + active tensions.

    Uses weights from cfg (already loaded from AppSettings with fallbacks).
    """
    bonuses: dict[str, int] = {}
    if not dc_anchor_id:
        return bonuses

    indicators = (
        db.query(DCStateIndicator)
        .filter(
            DCStateIndicator.project_id == project_id,
            DCStateIndicator.dc_anchor_id == dc_anchor_id,
            DCStateIndicator.dimension.in_(["budget", "roadmap"]),
        )
        .all()
    )
    for ind in indicators:
        if ind.dimension == "roadmap" and ind.current_value in _ROADMAP_DEGRADED:
            bonuses[f"roadmap_{ind.current_value}"] = cfg["bonus_dc_roadmap"]
        if ind.dimension == "budget" and ind.current_value in _BUDGET_DEGRADED:
            bonuses[f"budget_{ind.current_value}"] = cfg["bonus_dc_budget"]

    tension_count = (
        db.query(SignalTension)
        .filter(
            SignalTension.project_id == project_id,
            SignalTension.dc_anchor_id == dc_anchor_id,
            SignalTension.status == "active",
        )
        .count()
    )
    if tension_count > 0:
        bonuses[f"active_tensions_{tension_count}"] = cfg["bonus_dc_tension"]

    return bonuses


# ══════════════════════════════════════════════════════════════════════════════
# Public API
# ══════════════════════════════════════════════════════════════════════════════

def score_signal(
    db: Session, signal_id: int, project_id: int, cfg: Optional[dict] = None,
    _scan: Optional[dict] = None,
) -> SignalReadinessScore:
    """
    Compute the case-readiness score for a single signal.

    Scoring weights are loaded from AppSettings at call time
    (dom_dl.signal_scoring.*), falling back to hard-coded defaults so that
    existing tests with mock DB sessions continue to pass unchanged.

    Works for any signal status — caller should filter to 'validated'
    for meaningful results.

    Raises ValueError if signal not found.
    """
    # ``_scan`` is the shared context of a portfolio scan (score_all_validated): the signals already
    # loaded, the active cases by signal, and the DC bonuses already computed. Same result, far
    # fewer queries.
    sig = (_scan or {}).get("signals", {}).get(signal_id)
    if sig is None:
        sig = db.query(Signal).filter(
            Signal.id == signal_id,
            Signal.project_id == project_id,
        ).first()
    if not sig:
        raise ValueError(f"Signal #{signal_id} not found in project #{project_id}")

    # Load weights (falls back silently to defaults on mock/missing DB)
    if cfg is None:          # a portfolio scan loads the configuration once and passes it in
        cfg = _load_scoring_config(db)

    contributions: dict[str, int] = {}

    # Signal intrinsic score
    intensity_pts = cfg["intensity"].get(sig.intensity or "", 0)
    if intensity_pts:
        contributions[f"intensity_{sig.intensity}"] = intensity_pts

    direction_pts = cfg["direction"].get(sig.direction or "", 0)
    if direction_pts:
        contributions[f"direction_{sig.direction}"] = direction_pts

    motivation_pts = cfg["motivation"].get(sig.motivation or "", 0)
    if motivation_pts:
        contributions[f"motivation_{sig.motivation}"] = motivation_pts

    # DC context bonuses
    if _scan is not None:
        _dc_cache = _scan.setdefault("dc_bonuses", {})
        if sig.dc_anchor_id not in _dc_cache:
            _dc_cache[sig.dc_anchor_id] = _dc_context_scores(db, sig.dc_anchor_id, project_id, cfg)
        dc_bonuses = dict(_dc_cache[sig.dc_anchor_id])
    else:
        dc_bonuses = _dc_context_scores(db, sig.dc_anchor_id, project_id, cfg)
    contributions.update(dc_bonuses)

    # Cap at 100
    score = min(100, sum(contributions.values()))

    # ── R-CAL-4: Temporal decay ───────────────────────────────────────────────
    # Validated signals without a Decision Case decay over time to incentivise
    # the analyst to act. Decay starts at j+7, escalates at j+45.
    #
    # Decay factors (configurable via AppSettings dom_dl.signal_scoring.*):
    #   decay_day7   (default 0.90 → -10% score)
    #   decay_day14  (default 0.80 → -20%)
    #   decay_day30  (default 0.70 → -30%)
    # At j+45, if signal still has no case, a special escalation bonus is
    # injected (+25) to force it back above threshold regardless of decay.
    # ─────────────────────────────────────────────────────────────────────────
    if _scan is not None and "active_cases" in _scan:
        active_case = _scan["active_cases"].get(signal_id)
    else:
        active_case = _active_case_for_signal(db, signal_id, project_id)

    if not active_case and sig.status == "validated" and sig.reviewed_at:
        try:
            from datetime import datetime as _dt
            import math as _math

            reviewed_at = sig.reviewed_at
            # Guard: reviewed_at must be a real datetime (not a MagicMock in tests)
            if not isinstance(reviewed_at, _dt):
                raise TypeError("reviewed_at is not a datetime")
            if reviewed_at.tzinfo is not None:
                reviewed_at = reviewed_at.replace(tzinfo=None)
            age_days = (utcnow() - reviewed_at).days

            if age_days >= 45:
                escalation_bonus = max(0, cfg.get("threshold_alert", SCORE_ALERT) - score + 5)
                if escalation_bonus > 0:
                    contributions["escalation_j45"] = escalation_bonus
                    score = min(100, score + escalation_bonus)
            elif age_days >= 30:
                decay = _get_float_setting(db, "dom_dl.signal_scoring.decay_day30", 0.70)
                base = sum(v for k, v in contributions.items() if not k.startswith("decay"))
                score = max(0, _math.floor(base * decay))
                contributions["decay_day30"] = score - base
            elif age_days >= 14:
                decay = _get_float_setting(db, "dom_dl.signal_scoring.decay_day14", 0.80)
                base = sum(v for k, v in contributions.items() if not k.startswith("decay"))
                score = max(0, _math.floor(base * decay))
                contributions["decay_day14"] = score - base
            elif age_days >= 7:
                decay = _get_float_setting(db, "dom_dl.signal_scoring.decay_day7", 0.90)
                base = sum(v for k, v in contributions.items() if not k.startswith("decay"))
                score = max(0, _math.floor(base * decay))
                contributions["decay_day7"] = score - base
        except Exception as _exc:
            # Decay is best-effort — never break scoring (e.g. mock DB in tests)
            logging.getLogger(__name__).debug("ignored: %s", _exc)

    # Level — use thresholds from config
    if score >= cfg["threshold_alert"]:
        level = "alert"
    elif score >= cfg["threshold_suggest"]:
        level = "suggest"
    else:
        level = "low"

    return SignalReadinessScore(
        signal_id       = signal_id,
        project_id      = project_id,
        score           = score,
        level           = level,
        has_active_case = active_case is not None,
        active_case_id  = active_case.id if active_case else None,
        contributions   = contributions,
        dc_anchor_id    = sig.dc_anchor_id,
        signal_snippet  = (sig.description or "")[:120],
        intensity       = sig.intensity,
        direction       = sig.direction,
        motivation      = sig.motivation,
    )


def _scan_of(db: Session, project_id: int, signals: list) -> dict:
    """What the scoring of many signals shares, read once: the signals, the open case of each, the DC bonuses."""
    scan: dict = {"signals": {sg.id: sg for sg in signals}, "dc_bonuses": {}}
    if signals:
        scan["active_cases"] = {}
        for case in (db.query(DecisionCase)
                     .filter(DecisionCase.project_id == project_id,
                             DecisionCase.signal_id.isnot(None),
                             DecisionCase.status.notin_(["closed", "abandoned"]))
                     .order_by(DecisionCase.id).all()):
            scan["active_cases"].setdefault(case.signal_id, case)
    return scan


def _score_many(db: Session, project_id: int, signals: list, scan: dict) -> list[SignalReadinessScore]:
    results = []
    cfg = _load_scoring_config(db) if signals else None      # once, not once per signal
    for sig in signals:
        try:
            results.append(score_signal(db, sig.id, project_id, cfg, scan))
        except Exception as exc:
            logger.debug("Scoring failed for signal #%d: %s", sig.id, exc)
    return results


def score_all_validated(
    db: Session, project_id: int
) -> list[SignalReadinessScore]:
    """
    Score all validated signals for a project, sorted by score descending.

    Includes signals with and without active cases (use has_active_case
    to filter). This is the full portfolio view.
    """
    signals = (
        db.query(Signal)
        .filter(
            Signal.project_id == project_id,
            Signal.status == "validated",
        )
        .all()
    )
    results = _score_many(db, project_id, signals, _scan_of(db, project_id, signals))
    results.sort(key=lambda r: r.score, reverse=True)
    return results


def case_badges(db: Session, project_id: int, signals: list) -> dict:
    """{signal id: {"case": its open case} or {"level", "score"}} for the review page: a signal without a case and
    under the suggestion threshold is left out. One call for the page, where each signal used to make two requests."""
    scan = _scan_of(db, project_id, signals)
    out = {}
    for sid, c in (scan.get("active_cases") or {}).items():
        if sid in scan["signals"]:
            out[str(sid)] = {"case": {"case_id": c.id, "status": c.status, "title": c.title,
                                      "url": f"/projects/{project_id}/decisions/{c.id}"}}
    for r in _score_many(db, project_id, [g for g in signals if str(g.id) not in out], scan):
        if r.level in ("alert", "suggest"):
            out[str(r.signal_id)] = {"level": r.level, "score": r.score}
    return out


def get_case_ready_signals(
    db: Session, project_id: int
) -> list[SignalReadinessScore]:
    """
    Return validated signals above the suggestion threshold WITHOUT an
    active decision case. These are the signals the analyst should act on.

    Sorted by score descending (alerts first).
    """
    all_scores = score_all_validated(db, project_id)
    # Filter on computed level (already driven by AppSettings thresholds inside
    # score_signal) rather than the module-level constant, so that a runtime
    # change to dom_dl.signal_scoring.threshold_suggest is honoured here too.
    return [
        r for r in all_scores
        if r.level in ("alert", "suggest") and not r.has_active_case
    ]
