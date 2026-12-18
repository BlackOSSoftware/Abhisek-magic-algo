"""System settings: what happens to pendings / positions on mode change or side OFF."""

from __future__ import annotations

from unittest.mock import MagicMock

from engine.loop import LiveEngine
from engine.strategy import PaperLeg, PendingOrder
from shared.config import Settings


def _engine(**overrides) -> LiveEngine:
    eng = LiveEngine(settings=Settings(sim_mode=True, **overrides))
    eng._cancel_broker_pending = MagicMock()  # type: ignore[method-assign]
    eng._close_side = MagicMock()  # type: ignore[method-assign]
    eng._publish = MagicMock()  # type: ignore[method-assign]
    st = eng.strategy.state
    st.pending[1] = PendingOrder(side=1, level=101.0, bar_ts=900)
    st.pending[-1] = PendingOrder(side=-1, level=99.0, bar_ts=900)
    st.legs.append(PaperLeg(side=-1, entry=100.0, sl=105.0, tp=95.0, entry_ts=900))
    return eng


def test_mode_change_defaults_cancel_pending_keep_positions():
    eng = _engine()
    eng._apply_settings({"strategy_mode": "cross_break"}, user_change=True)
    assert eng.strategy.strategy_mode == "cross_break"
    assert eng.strategy.state.pending == {1: None, -1: None}
    eng._close_side.assert_not_called()


def test_mode_change_keep_pending_close_positions():
    eng = _engine(mode_change_cancel_pending=False, mode_change_close_positions=True)
    eng._apply_settings({"strategy_mode": "cross_break"}, user_change=True)
    assert eng.strategy.state.pending[1] is not None
    assert eng.strategy.state.pending[-1] is not None
    eng._cancel_broker_pending.assert_not_called()
    closed_sides = [c.args[0] for c in eng._close_side.call_args_list]
    assert closed_sides == [-1]
    assert eng._close_side.call_args.kwargs["reason"] == "MODE"


def test_side_off_only_touches_that_side():
    eng = _engine(side_off_cancel_pending=True, side_off_close_positions=True)
    eng._apply_settings({"sell_enable": False}, user_change=True)
    assert eng.strategy.state.pending[1] is not None  # BUY untouched
    assert eng.strategy.state.pending[-1] is None
    assert [c.args[0] for c in eng._close_side.call_args_list] == [-1]
    assert eng._close_side.call_args.kwargs["reason"] == "SIDE_OFF"


def test_side_off_keep_everything():
    eng = _engine(side_off_cancel_pending=False, side_off_close_positions=False)
    eng._apply_settings({"sell_enable": False}, user_change=True)
    assert eng.strategy.state.pending[-1] is not None
    eng._close_side.assert_not_called()
    # Later unrelated save must not drop the kept SELL pending
    eng._apply_settings({"profit_target": 6.0}, user_change=True)
    assert eng.strategy.state.pending[-1] is not None


def test_startup_replay_never_closes_or_cancels():
    eng = _engine(mode_change_close_positions=True, side_off_close_positions=True,
                  side_off_cancel_pending=False, mode_change_cancel_pending=True)
    eng._apply_settings({"strategy_mode": "cross_break", "sell_enable": False})
    eng._close_side.assert_not_called()
    assert eng.strategy.state.pending[1] is not None
    assert eng.strategy.state.pending[-1] is not None
