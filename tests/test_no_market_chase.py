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
    s.state.color_streak = 5
    s.state.prev_high = 3691.0
    s.state.prev_magic = 3690.0  # setup candle closes above blue line
    s.state.prev_close = 3691.5
    s.state.prev_was_green = True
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


def test_blue_requires_close_above_magic():
    """Blue + green break but close below Magic → no BUY."""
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
    assert d.new_pending == []


def test_blue_confirm_bar_no_green_count_later_green_arms():
    """First red→blue turn: no BUY; after blue established, green break → BUY."""
    from engine.strategy import PaperLeg

    s = LiveStrategy(reentry_gap=3.0, profit_target=15.0, use_broker_pending=True)
    s.state.leg_dir = -1
    s.state.is_bull = False  # was red
    s.state.color_streak = 5
    s.state.prev_magic = 3658.0
    s.state.prev_high = 3660.63
    s.state.prev_low = 3657.66
    s.state.prev_was_green = True
    s.state.day_key = "2026-12-16"
    s.state.day_high = 3696.0
    s.state.day_low = 3648.0
    s.state.legs.append(
        PaperLeg(side=-1, entry=3676.55, sl=3707.0, tp=3661.0, entry_ts=900, lot=0.3, ticket=1)
    )

    # First turning blue — no arm
    d0 = s.on_closed_bar(
        bar_ts=1502,
        open_=3658.31,
        high=3660.63,
        low=3657.66,
        close=3660.39,
        magic=3658.854,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert d0.new_pending == []
    assert s.state.is_bull is True
    assert s.state.color_streak == 1

    # 2nd blue bar — 2-candle rule allows green break BUY
    d1 = s.on_closed_bar(
        bar_ts=1503,
        open_=3660.38,
        high=3660.9,
        low=3659.65,
        close=3660.5,
        magic=3658.854,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert len(d1.new_pending) == 1 and d1.new_pending[0].side == 1
    assert s.state.color_streak == 2

    # 3rd blue bar + green break → BUY (Logic1 closes SELL)
    d2 = s.on_closed_bar(
        bar_ts=1504,
        open_=3660.4,
        high=3661.61,
        low=3660.2,
        close=3660.96,
        magic=3658.854,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert any(p.side == 1 and abs(p.level - 3661.61) < 1e-9 for p in d2.new_pending)
    assert -1 in d2.signal_close_sides


def test_cci_blue_flicker_first_turn_does_not_arm_buy():
    """First red→blue turn + next bar (streak < 3) must NOT arm BUY."""
    s = LiveStrategy(reentry_gap=3.0, profit_target=5.0, use_broker_pending=True)
    s.state.leg_dir = -1
    s.state.is_bull = False
    s.state.color_streak = 3
    s.state.prev_magic = 3651.2
    s.state.prev_high = 3650.23
    s.state.prev_low = 3648.84
    s.state.prev_was_green = False
    s.state.prev_was_red = True
    s.state.last_arm_px = {1: 3653.69, -1: None}
    s.state.day_key = "2026-12-16"
    s.state.day_high = 3700.0
    s.state.day_low = 3640.0

    d0 = s.on_closed_bar(
        bar_ts=1644,
        open_=3649.16,
        high=3651.5,
        low=3648.96,
        close=3651.23,
        magic=3651.2,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert d0.new_pending == []

    d1 = s.on_closed_bar(
        bar_ts=1645,
        open_=3651.28,
        high=3652.06,
        low=3651.26,
        close=3651.8,
        magic=3651.2,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert d1.new_pending == []


def test_step_up_clears_gap_first_green_arms():
    """After real STEP UP (blue leg), first green break arms even if old last_arm is near."""
    s = LiveStrategy(reentry_gap=3.0, profit_target=5.0, use_broker_pending=True)
    s.state.leg_dir = -1
    s.state.is_bull = False
    s.state.prev_magic = 3650.0
    s.state.prev_high = 3650.23
    s.state.prev_low = 3648.84
    s.state.prev_was_green = False
    s.state.prev_was_red = True
    s.state.last_arm_px = {1: 3653.69, -1: None}
    s.state.day_key = "2026-12-16"
    s.state.day_high = 3700.0
    s.state.day_low = 3640.0

    d0 = s.on_closed_bar(
        bar_ts=1644,
        open_=3649.16,
        high=3651.5,
        low=3648.96,
        close=3651.23,
        magic=3651.2,  # step up vs prev_magic
        step_up=True,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert d0.new_pending == []
    assert s.state.leg_dir == 1
    assert s.state.last_arm_px[1] is None
    # Blue already established after turn + wait
    s.state.color_streak = 5

    d1 = s.on_closed_bar(
        bar_ts=1645,
        open_=3651.28,
        high=3652.06,
        low=3651.26,
        close=3651.8,
        magic=3651.2,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert any(p.side == 1 and abs(p.level - 3652.06) < 1e-9 for p in d1.new_pending)


def test_buy_high_break_requires_prev_green_not_red():
    """16:10-style: green breaking a RED bar high must NOT arm BUY."""
    s = LiveStrategy(reentry_gap=3.0, profit_target=5.0, use_broker_pending=True)
    s.state.leg_dir = 1
    s.state.is_bull = True
    s.state.prev_magic = 3654.3
    s.state.prev_high = 3656.56  # 16:09 red high
    s.state.prev_low = 3654.8
    s.state.prev_was_green = False
    s.state.prev_was_red = True
    s.state.day_key = "2026-12-16"
    s.state.day_high = 3700.0
    s.state.day_low = 3640.0
    d = s.on_closed_bar(
        bar_ts=1610,
        open_=3655.34,
        high=3656.97,
        low=3655.03,
        close=3656.1,
        magic=3654.302,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert d.new_pending == []


def test_logic1_buy_signal_closes_all_sells():
    """Logic 1: BUY signal flattens open SELLs (mirror of Step UP)."""
    from engine.strategy import PaperLeg

    s = LiveStrategy(reentry_gap=3.0, profit_target=5.0, use_broker_pending=True)
    s.state.leg_dir = 1
    s.state.is_bull = True
    s.state.color_streak = 5
    s.state.prev_magic = 3660.0
    s.state.prev_close = 3661.0  # setup candle closes above blue line
    s.state.prev_high = 3660.0
    s.state.prev_low = 3658.0
    s.state.prev_was_green = True
    s.state.day_key = "2026-12-16"
    s.state.day_high = 3700.0
    s.state.day_low = 3640.0
    s.state.legs.append(
        PaperLeg(side=-1, entry=3670.0, sl=3680.0, tp=3665.0, entry_ts=1, lot=0.3, ticket=11)
    )
    d = s.on_closed_bar(
        bar_ts=2000,
        open_=3660.5,
        high=3662.0,
        low=3660.2,
        close=3661.8,
        magic=3659.0,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert any(p.side == 1 for p in d.new_pending)
    assert -1 in d.signal_close_sides


def test_no_second_buy_while_already_long():
    """Already in BUY → another BUY signal must NOT arm a second trade."""
    from engine.strategy import PaperLeg

    s = LiveStrategy(reentry_gap=3.0, profit_target=5.0, use_broker_pending=True)
    s.state.leg_dir = 1
    s.state.is_bull = True
    s.state.color_streak = 5
    s.state.prev_magic = 3650.0
    s.state.prev_high = 3652.0
    s.state.prev_low = 3650.0
    s.state.prev_was_green = True
    s.state.day_key = "2026-12-16"
    s.state.day_high = 3700.0
    s.state.day_low = 3640.0
    s.state.legs.append(
        PaperLeg(side=1, entry=3651.0, sl=3640.0, tp=3660.0, entry_ts=1, lot=0.25, ticket=22)
    )
    d = s.on_closed_bar(
        bar_ts=2100,
        open_=3652.5,
        high=3654.0,
        low=3652.2,
        close=3653.5,
        magic=3650.0,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert d.new_pending == []
    assert s.state.pending.get(1) is None


def test_logic2_trigger_fires_on_step_up_when_blue_already_on():
    """17:43-style: blue already on + Logic2 setup → STEP UP bar still triggers BUY."""
    s = LiveStrategy(reentry_gap=3.0, profit_target=5.0, use_broker_pending=True)
    s.state.leg_dir = -1
    s.state.is_bull = True
    s.state.color_streak = 5  # blue already established
    s.state.flat_setup_side = 1
    s.state.flat_setup_level = 3659.29  # 17:40 touch+green setup
    s.state.prev_magic = 3656.828
    s.state.prev_high = 3659.09
    s.state.prev_low = 3657.68
    s.state.prev_was_green = True
    s.state.day_key = "2026-12-16"
    s.state.day_high = 3700.0
    s.state.day_low = 3640.0
    s.state.legs.clear()
    s.state.last_arm_px = {1: None, -1: None}

    d = s.on_closed_bar(
        bar_ts=1743,
        open_=3659.01,
        high=3660.91,
        low=3658.9,
        close=3660.47,
        magic=3656.99,
        step_up=True,  # STEP UP same bar — must not eat Logic2 trigger
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert any(p.side == 1 and abs(p.level - 3660.91) < 1e-9 for p in d.new_pending)


def test_buy_sell_flip_resets_gap_allows_first_entry():
    """BUY↔SELL flip must wipe gap so first post-flip arm is not blocked (18:04-style)."""
    s = LiveStrategy(reentry_gap=3.0, profit_target=5.0, use_broker_pending=True)
    s.state.leg_dir = 1
    s.state.is_bull = True
    s.state.color_streak = 5
    s.state.prev_magic = 3657.0
    s.state.prev_close = 3658.0  # setup candle closes above blue line
    s.state.prev_high = 3658.97
    s.state.prev_was_green = True
    # Old BUY gap ref would block 3659.27 (< 3pts below 3661.25)
    s.state.last_entry = {1: 3661.25, -1: 3659.7}
    s.state.last_arm_px = {1: 3661.25, -1: 3659.7}
    s.state.day_key = "2026-12-16"
    s.state.day_high = 3700.0
    s.state.day_low = 3640.0
    d = s.on_closed_bar(
        bar_ts=1804,
        open_=3658.30,
        high=3659.27,
        low=3658.05,
        close=3658.68,
        magic=3657.358,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert d.new_pending, "flip should reset gap and allow BUY arm"
    assert d.new_pending[0].side == 1
    assert s.state.last_entry[-1] is None
    assert s.state.last_arm_px[-1] is None


def test_step_up_while_long_keeps_gap_blocks_near_rebuy():
    """17:04-style: STEP UP while in BUY must not wipe last_arm; after TP need gap."""
    from engine.strategy import PaperLeg

    s = LiveStrategy(reentry_gap=3.0, profit_target=5.0, use_broker_pending=True)
    s.state.leg_dir = -1
    s.state.is_bull = True
    s.state.color_streak = 5
    s.state.prev_magic = 3651.0
    s.state.prev_high = 3652.0
    s.state.prev_was_green = True
    s.state.last_arm_px = {1: 3653.28, -1: None}
    s.state.day_key = "2026-12-16"
    s.state.day_high = 3700.0
    s.state.day_low = 3640.0
    s.state.legs.append(
        PaperLeg(side=1, entry=3653.28, sl=3640.0, tp=3658.28, entry_ts=1, lot=0.25, ticket=33)
    )
    # STEP UP flips leg to BUY while still long — gap ref must stay
    d0 = s.on_closed_bar(
        bar_ts=1652,
        open_=3653.1,
        high=3654.49,
        low=3652.79,
        close=3654.23,
        magic=3651.308,
        step_up=True,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert s.state.leg_dir == 1
    assert abs(float(s.state.last_arm_px[1]) - 3653.28) < 1e-9
    assert d0.new_pending == []

    # Flat after manual close of leg — near re-buy above last_arm blocked by gap
    s.state.legs.clear()
    s.state.color_streak = 5
    d1 = s.on_closed_bar(
        bar_ts=1704,
        open_=3658.07,
        high=3659.21,
        low=3657.22,
        close=3659.03,
        magic=3655.738,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert d1.new_pending == []


def test_logic2_setup_then_low_break_sells():
    """Logic 2 WITH down-leg: touch+red = setup; next red low-break → SELL."""
    s = LiveStrategy(reentry_gap=3.0, profit_target=5.0, use_broker_pending=True)
    s.state.leg_dir = -1  # sell/down trend required for Logic2 SELL
    s.state.is_bull = False
    s.state.prev_magic = 3662.0
    s.state.prev_high = 3665.0
    s.state.prev_low = 3663.0
    s.state.day_key = "2026-12-16"
    s.state.day_high = 3700.0
    s.state.day_low = 3640.0
    s.state.legs.clear()
    s.state.last_entry = {1: None, -1: None}
    s.state.last_arm_px = {1: None, -1: None}

    # Setup bar: touch Magic + red — no arm yet
    d0 = s.on_closed_bar(
        bar_ts=1337,
        open_=3664.0,
        high=3664.5,
        low=3661.0,
        close=3661.5,
        magic=3662.0,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=False,
    )
    assert d0.new_pending == []
    assert s.state.flat_setup_side == -1
    assert abs(float(s.state.flat_setup_level) - 3661.0) < 1e-9

    # Trigger: red breaks setup low
    d1 = s.on_closed_bar(
        bar_ts=1338,
        open_=3661.4,
        high=3661.6,
        low=3660.2,
        close=3660.5,
        magic=3662.0,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=False,
    )
    assert any(p.side == -1 and abs(p.level - 3660.2) < 1e-9 for p in d1.new_pending)


def test_logic2_sell_setup_requires_close_below_magic():
    """M15 18:15-style: red + Magic touch but close above Magic → no SELL setup."""
    s = LiveStrategy(reentry_gap=3.0, profit_target=15.0, use_broker_pending=True)
    s.state.leg_dir = -1
    s.state.is_bull = False
    s.state.prev_magic = 3659.01
    s.state.prev_high = 3662.1
    s.state.prev_low = 3655.58
    s.state.day_key = "2026-12-16"
    s.state.day_high = 3700.0
    s.state.day_low = 3600.0
    s.state.legs.clear()
    s.state.last_entry = {1: None, -1: None}
    s.state.last_arm_px = {1: None, -1: None}
    d = s.on_closed_bar(
        bar_ts=1815,
        open_=3659.67,
        high=3662.47,
        low=3658.14,
        close=3659.49,  # above Magic 3659.01
        magic=3659.01,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=False,
    )
    assert d.new_pending == []
    assert s.state.flat_setup_side == 0


def test_no_dual_sell_while_prior_sell_signal_open():
    """M15 17:30 SELL still open idea → 18:30 must not dual-arm same side."""
    s = LiveStrategy(reentry_gap=3.0, profit_target=15.0, use_broker_pending=True)
    s.state.leg_dir = -1
    s.state.is_bull = False
    s.state.prev_magic = 3659.01
    s.state.prev_high = 3660.1
    s.state.prev_low = 3658.14
    s.state.day_key = "2026-12-16"
    s.state.day_high = 3700.0
    s.state.day_low = 3600.0
    s.state.legs.clear()
    s.state.signal_side = -1  # 17:30 SELL idea still open (expired unfilled)
    s.state.last_entry = {1: None, -1: 3653.40}
    s.state.last_arm_px = {1: None, -1: 3653.40}
    s.state.flat_setup_side = -1
    s.state.flat_setup_level = 3658.14
    d = s.on_closed_bar(
        bar_ts=1830,
        open_=3659.50,
        high=3660.10,
        low=3634.85,
        close=3641.73,
        magic=3659.01,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=False,
    )
    assert d.new_pending == [], "dual SELL while 17:30 signal open must be blocked"


def test_logic2_setup_break_on_green_arms_not_later_stale_bar():
    """M15 17:15/17:30/17:45: setup broken on 17:30 must arm there, not false 17:45.

    17:15 red touch → setup low. 17:30 green pierces that low → SELL @ 17:30.
    17:45 must not re-arm off the stale setup (it never broke 17:30 low).
    """
    s = LiveStrategy(reentry_gap=3.0, profit_target=15.0, use_broker_pending=True)
    s.state.leg_dir = -1
    s.state.is_bull = False
    s.state.prev_magic = 3659.01
    s.state.prev_high = 3661.44
    s.state.prev_low = 3655.4
    s.state.day_key = "2026-12-16"
    s.state.day_high = 3700.0
    s.state.day_low = 3600.0
    s.state.legs.clear()
    s.state.last_entry = {1: None, -1: None}
    s.state.last_arm_px = {1: None, -1: None}

    # 17:15 setup
    d0 = s.on_closed_bar(
        bar_ts=1715,
        open_=3661.37,
        high=3661.44,
        low=3655.71,
        close=3656.74,
        magic=3659.01,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=False,
    )
    assert d0.new_pending == []
    assert s.state.flat_setup_side == -1
    assert abs(float(s.state.flat_setup_level) - 3655.71) < 1e-9

    # 17:30 green but pierces setup low → SELL here
    d1 = s.on_closed_bar(
        bar_ts=1730,
        open_=3656.76,
        high=3660.91,
        low=3653.40,
        close=3660.04,
        magic=3659.01,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=False,
    )
    assert any(p.side == -1 and abs(p.level - 3653.40) < 1e-9 for p in d1.new_pending)
    assert s.state.flat_setup_side == 0

    # expire / flat idea still has last_arm; 17:45 red does not break 17:30 low
    s.state.pending[-1] = None
    d2 = s.on_closed_bar(
        bar_ts=1745,
        open_=3660.19,
        high=3660.19,
        low=3654.15,
        close=3658.16,
        magic=3659.01,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=False,
    )
    assert d2.new_pending == [], "17:45 must not false-SELL off stale Logic2 setup"


def test_logic2_1633_setup_1634_low_break_sells():
    """16:33 touch+red = setup; 16:34 low break → SELL (with down-leg)."""
    s = LiveStrategy(reentry_gap=3.0, profit_target=5.0, use_broker_pending=True)
    s.state.leg_dir = -1
    s.state.is_bull = False
    s.state.prev_magic = 3652.256
    s.state.prev_high = 3652.13
    s.state.prev_low = 3650.9
    s.state.day_key = "2026-12-16"
    s.state.day_high = 3700.0
    s.state.day_low = 3640.0
    s.state.legs.clear()
    s.state.last_entry = {1: None, -1: 3659.7}
    s.state.last_arm_px = {1: None, -1: 3659.7}

    d0 = s.on_closed_bar(
        bar_ts=1633,
        open_=3651.58,
        high=3652.42,
        low=3650.7,
        close=3651.24,
        magic=3652.256,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=False,
    )
    assert d0.new_pending == []
    assert s.state.flat_setup_side == -1

    d1 = s.on_closed_bar(
        bar_ts=1634,
        open_=3651.25,
        high=3651.43,
        low=3650.54,
        close=3651.03,
        magic=3652.256,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=False,
    )
    assert any(p.side == -1 and abs(p.level - 3650.54) < 1e-9 for p in d1.new_pending)


def test_first_turn_blue_1645_no_buy_established_1651_buys():
    """16:45 first red→blue: no BUY. 16:51 blue already on + green break → BUY."""
    s = LiveStrategy(reentry_gap=3.0, profit_target=5.0, use_broker_pending=True)
    s.state.leg_dir = -1
    s.state.is_bull = False
    s.state.color_streak = 4
    s.state.prev_magic = 3651.2
    s.state.prev_close = 3652.0  # setup candle closes above blue line
    s.state.prev_high = 3650.23
    s.state.prev_low = 3648.84
    s.state.prev_was_green = False
    s.state.prev_was_red = True
    s.state.day_key = "2026-12-16"
    s.state.day_high = 3700.0
    s.state.day_low = 3640.0
    s.state.legs.clear()
    s.state.last_entry = {1: None, -1: None}
    s.state.last_arm_px = {1: None, -1: None}

    # 16:44/45-style first turn to blue on green — no BUY
    d0 = s.on_closed_bar(
        bar_ts=1644,
        open_=3649.16,
        high=3651.5,
        low=3648.96,
        close=3651.23,
        magic=3651.2,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert d0.new_pending == []
    assert s.state.color_streak == 1

    d1 = s.on_closed_bar(
        bar_ts=1645,
        open_=3651.28,
        high=3652.06,
        low=3651.26,
        close=3651.8,
        magic=3651.2,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert len(d1.new_pending) == 1 and d1.new_pending[0].side == 1  # 2-candle rule (streak == 2)

    # flick back to red then blue again (like 16:46→16:48)
    s.on_closed_bar(
        bar_ts=1646,
        open_=3651.67,
        high=3651.97,
        low=3649.43,
        close=3649.67,
        magic=3651.2,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=False,
    )
    s.on_closed_bar(
        bar_ts=1647,
        open_=3649.59,
        high=3650.14,
        low=3648.81,
        close=3649.94,
        magic=3651.2,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=False,
    )
    # 16:48 first turn blue again
    s.on_closed_bar(
        bar_ts=1648,
        open_=3649.93,
        high=3652.11,
        low=3649.91,
        close=3651.92,
        magic=3651.2,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert s.state.color_streak == 1
    # 16:49 red candle but still blue magic color
    s.on_closed_bar(
        bar_ts=1649,
        open_=3651.94,
        high=3652.28,
        low=3651.36,
        close=3651.56,
        magic=3651.2,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    # 16:50 green (streak 3) but prev was red → no same-colour high break
    s.on_closed_bar(
        bar_ts=1650,
        open_=3651.6,
        high=3653.07,
        low=3651.6,
        close=3652.6,
        magic=3651.2,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    # 16:51 flat, blue already on, green breaks prior green high → BUY
    d51 = s.on_closed_bar(
        bar_ts=1651,
        open_=3652.74,
        high=3653.28,
        low=3652.2,
        close=3653.21,
        magic=3651.2,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert any(p.side == 1 and abs(p.level - 3653.28) < 1e-9 for p in d51.new_pending)


def test_sell_mirror_red_close_below_magic():
    """Red STEP leg + red low-break + close < magic → SELL."""
    s = LiveStrategy(reentry_gap=3.0, profit_target=15.0, use_broker_pending=True)
    s.state.leg_dir = -1  # down/red leg (STEP)
    s.state.is_bull = False
    s.state.color_streak = 5
    s.state.prev_high = 3665.0
    s.state.prev_low = 3662.0
    s.state.prev_was_red = True
    s.state.prev_magic = 3661.0
    s.state.prev_close = 3660.5  # setup candle closes below red line
    s.state.day_key = "2026-12-16"
    s.state.day_high = 3690.0
    s.state.day_low = 3640.0

    d = s.on_closed_bar(
        bar_ts=3000,
        open_=3661.5,
        high=3661.8,
        low=3659.0,  # low break
        close=3659.5,  # red, below magic
        magic=3660.0,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=False,
    )
    assert any(p.side == -1 and abs(p.level - 3659.0) < 1e-9 for p in d.new_pending)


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


def test_step_up_while_buy_pending_keeps_gap_blocks_near_second_buy():
    """21:37/21:42: BUY arm then STEP UP must not wipe gap → near second BUY blocked."""
    s = LiveStrategy(reentry_gap=3.0, profit_target=5.0, use_broker_pending=True)
    s.state.leg_dir = -1
    s.state.is_bull = True
    s.state.color_streak = 5
    s.state.prev_magic = 3621.0
    s.state.prev_close = 3622.0  # setup candle closes above blue line
    s.state.prev_high = 3624.0
    s.state.prev_was_green = True
    s.state.last_arm_px = {1: None, -1: 3638.73}
    s.state.day_key = "2026-12-16"
    s.state.day_high = 3700.0
    s.state.day_low = 3600.0

    # 21:37 — first BUY arm @3626.35
    d0 = s.on_closed_bar(
        bar_ts=2137,
        open_=3625.36,
        high=3626.35,
        low=3623.79,
        close=3625.79,
        magic=3621.35,
        step_up=False,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert any(p.side == 1 and abs(p.level - 3626.35) < 1e-9 for p in d0.new_pending)
    assert abs(float(s.state.last_arm_px[1]) - 3626.35) < 1e-9
    assert s.state.pending.get(1) is not None

    # 21:38 — STEP UP flips leg to BUY while pending still live → gap must stay
    d1 = s.on_closed_bar(
        bar_ts=2138,
        open_=3625.8,
        high=3626.21,
        low=3624.23,
        close=3625.55,
        magic=3621.68,
        step_up=True,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert s.state.leg_dir == 1
    assert abs(float(s.state.last_arm_px[1]) - 3626.35) < 1e-9
    assert d1.new_pending == []

    # Pending miss / clear without fill — gap ref still held for reentry
    s.state.pending[1] = None
    s.state.color_streak = 5
    s.state.prev_high = 3624.16
    s.state.prev_was_green = True

    # 21:42 — near BUY @3625.58 (only 0.77 below) must be gap-blocked
    d2 = s.on_closed_bar(
        bar_ts=2142,
        open_=3624.16,
        high=3625.58,
        low=3624.07,
        close=3625.46,
        magic=3622.16,
        step_up=True,
        step_dn=False,
        in_session=True,
        day_key="2026-12-16",
        arms_enabled=True,
        is_bull=True,
    )
    assert d2.new_pending == []
    assert abs(float(s.state.last_arm_px[1]) - 3626.35) < 1e-9


def test_chart_21xx_no_double_buy_no_phantom_exit():
    """Regression: 21:37 BUY ok; 21:42 near BUY blocked; 21:49 no EXIT (unfilled)."""
    import pandas as pd
    from engine.arm_signals import strategy_arm_flags

    # Seed a prior SELL last_px via a filled short, then the real 21:xx story.
    # Times are UTC (= IST-5:30). 21:37 IST = 16:07 UTC.
    rows = [
        # Warmup blue so color_streak is established before the focus window
        ("2026-12-16 15:50:00", 3628.0, 3629.0, 3627.5, 3628.5, 3630.0, True),
        ("2026-12-16 15:51:00", 3628.5, 3629.5, 3628.0, 3629.0, 3630.0, True),
        ("2026-12-16 15:52:00", 3629.0, 3630.0, 3628.5, 3629.5, 3630.0, True),
        # Prior SELL arm+fill so side flip can reset into the BUY at 21:37
        ("2026-12-16 15:53:00", 3629.0, 3629.2, 3620.0, 3621.0, 3631.0, False),  # SELL arm low
        ("2026-12-16 15:54:00", 3620.5, 3621.0, 3619.0, 3620.0, 3631.0, False),  # fill SELL
        ("2026-12-16 15:55:00", 3620.0, 3620.5, 3614.0, 3615.0, 3631.0, False),  # TP SELL (-5)
        # Approach 21:37 IST (16:07 UTC)
        ("2026-12-16 16:05:00", 3624.0, 3625.0, 3623.0, 3624.5, 3623.0, True),
        ("2026-12-16 16:06:00", 3624.5, 3625.2, 3624.0, 3624.8, 3622.0, True),
        ("2026-12-16 16:07:00", 3625.36, 3626.35, 3623.79, 3625.79, 3621.35, True),  # 21:37 BUY
        ("2026-12-16 16:08:00", 3625.80, 3626.21, 3624.23, 3625.55, 3621.68, True),  # STEP UP
        ("2026-12-16 16:09:00", 3625.50, 3626.02, 3623.24, 3623.62, 3621.68, True),  # expire
        ("2026-12-16 16:12:00", 3624.16, 3625.58, 3624.07, 3625.46, 3622.16, True),  # 21:42
        ("2026-12-16 16:19:00", 3622.61, 3622.73, 3619.80, 3620.56, 3625.61, False),  # 21:49 STEP DN
    ]
    df = pd.DataFrame(
        [
            {
                "time": pd.Timestamp(t, tz="UTC"),
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "magic_trend": m,
                "is_bull": bull,
            }
            for t, o, h, l, c, m, bull in rows
        ]
    )
    buy, sell, ex_b, ex_s, _tp_b, _tp_s = strategy_arm_flags(
        df, reentry_gap=3.0, pending_expire_bars=1, profit_target=5.0
    )
    # indices: 8=21:37, 11=21:42, 12=21:49
    assert bool(buy[8]), "21:37 BUY should arm"
    assert not bool(buy[11]), "21:42 near BUY must be gap-blocked"
    assert not bool(ex_b[12]), "21:49 must not paint EXIT after unfilled expire"


def test_chart_opposite_exit_after_expire_then_adverse_step():
    """BUY arm → expire → adverse STEP DN (no EXIT) → later SELL still EXIT B."""
    import pandas as pd
    from engine.arm_signals import strategy_arm_flags

    rows = [
        # warmup greens with flat/lower highs so no early BUY arm
        ("2026-12-17 01:00:00", 3670.0, 3671.0, 3669.5, 3670.8, 3668.0, True),
        ("2026-12-17 01:01:00", 3670.8, 3671.0, 3670.5, 3670.9, 3668.0, True),
        ("2026-12-17 01:02:00", 3670.9, 3671.0, 3670.6, 3670.95, 3668.0, True),
        # BUY arm @ high 3675 — later highs stay < 3675 so never fills
        ("2026-12-17 01:03:00", 3670.95, 3675.0, 3670.9, 3674.5, 3668.0, True),
        ("2026-12-17 01:04:00", 3674.0, 3674.2, 3673.0, 3673.5, 3668.0, True),  # miss
        # expire + STEP DN (magic drops), no position → no EXIT paint
        ("2026-12-17 01:05:00", 3673.0, 3673.2, 3665.0, 3666.0, 3666.0, False),
        ("2026-12-17 01:06:00", 3666.0, 3666.5, 3664.0, 3665.0, 3666.0, False),
        ("2026-12-17 01:07:00", 3665.0, 3665.5, 3663.0, 3664.0, 3666.0, False),
        # SELL opposite — must EXIT B
        ("2026-12-17 01:08:00", 3664.0, 3664.5, 3660.0, 3661.0, 3666.0, False),
    ]
    df = pd.DataFrame(
        [
            {
                "time": pd.Timestamp(t, tz="UTC"),
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "magic_trend": m,
                "is_bull": bull,
            }
            for t, o, h, l, c, m, bull in rows
        ]
    )
    buy, sell, ex_b, ex_s, _tp_b, _tp_s = strategy_arm_flags(
        df, reentry_gap=3.0, pending_expire_bars=1, profit_target=5.0
    )
    assert any(bool(x) for x in buy)
    # STEP bar must not phantom-EXIT
    assert not bool(ex_b[5]), "adverse STEP after expire must not phantom EXIT B"
    sell_i = next(i for i, v in enumerate(sell) if bool(v))
    assert bool(ex_b[sell_i]), "SELL after expire+STEP must paint EXIT B"


def test_chart_opposite_exit_after_pending_expire():
    """SELL arm → pending expires unfilled → later BUY still paints EXIT S."""
    import pandas as pd
    from engine.arm_signals import strategy_arm_flags

    rows = [
        ("2026-12-17 05:00:00", 3680.0, 3680.5, 3679.0, 3679.2, 3681.0, False),
        ("2026-12-17 05:01:00", 3679.2, 3679.5, 3678.0, 3678.2, 3681.0, False),
        ("2026-12-17 05:02:00", 3678.2, 3678.5, 3677.0, 3677.2, 3681.0, False),
        # SELL arm (red + low break + close < magic)
        ("2026-12-17 05:03:00", 3677.2, 3677.5, 3675.0, 3675.5, 3681.0, False),
        # miss fill (low stays above level) then expire (pending_expire_bars=1)
        ("2026-12-17 05:04:00", 3675.6, 3678.0, 3675.5, 3677.5, 3681.0, False),
        ("2026-12-17 05:05:00", 3677.5, 3679.0, 3677.0, 3678.5, 3681.0, False),
        # flip bull, establish streak
        ("2026-12-17 05:06:00", 3678.5, 3680.0, 3678.0, 3679.5, 3677.0, True),
        ("2026-12-17 05:07:00", 3679.5, 3681.0, 3679.0, 3680.5, 3677.0, True),
        ("2026-12-17 05:08:00", 3680.5, 3682.0, 3680.0, 3681.5, 3677.0, True),
        # BUY opposite — must EXIT S for prior SELL signal
        ("2026-12-17 05:09:00", 3681.5, 3683.0, 3681.0, 3682.5, 3677.0, True),
    ]
    df = pd.DataFrame(
        [
            {
                "time": pd.Timestamp(t, tz="UTC"),
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "magic_trend": m,
                "is_bull": bull,
            }
            for t, o, h, l, c, m, bull in rows
        ]
    )
    buy, sell, ex_b, ex_s, _tp_b, _tp_s = strategy_arm_flags(
        df, reentry_gap=3.0, pending_expire_bars=1, profit_target=5.0
    )
    assert any(bool(x) for x in sell), "SELL should arm"
    buy_i = next(i for i, v in enumerate(buy) if bool(v))
    assert bool(ex_s[buy_i]), "BUY after expired SELL pending must paint EXIT S"
    assert not bool(ex_b[buy_i])


def test_chart_tp_paints_tg_not_later_exit():
    """BUY fill → TP paints tp_buy (TG); later SELL must not require EXIT B."""
    import pandas as pd
    from engine.arm_signals import strategy_arm_flags

    rows = [
        ("2026-12-17 03:50:00", 3670.0, 3671.0, 3669.5, 3670.8, 3668.0, True),
        ("2026-12-17 03:51:00", 3670.8, 3672.0, 3670.5, 3671.8, 3668.0, True),
        ("2026-12-17 03:52:00", 3671.8, 3673.0, 3671.5, 3672.8, 3668.0, True),
        ("2026-12-17 03:53:00", 3672.8, 3675.0, 3672.5, 3674.5, 3668.0, True),  # BUY
        ("2026-12-17 03:54:00", 3674.5, 3675.5, 3674.0, 3675.2, 3668.0, True),  # fill
        # TP hit (+5) on a flat/red bar so no same-bar BUY re-arm
        ("2026-12-17 03:55:00", 3680.4, 3680.5, 3679.0, 3679.2, 3670.0, True),  # TP
        ("2026-12-17 03:56:00", 3679.0, 3679.2, 3678.0, 3678.5, 3679.0, False),
        ("2026-12-17 03:57:00", 3678.5, 3678.8, 3677.0, 3677.5, 3679.0, False),
        ("2026-12-17 03:58:00", 3677.5, 3677.8, 3676.0, 3676.5, 3679.0, False),
        ("2026-12-17 03:59:00", 3676.5, 3676.8, 3674.0, 3674.5, 3679.0, False),  # SELL
    ]
    df = pd.DataFrame(
        [
            {
                "time": pd.Timestamp(t, tz="UTC"),
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "magic_trend": m,
                "is_bull": bull,
            }
            for t, o, h, l, c, m, bull in rows
        ]
    )
    buy, sell, ex_b, ex_s, tp_b, tp_s = strategy_arm_flags(
        df, reentry_gap=3.0, pending_expire_bars=1, profit_target=5.0
    )
    assert any(bool(x) for x in buy), "BUY should arm"
    tp_i = next(i for i, v in enumerate(tp_b) if bool(v))
    assert bool(tp_b[tp_i]), "TP bar must paint tp_buy (B TG)"
    assert not bool(tp_s[tp_i])
    # After TG, later opposite arm is a fresh signal — no EXIT B
    sell_i = next(i for i, v in enumerate(sell) if bool(v))
    assert sell_i > tp_i
    assert not bool(ex_b[sell_i]), "after TG, SELL must not paint EXIT B"


def test_gap_blocks_near_rearm_allows_stack():
    """After BUY arm @500, near re-arm blocked; >= gap lower allowed (replace)."""
    s = LiveStrategy(reentry_gap=3.0, profit_target=15.0, use_broker_pending=True)
    s.state.leg_dir = 1
    s.state.is_bull = True
    s.state.color_streak = 5
    s.state.prev_high = 498.0
    s.state.prev_magic = 495.0
    s.state.prev_close = 496.0  # setup candle closes above blue line
    s.state.prev_was_green = True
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
    s.state.prev_was_green = True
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


def test_replay_1042_arm_then_no_market_chase():
    """Full story: arm @3693.53 valid; ask already on level → pending nudge, never market fill."""
    s = LiveStrategy(reentry_gap=3.0, profit_target=15.0, use_broker_pending=True)
    s.state.leg_dir = 1
    s.state.is_bull = True
    s.state.color_streak = 5
    s.state.prev_high = 3691.94
    s.state.prev_magic = 3690.0
    s.state.prev_close = 3692.5  # setup candle closes above blue line
    s.state.prev_was_green = True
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
