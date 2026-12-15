"use client";

import { useEffect, useState } from "react";
import type { LucideIcon } from "lucide-react";
import {
  Activity,
  ArrowDownToLine,
  ArrowUpToLine,
  TrendingUp,
  Wallet,
} from "lucide-react";
import { TradingChart } from "@/components/TradingChart";
import { api } from "@/lib/api";
import { formatIstClock } from "@/lib/istTime";
import { useLiveContext } from "@/lib/LiveContext";
import clsx from "clsx";

type SignalRow = {
  id?: number;
  ts?: number;
  bar_ts?: number;
  side: string;
  level: number;
  status: string;
};

function StatCard({
  label,
  value,
  icon: Icon,
  tone,
  prefix,
}: {
  label: string;
  value: string;
  icon: LucideIcon;
  tone?: "up" | "down" | "neutral" | "warn";
  prefix?: string;
}) {
  const toneCls =
    tone === "up"
      ? "text-up"
      : tone === "down"
        ? "text-down"
        : tone === "warn"
          ? "text-[var(--warn)]"
          : "text-[var(--text)]";
  const iconWrap =
    tone === "up"
      ? "bg-up/15 text-up"
      : tone === "down"
        ? "bg-down/15 text-down"
        : tone === "warn"
          ? "bg-[var(--warn)]/15 text-[var(--warn)]"
          : "bg-black/5 dark:bg-white/5 text-muted";

  return (
    <div className="bg-panel border border-border rounded-xl px-4 py-4 min-h-[88px] flex items-center gap-3.5 min-w-0">
      <div
        className={clsx(
          "shrink-0 h-11 w-11 rounded-xl flex items-center justify-center",
          iconWrap
        )}
      >
        <Icon size={22} strokeWidth={2} />
      </div>
      <div className="min-w-0 flex-1">
        <div className="text-xs text-muted tracking-wide truncate">{label}</div>
        <div className={clsx("text-2xl font-semibold tabular leading-none mt-1.5 truncate", toneCls)}>
          {prefix}
          {value}
        </div>
      </div>
    </div>
  );
}

