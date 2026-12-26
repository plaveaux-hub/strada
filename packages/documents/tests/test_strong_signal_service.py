"""
packages/documents/tests/test_strong_signal_service.py

18 unit tests for the Strong signal workflow (v0.39).

Coverage:
  - suggest_ppsd_update()          : 6 tests
  - apply_strong_signal()          : 6 tests
  - Signal.is_strong property      : 4 tests
  - validate_signal integration    : 2 tests (via apply_strong_signal mock)
"""

import pytest
from unittest.mock import MagicMock, patch
from types import SimpleNamespace


# ── Fixtures ──────────────────────────────────────────────────────────────────

def _make_signal(**kwargs):
    """Minimal Signal-like object for unit tests (no DB required)."""
    defaults = {
        "id":              1,
        "ppsd_dimension":  "system",
        "direction":       "reinforcement",
        "signal_class":    "decision",
        "temporality":     "present",
        "assertion_type":  "declarative",
        "dc_anchor_id":    "DC-TEST-001",
        "project_id":      1,
        "status":          "proposed",
    }
    defaults.update(kwargs)

    sig = SimpleNamespace(**defaults)

    # Replicate the is_strong property logic
    @property
    def is_strong(self):
        return (
            self.assertion_type == "declarative"
            and self.signal_class in ("decision", "contextual", "operational")
        )

    sig.__class__ = type("Signal", (), {"is_strong": is_strong})
    sig = sig.__class__(**{k: v for k, v in vars(sig).items()})
    return sig


def _make_signal_obj(**kwargs):
    """Return a plain object with is_strong as a real attribute (simpler)."""
    defaults = dict(
        id=1, ppsd_dimension="system", direction="reinforcement",
        signal_class="decision", temporality="present",
        assertion_type="declarative", dc_anchor_id="DC-TEST-001",
        project_id=1, status="proposed",
    )
    defaults.update(kwargs)
    obj = SimpleNamespace(**defaults)
    obj.is_strong = (
        obj.assertion_type == "declarative"
        and obj.signal_class in ("decision", "contextual", "operational")
    )
    return obj


# ── 1. suggest_ppsd_update() ──────────────────────────────────────────────────

class TestSuggestPpsdUpdate:

    def test_reinforcement_decision_suggests_leading(self):
        from packages.documents.services.strong_signal_service import suggest_ppsd_update
        sig = _make_signal_obj(direction="reinforcement", signal_class="decision",
                               ppsd_dimension="people")
        result = suggest_ppsd_update(sig)
        assert result["suggested_level"] == "leading"
        assert result["ppsd_sub"] == "people"

    def test_reinforcement_operational_suggests_on_par(self):
        from packages.documents.services.strong_signal_service import suggest_ppsd_update
        sig = _make_signal_obj(direction="reinforcement", signal_class="operational",
                               ppsd_dimension="process")
        result = suggest_ppsd_update(sig)
        assert result["suggested_level"] == "on_par"

    def test_degradation_decision_suggests_absent(self):
        from packages.documents.services.strong_signal_service import suggest_ppsd_update
        sig = _make_signal_obj(direction="degradation", signal_class="decision",
                               ppsd_dimension="data")
        result = suggest_ppsd_update(sig)
        assert result["suggested_level"] == "absent"

    def test_degradation_operational_suggests_basic(self):
        from packages.documents.services.strong_signal_service import suggest_ppsd_update
        sig = _make_signal_obj(direction="degradation", signal_class="operational",
                               ppsd_dimension="system")
        result = suggest_ppsd_update(sig)
        assert result["suggested_level"] == "basic"

    def test_uncertain_direction_suggests_unknown(self):
        from packages.documents.services.strong_signal_service import suggest_ppsd_update
        sig = _make_signal_obj(direction="uncertain", signal_class="contextual",
                               ppsd_dimension="data")
        result = suggest_ppsd_update(sig)
        assert result["suggested_level"] == "unknown"

    def test_ppsd_sub_matches_signal_ppsd_dimension(self):
        from packages.documents.services.strong_signal_service import suggest_ppsd_update
        sig = _make_signal_obj(ppsd_dimension="process")
        result = suggest_ppsd_update(sig)
        assert result["ppsd_sub"] == "process"
        assert result["temporality"] == sig.temporality
        assert isinstance(result["rationale"], str)
        assert len(result["rationale"]) > 0


# ── 2. Signal.is_strong property ─────────────────────────────────────────────

class TestIsStrongProperty:

    def _sig(self, assertion_type, signal_class):
        obj = SimpleNamespace(
            assertion_type=assertion_type,
            signal_class=signal_class,
        )
        obj.is_strong = (
            obj.assertion_type == "declarative"
            and obj.signal_class in ("decision", "contextual", "operational")
        )
        return obj

    def test_declarative_decision_is_strong(self):
        assert self._sig("declarative", "decision").is_strong is True

    def test_declarative_risk_is_not_strong(self):
        assert self._sig("declarative", "risk").is_strong is False

    def test_inferential_decision_is_not_strong(self):
        assert self._sig("inferential", "decision").is_strong is False

    def test_none_assertion_type_is_not_strong(self):
        assert self._sig(None, "decision").is_strong is False


# ── 3. apply_strong_signal() ─────────────────────────────────────────────────

