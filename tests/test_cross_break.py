"""Cross Break mode: Magic cross candle → next-bar break, SL = cross candle extreme."""

from __future__ import annotations

import pandas as pd

from engine.arm_signals import cross_break_setup, strategy_arm_flags
from engine.strategy import LiveStrategy

DAY = "2026-12-18"


def _bar(s: LiveStrategy, ts: int, o: float, h: float, l: float, c: float, magic: float, *, bull: bool,
         step_up: bool = False, step_dn: bool = False, in_session: bool = True):
    return s.on_closed_bar(
        bar_ts=ts,
        open_=o,
        high=h,
        low=l,
        close=c,
        magic=magic,
        step_up=step_up,
        step_dn=step_dn,
        in_session=in_session,
        day_key=DAY,
        arms_enabled=True,
        is_bull=bull,
    )


def _cross_strategy() -> LiveStrategy:
    return LiveStrategy(
        reentry_gap=3.0, profit_target=5.0, use_broker_pending=True, strategy_mode="cross_break"
    )


def test_setup_buy_on_cross_up_close_above():
    side, level, sl = cross_break_setup(
        open_=99.0, high=102.0, low=98.5, close=101.0, magic=97.0, prev_magic=100.0, prev_close=99.2
    )
    assert (side, level, sl) == (1, 102.0, 98.5)


def test_setup_sell_on_cross_down_close_below():
    side, level, sl = cross_break_setup(
        open_=101.0, high=101.5, low=97.0, close=98.0, magic=103.0, prev_magic=100.0, prev_close=100.8
    )
    assert (side, level, sl) == (-1, 97.0, 101.5)


def test_setup_sell_blocked_while_line_blue():
    side, _, _ = cross_break_setup(
        open_=3685.88, high=3690.32, low=3672.23, close=3672.57,
        magic=3675.184, prev_magic=3675.184, prev_close=3685.82, is_bull=True,
    )
    assert side == 0


def test_setup_buy_blocked_while_line_red():
    side, _, _ = cross_break_setup(
        open_=99.0, high=102.0, low=98.5, close=101.0, magic=97.0, prev_magic=100.0, prev_close=99.2,
        is_bull=False,
    )
    assert side == 0


def test_setup_ignores_wick_touch_without_cross():
    # Opened above the line, dipped through, closed above → not a cross
    side, _, _ = cross_break_setup(
        open_=101.0, high=102.0, low=99.0, close=101.5, magic=100.2, prev_magic=100.0, prev_close=101.2
    )
    assert side == 0


def test_setup_closes_back_below_is_not_buy():
    side, _, _ = cross_break_setup(
        open_=99.0, high=101.0, low=98.0, close=99.5, magic=100.5, prev_magic=100.0, prev_close=99.0
    )
    assert side == 0


def test_live_first_blue_bar_arms_buy_with_candle_sl():
    s = _cross_strategy()
    _bar(s, 900, 99.5, 100.0, 99.0, 99.2, 100.5, bull=False)  # below red line
    d = _bar(s, 1800, 99.3, 102.0, 98.8, 101.4, 97.5, bull=True, step_up=True)  # first blue
    assert len(d.new_pending) == 1
    p = d.new_pending[0]
    assert p.side == 1 and p.level == 102.0 and p.sl == 98.8
    assert s.sl_for_pending(p, 1, 102.0) == 98.8
    assert d.step_close_sides == [] and d.signal_close_sides == []


def test_live_stop_expires_after_next_candle():
    s = _cross_strategy()
    _bar(s, 900, 99.5, 100.0, 99.0, 99.2, 100.5, bull=False)
    _bar(s, 1800, 99.3, 102.0, 98.8, 101.4, 97.5, bull=True)
    d = _bar(s, 2700, 101.4, 101.9, 100.9, 101.6, 97.8, bull=True)  # never broke 102
    assert [p.side for p in d.expired_pendings] == [1]
    assert s.state.pending.get(1) is None
    assert d.new_pending == []


def test_live_no_gap_and_no_step_exit():
    s = _cross_strategy()
    s.state.last_arm_px[-1] = 100.0  # would block in classic gap
    _bar(s, 900, 99.0, 99.5, 98.5, 99.2, 98.0, bull=True)
    d = _bar(s, 1800, 99.2, 99.6, 96.5, 97.0, 101.0, bull=False, step_dn=True)  # cross down
    assert [(p.side, p.level, p.sl) for p in d.new_pending] == [(-1, 96.5, 99.6)]
    assert d.step_close_sides == []


def test_classic_default_unchanged_mode():
    s = LiveStrategy(reentry_gap=3.0, profit_target=5.0)
    assert s.strategy_mode == "classic"
    s.apply_settings(strategy_mode="bogus")
    assert s.strategy_mode == "classic"


def _df(rows):
    t0 = pd.Timestamp("2026-12-18 04:00", tz="UTC")  # 09:30 IST, inside session
    out = []
    for k, (o, h, l, c, m, bull) in enumerate(rows):
        out.append(
            {"time": t0 + pd.Timedelta(minutes=15 * k), "open": o, "high": h, "low": l,
             "close": c, "magic_trend": m, "is_bull": bull}
        )
    return pd.DataFrame(out)


def test_chart_buy_fill_then_target():
    df = _df([
        (99.5, 100.0, 99.0, 99.2, 100.5, False),
        (99.3, 102.0, 98.8, 101.4, 97.5, True),   # cross → BUY arm @102
        (101.5, 103.0, 101.2, 102.8, 97.8, True),  # fills 102
        (102.8, 107.5, 102.5, 107.0, 98.0, True),  # TP 107
    ])
    buy, sell, exb, exs, tpb, tps = strategy_arm_flags(df, profit_target=5.0, strategy_mode="cross_break")
    assert list(buy) == [False, True, False, False]
    assert not sell.any() and not exs.any() and not tps.any()
    assert list(tpb) == [False, False, False, True]
    assert not exb.any()


def test_chart_buy_stop_loss_paints_exit():
    df = _df([
        (99.5, 100.0, 99.0, 99.2, 100.5, False),
        (99.3, 102.0, 98.8, 101.4, 97.5, True),
        (101.5, 102.5, 101.2, 101.6, 97.8, True),  # fills 102
        (101.6, 101.7, 98.5, 98.9, 97.9, True),   # SL 98.8
    ])
    buy, _, exb, _, tpb, _ = strategy_arm_flags(df, profit_target=5.0, strategy_mode="cross_break")
    assert buy[1]
    assert list(exb) == [False, False, False, True]
    assert not tpb.any()


def test_chart_unfilled_next_bar_no_late_fill():
    df = _df([
        (99.5, 100.0, 99.0, 99.2, 100.5, False),
        (99.3, 102.0, 98.8, 101.4, 97.5, True),
        (101.4, 101.9, 100.9, 101.6, 97.8, True),  # no break
        (101.6, 110.0, 101.5, 109.0, 98.0, True),  # late break must not fill
    ])
    _, _, exb, _, tpb, _ = strategy_arm_flags(df, profit_target=5.0, strategy_mode="cross_break")
    assert not tpb.any() and not exb.any()