export default function DashboardPage() {
  const { snap } = useLiveContext();
  const [signals, setSignals] = useState<SignalRow[]>([]);
  const pnlTone = snap.today_pnl > 0 ? "up" : snap.today_pnl < 0 ? "down" : "neutral";
  const floatTone =
    snap.floating_pnl > 0 ? "up" : snap.floating_pnl < 0 ? "down" : "neutral";
  const pnlPrefix = snap.today_pnl > 0 ? "+" : "";
  const floatPrefix = snap.floating_pnl > 0 ? "+" : "";

  useEffect(() => {
    let dead = false;
    async function load() {
      try {
        const res = await api.signals();
        if (!dead) setSignals((res.signals || []) as SignalRow[]);
      } catch {
        /* ignore */
      }
    }
    load();
    const id = window.setInterval(load, 3000);
    return () => {
      dead = true;
      window.clearInterval(id);
    };
  }, [snap.signals_today, snap.pending.length]);

  // Live armed rows first, then recent DB signals (dedupe by bar_ts+side)
  const liveKeys = new Set(
    (snap.pending || []).map((p) => `${p.side}:${p.bar_ts}`)
  );
  const signalRows: SignalRow[] = [
    ...(snap.pending || []).map((p) => ({
      side: p.side,
      level: p.level,
      bar_ts: p.bar_ts,
      status: "ARMED",
    })),
    ...signals.filter((s) => !liveKeys.has(`${s.side}:${s.bar_ts}`)).slice(0, 12),
  ];

  return (
    <div className="space-y-4 h-full flex flex-col">
      <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-5 gap-3">
        <StatCard
          label="Today's P&L"
          value={snap.today_pnl.toFixed(2)}
          prefix={pnlPrefix}
          icon={Wallet}
          tone={pnlTone}
        />
        <StatCard
          label="Floating P&L"
          value={snap.floating_pnl.toFixed(2)}
          prefix={floatPrefix}
          icon={Activity}
          tone={floatTone}
        />
        <StatCard
          label="Today's Signals"
          value={String(snap.signals_today)}
          icon={TrendingUp}
          tone="neutral"
        />
        <StatCard
          label="Day High"
          value={snap.day_high != null ? snap.day_high.toFixed(2) : "—"}
          icon={ArrowUpToLine}
          tone="up"
        />
        <StatCard
          label="Day Low"
          value={snap.day_low != null ? snap.day_low.toFixed(2) : "—"}
          icon={ArrowDownToLine}
          tone="down"
        />
      </div>

      <div className="flex-1 min-h-[420px]">
        <TradingChart />
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-3 gap-3">
        <section className="bg-panel border border-border rounded overflow-hidden">
          <div className="px-3 py-2 border-b border-border text-sm font-medium">
            Today&apos;s Signals
          </div>
          <table className="w-full text-sm">
            <thead className="text-muted text-xs">
              <tr>
                <th className="text-left px-3 py-1">Time</th>
                <th className="text-left px-3 py-1">Side</th>
                <th className="text-right px-3 py-1">Entry</th>
                <th className="text-right px-3 py-1">Status</th>
              </tr>
            </thead>
            <tbody>
              {signalRows.length === 0 && (
                <tr>
                  <td colSpan={4} className="px-3 py-3 text-muted">
                    No signals yet
                  </td>
                </tr>
              )}
              {signalRows.map((s, i) => {
                const st = (s.status || "ARMED").toUpperCase();
                return (
                  <tr key={`${s.side}-${s.bar_ts ?? s.ts}-${i}`} className="border-t border-border">
                    <td className="px-3 py-1.5 tabular">
                      {formatIstClock(s.bar_ts ?? s.ts)}
                    </td>
                    <td
                      className={clsx(
                        "px-3 py-1.5",
                        s.side === "BUY" ? "text-up" : "text-down"
                      )}
                    >
                      {s.side}
                    </td>
                    <td className="px-3 py-1.5 text-right tabular">
                      {Number(s.level).toFixed(2)}
                    </td>
                    <td
                      className={clsx(
                        "px-3 py-1.5 text-right text-xs font-medium",
                        st === "FILLED"
                          ? "text-up"
                          : st === "EXPIRED"
                            ? "text-muted"
                            : "text-[var(--warn)]"
                      )}
                    >
                      {st === "ARMED" ? "WAITING" : st}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </section>

        <section className="bg-panel border border-border rounded overflow-hidden xl:col-span-2">
          <div className="px-3 py-2 border-b border-border text-sm font-medium">Open Positions</div>
          <div className="overflow-auto">
            <table className="w-full text-sm min-w-[720px]">
              <thead className="text-muted text-xs">
                <tr>
                  <th className="text-left px-3 py-1">Ticket</th>
                  <th className="text-left px-3 py-1">Side</th>
                  <th className="text-right px-3 py-1">Lot</th>
                  <th className="text-right px-3 py-1">Entry</th>
                  <th className="text-right px-3 py-1">Current</th>
                  <th className="text-right px-3 py-1">SL</th>
                  <th className="text-right px-3 py-1">TP</th>
                  <th className="text-right px-3 py-1">Float</th>
                </tr>
              </thead>
              <tbody>
                {snap.open_legs.length === 0 && (
                  <tr>
                    <td colSpan={8} className="px-3 py-3 text-muted">
                      No open positions
                    </td>
                  </tr>
                )}
                {snap.open_legs.map((leg) => (
                  <tr key={leg.ticket} className="border-t border-border">
                    <td className="px-3 py-1.5 tabular">{leg.ticket}</td>
                    <td className={clsx("px-3 py-1.5", leg.side === "BUY" ? "text-up" : "text-down")}>
                      {leg.side}
                    </td>
                    <td className="px-3 py-1.5 text-right tabular">{leg.lot ?? "—"}</td>
                    <td className="px-3 py-1.5 text-right tabular">
                      {leg.entry != null ? Number(leg.entry).toFixed(2) : "—"}
                    </td>
                    <td className="px-3 py-1.5 text-right tabular">
                      {leg.current != null ? Number(leg.current).toFixed(2) : "—"}
                    </td>
                    <td className="px-3 py-1.5 text-right tabular">
                      {leg.sl != null ? Number(leg.sl).toFixed(2) : "—"}
                    </td>
                    <td className="px-3 py-1.5 text-right tabular">
                      {leg.tp != null ? Number(leg.tp).toFixed(2) : "—"}
                    </td>
                    <td
                      className={clsx(
                        "px-3 py-1.5 text-right tabular",
                        (leg.floating_pnl ?? 0) >= 0 ? "text-up" : "text-down"
                      )}
                    >
                      {leg.floating_pnl != null ? Number(leg.floating_pnl).toFixed(2) : "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      </div>

      <section className="bg-panel border border-border rounded overflow-hidden">
        <div className="px-3 py-2 border-b border-border text-sm font-medium">Pending Orders</div>
        <table className="w-full text-sm">
          <thead className="text-muted text-xs">
            <tr>
              <th className="text-left px-3 py-1">Type</th>
              <th className="text-right px-3 py-1">Entry</th>
              <th className="text-right px-3 py-1">Status</th>
            </tr>
          </thead>
          <tbody>
            {snap.pending.length === 0 && (
              <tr>
                <td colSpan={3} className="px-3 py-3 text-muted">
                  No pending
                </td>
              </tr>
            )}
            {snap.pending.map((p, i) => {
              const kind = (snap.breakout_levels || []).find(
                (b) => b.side === p.side && Math.abs(Number(b.level) - Number(p.level)) < 1e-6
              )?.kind;
              return (
                <tr key={i} className="border-t border-border">
                  <td className={clsx("px-3 py-1.5", p.side === "BUY" ? "text-up" : "text-down")}>
                    {p.side} STOP
                  </td>
                  <td className="px-3 py-1.5 text-right tabular">
                    {p.level != null ? Number(p.level).toFixed(2) : "—"}
                  </td>
                  <td className="px-3 py-1.5 text-right text-[var(--warn)]">
                    {kind === "watch" ? "Watch" : "Armed"}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </section>
    </div>
  );
}