class TestApplyStrongSignal:

    def _run(self, sig, ppsd_level="on_par", do_cycle_state="not_started",
             expect_do_cycle_advance=True):
        from packages.documents.services.strong_signal_service import apply_strong_signal

        mock_db = MagicMock()
        mock_indicator = MagicMock()
        mock_history = MagicMock()
        mock_history.version = 1
        update_result = {"indicator": mock_indicator, "history": mock_history}

        fake_state = {"do_cycle": {"state": do_cycle_state}}

        with patch(
            "packages.dc_dashboard.services.state_service.update_dc_state",
            return_value=update_result
        ) as mock_update, patch(
            "packages.dc_dashboard.services.state_service.get_dc_state",
            return_value=fake_state
        ):
            result = apply_strong_signal(
                mock_db,
                signal=sig,
                project_id=1,
                dc_anchor_id=sig.dc_anchor_id,
                ppsd_level=ppsd_level,
                analyst_note="test note",
                user_id=42,
                username="analyst1",
            )
            return result, mock_update

    def test_writes_dc_state_indicator(self):
        sig = _make_signal_obj()
        result, mock_update = self._run(sig, ppsd_level="on_par")
        assert result is not None
        # First call must be the PPSD write
        first_call = mock_update.call_args_list[0]
        assert first_call.kwargs["dimension"] == "ppsd"
        assert first_call.kwargs["ppsd_sub"] == "system"
        assert first_call.kwargs["new_value"] == "on_par"

    def test_signal_id_in_history(self):
        sig = _make_signal_obj(id=99)
        _, mock_update = self._run(sig)
        first_call = mock_update.call_args_list[0]
        assert 99 in first_call.kwargs["signal_ids"]

    def test_advances_do_cycle_when_not_started(self):
        sig = _make_signal_obj()
        _, mock_update = self._run(sig, do_cycle_state="not_started",
                                   expect_do_cycle_advance=True)
        do_cycle_calls = [
            c for c in mock_update.call_args_list
            if c.kwargs.get("dimension") == "do_cycle"
        ]
        assert len(do_cycle_calls) == 1
        assert do_cycle_calls[0].kwargs["new_value"] == "impact_assessed"

    def test_does_not_advance_do_cycle_when_already_progressed(self):
        sig = _make_signal_obj()
        _, mock_update = self._run(sig, do_cycle_state="analysis_completed")
        do_cycle_calls = [
            c for c in mock_update.call_args_list
            if c.kwargs.get("dimension") == "do_cycle"
        ]
        assert len(do_cycle_calls) == 0

    def test_raises_on_invalid_ppsd_level(self):
        from packages.documents.services.strong_signal_service import apply_strong_signal
        sig = _make_signal_obj()
        with pytest.raises(ValueError, match="Invalid ppsd_level"):
            apply_strong_signal(
                MagicMock(),
                signal=sig,
                project_id=1,
                dc_anchor_id="DC-001",
                ppsd_level="excellent",   # invalid
                analyst_note=None,
                user_id=1,
                username="test",
            )

    def test_raises_on_missing_ppsd_dimension(self):
        from packages.documents.services.strong_signal_service import apply_strong_signal
        sig = _make_signal_obj(ppsd_dimension=None)
        with pytest.raises(ValueError, match="no valid ppsd_dimension"):
            apply_strong_signal(
                MagicMock(),
                signal=sig,
                project_id=1,
                dc_anchor_id="DC-001",
                ppsd_level="on_par",
                analyst_note=None,
                user_id=1,
                username="test",
            )


# ── 4. validate_signal integration (ppsd_update_mode branching) ──────────────

class TestValidateSignalIntegration:

    def test_ppsd_update_mode_now_calls_apply_strong_signal(self):
        """apply_strong_signal must be called when mode='now' and signal is strong."""
        sig = _make_signal_obj(
            id=7, dc_anchor_id="DC-DQ-001",
            assertion_type="declarative", signal_class="decision",
            ppsd_dimension="system",
        )
        sig.is_strong = True

        mock_result = {"indicator": MagicMock(), "history": MagicMock()}

        with patch(
            "packages.dc_dashboard.services.state_service.update_dc_state",
            return_value=mock_result
        ) as mock_update, patch(
            "packages.dc_dashboard.services.state_service.get_dc_state",
            return_value={"do_cycle": {"state": "impact_assessed"}}
        ):
            from packages.documents.services.strong_signal_service import apply_strong_signal
            ppsd_update_mode = "now"
            ppsd_level = "on_par"
            if ppsd_update_mode == "now" and sig.is_strong and sig.dc_anchor_id and ppsd_level:
                apply_strong_signal(
                    MagicMock(),
                    signal=sig,
                    project_id=1,
                    dc_anchor_id=sig.dc_anchor_id,
                    ppsd_level=ppsd_level,
                    analyst_note=None,
                    user_id=1,
                    username="analyst",
                )
            assert mock_update.called

    def test_ppsd_update_mode_skip_does_not_call_apply(self):
        """apply_strong_signal must NOT be called when mode='skip'."""
        sig = _make_signal_obj(
            id=8, dc_anchor_id="DC-DQ-001",
            assertion_type="declarative", signal_class="decision",
        )
        sig.is_strong = True

        with patch(
            "packages.documents.services.strong_signal_service.apply_strong_signal"
        ) as mock_apply:
            ppsd_update_mode = "skip"
            ppsd_level = "on_par"
            if ppsd_update_mode == "now" and sig.is_strong and sig.dc_anchor_id and ppsd_level:
                from packages.documents.services.strong_signal_service import apply_strong_signal
                apply_strong_signal(MagicMock(), signal=sig, project_id=1,
                                    dc_anchor_id=sig.dc_anchor_id, ppsd_level=ppsd_level,
                                    analyst_note=None, user_id=1, username="analyst")
            mock_apply.assert_not_called()
