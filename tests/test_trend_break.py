"""Trend Break mode: colour candle on the Magic side → next candle breaks it → trade."""

from __future__ import annotations

import pandas as pd

from engine.arm_signals import strategy_arm_flags, trend_break_setup
from engine.strategy import LiveStrategy, PaperLeg

DAY = "2026-12-18"


def _bar(s: LiveStrategy, ts: int, o: float, h: float, l: float, c: float, magic: float, *, bull: bool):
    return s.on_closed_bar(
        bar_ts=ts,
        open_=o,
        high=h,
        low=l,
        close=c,
        magic=magic,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key=DAY,
        arms_enabled=True,
        is_bull=bull,
    )


def _trend_strategy() -> LiveStrategy:
    return LiveStrategy(
        reentry_gap=3.0, profit_target=5.0, use_broker_pending=True, strategy_mode="trend_break"
    )


def _df(rows):
    t0 = pd.Timestamp("2026-12-18 09:30", tz="UTC")  # 09:30 MT5, inside session
    out = []
    for k, (o, h, l, c, m, bull) in enumerate(rows):
        out.append(
            {"time": t0 + pd.Timedelta(minutes=15 * k), "open": o, "high": h, "low": l,
             "close": c, "magic_trend": m, "is_bull": bull}
        )
    return pd.DataFrame(out)


def _flags(df):
    return strategy_arm_flags(df, profit_target=5.0, strategy_mode="trend_break")


def test_setup_green_above_blue_is_buy_at_high():
    assert trend_break_setup(
        open_=100.0, high=103.0, low=99.5, close=102.0, magic=98.0, is_bull=True
    ) == (1, 103.0)


def test_setup_red_below_red_is_sell_at_low():
    assert trend_break_setup(
        open_=100.0, high=100.5, low=96.0, close=97.0, magic=101.0, is_bull=False
    ) == (-1, 96.0)


def test_setup_needs_matching_line_colour():
    assert trend_break_setup(
        open_=100.0, high=103.0, low=99.5, close=102.0, magic=98.0, is_bull=False
    )[0] == 0
    assert trend_break_setup(
        open_=100.0, high=100.5, low=96.0, close=97.0, magic=101.0, is_bull=True
    )[0] == 0


def test_setup_red_candle_closed_above_red_line_is_not_sell():
    assert trend_break_setup(
        open_=104.0, high=104.5, low=101.0, close=102.0, magic=101.5, is_bull=False
    )[0] == 0


def test_setup_green_candle_closed_below_blue_line_is_not_buy():
    assert trend_break_setup(
        open_=96.0, high=99.0, low=95.5, close=97.5, magic=98.0, is_bull=True
    )[0] == 0


def test_setup_wrong_candle_colour_is_nothing():
    # red candle above blue line → no BUY; green candle below red line → no SELL
    assert trend_break_setup(
        open_=103.0, high=103.5, low=101.0, close=102.0, magic=98.0, is_bull=True
    )[0] == 0
    assert trend_break_setup(
        open_=96.0, high=98.0, low=95.5, close=97.0, magic=101.0, is_bull=False
    )[0] == 0


def test_chart_sell_marker_on_execution_candle_with_target_same_candle():
    df = _df([
        (101.0, 101.5, 99.0, 99.5, 102.0, False),   # red below red line → SELL stop @99
        (99.4, 99.6, 93.5, 94.0, 101.8, False),     # breaks 99 → SELL, 94 = TG same candle
    ])
    buy, sell, exb, exs, tpb, tps = _flags(df)
    assert list(sell) == [False, True]
    assert list(tps) == [False, True]
    assert not buy.any() and not exb.any() and not exs.any() and not tpb.any()


def test_chart_unfilled_setup_stays_until_later_break_or_flip():
    # Setup at bar 0 (@103), bar 1 doesn't break, bar 2 (red) doesn't break,
    # bar 3 breaks 102.8 (from bar 1's newer setup) → BUY fills on bar 3.
    df = _df([
        (100.0, 103.0, 99.5, 102.0, 98.0, True),    # BUY stop @103
        (102.0, 102.8, 101.5, 102.5, 98.2, True),   # no break → newer BUY stop @102.8
        (102.5, 102.6, 101.0, 101.2, 98.4, True),   # red candle, no break → stop @102.8 stays
        (101.2, 104.0, 101.0, 103.5, 98.6, True),   # breaks 102.8 → BUY fills!
    ])
    buy, sell, exb, exs, tpb, tps = _flags(df)
    assert list(buy) == [False, False, False, True]
    assert not sell.any() and not tpb.any() and not exb.any()


