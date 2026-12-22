"""Live engine (non-sim) Trend Break with market orders: reversal, TG, continuation."""

from __future__ import annotations

from unittest.mock import MagicMock

from engine.broker_mt5 import OrderResult
from engine.loop import LiveEngine
from shared.config import Settings

DAY = "2026-12-21"


class FakeBroker:
    """Records every MT5 request; fills market orders at the current bid/ask."""

    connected = True
    _mt5 = None

    def __init__(self) -> None:
        self.bid = 100.0
        self.ask = 100.2
        self.slip = 0.0
        self.next_ticket = 1000
        self.open: dict[int, int] = {}
        self.close_info: dict[int, dict] = {}
        self.calls: list[tuple] = []

    def ensure(self) -> bool:
        return True

    def tick(self) -> dict:
        return {"time": 1797800000, "bid": self.bid, "ask": self.ask}

    def order_market(self, *, side, lot, sl, tp, comment="TM", deviation=30):
        self.next_ticket += 1
        price = (self.ask if side == 1 else self.bid) + self.slip
        self.open[self.next_ticket] = side
        self.calls.append(("market", side, lot, sl, tp, price, self.next_ticket))
        return OrderResult(ok=True, ticket=self.next_ticket, price=price, rtt_ms=1.0)

    def order_pending_stop(self, **kw):  # must never be used in market mode
        self.calls.append(("pending_stop", kw))
        return OrderResult(ok=False, comment="not allowed")

    def close_position(self, ticket, deviation=30):
        if ticket not in self.open:
            return OrderResult(ok=False, comment="position not found")
        side = self.open.pop(ticket)
        price = self.bid if side == 1 else self.ask
        self.calls.append(("close", ticket, price))
        return OrderResult(ok=True, ticket=ticket, price=price, rtt_ms=1.0)

    def close_side(self, side):
        return [self.close_position(t) for t, s in list(self.open.items()) if s == side]

    def modify_position_sl_tp(self, ticket, *, sl, tp):
        self.calls.append(("modify", ticket, sl, tp))
        return OrderResult(ok=True)

    def positions(self, magic_only=True):
        return [{"ticket": t, "side_i": s} for t, s in self.open.items()]

    def pending_orders(self, magic_only=True):
        return []

    def cancel_pending_side(self, side):
        return []

    def position_close_info(self, ticket):
        return self.close_info.get(ticket)


def _engine():
    eng = LiveEngine(
        settings=Settings(
            sim_mode=False,
            strategy_mode="trend_break",
            timeframe="M15",
            profit_target=5.0,
            session_start="00:00",
            session_end="23:59",
        )
    )
    broker = FakeBroker()
    eng.broker = broker  # type: ignore[assignment]
    eng._publish = MagicMock()  # type: ignore[method-assign]
    events: list[tuple[str, dict]] = []
    eng._emit = lambda kind, payload: events.append((kind, payload))  # type: ignore[method-assign]
    return eng, broker, events


def _bar(eng, ts, o, h, l, c, magic, bull):
    return eng.strategy.on_closed_bar(
        bar_ts=ts, open_=o, high=h, low=l, close=c, magic=magic,
        step_up=False, step_dn=False, in_session=True, day_key=DAY,
        arms_enabled=True, is_bull=bull,
    )


def _tick(eng, broker, bid, ask, hi=None, lo=None):
    broker.bid, broker.ask = bid, ask
    eng.state.update(bid=bid, ask=ask)
    eng._on_tick(bid, ask, high_forming=hi, low_forming=lo)


def _closed(events):
    return [p for k, p in events if k == "trade_closed"]


def test_market_mode_has_no_broker_pending_stops():
    eng, broker, _ = _engine()
    assert eng.strategy.use_broker_pending is False
    _bar(eng, 900, 100.0, 103.0, 99.5, 102.0, 98.0, True)
    assert eng.strategy.state.pending[1] is not None
    assert not [c for c in broker.calls if c[0] == "pending_stop"]


def test_buy_breakout_sends_one_market_order_with_sl_tp():
    eng, broker, _ = _engine()
    _bar(eng, 900, 100.0, 103.0, 99.5, 102.0, 98.0, True)  # BUY stop @103, day low 99.5
    _tick(eng, broker, 102.7, 102.9, hi=102.9, lo=101.9)  # below level → nothing
    assert not [c for c in broker.calls if c[0] == "market"]
    _tick(eng, broker, 103.0, 103.2, hi=103.2, lo=101.9)  # breaks 103
    mk = [c for c in broker.calls if c[0] == "market"]
    assert len(mk) == 1
    _, side, lot, sl, tp, price, ticket = mk[0]
    assert side == 1 and lot == 0.01 and sl == 99.5 and price == 103.2
    assert abs(tp - 108.2) < 1e-9
    # Same candle, more ticks → no duplicate order
    _tick(eng, broker, 103.5, 103.7, hi=103.7, lo=101.9)
    assert len([c for c in broker.calls if c[0] == "market"]) == 1
    assert [(l.side, l.ticket) for l in eng.strategy.state.legs] == [(1, ticket)]


def test_reversal_opens_sell_and_closes_buy_as_signal():
    eng, broker, events = _engine()
    _bar(eng, 900, 100.0, 103.0, 99.5, 102.0, 98.0, True)
    _tick(eng, broker, 103.0, 103.2, hi=103.2, lo=101.9)  # BUY @103.2
    buy_ticket = eng.strategy.state.legs[0].ticket
    _bar(eng, 1800, 103.5, 103.6, 100.0, 100.2, 104.0, False)  # red below red → SELL stop @100
    assert [l.side for l in eng.strategy.state.legs] == [1]  # setup alone does not close BUY
    _tick(eng, broker, 99.9, 100.1, hi=100.3, lo=99.9)  # breaks 100
    mk = [c for c in broker.calls if c[0] == "market"]
    assert [c[1] for c in mk] == [1, -1]
    assert ("close", buy_ticket, 99.9) in broker.calls
    assert [l.side for l in eng.strategy.state.legs] == [-1]
    assert list(broker.open.values()) == [-1]
    tr = _closed(events)
    assert len(tr) == 1 and tr[0]["side"] == "BUY" and tr[0]["reason"] == "SIGNAL" and tr[0]["exit"] == 99.9


