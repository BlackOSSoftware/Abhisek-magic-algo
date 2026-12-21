"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import clsx from "clsx";
import {
  ArrowDownCircle,
  ArrowUpCircle,
  Clock3,
  Coins,
  Crosshair,
  Info,
  Layers,
  RefreshCcw,
  Save,
  Shield,
  SlidersHorizontal,
  Target,
  type LucideIcon,
} from "lucide-react";
import { Loader } from "@/components/Loader";
import { api } from "@/lib/api";
import { useLiveContext } from "@/lib/LiveContext";
import type { StrategyMode, StrategySettings } from "@/lib/types";

const TIMEFRAMES = ["M1", "M5", "M15"] as const;

const MODES: { value: StrategyMode; label: string }[] = [
  { value: "classic", label: "Classic (Logic 1 + Logic 2 + Gap)" },
  { value: "cross_break", label: "Cross Break (cross candle → next bar break)" },
  { value: "trend_break", label: "Trend Break (colour candle on Magic side → any bar break)" },
];

// Owned by the System page — Strategy save must not overwrite them with a stale copy
const SYSTEM_KEYS = new Set([
  "off_cancel_pending",
  "off_close_positions",
  "mode_change_cancel_pending",
  "mode_change_close_positions",
  "side_off_cancel_pending",
  "side_off_close_positions",
]);

const defaults: StrategySettings = {
  strategy_name: "Trend Magic M1",
  timeframe: "M1",
  strategy_mode: "classic",
  symbol: "XAUUSD",
  lot: 0.01,
  buy_lot: 0.01,
  sell_lot: 0.01,
  buy_enable: true,
  sell_enable: true,
  buy_sl_mode: "day_extreme",
  sell_sl_mode: "day_extreme",
  buy_sl_manual: null,
  sell_sl_manual: null,
  tp_mode: "fixed_points",
  profit_target: 15,
  tp_manual_price: null,
  reentry_gap: 3,
  max_buy_legs: 9999,
  max_sell_legs: 9999,
  session_start: "06:00",
  session_end: "00:30",
  off_cancel_pending: true,
  off_close_positions: false,
  auto_reconnect_mt5: true,
  auto_restart_engine: false,
  start_on_boot: false,
};

function asBool(v: unknown, fallback = true): boolean {
  if (typeof v === "boolean") return v;
  if (typeof v === "number") return v !== 0;
  if (typeof v === "string") {
    const s = v.trim().toLowerCase();
    if (["1", "true", "yes", "on"].includes(s)) return true;
    if (["0", "false", "no", "off", ""].includes(s)) return false;
  }
  return fallback;
}

function normalizeSettings(raw: Partial<StrategySettings> | Record<string, unknown>): StrategySettings {
  const lot = Number(raw.lot ?? 0.01) || 0.01;
  const tfRaw = String(raw.timeframe ?? defaults.timeframe ?? "M1").toUpperCase().trim();
  const timeframe = (TIMEFRAMES as readonly string[]).includes(tfRaw) ? tfRaw : "M1";
  const modeRaw = String(raw.strategy_mode ?? "").toLowerCase();
  const strategy_mode: StrategyMode =
    modeRaw === "cross_break" || modeRaw === "trend_break" ? modeRaw : "classic";
  return {
    ...defaults,
    ...(raw as StrategySettings),
    timeframe,
    strategy_mode,
    strategy_name: String(raw.strategy_name || `Trend Magic ${timeframe}`),
    lot,
    buy_lot: Number(raw.buy_lot ?? lot) || lot,
    sell_lot: Number(raw.sell_lot ?? lot) || lot,
    buy_enable: asBool(raw.buy_enable, true),
    sell_enable: asBool(raw.sell_enable, true),
  };
}

const inputCls =
  "w-full bg-bg border border-border rounded-md px-3 py-2 text-sm outline-none focus:border-accent";