def test_chart_unfilled_setup_cancelled_on_colour_flip():
    df = _df([
        (100.0, 103.0, 99.5, 102.0, 98.0, True),    # BUY stop @103
        (102.0, 102.5, 99.0, 99.5, 104.0, False),   # flips red → BUY stop cancelled
        (99.5, 110.0, 99.4, 109.0, 104.0, False),   # goes above 103 on red line → no BUY
    ])
    buy, *_ = _flags(df)
    assert not buy.any()


def test_chart_no_buy_after_red_candle():
    # Red candle then a candle breaking its high → not a BUY (setup must be green)
    df = _df([
        (103.0, 103.5, 101.0, 102.0, 98.0, True),   # red above blue line
        (102.0, 104.0, 101.8, 103.8, 98.2, True),   # breaks 103.5 — no trade
    ])
    buy, *_ = _flags(df)
    assert not buy.any()


def test_chart_opposite_fill_reverses_with_exit():
    df = _df([
        (100.0, 103.0, 99.5, 102.0, 98.0, True),     # BUY stop @103
        (102.0, 104.0, 101.9, 103.5, 98.5, True),    # BUY fills 103 (TP 108)
        (103.5, 103.6, 100.0, 100.2, 104.0, False),  # red below red line → SELL stop @100
        (100.2, 100.3, 99.0, 99.5, 103.8, False),    # SELL fills 100 → EXIT BUY same candle
    ])
    buy, sell, exb, exs, tpb, tps = _flags(df)
    assert list(buy) == [False, True, False, False]
    assert list(sell) == [False, False, False, True]
    assert list(exb) == [False, False, False, True]
    assert not tpb.any() and not tps.any() and not exs.any()


def test_chart_same_side_setup_ignored_while_in_trade():
    df = _df([
        (100.0, 103.0, 99.5, 102.0, 98.0, True),     # BUY stop @103
        (102.0, 104.0, 101.9, 103.8, 98.5, True),    # BUY fills 103, new green setup ignored
        (103.8, 105.0, 103.5, 104.5, 99.0, True),    # breaks 104 but already long
    ])
    buy, *_ = _flags(df)
    assert list(buy) == [False, True, False]


def test_chart_day_extreme_sl_paints_exit():
    df = _df([
        (99.3, 99.4, 97.0, 99.0, 98.0, True),        # red, day low 97
        (99.0, 103.0, 98.9, 102.0, 98.2, True),      # BUY stop @103
        (102.0, 104.0, 101.9, 103.8, 98.5, True),    # BUY fills 103, SL = 97
        (103.8, 103.9, 96.5, 97.0, 98.0, True),      # hits 97 → EXIT
    ])
    buy, _, exb, _, tpb, _ = _flags(df)
    assert buy[2]
    assert list(exb) == [False, False, False, True]
    assert not tpb.any()


def test_live_arms_stop_with_sl_from_settings_and_stays_until_flip():
    s = _trend_strategy()
    _bar(s, 900, 99.0, 99.4, 97.0, 99.2, 98.0, bull=True)
    d = _bar(s, 1800, 99.2, 103.0, 99.0, 102.0, 98.2, bull=True)
    assert [(p.side, p.level) for p in d.new_pending] == [(1, 103.0)]
    assert s.sl_for_pending(d.new_pending[0], 1, 103.0) == 97.0
    # Red candle on blue line, no break → stop stays active
    d = _bar(s, 2700, 102.0, 102.8, 101.5, 101.6, 98.4, bull=True)
    assert d.expired_pendings == []
    assert s.state.pending.get(1) is not None and s.state.pending[1].level == 103.0
    # Line flips red → BUY stop cancelled
    d = _bar(s, 3600, 101.6, 101.8, 99.0, 99.5, 104.0, bull=False)
    assert [p.side for p in d.expired_pendings] == [1]
    assert s.state.pending.get(1) is None


def test_live_no_arm_for_red_candle_or_wrong_side_close():
    s = _trend_strategy()
    d = _bar(s, 900, 103.0, 103.5, 101.0, 102.0, 98.0, bull=True)  # red above blue
    assert d.new_pending == []
    d = _bar(s, 1800, 104.0, 104.5, 101.0, 102.0, 101.5, bull=False)  # red above red line
    assert d.new_pending == []


