"use client";

import type { LucideIcon } from "lucide-react";
import {
  Activity,
  ArrowDownToLine,
  ArrowUpToLine,
  TrendingUp,
  Wallet,
} from "lucide-react";
import { TradingChart } from "@/components/TradingChart";
import { useLiveContext } from "@/lib/LiveContext";
import { formatIstClock } from "@/lib/istTime";
import clsx from "clsx";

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
  const pnlTone = snap.today_pnl > 0 ? "up" : snap.today_pnl < 0 ? "down" : "neutral";
  const floatTone =
    snap.floating_pnl > 0 ? "up" : snap.floating_pnl < 0 ? "down" : "neutral";
  const pnlPrefix = snap.today_pnl > 0 ? "+" : "";
  const floatPrefix = snap.floating_pnl > 0 ? "+" : "";

  return (
    <div className="space-y-4 h-full min-h-0 flex flex-col">
      <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-5 gap-3 shrink-0">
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

      <div className="flex-1 min-h-[420px] min-w-0">
        <TradingChart />
      </div>

      <section className="bg-panel border border-border rounded overflow-hidden shrink-0">
        <div className="px-3 py-2 border-b border-border text-sm font-medium">Open Positions</div>
        <div className="overflow-auto">
          <table className="w-full text-sm min-w-[720px]">
            <thead className="text-muted text-xs">
              <tr>
                <th className="text-left px-3 py-1">Ticket</th>
                <th className="text-left px-3 py-1">Side</th>
                <th className="text-left px-3 py-1">Signal</th>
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
                  <td colSpan={9} className="px-3 py-3 text-muted">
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
                  <td className="px-3 py-1.5 tabular text-muted">
                    {leg.signal_bar_ts != null
                      ? `${leg.side} · ${formatIstClock(leg.signal_bar_ts)} MT5`
                      : "—"}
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
  );
}
