"""Live Trend Break must never arm a same-side entry while the chart signal is still open."""

from __future__ import annotations

import pandas as pd

from tests.test_market_order_live import _engine, _tick

BAR = pd.Series(
    {
        "time": pd.Timestamp("2026-12-23 20:45", tz="UTC"),
        "open": 3605.70,
        "high": 3608.19,
        "low": 3605.37,
        "close": 3606.58,
    }
)


def _close_green_bar(eng, running_side):
    eng.magic.update_bar = lambda **kw: {  # type: ignore[method-assign]
        "magic": 3600.44, "is_bull": True, "step_up": False, "step_dn": False,
    }
    eng._trend_break_frame = lambda: pd.DataFrame({"x": [0, 1]})  # type: ignore[method-assign]
    eng._chart_running_side = lambda closed: running_side  # type: ignore[method-assign]
    eng._on_closed_bar(BAR)


def test_lost_guard_mid_chart_buy_does_not_arm_or_trade():
    eng, broker, events = _engine()
    st = eng.strategy.state
    st.skip_trend_side, st.skip_from_chart = 0, False  # guard lost (TF switch / restart)
    _close_green_bar(eng, running_side=1)
    assert st.pending[1] is None
    assert not any(k == "signal_armed" for k, _ in events)
    assert any(k == "arm_blocked_chart_running" for k, _ in events)
    assert st.skip_trend_side == 1 and st.skip_from_chart is True
    _tick(eng, broker, 3608.37, 3608.52, hi=3608.52, lo=3606.26)
    assert not [c for c in broker.calls if c[0] == "market"]


def test_fresh_signal_still_arms_when_no_chart_signal_running():
    eng, broker, events = _engine()
    _close_green_bar(eng, running_side=0)
    p = eng.strategy.state.pending[1]
    assert p is not None and abs(p.level - 3608.19) < 1e-9
    assert any(k == "signal_armed" for k, _ in events)
    _tick(eng, broker, 3608.37, 3608.52, hi=3608.52, lo=3606.26)
    assert [c[1] for c in broker.calls if c[0] == "market"] == [1]


def test_opposite_chart_signal_does_not_block_new_buy():
    eng, _, events = _engine()
    _close_green_bar(eng, running_side=-1)
    assert eng.strategy.state.pending[1] is not None
    assert not any(k == "arm_blocked_chart_running" for k, _ in events)