def test_live_skips_same_side_while_leg_open_but_arms_opposite():
    s = _trend_strategy()
    s.state.legs.append(PaperLeg(side=1, entry=103.0, sl=97.0, tp=108.0, entry_ts=0, ticket=1))
    d = _bar(s, 900, 100.0, 103.0, 99.5, 102.0, 98.0, bull=True)
    assert d.new_pending == []
    d = _bar(s, 1800, 103.5, 103.6, 100.0, 100.2, 104.0, bull=False)
    assert [(p.side, p.level) for p in d.new_pending] == [(-1, 100.0)]
    assert d.signal_close_sides == [] and d.step_close_sides == []


def test_chart_after_tg_same_trend_needs_magic_touch():
    df = _df([
        (100.0, 103.0, 99.5, 102.0, 98.0, True),     # first BUY setup @103
        (102.0, 109.0, 101.9, 108.5, 98.5, True),    # BUY fills 103, TG 108 same bar
        (108.5, 111.0, 108.0, 110.5, 100.0, True),   # green away from Magic → no setup
        (110.5, 113.0, 110.0, 112.5, 102.0, True),   # breaks 111 but no trade
        (104.0, 106.0, 101.5, 105.5, 102.0, True),   # touches Magic 102, green close > 102 → BUY setup @106
        (105.5, 107.0, 105.0, 106.8, 102.5, True),   # breaks 106 → BUY fills!
    ])
    buy, sell, exb, exs, tpb, tps = _flags(df)
    assert list(buy) == [False, True, False, False, False, True]
    assert list(tpb) == [False, True, False, False, False, False]
    assert not sell.any()


def test_chart_after_tg_trend_flip_resets_touch_requirement():
    df = _df([
        (100.0, 103.0, 99.5, 102.0, 98.0, True),     # BUY setup @103
        (102.0, 109.0, 101.9, 108.5, 98.5, True),    # BUY fills 103, TG 108
        (105.0, 105.5, 102.0, 103.0, 107.0, False),  # flips red, away from Magic 107 → SELL setup @102
        (103.0, 103.2, 101.0, 101.5, 106.5, False),  # breaks 102 → SELL fills
    ])
    buy, sell, _, _, tpb, _ = _flags(df)
    assert list(buy) == [False, True, False, False]
    assert list(sell) == [False, False, False, True]
    assert list(tpb) == [False, True, False, False]


def test_live_need_touch_after_tg_and_reset_on_flip():
    s = _trend_strategy()
    _bar(s, 900, 100.0, 103.0, 99.5, 102.0, 98.0, bull=True)
    s.state.need_touch_side = 1
    # Away from Magic → blocked
    d = _bar(s, 1800, 108.5, 111.0, 108.0, 110.5, 100.0, bull=True)
    assert d.new_pending == []
    # Touches Magic → armed, and the touch clears the rule
    d = _bar(s, 2700, 104.0, 106.0, 99.5, 105.5, 100.0, bull=True)
    assert [(p.side, p.level) for p in d.new_pending] == [(1, 106.0)]
    assert s.state.need_touch_side == 0


def test_live_colour_flip_without_touch_keeps_rule():
    s = _trend_strategy()
    _bar(s, 900, 100.0, 103.0, 99.5, 102.0, 98.0, bull=True)
    s.state.need_touch_side = 1
    _bar(s, 1800, 108.0, 108.5, 107.0, 107.5, 99.0, bull=False)  # red line, no touch
    assert s.state.need_touch_side == 1
    d = _bar(s, 2700, 107.5, 110.0, 107.0, 109.5, 99.5, bull=True)  # green, no touch
    assert d.new_pending == []


def test_chart_touch_after_tg_reopens_buys_on_later_candles():
    # 21-Dec 06:30 case: after TG, a candle touches the blue line (red, no setup);
    # a later green candle above the line (no touch itself) is a normal BUY setup.
    df = _df([
        (100.0, 103.0, 99.5, 102.0, 98.0, True),     # BUY setup @103
        (102.0, 109.0, 101.9, 108.5, 98.5, True),    # BUY fills, TG 108
        (108.0, 108.5, 98.8, 99.2, 99.0, True),      # red, touches line 99 → touch done
        (99.5, 102.0, 99.4, 101.5, 99.2, True),      # green above line, no touch → BUY setup @102
        (101.5, 102.5, 101.0, 102.2, 99.4, True),    # breaks 102 → BUY
    ])
    buy, *_ = _flags(df)
    assert list(buy) == [False, True, False, False, True]


def test_live_touch_after_tg_clears_requirement():
    s = _trend_strategy()
    s.state.need_touch_side = 1
    _bar(s, 900, 108.0, 108.5, 98.8, 99.2, 99.0, bull=True)  # red, touches line
    assert s.state.need_touch_side == 0
    d = _bar(s, 1800, 99.5, 102.0, 99.4, 101.5, 99.2, bull=True)
    assert [(p.side, p.level) for p in d.new_pending] == [(1, 102.0)]


