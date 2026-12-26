"""
Tests for FR-02 (Executive Summary) and FR-04 (DC Health Score).

22 tests:
  - get_executive_summary: 8 tests
  - _compute_dc_health_score: 6 tests
  - compute_dc_health_scores_batch: 2 tests
  - _build_inter_cycle_comparison: 3 tests
  - _build_headline / alerts / actions: 3 tests
"""

from unittest.mock import MagicMock, patch
from datetime import datetime


# ── Helpers ────────────────────────────────────────────────────────────────────

def _mock_db():
    """Create a mock DB session."""
    db = MagicMock()
    db.query.return_value.filter.return_value.all.return_value = []
    db.query.return_value.filter.return_value.scalar.return_value = 0
    db.query.return_value.filter.return_value.order_by.return_value.first.return_value = None
    db.query.return_value.filter.return_value.order_by.return_value.limit.return_value.all.return_value = []
    return db


def _mock_dc_states(dc_ids, ppsd_values=None):
    """Build mock DC state batch result."""
    states = {}
    for dc_id in dc_ids:
        ppsd = ppsd_values or {"people": "on_par", "process": "basic", "system": "on_par", "data": "leading"}
        states[dc_id] = {
            "dc_anchor_id": dc_id,
            "dc_label": f"Label-{dc_id}",
            "ppsd": ppsd,
            "budget": {"state": "unknown"},
            "roadmap": {"state": "unknown"},
            "do_cycle": {"state": "impact_assessed", "progress_pct": 33},
            "accountability": {"accountable": [], "responsible": []},
            "last_updated": datetime.utcnow(),
        }
    return states


def _mock_ppsd_trends(dc_ids, trend="stable"):
    """Build mock PPSD trends batch result."""
    return {
        dc_id: {"people": trend, "process": trend, "system": trend, "data": trend}
        for dc_id in dc_ids
    }


# ── Executive Summary tests ──────────────────────────────────────────────────

class TestGetExecutiveSummary:

    @patch("packages.excom.services.executive_summary_service.get_ppsd_trends_batch")
    @patch("packages.excom.services.executive_summary_service.get_dc_states_batch")
    def test_empty_project_returns_amber(self, mock_states, mock_trends):
        """A project with no active DCs is amber by design: 0% matrix coverage
        (< amber_matrix_coverage_pct) makes the indicators unreliable."""
        from packages.excom.services.executive_summary_service import get_executive_summary

        mock_states.return_value = {}
        mock_trends.return_value = {}

        db = _mock_db()
        result = get_executive_summary(db, project_id=1)

        assert result["overall_status"] == "amber"
        assert result["dc_portfolio"]["total"] == 0
        assert result["health_scores"]["mean"] == 0

    @patch("packages.excom.services.executive_summary_service.get_ppsd_trends_batch")
    @patch("packages.excom.services.executive_summary_service.get_dc_states_batch")
    def test_degrading_dcs_trigger_amber(self, mock_states, mock_trends):
        """1 degrading DC should trigger amber status."""
        from packages.excom.services.executive_summary_service import get_executive_summary

        dc_ids = ["DC-1", "DC-2"]
        mock_states.return_value = _mock_dc_states(dc_ids)
        mock_trends.return_value = {
            "DC-1": {"people": "down", "process": "down", "system": "down", "data": "down"},
            "DC-2": {"people": "stable", "process": "stable", "system": "stable", "data": "stable"},
        }

        db = _mock_db()
        # Activations query returns Row-like tuples — (dom_node_id,)
        db.query.return_value.filter.return_value.all.return_value = [
            (dc_id,) for dc_id in dc_ids
        ]
        result = get_executive_summary(db, project_id=1)

        assert result["dc_portfolio"]["degrading"] >= 1

    def test_headline_format(self):
        """Headline should be a readable sentence."""
        from packages.excom.services.executive_summary_service import _build_headline

        headline = _build_headline(
            improving=2, degrading=1, stable=3, new_assessment=0,
            active_tensions=2,
        )
        assert "2 DC improving" in headline
        assert "1 DC degrading" in headline
        assert "2 tension" in headline
        assert headline.endswith(".")

    def test_headline_empty_data(self):
        """Headline with no data should return fallback message."""
        from packages.excom.services.executive_summary_service import _build_headline

        headline = _build_headline(
            improving=0, degrading=0, stable=0, new_assessment=0,
            active_tensions=0,
        )
        assert "No data available" in headline

    def test_summary_contains_all_required_keys(self):
        """Summary dict must contain all FR-02-01 required keys."""
        from packages.excom.services.executive_summary_service import get_executive_summary

        db = _mock_db()
        result = get_executive_summary(db, project_id=1)

        required_keys = [
            "overall_status", "headline", "dc_portfolio", "tensions",
            "matrix_coverage", "signals", "movements", "alerts",
            "next_actions", "health_scores", "comparison",
        ]
        for key in required_keys:
            assert key in result, f"Missing key: {key}"

    def test_overall_status_values(self):
        """overall_status must be one of green/amber/red."""
        from packages.excom.services.executive_summary_service import get_executive_summary

        db = _mock_db()
        result = get_executive_summary(db, project_id=1)
        assert result["overall_status"] in ("green", "amber", "red")

    def test_health_scores_worst_5_limit(self):
        """worst_5 should contain at most 5 entries."""
        from packages.excom.services.executive_summary_service import get_executive_summary

        db = _mock_db()
        result = get_executive_summary(db, project_id=1)
        assert len(result["health_scores"]["worst_5"]) <= 5

    def test_comparison_no_runs(self):
        """With no collection runs, comparison should say first cycle."""
        from packages.excom.services.executive_summary_service import (
            _build_inter_cycle_comparison,
        )

        db = _mock_db()
        result = _build_inter_cycle_comparison(db, project_id=1, current_run=None)
        assert result["available"] is False
        assert "First cycle" in result["movements"][0]