def test_tg_then_continuation_needs_magic_touch():
    eng, broker, events = _engine()
    _bar(eng, 900, 101.0, 101.5, 99.0, 99.5, 102.0, False)  # SELL stop @99
    _tick(eng, broker, 98.9, 99.1, hi=99.6, lo=98.9)  # SELL @98.9, TP 93.9
    _tick(eng, broker, 93.7, 93.9, hi=99.6, lo=93.7)  # TG
    tr = _closed(events)
    assert len(tr) == 1 and tr[0]["reason"] == "TP"
    assert eng.strategy.state.need_touch_side == -1
    # Same trend, red candle away from the line → no new SELL
    _bar(eng, 1800, 96.0, 96.5, 93.0, 93.5, 99.0, False)
    assert eng.strategy.state.pending[-1] is None
    # Pulls back and touches the red line, closes below → SELL setup
    _bar(eng, 2700, 98.5, 99.2, 95.0, 95.5, 99.0, False)
    assert eng.strategy.state.pending[-1] is not None
    _tick(eng, broker, 94.9, 95.1, hi=95.6, lo=94.9)
    assert [c[1] for c in broker.calls if c[0] == "market"] == [-1, -1]


def test_slippage_syncs_broker_tp_to_engine_tp():
    eng, broker, _ = _engine()
    _bar(eng, 900, 100.0, 103.0, 99.5, 102.0, 98.0, True)
    broker.slip = 0.3
    _tick(eng, broker, 103.0, 103.2, hi=103.2, lo=101.9)  # sent TP 108.2, filled 103.5
    mod = [c for c in broker.calls if c[0] == "modify"]
    assert len(mod) == 1 and abs(mod[0][3] - 108.5) < 1e-9
    assert abs(eng.strategy.state.legs[0].tp - 108.5) < 1e-9


def test_broker_side_tp_is_booked_as_tp_and_arms_touch_rule():
    eng, broker, events = _engine()
    _bar(eng, 900, 100.0, 103.0, 99.5, 102.0, 98.0, True)
    _tick(eng, broker, 103.0, 103.2, hi=103.2, lo=101.9)
    t = eng.strategy.state.legs[0].ticket
    broker.open.pop(t)  # MT5 TP hit between engine ticks
    broker.close_info[t] = {"price": 108.2, "reason": "TP"}
    for _ in range(5):
        eng._reconcile_broker_legs()
    tr = _closed(events)
    assert len(tr) == 1 and tr[0]["reason"] == "TP" and tr[0]["exit"] == 108.2
    assert eng.strategy.state.legs == []
    assert eng.strategy.state.need_touch_side == 1


def _restore_with(eng, rows):
    import pandas as pd
    from unittest.mock import patch

    t0 = pd.Timestamp("2026-12-21 09:00", tz="UTC")
    df = pd.DataFrame(
        [
            {"time": t0 + pd.Timedelta(minutes=15 * i), "open": o, "high": h, "low": l,
             "close": c, "magic_trend": m, "is_bull": b}
            for i, (o, h, l, c, m, b) in enumerate(rows)
        ]
    )
    eng._copy_strategy_rates = lambda bars=600: df  # type: ignore[method-assign]
    with patch("engine.magic.compute_full", lambda d, **kw: d):
        eng._restore_trend_break_pending()


RED = 3650.84


def test_restart_restores_untouched_sell_stop_and_fills_on_later_candle():
    eng, broker, events = _engine()
    _restore_with(eng, [
        (3649.2, 3651.9, 3647.1, 3649.6, RED, False),  # green, no setup
        (3649.6, 3650.1, 3644.18, 3644.6, RED, False),  # SELL setup @3644.18
        (3644.6, 3648.1, 3644.3, 3646.4, RED, False),  # next candle misses by 0.12
        (3646.4, 3647.8, 3645.0, 3645.5, RED, False),  # forming, not broken yet
    ])
    p = eng.strategy.state.pending[-1]
    assert p is not None and abs(p.level - 3644.18) < 1e-9
    assert any(k == "signal_restored" for k, _ in events)
    _tick(eng, broker, 3644.1, 3644.3, hi=3647.8, lo=3644.1)
    mk = [c for c in broker.calls if c[0] == "market"]
    assert len(mk) == 1 and mk[0][1] == -1


def test_restart_does_not_chase_a_stop_already_broken():
    eng, _, _ = _engine()
    _restore_with(eng, [
        (3649.6, 3650.1, 3644.18, 3644.6, RED, False),  # SELL setup @3644.18
        (3644.6, 3648.1, 3644.3, 3646.4, RED, False),
        (3646.4, 3647.8, 3643.5, 3645.5, RED, False),  # forming already broke it
    ])
    assert eng.strategy.state.pending[-1] is None


def test_restart_drops_setup_from_before_colour_flip():
    eng, _, _ = _engine()
    _restore_with(eng, [
        (3649.6, 3650.1, 3644.18, 3644.6, RED, False),  # SELL setup, red run
        (3646.0, 3655.0, 3645.0, 3654.0, 3645.0, True),  # Magic flips blue
        (3654.0, 3656.0, 3653.0, 3653.5, 3645.0, True),
    ])
    assert eng.strategy.state.pending[-1] is None
