"""Trend entries need the setup (previous) candle to close on the trend side of Magic.

Dec 21 11:00 IST: 10:45 red candle closed ABOVE the red Magic line, so the
11:00 red low-break must NOT arm a SELL. Mirror case for BUY on blue.
"""

from __future__ import annotations

from engine.strategy import LiveStrategy


def _red_strategy(prev_close: float, prev_magic: float) -> LiveStrategy:
    s = LiveStrategy(reentry_gap=3.0, profit_target=5.0, use_broker_pending=True)
    s.state.leg_dir = -1
    s.state.is_bull = False
    s.state.color_streak = 5
    s.state.prev_high = 3665.0
    s.state.prev_low = 3662.0
    s.state.prev_was_red = True
    s.state.prev_magic = prev_magic
    s.state.prev_close = prev_close
    s.state.day_key = "2026-12-21"
    s.state.day_high = 3690.0
    s.state.day_low = 3640.0
    return s


def _sell_bar(s: LiveStrategy):
    return s.on_closed_bar(
        bar_ts=1100,
        open_=3661.5,
        high=3661.8,
        low=3659.0,  # breaks previous low 3662.0
        close=3659.5,  # red, below red Magic line
        magic=3660.0,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-21",
        arms_enabled=True,
        is_bull=False,
    )


def test_sell_blocked_when_setup_candle_closed_above_red_line():
    s = _red_strategy(prev_close=3661.5, prev_magic=3660.0)  # 10:45-style
    d = _sell_bar(s)
    assert not any(p.side == -1 for p in d.new_pending)


def test_sell_armed_when_setup_candle_closed_below_red_line():
    s = _red_strategy(prev_close=3659.0, prev_magic=3660.0)
    d = _sell_bar(s)
    assert any(p.side == -1 and abs(p.level - 3659.0) < 1e-9 for p in d.new_pending)
