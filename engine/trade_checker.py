"""
Live Trade Checker — validates fills/exits against OUR strategy signals.

Rules (chart / arm_signals source of truth):
  • BUY/SELL arms come from candle buy_signal / sell_signal
  • EXIT B / EXIT S come from candle exit_buy / exit_sell (signals only — not MT5 history)
  • Opposite arm after other side was armed → EXIT on the new arm bar
    (e.g. SELL @16:34 then BUY @16:51 → EXIT S on 16:51)
  • Adverse Magic STEP while that side is the live signal → EXIT on that bar
  • Filled DB signals should sit on (or next to) an arm bar
  • STEP/SIGNAL trade closes should land on a matching EXIT flag bar
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Optional


@dataclass
class CheckIssue:
    code: str
    severity: str  # error | warn | info
    bar_ts: Optional[int] = None
    side: Optional[str] = None
    message: str = ""
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class CheckReport:
    ok: bool
    bars: int = 0
    arms_buy: int = 0
    arms_sell: int = 0
    exits_buy: int = 0
    exits_sell: int = 0
    signals_checked: int = 0
    trades_checked: int = 0
    issues: list[CheckIssue] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "bars": self.bars,
            "arms_buy": self.arms_buy,
            "arms_sell": self.arms_sell,
            "exits_buy": self.exits_buy,
            "exits_sell": self.exits_sell,
            "signals_checked": self.signals_checked,
            "trades_checked": self.trades_checked,
            "issue_count": len(self.issues),
            "errors": sum(1 for i in self.issues if i.severity == "error"),
            "warns": sum(1 for i in self.issues if i.severity == "warn"),
            "issues": [i.to_dict() for i in self.issues],
        }


def _bar_ts(c: dict) -> int:
    return int(c.get("time") or 0)


def _floor_min(ts: int) -> int:
    return (int(ts) // 60) * 60


def index_candles(candles: list[dict]) -> dict[int, dict]:
    out: dict[int, dict] = {}
    for c in candles:
        t = _bar_ts(c)
        if t > 0:
            out[_floor_min(t)] = c
    return out


def nearest_bar(ts: int, by_time: dict[int, dict], window: int = 120) -> Optional[int]:
    bar = _floor_min(ts)
    if bar in by_time:
        return bar
    for d in range(60, window + 1, 60):
        if bar - d in by_time:
            return bar - d
        if bar + d in by_time:
            return bar + d
    return None


def check_signal_exits(
    candles: list[dict],
    trades: Optional[list[dict]] = None,
) -> list[CheckIssue]:
    """
    Opposite-arm EXIT consistency (Logic1).

    TP/SL/MANUAL clears live signal side (those are not EXIT B/S markers).
    STEP/SIGNAL / exit_* flags also clear. Then opposite arm must paint EXIT.
    """
    issues: list[CheckIssue] = []
    signal_side = 0  # 1 BUY, -1 SELL

    # bar_ts → sides closed by non-signal reasons (TP/SL/MANUAL/KILL)
    cleared: dict[int, set[str]] = {}
    for tr in trades or []:
        reason = str(tr.get("reason") or "").upper()
        side = str(tr.get("side") or "").upper()
        exit_ts = tr.get("exit_ts")
        if not exit_ts or int(exit_ts) < 1_000_000_000:
            continue
        bar = _floor_min(int(exit_ts))
        if reason in ("TP", "SL", "MANUAL", "KILL", "EOD"):
            cleared.setdefault(bar, set()).add(side)
        # STEP/SIGNAL also end the side — prefer chart exit_*, but clear state either way
        if reason in ("STEP", "SIGNAL"):
            cleared.setdefault(bar, set()).add(side)

    for c in candles:
        t = _bar_ts(c)
        bar = _floor_min(t)
        exit_b = bool(c.get("exit_buy"))
        exit_s = bool(c.get("exit_sell"))
        buy = bool(c.get("buy_signal"))
        sell = bool(c.get("sell_signal"))

        # Price / manual closes clear signal side (not chart EXIT markers)
        for s in cleared.get(bar, set()):
            if s == "BUY" and signal_side == 1:
                signal_side = 0
            if s == "SELL" and signal_side == -1:
                signal_side = 0

        # Chart EXIT flags clear
        if exit_b and signal_side == 1:
            signal_side = 0
        if exit_s and signal_side == -1:
            signal_side = 0

        if buy:
            if signal_side == -1 and not exit_s:
                issues.append(
                    CheckIssue(
                        code="missing_exit_s_on_buy_arm",
                        severity="error",
                        bar_ts=t,
                        side="SELL",
                        message="BUY arm after SELL signal but exit_sell missing (Logic1)",
                    )
                )
            signal_side = 1
        if sell:
            if signal_side == 1 and not exit_b:
                issues.append(
                    CheckIssue(
                        code="missing_exit_b_on_sell_arm",
                        severity="error",
                        bar_ts=t,
                        side="BUY",
                        message="SELL arm after BUY signal but exit_buy missing (Logic1)",
                    )
                )
            signal_side = -1

    return issues


def check_db_signals(
    candles: list[dict],
    signals: list[dict],
    *,
    window: int = 300,
) -> list[CheckIssue]:
    """FILLED/ARMED rows should align with chart arm flags (±5m)."""
    by_time = index_candles(candles)
    issues: list[CheckIssue] = []
    for s in signals:
        side = str(s.get("side") or "").upper()
        status = str(s.get("status") or "").upper()
        bar_ts = s.get("bar_ts") or s.get("ts")
        if not bar_ts:
            continue
        bar = nearest_bar(int(bar_ts), by_time, window=window)
        if bar is None:
            if status in ("FILLED", "ARMED"):
                issues.append(
                    CheckIssue(
                        code="signal_bar_missing",
                        severity="warn",
                        bar_ts=int(bar_ts),
                        side=side,
                        message=f"signal {status} bar not in chart window",
                        detail={"level": s.get("level")},
                    )
                )
            continue
        if status not in ("FILLED", "ARMED"):
            continue
        ok = False
        for d in range(0, window + 1, 60):
            for b in (bar - d, bar + d):
                c2 = by_time.get(b)
                if not c2:
                    continue
                if side == "BUY" and bool(c2.get("buy_signal")):
                    ok = True
                if side == "SELL" and bool(c2.get("sell_signal")):
                    ok = True
            if ok:
                break
        if not ok:
            issues.append(
                CheckIssue(
                    code="filled_without_arm",
                    severity="warn",
                    bar_ts=bar,
                    side=side,
                    message=f"{status} {side} has no matching chart arm within ±{window // 60}m",
                    detail={"level": s.get("level"), "status": status},
                )
            )
    return issues


def check_db_trades(
    candles: list[dict],
    trades: list[dict],
    *,
    window: int = 180,
) -> list[CheckIssue]:
    """
    STEP/SIGNAL closes should match EXIT flags.
    TP/SL are price exits — only warn if completely off chart.
    """
    by_time = index_candles(candles)
    issues: list[CheckIssue] = []
    for tr in trades:
        reason = str(tr.get("reason") or "").upper()
        side = str(tr.get("side") or "").upper()
        exit_ts = tr.get("exit_ts")
        if not exit_ts or int(exit_ts) < 1_000_000_000:
            continue
        bar = nearest_bar(int(exit_ts), by_time, window=window)
        if bar is None:
            issues.append(
                CheckIssue(
                    code="trade_exit_off_chart",
                    severity="warn",
                    bar_ts=int(exit_ts),
                    side=side,
                    message=f"{reason} close not in chart window",
                    detail={"entry": tr.get("entry"), "exit": tr.get("exit")},
                )
            )
            continue
        c = by_time[bar]
        if reason in ("STEP", "SIGNAL"):
            need = "exit_buy" if side == "BUY" else "exit_sell"
            # also accept ±1m (bar_ts vs wall clock legacy)
            ok = bool(c.get(need))
            if not ok:
                for d in (-60, 60, -120, 120):
                    alt = by_time.get(bar + d)
                    if alt and bool(alt.get(need)):
                        ok = True
                        break
            if not ok:
                issues.append(
                    CheckIssue(
                        code="mt5_exit_without_signal",
                        severity="error",
                        bar_ts=bar,
                        side=side,
                        message=f"MT5 {reason} {side} close has no chart {need} (exits must follow signals)",
                        detail={"reason": reason, "exit": tr.get("exit")},
                    )
                )
    return issues


def run_trade_check(
    candles: list[dict],
    *,
    signals: Optional[list[dict]] = None,
    trades: Optional[list[dict]] = None,
) -> CheckReport:
    candles = [c for c in (candles or []) if c and _bar_ts(c) > 0]
    signals = list(signals or [])
    trades = list(trades or [])

    issues: list[CheckIssue] = []
    # Logic1 opposite-EXIT unit helper — live chart sim can TP-clear without a DB
    # trade, so we only enforce EXIT via DB STEP/SIGNAL ↔ chart exit_* below.
    issues.extend(check_db_signals(candles, signals))
    issues.extend(check_db_trades(candles, trades))
    # Optional: surface Logic1 arm↔EXIT gaps as warns (not hard-fail live)
    for iss in check_signal_exits(candles, trades=trades):
        iss.severity = "warn"
        issues.append(iss)

    arms_buy = sum(1 for c in candles if c.get("buy_signal"))
    arms_sell = sum(1 for c in candles if c.get("sell_signal"))
    exits_buy = sum(1 for c in candles if c.get("exit_buy"))
    exits_sell = sum(1 for c in candles if c.get("exit_sell"))
    errors = [i for i in issues if i.severity == "error"]

    return CheckReport(
        ok=len(errors) == 0,
        bars=len(candles),
        arms_buy=arms_buy,
        arms_sell=arms_sell,
        exits_buy=exits_buy,
        exits_sell=exits_sell,
        signals_checked=len(signals),
        trades_checked=len(trades),
        issues=issues,
    )