function istDayKeyFromUnix(ts: number): string {
  // Asia/Kolkata = UTC+5:30
  const d = new Date((ts + 5.5 * 3600) * 1000);
  const y = d.getUTCFullYear();
  const m = String(d.getUTCMonth() + 1).padStart(2, "0");
  const day = String(d.getUTCDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

export default function StrategyPage() {
  const { snap, setToast } = useLiveContext();
  const [form, setForm] = useState<StrategySettings>(defaults);
  const [savedAt, setSavedAt] = useState<string | null>(null);
  const [symbolKey, setSymbolKey] = useState(0);
  const [loading, setLoading] = useState(true);
  const [fallbackHigh, setFallbackHigh] = useState<number | null>(null);
  const [fallbackLow, setFallbackLow] = useState<number | null>(null);
  const [fallbackDay, setFallbackDay] = useState<string | null>(null);

  // Load once on mount — do NOT rebind to snap.settings (WS overwrote edits every tick)
  useEffect(() => {
    let alive = true;
    api
      .settings()
      .then((s) => {
        if (!alive) return;
        setForm(normalizeSettings(s as StrategySettings));
        setSavedAt((s._updated_at as string) || null);
      })
      .catch(() => {
        if (!alive) return;
        setForm(normalizeSettings((snap.settings || {}) as StrategySettings));
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- intentional mount-only load
  }, []);

  // Live day H/L from snapshot; if missing, detect via /live/day (M1 IST today)
  useEffect(() => {
    if (snap.day_high != null && snap.day_low != null) {
      setFallbackHigh(null);
      setFallbackLow(null);
      setFallbackDay(null);
      return;
    }
    let alive = true;
    async function loadExtremes() {
      try {
        const res = await api.dayExtremes();
        if (!alive) return;
        if (res.day_high != null && res.day_low != null) {
          setFallbackHigh(res.day_high);
          setFallbackLow(res.day_low);
          setFallbackDay(res.day_key);
          return;
        }
        // chart fallback
        const chart = await api.chartTail(800, "M1");
        const candles = (chart.candles || []) as { time: number; high: number; low: number }[];
        if (!candles.length || !alive) return;
        const today = istDayKeyFromUnix(candles[candles.length - 1].time);
        let hi = -Infinity;
        let lo = Infinity;
        for (const c of candles) {
          if (istDayKeyFromUnix(c.time) !== today) continue;
          if (c.high > hi) hi = c.high;
          if (c.low < lo) lo = c.low;
        }
        if (!alive) return;
        if (Number.isFinite(hi) && Number.isFinite(lo)) {
          setFallbackHigh(hi);
          setFallbackLow(lo);
          setFallbackDay(today);
        }
      } catch {
        /* ignore */
      }
    }
    loadExtremes();
    const id = setInterval(loadExtremes, 10000);
    return () => {
      alive = false;
      clearInterval(id);
    };
  }, [snap.day_high, snap.day_low, snap.updated_at]);

  const liveDayHigh = snap.day_high ?? fallbackHigh;
  const liveDayLow = snap.day_low ?? fallbackLow;
  const liveDayKey = snap.day_key ?? fallbackDay;
  const isCross = form.strategy_mode === "cross_break";
  const isTrend = form.strategy_mode === "trend_break";
  const isReverseOnly = isTrend && form.tp_mode === "reverse_only";
  const gapOff = isCross || isTrend;
  const slOff = isCross || isReverseOnly;

  function set<K extends keyof StrategySettings>(key: K, value: StrategySettings[K]) {
    setForm((f) => ({ ...f, [key]: value }));
  }

  async function save() {
    const buyLot = Number(form.buy_lot ?? form.lot);
    const sellLot = Number(form.sell_lot ?? form.lot);
    if (
      buyLot <= 0 ||
      sellLot <= 0 ||
      (!gapOff && form.reentry_gap <= 0) ||
      (!isReverseOnly && form.profit_target <= 0)
    ) {
      setToast("Invalid volume / gap / target");
      return;
    }
    if (!slOff && form.buy_sl_mode === "manual" && !(Number(form.buy_sl_manual) > 0)) {
      setToast("BUY SL points required");
      return;
    }
    if (!slOff && form.sell_sl_mode === "manual" && !(Number(form.sell_sl_manual) > 0)) {
      setToast("SELL SL points required");
      return;
    }
    if (!form.buy_enable && !form.sell_enable) {
      setToast("Enable BUY and/or SELL");
      return;
    }
    if (snap.engine === "RUNNING") {
      if (!confirm("Algo is Running. Save settings and reload engine config?")) return;
    }
    try {
      const strategyFields = Object.fromEntries(
        Object.entries(form).filter(([k]) => !SYSTEM_KEYS.has(k))
      ) as StrategySettings;
      const payload = {
        ...strategyFields,
        buy_enable: asBool(form.buy_enable, true),
        sell_enable: asBool(form.sell_enable, true),
        buy_lot: buyLot,
        sell_lot: sellLot,
        lot: buyLot,
        tp_mode: isReverseOnly ? "reverse_only" : "fixed_points",
        tp_manual_price: null,
        max_buy_legs: 9999,
        max_sell_legs: 9999,
      };
      const res = await api.saveSettings(payload as unknown as Record<string, unknown>);
      setSavedAt(res.updated_at);
      setForm(normalizeSettings(res.settings as StrategySettings));
      const sides = [
        payload.buy_enable ? "BUY" : null,
        payload.sell_enable ? "SELL" : null,
      ]
        .filter(Boolean)
        .join("+");
      setToast(`Saved · ${sides || "none"} · lots ${buyLot}/${sellLot}`);
    } catch (e) {
      setToast(e instanceof Error ? e.message : "Save failed");
    }
  }

  function reset() {
    setForm(defaults);
    setSymbolKey((k) => k + 1); // remount search so typed query clears even if symbol unchanged
  }

  if (loading) {
    return <Loader fullscreen label="Loading settings…" />;
  }

  return (
    <div className="h-full w-full max-w-6xl mx-auto flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <span className="inline-flex h-10 w-10 items-center justify-center rounded-lg bg-accent/15 text-accent">
            <SlidersHorizontal size={20} />
          </span>
          <div>
            <h1 className="text-lg font-semibold leading-tight">Strategy Settings</h1>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {savedAt && <span className="text-xs text-muted hidden sm:inline">Saved {savedAt}</span>}
          <button
            type="button"
            onClick={reset}
            className="inline-flex items-center gap-2 px-3 py-2 rounded-md border border-border text-sm hover:bg-black/5 dark:hover:bg-white/5"
          >
            <RefreshCcw size={15} />
            Reset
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

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 content-start">
        {/* General */}
        <Card icon={Coins} title="General">
          <Field label="Trading Symbol (MT5 search)">
            <SymbolSearch
              key={symbolKey}
              value={form.symbol}
              onChange={(sym) => set("symbol", sym)}
            />
          </Field>
          <Field label="Chart / Magic timeframe">
            <p className="text-xs text-muted mb-2 flex items-center gap-1.5">
              <Info size={12} />
              Same Trend Magic runs on this TF — signals + chart both use it.
            </p>
            <select
              className={inputCls}
              value={form.timeframe || "M1"}
              onChange={(e) => {
                const tf = e.target.value;
                set("timeframe", tf);
                set("strategy_name", `Trend Magic ${tf}`);
              }}
            >
              {TIMEFRAMES.map((t) => (
                <option key={t} value={t}>
                  {t}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Strategy mode">
            <select
              className={inputCls}
              value={form.strategy_mode}
              onChange={(e) => set("strategy_mode", e.target.value as StrategyMode)}
            >
              {MODES.map((m) => (
                <option key={m.value} value={m.value}>
                  {m.label}
                </option>
              ))}
            </select>
            {isCross && (
              <p className="text-xs text-muted mt-2 leading-relaxed">
                Candle crosses Magic and closes above → next candle breaks its high = BUY (SL = cross
                candle low). Closes below → next candle breaks its low = SELL (SL = cross candle high).
                Target same as below · no gap · no Logic 1 / Logic 2.
              </p>
            )}
            {isTrend && (
              <p className="text-xs text-muted mt-2 leading-relaxed">
                Green candle closes above blue Magic → any later candle breaks high = BUY (mirror
                for SELL). Choose Target Points or Reverse Only in the Take Profit box below.
              </p>
            )}
          </Field>
        </Card>

        {/* Side enable + separate qty */}
        <Card icon={Crosshair} title="Trade Sides & Qty">
          <p className="text-xs text-muted mb-3 flex items-center gap-1.5">
            <Info size={12} />
            Turn a side off to run BUY-only or SELL-only. Lot is separate per side.
          </p>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div
              className={clsx(
                "rounded-md border p-3 space-y-3",
                form.buy_enable ? "border-up/30 bg-up/5" : "border-border opacity-70"
              )}
            >
              <label className="flex items-center justify-between gap-2 cursor-pointer">
                <span className="inline-flex items-center gap-1.5 text-sm font-medium text-up">
                  <ArrowUpCircle size={16} /> BUY side
                </span>
                <input
                  type="checkbox"
                  className="h-4 w-4 accent-[var(--up)]"
                  checked={!!form.buy_enable}
                  onChange={(e) => set("buy_enable", e.target.checked)}
                />
              </label>
              <Field label="BUY Lot (e.g. 0.01 / 1 / 2)">
                <input
                  type="number"
                  step="0.01"
                  min="0.01"
                  max="20"
                  className={inputCls}
                  disabled={!form.buy_enable}
                  value={form.buy_lot}
                  onChange={(e) => {
                    const v = Number(e.target.value);
                    set("buy_lot", v);
                    set("lot", v);
                  }}
                />
              </Field>
            </div>
            <div
              className={clsx(
                "rounded-md border p-3 space-y-3",
                form.sell_enable ? "border-down/30 bg-down/5" : "border-border opacity-70"
              )}
            >
              <label className="flex items-center justify-between gap-2 cursor-pointer">
                <span className="inline-flex items-center gap-1.5 text-sm font-medium text-down">
                  <ArrowDownCircle size={16} /> SELL side
                </span>
                <input
                  type="checkbox"
                  className="h-4 w-4 accent-[var(--down)]"
                  checked={!!form.sell_enable}
                  onChange={(e) => set("sell_enable", e.target.checked)}
                />
              </label>
              <Field label="SELL Lot (e.g. 0.01 / 1 / 2)">
                <input
                  type="number"
                  step="0.01"
                  min="0.01"
                  max="20"
                  className={inputCls}
                  disabled={!form.sell_enable}
                  value={form.sell_lot}
                  onChange={(e) => set("sell_lot", Number(e.target.value))}
                />
              </Field>
            </div>
          </div>
        </Card>

        {/* Session */}
        <Card icon={Clock3} title="Trading Session">
          <p className="text-xs text-muted mb-3 flex items-center gap-1.5">
            <Info size={12} />
            Asia/Kolkata · outside session = no new arms, SL/TP continue
          </p>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <Field label="Start Time">
              <input
                type="time"
                className={inputCls}
                value={form.session_start}
                onChange={(e) => set("session_start", e.target.value)}
              />
            </Field>
            <Field label="End Time">
              <input
                type="time"
                className={inputCls}
                value={form.session_end}
                onChange={(e) => set("session_end", e.target.value)}
              />
            </Field>
          </div>
        </Card>

        {/* Stop Loss */}
        <Card icon={Shield} title="Stop Loss">
          <p className="text-xs text-muted mb-3 flex items-center gap-1.5">
            <Info size={12} />
            {isCross
              ? "Cross Break mode: SL = cross candle low (BUY) / high (SELL) — settings below not used"
              : isReverseOnly
                ? "Reverse Only target: NO Stop Loss — exits only on opposite BUY ↔ SELL reversal"
                : "Manual mode uses POINTS from entry (BUY = Entry − pts · SELL = Entry + pts)"}
          </p>
          <fieldset
            disabled={slOff}
            className={clsx("grid grid-cols-1 sm:grid-cols-2 gap-3", slOff && "opacity-50")}
          >
            <Field label="BUY Stop Loss">
              <select
                className={inputCls}
                value={form.buy_sl_mode}
                onChange={(e) => set("buy_sl_mode", e.target.value)}
              >
                <option value="day_extreme">Today&apos;s IST Day Low</option>
                <option value="manual">Manual Points</option>
              </select>
            </Field>
            {form.buy_sl_mode === "manual" ? (
              <Field label="BUY SL Points">
                <input
                  type="number"
                  step="0.1"
                  min="0.1"
                  className={inputCls}
                  placeholder="e.g. 15"
                  value={form.buy_sl_manual ?? ""}
                  onChange={(e) => set("buy_sl_manual", Number(e.target.value))}
                />
              </Field>
            ) : (
              <LiveExtreme
                tone="up"
                label="Today Day Low"
                value={liveDayLow}
                dayKey={liveDayKey}
              />
            )}
            <Field label="SELL Stop Loss">
              <select
                className={inputCls}
                value={form.sell_sl_mode}
                onChange={(e) => set("sell_sl_mode", e.target.value)}
              >
                <option value="day_extreme">Today&apos;s IST Day High</option>
                <option value="manual">Manual Points</option>
              </select>
            </Field>
            {form.sell_sl_mode === "manual" ? (
              <Field label="SELL SL Points">
                <input
                  type="number"
                  step="0.1"
                  min="0.1"
                  className={inputCls}
                  placeholder="e.g. 15"
                  value={form.sell_sl_manual ?? ""}
                  onChange={(e) => set("sell_sl_manual", Number(e.target.value))}
                />
              </Field>
            ) : (
              <LiveExtreme
                tone="down"
                label="Today Day High"
                value={liveDayHigh}
                dayKey={liveDayKey}
              />
            )}
          </fieldset>
        </Card>

        {/* Take Profit */}
        <Card icon={Target} title="Take Profit">
          {isTrend && (
            <Field label="Target Mode (Trend Break)">
              <select
                className={inputCls}
                value={form.tp_mode === "reverse_only" ? "reverse_only" : "fixed_points"}
                onChange={(e) => set("tp_mode", e.target.value as StrategySettings["tp_mode"])}
              >
                <option value="fixed_points">Target Points (TG + touch re-entry)</option>
                <option value="reverse_only">Reverse Only (no TG/SL, exit only on BUY ↔ SELL)</option>
              </select>
            </Field>
          )}
          <Field label={isReverseOnly ? "Target Points (off in Reverse Only)" : "Target Points"}>
            <input
              type="number"
              className={clsx(inputCls, isReverseOnly && "opacity-50 cursor-not-allowed")}
              disabled={isReverseOnly}
              value={form.profit_target}
              onChange={(e) => {
                set("profit_target", Number(e.target.value));
                set("tp_mode", "fixed_points");
              }}
            />
          </Field>
          <p className="text-xs text-muted mt-3">
            {isReverseOnly
              ? "Reverse Only: no target and no stop-loss — trade exits only when an opposite BUY ↔ SELL fills"
              : "Default Gold target 15 · BUY = Entry + Target · SELL = Entry − Target"}
          </p>
        </Card>

        {/* Re-entry */}
        <Card icon={Layers} title="Re-entry & Stacking">
          <Field
            label={
              isCross
                ? "Re-entry Gap (off in Cross Break mode)"
                : isTrend
                  ? "Re-entry Gap (off in Trend Break mode)"
                  : "Re-entry Gap"
            }
          >
            <input
              type="number"
              className={clsx(inputCls, gapOff && "opacity-50 cursor-not-allowed")}
              disabled={gapOff}
              value={form.reentry_gap}
              onChange={(e) => set("reentry_gap", Number(e.target.value))}
            />
          </Field>
          <div className="mt-3 flex flex-wrap gap-2 text-xs">
            <span className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-up/10 text-up">
              <ArrowUpCircle size={12} /> BUY stacks lower
            </span>
            <span className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-down/10 text-down">
              <ArrowDownCircle size={12} /> SELL stacks upper
            </span>
            <span className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-accent/10 text-accent">
              <Crosshair size={12} /> Same-side gap required · no max leg cap
            </span>
          </div>
        </Card>

      </div>
    </div>
  );
}

function Card({
  icon: Icon,
  title,
  children,
}: {
  icon: LucideIcon;
  title: string;
  children: ReactNode;
}) {
  return (
    <section className="bg-panel border border-border rounded-lg p-4">
      <div className="flex items-center gap-2 mb-3">
        <span className="inline-flex h-8 w-8 items-center justify-center rounded-md bg-accent/10 text-accent">
          <Icon size={16} />
        </span>
        <h2 className="text-sm font-semibold">{title}</h2>
      </div>
      {children}
    </section>
  );
}

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <label className="block space-y-1 min-w-0">
      <span className="text-xs text-muted">{label}</span>
      {children}
    </label>
  );
}

type SymbolHit = {
  symbol: string;
  description?: string;
  path?: string;
  visible?: boolean;
};

function SymbolSearch({
  value,
  onChange,
}: {
  value: string;
  onChange: (symbol: string) => void;
}) {
  const [query, setQuery] = useState(value || "");
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [hits, setHits] = useState<SymbolHit[]>([]);
  const [error, setError] = useState<string | null>(null);
  const boxRef = useRef<HTMLDivElement>(null);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    setQuery(value || "");
  }, [value]);

  useEffect(() => {
    function onDoc(e: MouseEvent) {
      if (!boxRef.current?.contains(e.target as Node)) setOpen(false);
    }
    document.addEventListener("mousedown", onDoc);
    return () => document.removeEventListener("mousedown", onDoc);
  }, []);

  useEffect(() => {
    return () => {
      if (timerRef.current) clearTimeout(timerRef.current);
    };
  }, []);

  function search(q: string) {
    if (timerRef.current) clearTimeout(timerRef.current);
    timerRef.current = setTimeout(async () => {
      setLoading(true);
      setError(null);
      try {
        const res = await api.symbols(q, 40);
        setHits(res.symbols || []);
        setOpen(true);
      } catch (e) {
        setHits([]);
        setError(e instanceof Error ? e.message : "MT5 symbol search failed");
        setOpen(true);
      } finally {
        setLoading(false);
      }
    }, 220);
  }

  return (
    <div ref={boxRef} className="relative">
      <input
        className={inputCls}
        value={query}
        placeholder="Type to search MT5 symbols…"
        autoComplete="off"
        onFocus={() => {
          if (hits.length === 0) search(query);
          else setOpen(true);
        }}
        onChange={(e) => {
          const v = e.target.value;
          setQuery(v);
          search(v);
        }}
        onBlur={() => {
          // Keep display in sync with saved form symbol if user typed without picking
          if (query.trim() && query.trim() !== value) {
            setQuery(value || "");
          }
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            // Only commit a real MT5 hit — never free-typed invalid symbols
            const pick = hits[0]?.symbol;
            if (pick) {
              onChange(pick);
              setQuery(pick);
              setOpen(false);
            }
          }
        }}
      />
      {open && (
        <div className="absolute z-30 mt-1 w-full max-h-56 overflow-auto rounded-md border border-border bg-panel shadow-lg">
          {loading && (
            <div className="px-3 py-2 text-xs text-muted">Searching MT5…</div>
          )}
          {error && !loading && (
            <div className="px-3 py-2 text-xs text-down">{error}</div>
          )}
          {!loading && !error && hits.length === 0 && (
            <div className="px-3 py-2 text-xs text-muted">No symbols match</div>
          )}
          {hits.map((h) => (
            <button
              key={h.symbol}
              type="button"
              className={clsx(
                "w-full text-left px-3 py-2 text-sm hover:bg-accent/10 border-b border-border/60 last:border-0",
                h.symbol === value && "bg-accent/10"
              )}
              onClick={() => {
                onChange(h.symbol);
                setQuery(h.symbol);
                setOpen(false);
              }}
            >
              <div className="font-medium tabular">{h.symbol}</div>
              {(h.description || h.path) && (
                <div className="text-[11px] text-muted truncate">
                  {h.description || h.path}
                </div>
              )}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

function LiveExtreme({
  tone,
  label,
  value,
  dayKey,
}: {
  tone: "up" | "down";
  label: string;
  value?: number | null;
  dayKey?: string | null;
}) {
  const ready = value != null && Number.isFinite(value);
  return (
    <div
      className={clsx(
        "flex flex-col justify-center rounded-md border px-3 py-1.5 self-end min-h-[42px]",
        tone === "up" ? "border-up/25 bg-up/5" : "border-down/25 bg-down/5"
      )}
    >
      <div className="text-[10px] uppercase tracking-wide text-muted">
        {label}
        {dayKey ? ` · ${dayKey}` : ""}
      </div>
      <div
        className={clsx(
          "text-sm font-semibold tabular",
          tone === "up" ? "text-up" : "text-down"
        )}
      >
        {ready ? value!.toFixed(2) : "Waiting for live feed…"}
      </div>
    </div>
  );
}
