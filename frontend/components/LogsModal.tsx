"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { RefreshCcw, X } from "lucide-react";
import { api } from "@/lib/api";
import { formatIstDateTime } from "@/lib/istTime";
import clsx from "clsx";

type LogEvent = {
  id: number;
  ts: number;
  kind: string;
  created_at?: string;
  payload?: Record<string, unknown>;
};

const KIND_FILTERS = [
  { key: "", label: "All" },
  { key: "order_filled", label: "Fills" },
  { key: "trade_closed", label: "Closes" },
  { key: "signal_armed", label: "Arms" },
  { key: "pending_placed", label: "Pending" },
  { key: "pending_expired", label: "Expired" },
  { key: "engine_start", label: "Engine" },
] as const;

function kindTone(kind: string): string {
  if (kind.includes("error") || kind.includes("reject") || kind.includes("fail")) {
    return "text-down";
  }
  if (kind.includes("filled") || kind.includes("start") || kind.includes("placed")) {
    return "text-up";
  }
  if (kind.includes("expired") || kind.includes("stop") || kind.includes("kill")) {
    return "text-[var(--warn)]";
  }
  return "text-[var(--text)]";
}

function payloadPreview(payload: Record<string, unknown> | undefined): string {
  if (!payload || Object.keys(payload).length === 0) return "—";
  try {
    return JSON.stringify(payload);
  } catch {
    return String(payload);
  }
}

export function LogsModal({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [events, setEvents] = useState<LogEvent[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [kind, setKind] = useState("");
  const [auto, setAuto] = useState(true);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await api.events(250, kind || undefined);
      setEvents((res.events || []) as LogEvent[]);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to load logs");
    } finally {
      setLoading(false);
    }
  }, [kind]);

  useEffect(() => {
    if (!open) return;
    load();
  }, [open, load]);

  useEffect(() => {
    if (!open || !auto) return;
    const id = window.setInterval(load, 3000);
    return () => window.clearInterval(id);
  }, [open, auto, load]);

  useEffect(() => {
    if (!open) return;
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") onClose();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  const kindsPresent = useMemo(() => {
    const s = new Set(events.map((e) => e.kind));
    return [...s].sort();
  }, [events]);

  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-[80] flex items-end sm:items-center justify-center p-0 sm:p-4"
      role="dialog"
      aria-modal="true"
      aria-label="System logs"
    >
      <button
        type="button"
        className="absolute inset-0 bg-black/50 backdrop-blur-[1px]"
        aria-label="Close logs"
        onClick={onClose}
      />
      <div className="relative z-[81] w-full sm:max-w-4xl max-h-[92vh] sm:max-h-[85vh] flex flex-col rounded-t-xl sm:rounded-xl border border-border bg-panel shadow-2xl overflow-hidden">
        <div className="flex items-center gap-2 px-3 sm:px-4 py-3 border-b border-border shrink-0">
          <div className="min-w-0 flex-1">
            <h2 className="text-sm font-semibold leading-tight">System Logs</h2>
            <p className="text-[11px] text-muted truncate">
              Live engine events · MT5 · {events.length} rows
              {kindsPresent.length ? ` · ${kindsPresent.length} kinds` : ""}
            </p>
          </div>
          <label className="hidden sm:inline-flex items-center gap-1.5 text-[11px] text-muted mr-1">
            <input
              type="checkbox"
              checked={auto}
              onChange={(e) => setAuto(e.target.checked)}
              className="rounded border-border"
            />
            Auto
          </label>
          <button
            type="button"
            onClick={load}
            disabled={loading}
            className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-md border border-border text-xs hover:bg-black/5 dark:hover:bg-white/5 disabled:opacity-50"
          >
            <RefreshCcw size={13} className={loading ? "animate-spin" : ""} />
            Refresh
          </button>
          <button
            type="button"
            onClick={onClose}
            className="inline-flex h-8 w-8 items-center justify-center rounded-md text-muted hover:bg-black/5 dark:hover:bg-white/5"
            aria-label="Close"
          >
            <X size={16} />
          </button>
        </div>

        <div className="flex gap-1.5 px-3 sm:px-4 py-2 border-b border-border overflow-x-auto shrink-0">
          {KIND_FILTERS.map((f) => (
            <button
              key={f.key || "all"}
              type="button"
              onClick={() => setKind(f.key)}
              className={clsx(
                "px-2.5 py-1 rounded-md text-[11px] font-medium shrink-0 border transition",
                kind === f.key
                  ? "border-accent bg-accent/10 text-accent"
                  : "border-transparent text-muted hover:bg-black/5 dark:hover:bg-white/5"
              )}
            >
              {f.label}
            </button>
          ))}
        </div>

        <div className="flex-1 min-h-0 overflow-auto">
          {error && (
            <div className="px-4 py-3 text-sm text-down border-b border-down/20 bg-down/5">
              {error}
            </div>
          )}
          {loading && events.length === 0 && (
            <div className="px-4 py-8 text-sm text-muted text-center">Loading logs…</div>
          )}
          {!loading && !error && events.length === 0 && (
            <div className="px-4 py-8 text-sm text-muted text-center">No events yet</div>
          )}
          {events.length > 0 && (
            <table className="w-full text-xs sm:text-sm">
              <thead className="sticky top-0 bg-panel border-b border-border text-muted text-[10px] uppercase tracking-wide">
                <tr>
                  <th className="text-left font-medium px-3 py-2 w-[9.5rem]">Time (MT5)</th>
                  <th className="text-left font-medium px-2 py-2 w-[8.5rem]">Kind</th>
                  <th className="text-left font-medium px-3 py-2">Details</th>
                </tr>
              </thead>
              <tbody>
                {events.map((ev) => (
                  <tr key={ev.id} className="border-t border-border/70 align-top hover:bg-black/[0.02] dark:hover:bg-white/[0.03]">
                    <td className="px-3 py-2 tabular text-muted whitespace-nowrap">
                      {formatIstDateTime(Math.floor(Number(ev.ts)))}
                    </td>
                    <td className={clsx("px-2 py-2 font-medium whitespace-nowrap", kindTone(ev.kind))}>
                      {ev.kind}
                    </td>
                    <td className="px-3 py-2 font-mono text-[11px] text-muted break-all">
                      {payloadPreview(ev.payload)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </div>
  );
}
