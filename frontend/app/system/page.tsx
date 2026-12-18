"use client";

import { useEffect, useState } from "react";
import clsx from "clsx";
import {
  Activity,
  Ban,
  CheckCircle2,
  CircleOff,
  Database,
  Layers,
  ListOrdered,
  Moon,
  Power,
  Repeat,
  Save,
  ScrollText,
  Server,
  Settings,
  ShieldAlert,
  Sun,
  ToggleLeft,
  Trash2,
  UserRound,
  Wifi,
  XCircle,
  type LucideIcon,
} from "lucide-react";
import { api } from "@/lib/api";
import { LogsModal } from "@/components/LogsModal";
import { useLiveContext } from "@/lib/LiveContext";

export default function SystemPage() {
  const { snap, setToast } = useLiveContext();
  const [offCancelPending, setOffCancelPending] = useState(true);
  const [offClosePositions, setOffClosePositions] = useState(false);
  const [modeCancelPending, setModeCancelPending] = useState(true);
  const [modeClosePositions, setModeClosePositions] = useState(false);
  const [sideOffCancelPending, setSideOffCancelPending] = useState(true);
  const [sideOffClosePositions, setSideOffClosePositions] = useState(false);
  const [theme, setTheme] = useState<"light" | "dark">("light");
  const [logsOpen, setLogsOpen] = useState(false);
  const [clearingDb, setClearingDb] = useState(false);

  useEffect(() => {
    const t = (localStorage.getItem("tm-theme") as "light" | "dark") || "light";
    setTheme(t);
    api.settings().then((s) => {
      setOffCancelPending(Boolean(s.off_cancel_pending ?? true));
      setOffClosePositions(Boolean(s.off_close_positions ?? false));
      setModeCancelPending(Boolean(s.mode_change_cancel_pending ?? true));
      setModeClosePositions(Boolean(s.mode_change_close_positions ?? false));
      setSideOffCancelPending(Boolean(s.side_off_cancel_pending ?? true));
      setSideOffClosePositions(Boolean(s.side_off_close_positions ?? false));
    });
  }, []);

  function applyTheme(next: "light" | "dark") {
    setTheme(next);
    localStorage.setItem("tm-theme", next);
    document.documentElement.classList.toggle("dark", next === "dark");
  }

  async function save() {
    try {
      await api.saveSettings({
        off_cancel_pending: offCancelPending,
        off_close_positions: offClosePositions,
        mode_change_cancel_pending: modeCancelPending,
        mode_change_close_positions: modeClosePositions,
        side_off_cancel_pending: sideOffCancelPending,
        side_off_close_positions: sideOffClosePositions,
      });
      setToast("Configuration Saved");
    } catch (e) {
      setToast(e instanceof Error ? e.message : "Save failed");
    }
  }

  async function clearDb() {
    const ok = window.confirm(
      "Clear database history?\n\nDeletes: trades, signals, events, daily stats.\nKeeps: settings.\nDoes NOT close open MT5 positions."
    );
    if (!ok) return;
    setClearingDb(true);
    try {
      const res = await api.clearDb();
      const n =
        (res.deleted?.trades || 0) +
        (res.deleted?.signals || 0) +
        (res.deleted?.events || 0) +
        (res.deleted?.daily_stats || 0);
      setToast(`DB cleared (${n} rows)`);
    } catch (e) {
      setToast(e instanceof Error ? e.message : "DB clear failed");
    } finally {
      setClearingDb(false);
    }
  }

  const tickAge =
    snap.feed_age_ms != null ? `${Math.round(snap.feed_age_ms)} ms` : "—";
  const tickStale = (snap.feed_age_ms ?? 0) > 5000;

  return (
    <div className="h-full w-full max-w-6xl mx-auto flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <span className="inline-flex h-10 w-10 items-center justify-center rounded-lg bg-accent/15 text-accent">
            <Settings size={20} />
          </span>
          <div>
            <h1 className="text-lg font-semibold leading-tight">System Settings</h1>
            <p className="text-sm text-muted">
              Algo OFF · Mode change · Side OFF behaviour · Connection · Appearance
            </p>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => setLogsOpen(true)}
            className="inline-flex items-center gap-2 px-3 py-2 rounded-md border border-border text-sm hover:bg-black/5 dark:hover:bg-white/5"
          >
            <ScrollText size={16} />
            Logs
          </button>
          <button
            type="button"
            onClick={save}
            className="inline-flex items-center gap-2 px-4 py-2 rounded-md btn-accent text-sm font-medium shadow-sm"
          >
            <Save size={16} />
            Save Changes
          </button>
        </div>
      </div>

      <div className="grid grid-cols-2 md:grid-cols-5 gap-2">
        <StatusTile
          icon={Server}
          label="MT5"
          value={snap.mt5_connected ? "Connected" : "Disconnected"}
          ok={!!snap.mt5_connected}
        />
        <StatusTile
          icon={Wifi}
          label="Broker"
          value={snap.broker_connected ? "Connected" : "Disconnected"}
          ok={!!snap.broker_connected}
        />
        <StatusTile
          icon={UserRound}
          label="Account"
          value={snap.account_login ? String(snap.account_login) : "—"}
          ok={!!snap.account_login}
        />
        <StatusTile
          icon={Activity}
          label="Tick Age"
          value={tickAge}
          ok={!tickStale && snap.feed_age_ms != null}
        />
        <StatusTile
          icon={Power}
          label="Engine"
          value={snap.engine}
          ok={snap.engine === "RUNNING"}
          className="col-span-2 md:col-span-1"
        />
      </div>

      {snap.error && (
        <div className="flex items-center gap-2 text-sm text-down bg-down/5 border border-down/30 rounded-md px-3 py-2">
          <XCircle size={16} />
          {snap.error}
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 content-start">
        <section className="bg-panel border border-border rounded-lg p-4 flex flex-col gap-4">
          <SectionTitle icon={ShieldAlert} title="Algo OFF Behaviour" />
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <OptionGroup
              icon={ListOrdered}
              title="Pending Orders"
              options={[
                {
                  key: "cancel",
                  label: "Cancel All Pending",
                  icon: Ban,
                  active: offCancelPending,
                  onSelect: () => setOffCancelPending(true),
                },
                {
                  key: "keep",
                  label: "Keep Pending Active",
                  icon: CheckCircle2,
                  active: !offCancelPending,
                  onSelect: () => setOffCancelPending(false),
                },
              ]}
            />
            <OptionGroup
              icon={Layers}
              title="Open Positions"
              options={[
                {
                  key: "close",
                  label: "Close All Positions",
                  icon: CircleOff,
                  active: offClosePositions,
                  onSelect: () => setOffClosePositions(true),
                },
                {
                  key: "keep",
                  label: "Keep Positions Active",
                  icon: CheckCircle2,
                  active: !offClosePositions,
                  onSelect: () => setOffClosePositions(false),
                },
              ]}
            />
          </div>
        </section>

        <section className="bg-panel border border-border rounded-lg p-4 flex flex-col gap-4">
          <SectionTitle icon={Repeat} title="Strategy Mode Change" />
          <p className="text-xs text-muted -mt-2">
            When Strategy mode is switched (Classic ↔ Cross Break) and saved.
          </p>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <KeepOrRemove
              kind="pending"
              remove={modeCancelPending}
              setRemove={setModeCancelPending}
            />
            <KeepOrRemove
              kind="positions"
              remove={modeClosePositions}
              setRemove={setModeClosePositions}
            />
          </div>
        </section>

        <section className="bg-panel border border-border rounded-lg p-4 flex flex-col gap-4">
          <SectionTitle icon={ToggleLeft} title="BUY / SELL Side OFF" />
          <p className="text-xs text-muted -mt-2">
            When a side is turned off in Strategy (e.g. BUY only → SELL orders).
          </p>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <KeepOrRemove
              kind="pending"
              remove={sideOffCancelPending}
              setRemove={setSideOffCancelPending}
            />
            <KeepOrRemove
              kind="positions"
              remove={sideOffClosePositions}
              setRemove={setSideOffClosePositions}
            />
          </div>
        </section>

        <section className="bg-panel border border-border rounded-lg p-4">
          <SectionTitle icon={Sun} title="Appearance" />
          <div className="mt-3 grid grid-cols-1 sm:grid-cols-2 gap-3">
            <ThemeCard
              active={theme === "light"}
              icon={Sun}
              title="Light Theme"
              subtitle="White trading terminal"
              onClick={() => applyTheme("light")}
            />
            <ThemeCard
              active={theme === "dark"}
              icon={Moon}
              title="Dark Theme"
              subtitle="Low-light panels"
              onClick={() => applyTheme("dark")}
            />
          </div>
        </section>

        <section className="bg-panel border border-border rounded-lg p-4 lg:col-span-2">
          <SectionTitle icon={Database} title="Database" />
          <div className="mt-3 flex flex-col sm:flex-row sm:items-center gap-3 justify-between">
            <div className="text-sm text-muted max-w-xl">
              Clear local SQLite history (trades, signals, events, daily stats). Settings stay.
              Open MT5 positions are not closed.
            </div>
            <button
              type="button"
              disabled={clearingDb}
              onClick={clearDb}
              className="inline-flex items-center justify-center gap-2 px-4 py-2 rounded-md border border-down/50 bg-down/10 text-down text-sm font-medium hover:bg-down/15 disabled:opacity-50 shrink-0"
            >
              <Trash2 size={16} />
              {clearingDb ? "Clearing…" : "Clear DB"}
            </button>
          </div>
        </section>
      </div>

      <LogsModal open={logsOpen} onClose={() => setLogsOpen(false)} />
    </div>
  );
}

function SectionTitle({
  icon: Icon,
  title,
}: {
  icon: LucideIcon;
  title: string;
}) {
  return (
    <div className="flex items-center gap-2">
      <span className="inline-flex h-8 w-8 items-center justify-center rounded-md bg-accent/10 text-accent">
        <Icon size={16} />
      </span>
      <h2 className="text-sm font-semibold">{title}</h2>
    </div>
  );
}

function StatusTile({
  icon: Icon,
  label,
  value,
  ok,
  className,
}: {
  icon: LucideIcon;
  label: string;
  value: string;
  ok: boolean;
  className?: string;
}) {
  return (
    <div
      className={clsx(
        "bg-panel border border-border rounded-lg px-3 py-2.5 flex items-center gap-3",
        className
      )}
    >
      <span
        className={clsx(
          "inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-md",
          ok ? "bg-up/10 text-up" : "bg-down/10 text-down"
        )}
      >
        <Icon size={16} />
      </span>
      <div className="min-w-0">
        <div className="text-[10px] uppercase tracking-wide text-muted">{label}</div>
        <div className="text-sm font-semibold tabular truncate">{value}</div>
      </div>
    </div>
  );
}

function KeepOrRemove({
  kind,
  remove,
  setRemove,
}: {
  kind: "pending" | "positions";
  remove: boolean;
  setRemove: (v: boolean) => void;
}) {
  const pending = kind === "pending";
  return (
    <OptionGroup
      icon={pending ? ListOrdered : Layers}
      title={pending ? "Pending Orders" : "Open Positions"}
      options={[
        {
          key: "remove",
          label: pending ? "Cancel Pending" : "Close Positions",
          icon: pending ? Ban : CircleOff,
          active: remove,
          onSelect: () => setRemove(true),
        },
        {
          key: "keep",
          label: pending ? "Keep Pending Active" : "Keep Positions Active",
          icon: CheckCircle2,
          active: !remove,
          onSelect: () => setRemove(false),
        },
      ]}
    />
  );
}

function OptionGroup({
  icon: Icon,
  title,
  options,
}: {
  icon: LucideIcon;
  title: string;
  options: {
    key: string;
    label: string;
    icon: LucideIcon;
    active: boolean;
    onSelect: () => void;
  }[];
}) {
  return (
    <div className="rounded-md border border-border bg-bg/60 p-3 space-y-2">
      <div className="flex items-center gap-1.5 text-xs font-medium text-muted uppercase tracking-wide">
        <Icon size={13} />
        {title}
      </div>
      <div className="space-y-1.5">
        {options.map((opt) => {
          const OptIcon = opt.icon;
          return (
            <button
              key={opt.key}
              type="button"
              onClick={opt.onSelect}
              className={clsx(
                "w-full flex items-center gap-2 rounded-md px-2.5 py-2 text-left text-sm border transition",
                opt.active
                  ? "border-accent bg-accent/10 text-accent"
                  : "border-transparent hover:bg-black/5 dark:hover:bg-white/5 text-[var(--text)]"
              )}
            >
              <OptIcon size={15} />
              <span className="font-medium">{opt.label}</span>
            </button>
          );
        })}
      </div>
    </div>
  );
}

function ThemeCard({
  active,
  icon: Icon,
  title,
  subtitle,
  onClick,
}: {
  active: boolean;
  icon: LucideIcon;
  title: string;
  subtitle: string;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={clsx(
        "flex items-center gap-3 rounded-lg border px-3 py-3 text-left transition",
        active ? "border-accent bg-accent/10" : "border-border hover:bg-black/5 dark:hover:bg-white/5"
      )}
    >
      <span
        className={clsx(
          "inline-flex h-10 w-10 items-center justify-center rounded-md",
          active ? "btn-accent" : "bg-bg text-muted"
        )}
      >
        <Icon size={18} />
      </span>
      <div>
        <div className={clsx("text-sm font-semibold", active && "text-accent")}>{title}</div>
        <div className="text-xs text-muted">{subtitle}</div>
      </div>
    </button>
  );
}
