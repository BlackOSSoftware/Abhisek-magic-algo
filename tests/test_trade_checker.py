"""Live trade checker — signal EXIT rules (not MT5 history)."""

from __future__ import annotations

from engine.trade_checker import check_signal_exits, run_trade_check


def _c(
    t: int,
    *,
    buy: bool = False,
    sell: bool = False,
    exit_b: bool = False,
    exit_s: bool = False,
    mag: float = 100.0,
) -> dict:
    return {
        "time": t,
        "buy_signal": buy,
        "sell_signal": sell,
        "exit_buy": exit_b,
        "exit_sell": exit_s,
        "magic_trend": mag,
    }


def test_1634_sell_1651_buy_requires_exit_s():
    """User rule: SELL@16:34 then BUY@16:51 → EXIT S on BUY bar."""
    t0 = 1_700_000_000
    candles = [
        _c(t0, sell=True, mag=100.0),  # 16:34 SELL
        _c(t0 + 60, mag=100.0),
        _c(t0 + 120, buy=True, exit_s=True, mag=100.5),  # 16:51 BUY + EXIT S
    ]
    issues = check_signal_exits(candles)
    assert not any(i.code == "missing_exit_s_on_buy_arm" for i in issues)

    bad = [
        _c(t0, sell=True, mag=100.0),
        _c(t0 + 120, buy=True, exit_s=False, mag=100.5),  # missing EXIT S
    ]
    issues_bad = check_signal_exits(bad)
    assert any(i.code == "missing_exit_s_on_buy_arm" for i in issues_bad)


def test_tp_clears_side_so_later_opposite_arm_ok():
    """After BUY→TP, a later SELL arm must NOT demand EXIT B."""
    t0 = 1_700_000_000
    candles = [
        _c(t0, buy=True, mag=100.0),
        _c(t0 + 60, mag=100.0),
        _c(t0 + 120, sell=True, mag=99.0),
    ]
    trades = [{"side": "BUY", "reason": "TP", "exit_ts": t0 + 60, "entry": 100, "exit": 105}]
    issues = check_signal_exits(candles, trades=trades)
    assert not any(i.code == "missing_exit_b_on_sell_arm" for i in issues)


def test_mt5_step_close_without_chart_exit_is_error():
    t0 = 1_700_000_000
    candles = [_c(t0, mag=100.0), _c(t0 + 60, mag=99.0)]
    trades = [
        {
            "side": "BUY",
            "reason": "STEP",
            "exit_ts": t0 + 60,
            "entry": 100.0,
            "exit": 99.0,
        }
    ]
    report = run_trade_check(candles, trades=trades)
    assert report.ok is False
    assert any(i.code == "mt5_exit_without_signal" for i in report.issues)


def test_mt5_step_close_with_matching_exit_ok():
    t0 = 1_700_000_000
    candles = [_c(t0, buy=True, mag=100.0), _c(t0 + 60, exit_b=True, mag=99.0)]
    trades = [
        {
            "side": "BUY",
            "reason": "STEP",
            "exit_ts": t0 + 60,
            "entry": 100.0,
            "exit": 99.0,
        }
    ]
    report = run_trade_check(candles, trades=trades)
    assert not any(i.code == "mt5_exit_without_signal" for i in report.issues)


def test_filled_signal_must_match_arm():
    t0 = 1_700_000_000
    candles = [_c(t0, buy=True, mag=100.0)]
    signals = [{"side": "BUY", "status": "FILLED", "bar_ts": t0, "level": 100.0}]
    report = run_trade_check(candles, signals=signals)
    assert not any(i.code == "filled_without_arm" for i in report.issues)

    bad_signals = [{"side": "SELL", "status": "FILLED", "bar_ts": t0, "level": 100.0}]
    report_bad = run_trade_check(candles, signals=bad_signals)
    assert any(i.code == "filled_without_arm" for i in report_bad.issues)
