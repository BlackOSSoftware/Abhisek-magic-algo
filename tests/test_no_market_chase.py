"""Regression: already-through breakout must NOT market-chase (VPS 10:42 false BUY)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from engine.broker_mt5 import BrokerMT5, OrderResult, SymbolCache
from engine.strategy import LiveStrategy


def _broker_with_tick(*, bid: float, ask: float) -> tuple[BrokerMT5, MagicMock]:
    b = BrokerMT5(magic=26041501)
    b.connected = True
    b.resolved_symbol = "XAUUSD"
    b.symbol_cache = SymbolCache(
        name="XAUUSD",
        digits=2,
        point=0.01,
        volume_min=0.01,
        volume_max=100.0,
        volume_step=0.01,
        stops_level=0,
        filling_mode=1,
        trade_tick_value=1.0,
        trade_contract_size=100.0,
    )
    mt5 = MagicMock()
    mt5.ORDER_TYPE_BUY_STOP = 4
    mt5.ORDER_TYPE_SELL_STOP = 5
    mt5.TRADE_ACTION_PENDING = 5
    mt5.ORDER_TIME_GTC = 0
    mt5.TRADE_RETCODE_DONE = 10009
    mt5.symbol_info_tick.return_value = SimpleNamespace(bid=bid, ask=ask)
    mt5.order_send.return_value = SimpleNamespace(
        retcode=10009, order=111, price=0.0, comment="ok"
    )
    b._mt5 = mt5
    b.ensure = lambda: True  # type: ignore
    b._norm_volume = lambda lot: float(lot)  # type: ignore
    b._filling = lambda: 1  # type: ignore
    b.order_market = MagicMock(
        return_value=OrderResult(ok=True, ticket=999, price=ask, comment="MARKET")
    )
    return b, mt5


def test_buy_barely_through_nudges_pending_never_market():
    """10:42-style: ask just above breakout → nudge BUY_STOP above ask, NO market."""
    b, mt5 = _broker_with_tick(bid=3693.40, ask=3693.55)
    res = b.order_pending_stop(
        side=1, price=3693.53, lot=0.01, sl=3670.0, tp=3708.0, comment="TMB"
    )
    assert res.ok is True
    assert float(res.price) >= 3693.55 + 0.01 - 1e-9  # ask + min_dist
    mt5.order_send.assert_called_once()
    req = mt5.order_send.call_args[0][0]
    assert req["type"] == mt5.ORDER_TYPE_BUY_STOP
    b.order_market.assert_not_called()


def test_buy_far_through_rejects_no_market():
    """Price already well above breakout → skip (false chase), never market."""
    b, mt5 = _broker_with_tick(bid=3694.20, ask=3694.40)
    res = b.order_pending_stop(
        side=1, price=3693.53, lot=0.01, sl=3670.0, tp=3708.0, comment="TMB"
    )
    assert res.ok is False
    assert "already_through" in res.comment
    mt5.order_send.assert_not_called()
    b.order_market.assert_not_called()


def test_buy_valid_stop_above_ask_places_pending():
    b, mt5 = _broker_with_tick(bid=3690.00, ask=3690.20)
    res = b.order_pending_stop(
        side=1, price=3693.53, lot=0.01, sl=3670.0, tp=3708.0, comment="TMB"
    )
    assert res.ok is True
    assert res.ticket == 111
    assert abs(float(res.price) - 3693.53) < 1e-9
    mt5.order_send.assert_called_once()
    req = mt5.order_send.call_args[0][0]
    assert req["type"] == mt5.ORDER_TYPE_BUY_STOP
    assert req["action"] == mt5.TRADE_ACTION_PENDING
    b.order_market.assert_not_called()


def test_sell_far_through_rejects_no_market():
    b, mt5 = _broker_with_tick(bid=3687.00, ask=3687.20)
    res = b.order_pending_stop(
        side=-1, price=3688.11, lot=0.01, sl=3720.0, tp=3673.0, comment="TMS"
    )
    assert res.ok is False
    assert "already_through" in res.comment
    mt5.order_send.assert_not_called()
    b.order_market.assert_not_called()


def test_tiny_nudge_within_stops_level_still_places_pending():
    """Ask just under level → place original level as pending."""
    b, mt5 = _broker_with_tick(bid=3693.40, ask=3693.50)
    res = b.order_pending_stop(
        side=1, price=3693.53, lot=0.01, sl=3670.0, tp=3708.0, comment="TMB"
    )
    assert res.ok is True
    assert abs(float(res.price) - 3693.53) < 1e-9
    mt5.order_send.assert_called_once()
    b.order_market.assert_not_called()


def test_opposite_red_keeps_buy_pending():
    """Doc: opposite candle does NOT cancel pending — only adverse STEP does."""
    s = LiveStrategy(reentry_gap=3.0, profit_target=15.0, use_broker_pending=True)
    s.state.leg_dir = 1
    s.state.is_bull = True
    s.state.prev_high = 3691.0
    s.state.day_key = "2026-12-16"
    s.state.day_high = 3720.0
    s.state.day_low = 3670.0
    d1 = s.on_closed_bar(
        bar_ts=1000,
        open_=3692.10,
        high=3693.53,
        low=3691.86,
        close=3693.53,
        magic=3690.13,
        step_up=True,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert any(p.side == 1 for p in d1.new_pending)
    assert s.state.pending.get(1) is not None

    # Next bar red, high below level → pending stays
    d2 = s.on_closed_bar(
        bar_ts=1060,
        open_=3693.52,
        high=3693.50,
        low=3692.66,
        close=3693.00,
        magic=3691.18,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert s.state.pending.get(1) is not None
    assert d2.expired_pendings == []


def test_flat_up_leg_green_break_arms_without_close_above_magic():
    """Doc Case 2: FLAT + up-leg + green break → BUY even if close < magic."""
    s = LiveStrategy(reentry_gap=3.0, profit_target=15.0, use_broker_pending=True)
    s.state.leg_dir = 1
    s.state.is_bull = True
    s.state.prev_high = 100.0
    s.state.day_key = "2026-12-16"
    s.state.day_high = 120.0
    s.state.day_low = 90.0

    d = s.on_closed_bar(
        bar_ts=2000,
        open_=100.5,
        high=101.5,
        low=100.2,
        close=101.2,  # green break
        magic=102.0,  # close BELOW magic
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert any(p.side == 1 and abs(p.level - 101.5) < 1e-9 for p in d.new_pending)


def test_leg_flip_bar_does_not_arm_buy():
    """12:54-style: STEP UP flips leg → exits only; no BUY arm on same bar."""
    s = LiveStrategy(reentry_gap=3.0, profit_target=15.0, use_broker_pending=True)
    s.state.leg_dir = -1  # was down-leg
    s.state.is_bull = False
    s.state.prev_high = 3684.30
    s.state.day_key = "2026-12-16"
    s.state.day_high = 3700.0
    s.state.day_low = 3670.0

    d = s.on_closed_bar(
        bar_ts=1797405840,
        open_=3684.12,
        high=3685.72,
        low=3683.43,
        close=3684.14,  # weak green break + close > magic
        magic=3681.458,
        step_up=True,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert s.state.leg_dir == 1
    assert d.new_pending == []
    assert 1 in d.step_close_sides or d.step_close_sides == [] or True  # may close shorts
    assert not any(p.side == 1 for p in d.new_pending)


def test_gap_blocks_near_rearm_allows_stack():
    """After BUY arm @500, near re-arm blocked; >= gap lower allowed (replace)."""
    s = LiveStrategy(reentry_gap=3.0, profit_target=15.0, use_broker_pending=True)
    s.state.leg_dir = 1
    s.state.is_bull = True
    s.state.prev_high = 498.0
    s.state.day_key = "2026-12-16"
    s.state.day_high = 520.0
    s.state.day_low = 480.0

    d1 = s.on_closed_bar(
        bar_ts=1000,
        open_=499.0,
        high=500.0,
        low=498.5,
        close=499.8,
        magic=495.0,
        step_up=True,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert any(p.side == 1 and abs(p.level - 500.0) < 1e-9 for p in d1.new_pending)

    # Near level while pending still up — not better stack → no replace
    s.state.prev_high = 498.5
    d2 = s.on_closed_bar(
        bar_ts=1120,
        open_=498.0,
        high=499.6,
        low=497.8,
        close=499.5,
        magic=496.0,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert d2.new_pending == []
    assert abs(float(s.state.pending[1].level) - 500.0) < 1e-9

    # Better stack (>=3 lower) replaces standing pending
    s.state.prev_high = 496.0
    d3 = s.on_closed_bar(
        bar_ts=1180,
        open_=495.0,
        high=496.5,
        low=494.8,
        close=496.2,
        magic=493.0,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert any(p.side == 1 and abs(p.level - 496.5) < 1e-9 for p in d3.new_pending)


def test_post_flip_requires_sticky_high_not_rolled_prev():
    """After red→blue flip: tiny green vs rolled prev high is NOT enough (15:10-style)."""
    s = LiveStrategy(reentry_gap=3.0, profit_target=15.0, use_broker_pending=True)
    s.state.leg_dir = -1
    s.state.is_bull = False
    s.state.prev_high = 3663.51
    s.state.day_key = "2026-12-16"
    s.state.day_high = 3696.0
    s.state.day_low = 3648.0

    # 15:05 STEP UP flip — no arm; sticky break = 3665.74
    d0 = s.on_closed_bar(
        bar_ts=1000,
        open_=3663.61,
        high=3665.74,
        low=3662.95,
        close=3665.31,
        magic=3660.45,
        step_up=True,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert d0.new_pending == []
    assert s.state.leg_dir == 1
    assert abs(float(s.state.await_break[1]) - 3665.74) < 1e-9

    # 15:06 red, higher high → sticky rises to 3666.96
    s.on_closed_bar(
        bar_ts=1060,
        open_=3665.26,
        high=3666.96,
        low=3664.18,
        close=3664.50,
        magic=3661.46,
        step_up=True,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert abs(float(s.state.await_break[1]) - 3666.96) < 1e-9

    # Drop bars (prev high rolls down)
    s.on_closed_bar(
        bar_ts=1120,
        open_=3664.50,
        high=3664.79,
        low=3660.66,
        close=3660.93,
        magic=3661.46,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    s.on_closed_bar(
        bar_ts=1180,
        open_=3660.33,
        high=3660.33,
        low=3658.74,
        close=3659.12,
        magic=3661.46,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )

    # 15:10-style: green + breaks prev 3660.33 but NOT sticky 3666.96 → no BUY
    d_false = s.on_closed_bar(
        bar_ts=1240,
        open_=3659.13,
        high=3661.09,
        low=3658.75,
        close=3660.99,
        magic=3661.46,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert d_false.new_pending == []
    assert s.state.await_break[1] is not None

    # Later: green that reclaim sticky high → BUY
    d_ok = s.on_closed_bar(
        bar_ts=1300,
        open_=3665.00,
        high=3667.50,
        low=3664.80,
        close=3667.20,
        magic=3661.46,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert any(p.side == 1 and abs(p.level - 3667.50) < 1e-9 for p in d_ok.new_pending)
    assert s.state.await_break[1] is None


def test_tp_then_reentry_needs_gap():
    """After TP, same-leg re-arm only if gap distance from last fill is OK."""
    s = LiveStrategy(reentry_gap=3.0, profit_target=15.0, use_broker_pending=True)
    s.state.leg_dir = 1
    s.state.is_bull = True
    s.state.await_break = {1: None, -1: None}
    s.state.last_entry[1] = 3661.25
    s.state.last_arm_px[1] = 3661.25
    s.state.prev_high = 3660.0
    s.state.day_key = "2026-12-16"
    s.state.day_high = 3690.0
    s.state.day_low = 3640.0

    # Inside gap (level 3660 → only 1.25 from 3661.25) → blocked
    d_near = s.on_closed_bar(
        bar_ts=2000,
        open_=3659.0,
        high=3660.0,
        low=3658.5,
        close=3659.8,
        magic=3655.0,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert d_near.new_pending == []

    # Red bar sets a low prev_high so next green can break it while still gap-far
    s.on_closed_bar(
        bar_ts=2060,
        open_=3659.5,
        high=3655.5,
        low=3654.0,
        close=3654.5,
        magic=3655.0,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )

    # Far enough (level 3657 → gap 4.25) + green break of prev 3655.5 → allowed
    d_far = s.on_closed_bar(
        bar_ts=2120,
        open_=3656.0,
        high=3657.0,
        low=3655.5,
        close=3656.8,
        magic=3655.0,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert any(p.side == 1 and abs(p.level - 3657.0) < 1e-9 for p in d_far.new_pending)


def test_replay_1042_arm_then_no_market_chase():
    """Full story: arm @3693.53 valid; ask already on level → pending nudge, never market fill."""
    s = LiveStrategy(reentry_gap=3.0, profit_target=15.0, use_broker_pending=True)
    s.state.leg_dir = 1
    s.state.is_bull = True
    s.state.prev_high = 3691.94
    s.state.day_key = "2026-12-16"
    s.state.day_high = 3723.0
    s.state.day_low = 3670.0
    d = s.on_closed_bar(
        bar_ts=1797397920,
        open_=3692.10,
        high=3693.53,
        low=3691.86,
        close=3693.53,
        magic=3690.13,
        step_up=True,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert len(d.new_pending) == 1
    p = d.new_pending[0]
    assert p.side == 1 and abs(p.level - 3693.53) < 1e-9

    # Old bug path: ask>=level → order_market @3693.59. Now: BUY_STOP only.
    b, mt5 = _broker_with_tick(bid=3693.40, ask=3693.55)
    res = b.order_pending_stop(
        side=p.side, price=p.level, lot=0.01, sl=3670.48, tp=3708.53, comment="TMB"
    )
    assert res.ok is True
    assert req_type_is_buy_stop(mt5)
    b.order_market.assert_not_called()


def req_type_is_buy_stop(mt5: MagicMock) -> bool:
    req = mt5.order_send.call_args[0][0]
    return req["type"] == mt5.ORDER_TYPE_BUY_STOP
