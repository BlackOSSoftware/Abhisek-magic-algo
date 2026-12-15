"use client";

import type { ComponentType } from "react";
import clsx from "clsx";
import {
  Activity,
  ArrowDownRight,
  ArrowUpRight,
  Menu,
  Power,
  Server,
  Unplug,
  Wifi,
  WifiOff,
} from "lucide-react";
import type { LiveSnapshot } from "@/lib/types";

function StatusChip({
  ok,
  icon: Icon,
  label,
  className,
}: {
  ok: boolean;
  icon: ComponentType<{ size?: number; className?: string }>;
  label: string;
  className?: string;
}) {
  return (
    <span
      className={clsx(
        "inline-flex items-center gap-1.5 px-2 py-1 rounded-md text-[11px] font-medium border whitespace-nowrap",
        ok ? "border-up/35 text-up bg-up/5" : "border-down/35 text-down bg-down/5",
        className
      )}
      title={label}
    >
      <Icon size={13} />
      <span className="hidden sm:inline">{label}</span>
    </span>
  );
}

function engineTone(engine: string) {
  if (engine === "RUNNING") return "text-up border-up/35 bg-up/5";
  if (engine === "ERROR" || engine === "DISCONNECTED") return "text-down border-down/35 bg-down/5";
  if (
    engine === "PAUSED" ||
    engine === "SYNCING" ||
    engine === "INITIALIZING" ||
    engine === "CONNECTING"
  )
    return "text-warn border-warn/35 bg-warn/5";
  return "text-muted border-border bg-black/[0.02] dark:bg-white/[0.03]";
}

export function HeaderBar({
  snap,
  liveOk,
  wsOk,
  onToggle,
  onMenu,
}: {
  snap: LiveSnapshot;
  liveOk: boolean;
  wsOk?: boolean;
  onToggle: () => void;
  onMenu?: () => void;
}) {
  const running = snap.engine === "RUNNING";
  const connecting = snap.engine === "CONNECTING";
  const feedOk = liveOk || snap.bid != null;

  return (
    <header className="min-h-12 border-b border-border bg-panel px-2 sm:px-4 py-2 flex flex-wrap items-center gap-2 sm:gap-3 shrink-0">
      <button
        type="button"
        className="md:hidden p-2 rounded-md text-muted hover:bg-black/5 dark:hover:bg-white/5"
        onClick={onMenu}
        aria-label="Open menu"
      >
        <Menu size={20} />
      </button>

      <div className="flex items-center gap-1.5 font-semibold text-sm min-w-0">
        <Server size={15} className="text-accent shrink-0" />
        <span className="truncate">{snap.symbol}</span>
      </div>

      <div className="flex items-center gap-2 sm:gap-3 tabular text-sm">
        <div className="flex items-center gap-1" title="Bid">
          <ArrowDownRight size={14} className="text-down shrink-0" />
          <span className="text-muted text-[10px] uppercase hidden sm:inline">Bid</span>
          <span className="font-medium">{snap.bid?.toFixed(2) ?? "—"}</span>
        </div>
        <div className="flex items-center gap-1" title="Ask">
          <ArrowUpRight size={14} className="text-up shrink-0" />
          <span className="text-muted text-[10px] uppercase hidden sm:inline">Ask</span>
          <span className="font-medium">{snap.ask?.toFixed(2) ?? "—"}</span>
        </div>
      </div>

      <div className="flex items-center gap-1.5 sm:gap-2 flex-wrap">
        <StatusChip
          ok={feedOk}
          icon={feedOk ? Wifi : WifiOff}
          label={
            wsOk
              ? "Live"
              : feedOk
                ? "Live (REST)"
                : "Feed Down"
          }
        />
        <StatusChip
          ok={!!snap.mt5_connected}
          icon={snap.mt5_connected ? Server : Unplug}
          label={snap.mt5_connected ? "MT5" : "MT5 Off"}
        />
        <span
          className={clsx(
            "inline-flex items-center gap-1.5 px-2 py-1 rounded-md text-[11px] font-medium border whitespace-nowrap",
            engineTone(snap.engine)
          )}
          title={`Engine: ${snap.engine}`}
        >
          <Activity size={13} />
          <span className="hidden sm:inline">Engine:</span>
          <span>{connecting ? "…" : snap.engine}</span>
        </span>
      </div>

      <div className="ml-auto flex items-center">
        <button
          type="button"
          onClick={onToggle}
          disabled={connecting}
          className={clsx(
            "inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md text-sm font-medium text-white shadow-sm disabled:opacity-50",
            running ? "bg-down hover:brightness-95 text-white" : "btn-accent"
          )}
        >
          <Power size={15} />
          <span>{running ? "Stop Algo" : connecting ? "…" : "Start Algo"}</span>
        </button>
      </div>
    </header>
  );
}