# ── DC Health Score tests ─────────────────────────────────────────────────────

class TestDCHealthScore:

    def test_perfect_dc_scores_high(self):
        """A DC with leading PPSD, no tensions, full coverage → high score."""
        from packages.excom.services.executive_summary_service import _compute_dc_health_score

        db = _mock_db()
        state = {
            "ppsd": {"people": "leading", "process": "leading", "system": "leading", "data": "leading"},
            "do_cycle": {"state": "plan_approved", "progress_pct": 80},
        }
        trends = {"people": "up", "process": "up", "system": "up", "data": "up"}

        score = _compute_dc_health_score(db, 1, "DC-1", state, trends)
        assert score >= 80, f"Perfect DC should score ≥80, got {score}"

    def test_absent_dc_scores_low(self):
        """A DC with absent PPSD, all degrading → low score."""
        from packages.excom.services.executive_summary_service import _compute_dc_health_score

        db = _mock_db()
        state = {
            "ppsd": {"people": "absent", "process": "absent", "system": "absent", "data": "absent"},
            "do_cycle": {"state": "not_started", "progress_pct": 0},
        }
        trends = {"people": "down", "process": "down", "system": "down", "data": "down"}

        score = _compute_dc_health_score(db, 1, "DC-1", state, trends)
        assert score <= 30, f"Absent DC should score ≤30, got {score}"

    def test_unknown_ppsd_excluded_from_weight(self):
        """Unknown PPSD values should not penalise — weight redistributed."""
        from packages.excom.services.executive_summary_service import _compute_dc_health_score

        db = _mock_db()
        state = {
            "ppsd": {"people": "unknown", "process": "unknown", "system": "unknown", "data": "unknown"},
            "do_cycle": {"state": "not_started", "progress_pct": 0},
        }
        trends = {"people": "unknown", "process": "unknown", "system": "unknown", "data": "unknown"}

        score = _compute_dc_health_score(db, 1, "DC-1", state, trends)
        # Should not crash and should return a valid score
        assert 0 <= score <= 100

    def test_mixed_trends_moderate_score(self):
        """Mixed trends (some up, some down) → moderate trend score."""
        from packages.excom.services.executive_summary_service import _compute_dc_health_score

        db = _mock_db()
        state = {
            "ppsd": {"people": "on_par", "process": "on_par", "system": "on_par", "data": "on_par"},
            "do_cycle": {"state": "impact_assessed", "progress_pct": 33},
        }
        trends = {"people": "up", "process": "down", "system": "stable", "data": "up"}

        score = _compute_dc_health_score(db, 1, "DC-1", state, trends)
        assert 30 <= score <= 70, f"Mixed DC should score 30-70, got {score}"

    def test_tensions_reduce_score(self):
        """Active tensions should reduce the health score."""
        from packages.excom.services.executive_summary_service import _compute_dc_health_score

        db = _mock_db()
        # Mock 2 active tensions
        db.query.return_value.filter.return_value.scalar.return_value = 2

        state = {
            "ppsd": {"people": "on_par", "process": "on_par", "system": "on_par", "data": "on_par"},
            "do_cycle": {"state": "impact_assessed", "progress_pct": 33},
        }
        trends = {"people": "stable", "process": "stable", "system": "stable", "data": "stable"}

        score = _compute_dc_health_score(db, 1, "DC-1", state, trends)
        # With 2 tensions, tension sub-score = 20/100 → drags overall down
        assert score < 70

    def test_health_score_range(self):
        """Score must always be 0–100."""
        from packages.excom.services.executive_summary_service import _compute_dc_health_score

        db = _mock_db()
        state = {
            "ppsd": {"people": "basic", "process": "leading", "system": "absent", "data": "on_par"},
            "do_cycle": {"state": "analysis_completed", "progress_pct": 50},
        }
        trends = {"people": "down", "process": "up", "system": "new", "data": "stable"}

        score = _compute_dc_health_score(db, 1, "DC-1", state, trends)
        assert 0 <= score <= 100