def test_chart_one_candle_colour_flicker_without_touch_keeps_rule():
    # 17-Dec 11:15 case: TG BUY, line flickers red for one candle that closes
    # above it without touching → next green candle away from the line stays blocked.
    df = _df([
        (100.0, 103.0, 99.5, 102.0, 98.0, True),     # BUY setup @103
        (102.0, 109.0, 101.9, 108.5, 98.5, True),    # BUY fills, TG 108
        (108.0, 108.5, 107.0, 107.5, 99.0, False),   # line red, no touch, close above line
        (107.5, 110.0, 107.0, 109.5, 99.5, True),    # blue, green, no touch → blocked
        (109.5, 110.5, 109.0, 110.2, 100.0, True),   # breaks 110 → no trade
    ])
    buy, sell, _, _, tpb, _ = _flags(df)
    assert list(buy) == [False, True, False, False, False]
    assert not sell.any()
    assert list(tpb) == [False, True, False, False, False]


def test_chart_reverse_only_no_tg_exits_on_day_extreme_sl():
    df = _df([
        (100.0, 103.0, 99.5, 102.0, 98.0, True),     # BUY setup @103
        (102.0, 120.0, 101.9, 118.0, 98.5, True),    # BUY fills 103 (SL = day low 99.5); +17 pts, NO TG
        (118.0, 119.0, 80.0, 115.0, 98.5, True),     # dips below 99.5 → SL EXIT BUY
        (115.0, 116.0, 95.0, 96.0, 100.0, False),    # red below red line → SELL setup @95
        (96.0, 96.5, 90.0, 91.0, 99.5, False),       # breaks 95 → SELL fills (flat, no EXIT)
    ])
    buy, sell, exb, exs, tpb, tps = strategy_arm_flags(
        df, profit_target=5.0, strategy_mode="trend_break", tp_mode="reverse_only"
    )
    assert list(buy) == [False, True, False, False, False]
    assert list(sell) == [False, False, False, False, True]
    assert list(exb) == [False, False, True, False, False]
    assert not exs.any() and not tpb.any() and not tps.any()


def test_chart_reverse_only_opposite_fill_reverses_before_sl():
    df = _df([
        (100.0, 103.0, 99.5, 102.0, 98.0, True),     # BUY setup @103
        (102.0, 120.0, 101.9, 118.0, 98.5, True),    # BUY fills 103 (SL 99.5), NO TG
        (115.0, 116.0, 100.0, 101.0, 102.0, False),  # red below red line → SELL setup @100
        (101.0, 101.5, 99.8, 99.9, 101.5, False),    # breaks 100 → SELL fills + EXIT BUY
    ])
    buy, sell, exb, exs, tpb, tps = strategy_arm_flags(
        df, profit_target=5.0, strategy_mode="trend_break", tp_mode="reverse_only"
    )
    assert list(buy) == [False, True, False, False]
    assert list(sell) == [False, False, False, True]
    assert list(exb) == [False, False, False, True]
    assert not tpb.any() and not tps.any()


def test_live_reverse_only_sends_day_extreme_sl_and_no_tp():
    s = LiveStrategy(
        reentry_gap=3.0,
        profit_target=5.0,
        use_broker_pending=True,
        strategy_mode="trend_break",
        tp_mode="reverse_only",
    )
    d = _bar(s, 900, 100.0, 103.0, 99.5, 102.0, 98.0, bull=True)
    assert len(d.new_pending) == 1
    p = d.new_pending[0]
    assert s.sl_for_pending(p, 1, 103.0) == 99.5  # day low
    assert s._tp_for(1, 103.0) == 0.0


def test_live_skip_trend_side_blocks_until_opposite_flip():
    s = _trend_strategy()
    s.state.skip_trend_side = -1
    # Red candle below red line while skip_trend_side == -1 → must NOT arm SELL
    d1 = _bar(s, 900, 100.0, 100.5, 97.0, 98.0, 102.0, bull=False)
    assert d1.new_pending == []
    assert s.state.skip_trend_side == -1
    # Magic flips blue + green candle above blue line → clears skip and arms BUY
    d2 = _bar(s, 1800, 98.0, 104.0, 97.5, 103.0, 99.0, bull=True)
    assert s.state.skip_trend_side == 0
    assert [(p.side, p.level) for p in d2.new_pending] == [(1, 104.0)]



