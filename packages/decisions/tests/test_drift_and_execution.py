"""
packages/decisions/tests/test_drift_and_execution.py
=====================================================

Tests for:
  - drift_scheduler: _is_due, scheduler lifecycle (start/stop/is_alive)
  - execution_drift_service: on_task_status_changed routing logic

Strategy: pure unit tests with MagicMock — no live DB, no threading.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch


# ── Helpers ──────────────────────────────────────────────────────────────────

def _projection(last_checked_at=None, monitoring_frequency=30, is_active=True):
    p = MagicMock()
    p.id = 1
    p.case_id = 10
    p.is_active = is_active
    p.last_checked_at = last_checked_at
    p.monitoring_frequency = monitoring_frequency
    return p


def _db():
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = None
    db.query.return_value.filter.return_value.all.return_value = []
    return db


# ══════════════════════════════════════════════════════════════════════════════
# drift_scheduler — _is_due
# ══════════════════════════════════════════════════════════════════════════════

class TestIsDue:

    def test_due_if_never_checked(self):
        from packages.decisions.services.drift_scheduler import _is_due
        proj = _projection(last_checked_at=None)
        assert _is_due(proj, datetime.utcnow()) is True

    def test_not_due_if_recently_checked(self):
        from packages.decisions.services.drift_scheduler import _is_due
        proj = _projection(
            last_checked_at=datetime.utcnow() - timedelta(days=5),
            monitoring_frequency=30,
        )
        assert _is_due(proj, datetime.utcnow()) is False

    def test_due_if_overdue(self):
        from packages.decisions.services.drift_scheduler import _is_due
        proj = _projection(
            last_checked_at=datetime.utcnow() - timedelta(days=31),
            monitoring_frequency=30,
        )
        assert _is_due(proj, datetime.utcnow()) is True

    def test_due_exactly_at_boundary(self):
        from packages.decisions.services.drift_scheduler import _is_due
        now = datetime.utcnow()
        proj = _projection(
            last_checked_at=now - timedelta(days=30),
            monitoring_frequency=30,
        )
        # Exactly at boundary — should be due
        assert _is_due(proj, now) is True

    def test_defaults_to_30_day_frequency_when_none(self):
        from packages.decisions.services.drift_scheduler import _is_due
        proj = _projection(
            last_checked_at=datetime.utcnow() - timedelta(days=31),
            monitoring_frequency=None,
        )
        assert _is_due(proj, datetime.utcnow()) is True

    def test_respects_custom_frequency(self):
        from packages.decisions.services.drift_scheduler import _is_due
        proj = _projection(
            last_checked_at=datetime.utcnow() - timedelta(days=8),
            monitoring_frequency=7,
        )
        assert _is_due(proj, datetime.utcnow()) is True

    def test_not_due_with_weekly_frequency_checked_yesterday(self):
        from packages.decisions.services.drift_scheduler import _is_due
        proj = _projection(
            last_checked_at=datetime.utcnow() - timedelta(days=1),
            monitoring_frequency=7,
        )
        assert _is_due(proj, datetime.utcnow()) is False


# ══════════════════════════════════════════════════════════════════════════════
# drift_scheduler — lifecycle
# ══════════════════════════════════════════════════════════════════════════════

class TestSchedulerLifecycle:

    def test_is_alive_returns_false_before_start(self):
        import packages.decisions.services.drift_scheduler as sched
        # Reset state
        sched._thread = None
        assert sched.is_alive() is False

    def test_is_alive_returns_false_for_dead_thread(self):
        import packages.decisions.services.drift_scheduler as sched
        dead_thread = MagicMock()
        dead_thread.is_alive.return_value = False
        sched._thread = dead_thread
        assert sched.is_alive() is False
        sched._thread = None  # cleanup

    def test_is_alive_returns_true_for_live_thread(self):
        import packages.decisions.services.drift_scheduler as sched
        live_thread = MagicMock()
        live_thread.is_alive.return_value = True
        sched._thread = live_thread
        assert sched.is_alive() is True
        sched._thread = None  # cleanup

    def test_stop_sets_stop_event(self):
        import packages.decisions.services.drift_scheduler as sched
        sched._stop_event.clear()
        thread = MagicMock()
        thread.is_alive.return_value = True
        sched._thread = thread
        sched.stop_scheduler()
        assert sched._stop_event.is_set()
        sched._thread = None
        sched._stop_event.clear()


# ══════════════════════════════════════════════════════════════════════════════
# execution_drift_service — on_task_status_changed
# ══════════════════════════════════════════════════════════════════════════════

class TestOnTaskStatusChanged:

    def test_no_op_for_non_trigger_status(self):
        from packages.decisions.services.execution_drift_service import on_task_status_changed
        db = _db()
        result = on_task_status_changed(db, case_id=1, task_id=1,
                                        new_status="pending", user_id=1)
        assert result == []
        db.query.assert_not_called()

    def test_no_op_for_in_progress(self):
        from packages.decisions.services.execution_drift_service import on_task_status_changed
        db = _db()
        result = on_task_status_changed(db, case_id=1, task_id=1,
                                        new_status="in_progress", user_id=1)
        assert result == []

    def test_triggers_drift_check_for_done(self):
        from packages.decisions.services.execution_drift_service import on_task_status_changed
        db = _db()

        proj = MagicMock()
        proj.id = 5
        proj.case_id = 1
        db.query.return_value.filter.return_value.first.return_value = proj

        with patch(
            "packages.decisions.services.consequence_service.check_drift",
            return_value=[]
        ):
            with patch(
                "packages.decisions.services.execution_drift_service.check_drift",
                return_value=[], create=True
            ):
                result = on_task_status_changed(db, case_id=1, task_id=1,
                                                new_status="done", user_id=42)
        assert isinstance(result, list)

    def test_triggers_drift_check_for_blocked(self):
        from packages.decisions.services.execution_drift_service import on_task_status_changed
        db = _db()

        proj = MagicMock()
        proj.id = 5
        proj.case_id = 1
        db.query.return_value.filter.return_value.first.return_value = proj

        with patch(
            "packages.decisions.services.execution_drift_service.check_drift",
            return_value=[], create=True
        ):
            result = on_task_status_changed(db, case_id=1, task_id=1,
                                            new_status="blocked", user_id=1,
                                            blockage_reason="Vendor delayed")
        assert isinstance(result, list)

    def test_triggers_drift_check_for_cancelled(self):
        from packages.decisions.services.execution_drift_service import on_task_status_changed
        db = _db()

        proj = MagicMock()
        proj.id = 5
        proj.case_id = 1
        db.query.return_value.filter.return_value.first.return_value = proj

        with patch(
            "packages.decisions.services.execution_drift_service.check_drift",
            return_value=[], create=True
        ):
            result = on_task_status_changed(db, case_id=1, task_id=1,
                                            new_status="cancelled", user_id=1)
        assert isinstance(result, list)

    def test_returns_empty_when_no_active_projection(self):
        from packages.decisions.services.execution_drift_service import on_task_status_changed
        db = _db()
        # No projection found
        db.query.return_value.filter.return_value.first.return_value = None
        result = on_task_status_changed(db, case_id=1, task_id=1,
                                        new_status="done", user_id=1)
        assert result == []