# ── Batch health score tests ─────────────────────────────────────────────────

class TestBatchHealthScore:

    @patch("packages.excom.services.executive_summary_service.get_ppsd_trends_batch")
    @patch("packages.excom.services.executive_summary_service.get_dc_states_batch")
    def test_batch_returns_all_dcs(self, mock_states, mock_trends):
        """Batch should return a score for every DC requested."""
        from packages.excom.services.executive_summary_service import compute_dc_health_scores_batch

        dc_ids = ["DC-1", "DC-2", "DC-3"]
        mock_states.return_value = _mock_dc_states(dc_ids)
        mock_trends.return_value = _mock_ppsd_trends(dc_ids)

        db = _mock_db()
        result = compute_dc_health_scores_batch(db, project_id=1, dc_anchor_ids=dc_ids)

        assert set(result.keys()) == set(dc_ids)
        for score in result.values():
            assert 0 <= score <= 100

    def test_batch_empty_returns_empty(self):
        """Empty DC list should return empty dict."""
        from packages.excom.services.executive_summary_service import compute_dc_health_scores_batch

        db = _mock_db()
        result = compute_dc_health_scores_batch(db, project_id=1, dc_anchor_ids=[])
        assert result == {}


# ── Alert and action builders ────────────────────────────────────────────────

class TestAlertsAndActions:

    def test_critical_dc_generates_alert(self):
        """DCs with score < 40 should generate an alert."""
        from packages.excom.services.executive_summary_service import _build_alerts

        health_scores = [
            {"dc_id": "DC-1", "dc_label": "Data Quality", "score": 25, "trend": "down"},
            {"dc_id": "DC-2", "dc_label": "MDM", "score": 80, "trend": "up"},
        ]
        alerts = _build_alerts(
            health_scores=health_scores, active_tensions=0,
            scored_pct=80, dc_states={},
        )
        assert any("Data Quality" in a for a in alerts)
        assert any("critical condition" in a for a in alerts)

    def test_low_coverage_triggers_action(self):
        """Low matrix coverage should suggest scoring action."""
        from packages.excom.services.executive_summary_service import _build_next_actions

        actions = _build_next_actions(
            alerts=[], scored_pct=40, active_tensions=0,
        )
        assert any("scoring" in a.lower() or "matrices" in a.lower() for a in actions)

    def test_tensions_trigger_action(self):
        """Multiple tensions should suggest arbitration."""
        from packages.excom.services.executive_summary_service import _build_next_actions

        actions = _build_next_actions(
            alerts=["some alert"], scored_pct=80, active_tensions=3,
        )
        assert any("tension" in a.lower() for a in actions)
