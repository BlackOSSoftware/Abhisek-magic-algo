"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createChart, IChartApi, ISeriesApi, LineData, LineType, SeriesMarker, Time, UTCTimestamp } from "lightweight-charts";
import clsx from "clsx";
import { api } from "@/lib/api";
import { formatIst, formatIstTick } from "@/lib/istTime";

type BacktestResult = Awaited<ReturnType<typeof api.runBacktest>>;
type BacktestCandle = BacktestResult["candles"][number];
type BacktestTrade = BacktestResult["trades"][number];

const MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const IST_OFFSET_SEC = 19800;

function genMonthOptions(count = 24): { value: string; label: string }[] {
  const now = new Date();
  const list: { value: string; label: string }[] = [];
  for (let i = 0; i < count; i++) {
    const d = new Date(now.getFullYear(), now.getMonth() - i, 1);
    const value = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
    list.push({ value, label: `${MONTH_NAMES[d.getMonth()]} ${d.getFullYear()}` });
  }
  return list;
}

function monthToDateRange(fromMonth: string, toMonth: string): { start: string; end: string } {
  const start = `${fromMonth}-01`;
  const [y, m] = toMonth.split("-").map(Number);
  const lastDay = new Date(y, m, 0).getDate();
  const end = `${toMonth}-${String(lastDay).padStart(2, "0")}`;
  return { start, end };
}

function monthLabel(ym: string) {
  const [y, m] = ym.split("-");
  const idx = Number(m) - 1;
  if (!y || idx < 0 || idx > 11) return ym;
  return `${MONTH_NAMES[idx]} ${y}`;
}

function money(n: number) {
  const abs = Math.abs(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return n < 0 ? `-$${abs}` : `$${abs}`;
}

function signedUsd(n: number) {
  const abs = Math.abs(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  if (n > 0) return `+$${abs}`;
  if (n < 0) return `-$${abs}`;
  return `$0.00`;
}

function signedPts(n: number) {
  return `${n > 0 ? "+" : ""}${n.toFixed(2)}`;
}

function ratioText(n: number) {
  if (!Number.isFinite(n)) return "—";
  return n.toFixed(2);
}

function shortWhen(t?: string) {
  if (!t) return "";
  const [d, time] = t.split(" ");
  const parts = d?.split("-") ?? [];
  if (parts.length < 3) return t;
  return `${parts[2]} ${MONTH_NAMES[Number(parts[1]) - 1]} ${time?.slice(0, 5) ?? ""}`.trim();
}

/** Longest consecutive run of wins/losses — same rule as TradeHistoryPanel.bestStreak(). */
function bestStreak(trades: BacktestTrade[], wantWin: boolean) {
  let run = 0;
  let best = 0;
  let end = -1;
  trades.forEach((t, i) => {
    const hit = wantWin ? t.pnl_usd > 0 : t.pnl_usd < 0;
    if (hit) {
      run += 1;
      if (run > best) {
        best = run;
        end = i;
      }
    } else {
      run = 0;
    }
  });
  if (best === 0 || end < 0) return { count: 0, usd: 0, label: "—" };
  const runTrades = trades.slice(end - best + 1, end + 1);
  const from = runTrades[0];
  const to = runTrades[runTrades.length - 1];
  const usd = runTrades.reduce((sum, t) => sum + t.pnl_usd, 0);
  return { count: best, usd, label: `${shortWhen(from.entry_time)} → ${shortWhen(to.exit_time)}` };
}

type DerivedMonth = {
  key: string;
  label: string;
  net: number;
  trades: number;
  wins: number;
  winRate: number;
  maxDd: number;
  bestUsd: number;
  worstUsd: number;
};

/** Port of TradeHistoryPanel.summarize(): all stats computed from the trade list. */
function summarizeTrades(trades: BacktestTrade[]) {
  const wins = trades.filter((t) => t.pnl_usd > 0);
  const losses = trades.filter((t) => t.pnl_usd < 0);
  const grossProfit = wins.reduce((s, t) => s + t.pnl_usd, 0);
  const grossLoss = losses.reduce((s, t) => s + t.pnl_usd, 0);
  const net = trades.reduce((s, t) => s + t.pnl_usd, 0);
  const best = wins.length ? wins.reduce((a, b) => (b.pnl_usd > a.pnl_usd ? b : a), wins[0]) : null;
  const worst = losses.length ? losses.reduce((a, b) => (b.pnl_usd < a.pnl_usd ? b : a), losses[0]) : null;

  // Equity curve from cumulative closed PnL (starts at 0) — drawdown rule from the reference.
  let equity = 0;
  let peak = 0;
  let maxDd = 0;
  let maxDdPct = 0;
  let ddPeakAt = 0;
  let ddLowAt = 0;
  const curve: number[] = [];
  for (const t of trades) {
    equity += t.pnl_usd;
    curve.push(equity);
    if (equity > peak) peak = equity;
    const dd = peak - equity;
    if (dd > maxDd) {
      maxDd = dd;
      ddPeakAt = peak;
      ddLowAt = equity;
    }
    const pct = peak > 0 ? (dd / peak) * 100 : 0;
    if (pct > maxDdPct) maxDdPct = pct;
  }

  const avgWin = wins.length ? grossProfit / wins.length : 0;
  const avgLoss = losses.length ? grossLoss / losses.length : 0;
  const payoff = avgLoss < 0 ? avgWin / Math.abs(avgLoss) : wins.length ? Infinity : 0;
  const ratio = losses.length ? wins.length / losses.length : wins.length ? Infinity : 0;
  const profitFactor =
    grossLoss < 0 ? grossProfit / Math.abs(grossLoss) : grossProfit > 0 ? 999 : 0;

  // Trade days by ENTRY date (same as reference avgTradesPerDay)
  const tradeDays = new Set(
    trades.map((t) => (t.entry_time || "").slice(0, 10)).filter((d) => d.length === 10),
  ).size;

  const longs = trades.filter((t) => t.side === "BUY");
  const shorts = trades.filter((t) => t.side === "SELL");

  // Months grouped by EXIT month (same as reference summarize())
  const monthMap = new Map<string, BacktestTrade[]>();
  for (const t of trades) {
    const key = (t.exit_time || "").slice(0, 7);
    if (key.length !== 7) continue;
    const list = monthMap.get(key) ?? [];
    list.push(t);
    monthMap.set(key, list);
  }
  const months: DerivedMonth[] = [...monthMap.entries()]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([key, list]) => {
      let eq = 0;
      let pk = 0;
      let dd = 0;
      for (const t of list) {
        eq += t.pnl_usd;
        if (eq > pk) pk = eq;
        dd = Math.max(dd, pk - eq);
      }
      const w = list.filter((t) => t.pnl_usd > 0).length;
      return {
        key,
        label: monthLabel(key),
        net: list.reduce((s, t) => s + t.pnl_usd, 0),
        trades: list.length,
        wins: w,
        winRate: list.length ? (w / list.length) * 100 : 0,
        maxDd: dd,
        bestUsd: Math.max(...list.map((t) => t.pnl_usd)),
        worstUsd: Math.min(...list.map((t) => t.pnl_usd)),
      };
    });
  const bestMonth = months.length ? months.reduce((a, b) => (b.net > a.net ? b : a), months[0]) : null;
  const worstMonth = months.length ? months.reduce((a, b) => (b.net < a.net ? b : a), months[0]) : null;

  // Days grouped by EXIT date (matches Daily P/L calendar)
  const dayMap = new Map<
    string,
    { day: string; net: number; trades: number; buyCount: number; buyNet: number; sellCount: number; sellNet: number }
  >();
  for (const t of trades) {
    const day = (t.exit_time || "").slice(0, 10);
    if (day.length !== 10) continue;
    const cur = dayMap.get(day) ?? { day, net: 0, trades: 0, buyCount: 0, buyNet: 0, sellCount: 0, sellNet: 0 };
    cur.net += t.pnl_usd;
    cur.trades += 1;
    if (t.side === "BUY") {
      cur.buyCount += 1;
      cur.buyNet += t.pnl_usd;
    } else {
      cur.sellCount += 1;
      cur.sellNet += t.pnl_usd;
    }
    dayMap.set(day, cur);
  }
  const dayList = [...dayMap.values()].sort((a, b) => a.day.localeCompare(b.day));
  const bestDay = dayList.length ? dayList.reduce((a, b) => (b.net > a.net ? b : a), dayList[0]) : null;
  const worstDay = dayList.length ? dayList.reduce((a, b) => (b.net < a.net ? b : a), dayList[0]) : null;

  return {
    trades,
    curve,
    wins: wins.length,
    losses: losses.length,
    winRate: trades.length ? (wins.length / trades.length) * 100 : 0,
    grossProfit,
    grossLoss,
    net,
    expectancy: trades.length ? net / trades.length : 0,
    avgWin,
    avgLoss,
    payoff,
    ratio,
    profitFactor,
    best,
    worst,
    maxDd,
    maxDdPct,
    ddPeakAt,
    ddLowAt,
    finalEquity: equity,
    tradeDays,
    avgPerDay: tradeDays ? trades.length / tradeDays : 0,
    longCount: longs.length,
    shortCount: shorts.length,
    longNet: longs.reduce((s, t) => s + t.pnl_usd, 0),
    shortNet: shorts.reduce((s, t) => s + t.pnl_usd, 0),
    winStreak: bestStreak(trades, true),
    lossStreak: bestStreak(trades, false),
    months,
    bestMonth,
    worstMonth,
    bestDay,
    worstDay,
    dayList,
  };
}

function xmlText(value: string) {
  return value.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

function sheetRow(values: (string | number)[]) {
  const cells = values
    .map((value) => {
      const numeric = typeof value === "number" && Number.isFinite(value);
      const type = numeric ? "Number" : "String";
      const body = numeric ? String(value) : xmlText(String(value));
      return `<Cell><Data ss:Type="${type}">${body}</Data></Cell>`;
    })
    .join("");
  return `<Row>${cells}</Row>`;
}

function sheet(name: string, rows: (string | number)[][]) {
  return `<Worksheet ss:Name="${xmlText(name)}"><Table>${rows.map(sheetRow).join("")}</Table></Worksheet>`;
}

function downloadExcel(name: string, sheets: { name: string; rows: (string | number)[][] }[]) {
  const xml = `<?xml version="1.0"?>
<?mso-application progid="Excel.Sheet"?>
<Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet" xmlns:ss="urn:schemas-microsoft-com:office:spreadsheet">
${sheets.map((item) => sheet(item.name, item.rows)).join("")}
</Workbook>`;
  const blob = new Blob([xml], { type: "application/vnd.ms-excel" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  URL.revokeObjectURL(url);
}

const MAGIC_BULL = "#2962FF";
const MAGIC_BEAR = "#FF5252";
const CANDLE_UP = "#1a7f4b";
const CANDLE_DOWN = "#c62828";

function BacktestCandleChart({ candles, symbol, timeframe }: { candles: BacktestCandle[]; symbol: string; timeframe: string }) {
  const containerRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const candleSeriesRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const magicSeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const barByTimeRef = useRef<Map<number, BacktestCandle>>(new Map());
  const [hoverBar, setHoverBar] = useState<BacktestCandle | null>(null);
  const readoutBar = hoverBar ?? (candles.length > 0 ? candles[candles.length - 1] : null);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const chart = createChart(el, {
      layout: {
        background: { color: "transparent" },
        textColor:
          getComputedStyle(document.documentElement).getPropertyValue("--muted").trim() ||
          "#6b6b6b",
      },
      grid: {
        vertLines: { color: "rgba(127,127,127,0.12)" },
        horzLines: { color: "rgba(127,127,127,0.12)" },
      },
      crosshair: { mode: 1 },
      rightPriceScale: { borderVisible: false },
      localization: {
        locale: "en-IN",
        timeFormatter: (t: Time) => formatIst(t as number),
      },
      timeScale: {
        borderVisible: false,
        timeVisible: true,
        secondsVisible: false,
        tickMarkFormatter: (t: Time, tickMarkType: number) =>
          formatIstTick(t as number, tickMarkType),
      },
      handleScroll: { mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: false },
      handleScale: { axisPressedMouseMove: true, mouseWheel: true, pinch: true },
      width: el.clientWidth,
      height: el.clientHeight || 460,
    });
    const cs = chart.addCandlestickSeries({
      upColor: CANDLE_UP,
      downColor: CANDLE_DOWN,
      borderUpColor: CANDLE_UP,
      borderDownColor: CANDLE_DOWN,
      wickUpColor: CANDLE_UP,
      wickDownColor: CANDLE_DOWN,
    });
    const magic = chart.addLineSeries({
      color: MAGIC_BULL,
      lineWidth: 2,
      lineType: LineType.WithSteps,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
    });
    chartRef.current = chart;
    candleSeriesRef.current = cs;
    magicSeriesRef.current = magic;

    chart.subscribeCrosshairMove((param) => {
      if (!param.time) {
        setHoverBar(null);
        return;
      }
      const fromMap = barByTimeRef.current.get(Number(param.time));
      if (fromMap) {
        setHoverBar(fromMap);
        return;
      }
      const bar = param.seriesData?.get(cs) as
        | { open?: number; high?: number; low?: number; close?: number }
        | undefined;
      if (bar && Number.isFinite(bar.open) && Number.isFinite(bar.close)) {
        const mPt = param.seriesData?.get(magic) as { value?: number } | undefined;
        setHoverBar({
          time: Number(param.time),
          open: Number(bar.open),
          high: Number(bar.high),
          low: Number(bar.low),
          close: Number(bar.close),
          magic_trend: mPt?.value != null ? Number(mPt.value) : null,
          is_bull: false,
        } as BacktestCandle);
      } else {
        setHoverBar(null);
      }
    });

    const ro = new ResizeObserver(() => {
      if (containerRef.current) {
        chart.applyOptions({
          width: containerRef.current.clientWidth,
          height: containerRef.current.clientHeight || 460,
        });
      }
    });
    ro.observe(el);
    return () => {
      ro.disconnect();
      chart.remove();
      chartRef.current = null;
    };
  }, []);

  useEffect(() => {
    const cs = candleSeriesRef.current;
    const magic = magicSeriesRef.current;
    const chart = chartRef.current;
    if (!cs || !magic || !chart) return;

    barByTimeRef.current = new Map(candles.map((c) => [Math.floor(c.time), c]));
    setHoverBar(null);
    cs.setData(
      candles.map((c) => ({
        time: Math.floor(c.time) as UTCTimestamp,
        open: c.open,
        high: c.high,
        low: c.low,
        close: c.close,
      }))
    );

    const lineData: LineData[] = [];
    for (const c of candles) {
      if (c.magic_trend == null || !Number.isFinite(Number(c.magic_trend))) continue;
      lineData.push({
        time: Math.floor(c.time) as UTCTimestamp,
        value: Number(c.magic_trend),
        color: c.is_bull ? MAGIC_BULL : MAGIC_BEAR,
      });
    }
    for (let i = 0; i < lineData.length - 1; i++) {
      lineData[i] = { ...lineData[i], color: lineData[i + 1].color };
    }
    magic.setData(lineData);

    const markers: SeriesMarker<Time>[] = [];
    for (const c of candles) {
      const t = Math.floor(c.time) as UTCTimestamp as Time;
      if (c.buy_signal) {
        markers.push({ time: t, position: "belowBar", color: CANDLE_UP, shape: "arrowUp", text: "BUY" });
      }
      if (c.sell_signal) {
        markers.push({ time: t, position: "aboveBar", color: CANDLE_DOWN, shape: "arrowDown", text: "SELL" });
      }
      if (c.exit_buy) {
        markers.push({ time: t, position: "belowBar", color: "#FF9800", shape: "square", text: "EXIT B" });
      }
      if (c.exit_sell) {
        markers.push({ time: t, position: "aboveBar", color: "#FF9800", shape: "square", text: "EXIT S" });
      }
      if (c.tp_buy) {
        markers.push({ time: t, position: "aboveBar", color: "#0D9488", shape: "circle", text: "B TG" });
      }
      if (c.tp_sell) {
        markers.push({ time: t, position: "belowBar", color: "#D97706", shape: "circle", text: "S TG" });
      }
    }
    cs.setMarkers(markers);
    const total = candles.length;
    if (total > 180) {
      chart.timeScale().setVisibleLogicalRange({ from: total - 180, to: total + 5 });
    } else {
      chart.timeScale().fitContent();
    }
  }, [candles]);

  const zoom = (factor: number) => {
    const chart = chartRef.current;
    if (!chart) return;
    const r = chart.timeScale().getVisibleLogicalRange();
    if (!r) return;
    const center = (r.from + r.to) / 2;
    const half = Math.max(10, ((r.to - r.from) * factor) / 2);
    chart.timeScale().setVisibleLogicalRange({ from: center - half, to: center + half });
  };

  return (
    <div className="flex h-full flex-col bg-panel">
      <div className="flex items-center justify-between border-b border-line px-3 py-1.5 text-xs text-muted">
        <div className="flex items-center gap-2">
          <span className="font-semibold text-ink">
            {symbol} · {timeframe}
          </span>
          <span>({candles.length} bars · IST)</span>
          <span className="ml-2 inline-flex items-center gap-1">
            <span className="h-2 w-2 rounded-full" style={{ backgroundColor: MAGIC_BULL }} />
            Bull
          </span>
          <span className="inline-flex items-center gap-1">
            <span className="h-2 w-2 rounded-full" style={{ backgroundColor: MAGIC_BEAR }} />
            Bear
          </span>
        </div>
        <div className="flex items-center gap-1">
          <button type="button" onClick={() => zoom(0.65)} className="rounded border border-line bg-bg px-2 py-0.5 text-ink hover:bg-panel">+</button>
          <button type="button" onClick={() => zoom(1.5)} className="rounded border border-line bg-bg px-2 py-0.5 text-ink hover:bg-panel">−</button>
          <button type="button" onClick={() => chartRef.current?.timeScale().fitContent()} className="rounded border border-line bg-bg px-2 py-0.5 text-ink hover:bg-panel">Fit</button>
          <button
            type="button"
            onClick={() => {
              const total = candles.length;
              if (total > 180) chartRef.current?.timeScale().setVisibleLogicalRange({ from: total - 180, to: total + 5 });
              else chartRef.current?.timeScale().fitContent();
            }}
            className="rounded border border-line bg-bg px-2 py-0.5 text-ink hover:bg-panel"
          >
            Reset
          </button>
        </div>
      </div>
      <div className="relative min-h-0 w-full flex-1">
        <div ref={containerRef} className="h-full w-full" />
        {readoutBar && (
          <div className="pointer-events-none absolute left-3 top-2 z-20 flex flex-wrap items-center gap-x-2.5 gap-y-0.5 rounded-md border border-line/70 bg-panel/90 px-2.5 py-1 text-xs tabular-nums shadow-sm">
            <span className="text-muted font-medium">
              {formatIst(Math.floor(readoutBar.time))} IST{hoverBar ? "" : " · last"}
            </span>
            {(() => {
              const up = readoutBar.close >= readoutBar.open;
              const tone = up ? "font-medium text-[#16A34A]" : "font-medium text-[#DC2626]";
              return (
                <>
                  <span>
                    <span className="text-muted">O </span>
                    <span className={tone}>{readoutBar.open.toFixed(2)}</span>
                  </span>
                  <span>
                    <span className="text-muted">H </span>
                    <span className={tone}>{readoutBar.high.toFixed(2)}</span>
                  </span>
                  <span>
                    <span className="text-muted">L </span>
                    <span className={tone}>{readoutBar.low.toFixed(2)}</span>
                  </span>
                  <span>
                    <span className="text-muted">C </span>
                    <span className={tone}>{readoutBar.close.toFixed(2)}</span>
                  </span>
                </>
              );
            })()}
            <span>
              <span className="text-muted">Magic </span>
              <span className={readoutBar.is_bull ? "font-medium text-[#2962FF]" : "font-medium text-[#FF5252]"}>
                {readoutBar.magic_trend != null && Number.isFinite(Number(readoutBar.magic_trend))
                  ? Number(readoutBar.magic_trend).toFixed(2)
                  : "—"}
              </span>
            </span>
          </div>
        )}
      </div>
    </div>
  );
}

function Cell({
  label,
  value,
  sub,
  tone = "flat",
}: {
  label: string;
  value: string;
  sub?: string;
  tone?: "up" | "down" | "flat";
}) {
  const color = tone === "up" ? "text-emerald-400" : tone === "down" ? "text-rose-400" : "text-ink";
  return (
    <div className="rounded border border-line bg-bg/70 px-2.5 py-1.5">
      <div className="text-[10px] text-muted">{label}</div>
      <div className={clsx("mt-0.5 font-mono text-[13px] font-semibold leading-tight", color)}>{value}</div>
      {sub ? (
        <div className="mt-0.5 truncate text-[10px] leading-snug text-muted" title={sub}>
          {sub}
        </div>
      ) : null}
    </div>
  );
}

/** Day-by-day P/L calendar per month (grouped by exit date), shown above the trade table. */
function MonthlyPnLCalendar({ months, trades }: { months: DerivedMonth[]; trades: BacktestTrade[] }) {
  const byDay = new Map<string, { net: number; count: number }>();
  for (const t of trades) {
    const day = (t.exit_time || "").slice(0, 10);
    const cur = byDay.get(day) ?? { net: 0, count: 0 };
    cur.net += t.pnl_usd;
    cur.count += 1;
    byDay.set(day, cur);
  }
  const weekdays = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

  return (
    <div className="space-y-3">
      {months.map((m) => {
        const [y, mo] = m.key.split("-").map(Number);
        const firstDay = new Date(y, mo - 1, 1);
        const daysInMonth = new Date(y, mo, 0).getDate();
        const leadBlanks = (firstDay.getDay() + 6) % 7; // Mon = 0
        const cells: (number | null)[] = [
          ...Array<null>(leadBlanks).fill(null),
          ...Array.from({ length: daysInMonth }, (_, i) => i + 1),
        ];
        return (
          <div key={m.key} className="overflow-hidden rounded border border-line">
            <div className="flex flex-wrap items-center justify-between gap-2 bg-bg/70 px-2.5 py-1.5 text-[11px]">
              <span className="font-semibold text-ink">{m.label} — Daily P/L</span>
              <span className="font-mono">
                <span className={m.net >= 0 ? "text-emerald-400" : "text-rose-400"}>{signedUsd(m.net)}</span>
                <span className="text-muted"> · {m.trades}T · {m.winRate.toFixed(0)}%</span>
              </span>
            </div>
            <div className="p-2">
              <div className="mb-1 grid grid-cols-7 gap-1">
                {weekdays.map((w) => (
                  <div key={w} className="py-0.5 text-center text-[10px] font-medium text-muted">
                    {w}
                  </div>
                ))}
              </div>
              <div className="grid grid-cols-7 gap-1">
                {cells.map((dayNum, idx) => {
                  if (dayNum === null) return <div key={`b-${idx}`} className="h-12 rounded bg-bg/20" />;
                  const key = `${m.key}-${String(dayNum).padStart(2, "0")}`;
                  const info = byDay.get(key);
                  const tone = !info
                    ? "border-line/60 bg-bg/40 text-muted"
                    : info.net > 0
                      ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                      : info.net < 0
                        ? "border-rose-500/40 bg-rose-500/15 text-rose-300"
                        : "border-line bg-bg/60 text-ink";
                  return (
                    <div key={key} className={clsx("flex h-14 min-w-0 flex-col justify-between overflow-visible rounded border px-1 py-0.5", tone)}>
                      <div className="flex items-center justify-between gap-0.5 text-[10px]">
                        <span className="opacity-80">{dayNum}</span>
                        {info && <span className="whitespace-nowrap opacity-75">{info.count}T</span>}
                      </div>
                      <div className="whitespace-nowrap font-mono text-[10px] font-semibold leading-tight">{info ? signedUsd(info.net) : "—"}</div>
                    </div>
                  );
                })}
              </div>
            </div>
          </div>
        );
      })}
    </div>
  );
}

export default function BacktestPage() {
  const monthOptions = useMemo(() => genMonthOptions(24), []);
  const thisMonth = monthOptions[0].value;

  const [monthFrom, setMonthFrom] = useState(thisMonth);
  const [monthTo, setMonthTo] = useState(thisMonth);
  const [timeframe, setTimeframe] = useState("M15");
  const [tpMode, setTpMode] = useState<"fixed_points" | "reverse_only">("fixed_points");
  const [tpPoints, setTpPoints] = useState(50);
  const [sessionStart, setSessionStart] = useState("00:00");
  const [sessionEnd, setSessionEnd] = useState("23:59");
  const [historyOpen, setHistoryOpen] = useState(true);

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [res, setRes] = useState<BacktestResult | null>(null);

  const run = useCallback(
    async (overrides?: { from?: string; to?: string; tf?: string; mode?: "fixed_points" | "reverse_only"; tp?: number }) => {
      const f = overrides?.from ?? monthFrom;
      const t = overrides?.to ?? monthTo;
      const tf = overrides?.tf ?? timeframe;
      const mode = overrides?.mode ?? tpMode;
      const tp = overrides?.tp ?? tpPoints;
      const { start, end } = monthToDateRange(f, t);

      setLoading(true);
      setError(null);
      try {
        const out = await api.runBacktest({
          start_date: start,
          end_date: end,
          timeframe: tf,
          tp_mode: mode,
          profit_target: Number(tp) || 50,
          lot: 0.01,
          session_start: sessionStart,
          session_end: sessionEnd,
        });
        setRes(out);
      } catch (e) {
        setError(String(e));
      } finally {
        setLoading(false);
      }
    },
    [monthFrom, monthTo, timeframe, tpMode, tpPoints, sessionStart, sessionEnd]
  );

  useEffect(() => {
    void run();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const onFromChange = (val: string) => {
    const nextTo = monthTo >= val ? monthTo : val;
    setMonthFrom(val);
    setMonthTo(nextTo);
    void run({ from: val, to: nextTo });
  };

  const onToChange = (val: string) => {
    const nextFrom = monthFrom <= val ? monthFrom : val;
    setMonthFrom(nextFrom);
    setMonthTo(val);
    void run({ from: nextFrom, to: val });
  };

  const onMonthClick = (ym: string) => {
    setMonthFrom(ym);
    setMonthTo(ym);
    void run({ from: ym, to: ym });
  };

  const s = useMemo(() => summarizeTrades(res?.trades ?? []), [res]);
  const pnlTone = s.net >= 0 ? "up" : "down";

  return (
    <div className="-m-2 flex h-[calc(100vh-5.5rem)] flex-col overflow-hidden">
      {/* Top toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line bg-panel px-3 py-2 text-xs">
        <div className="flex flex-wrap items-center gap-2">
          <span className="mr-1 text-sm font-semibold text-ink">Trend Break Backtest</span>
          <span className="rounded border border-line bg-bg px-2 py-0.5 text-[11px] text-muted">0.01 lot ($1/pt)</span>

          <select
            value={timeframe}
            onChange={(e) => {
              setTimeframe(e.target.value);
              void run({ tf: e.target.value });
            }}
            className="rounded border border-line bg-bg px-2 py-1 text-xs text-ink"
          >
            <option value="M15">M15</option>
            <option value="M5">M5</option>
            <option value="M1">M1</option>
          </select>

          <select
            value={tpMode}
            onChange={(e) => {
              const m = e.target.value as "fixed_points" | "reverse_only";
              setTpMode(m);
              void run({ mode: m });
            }}
            className="rounded border border-line bg-bg px-2 py-1 text-xs text-ink"
          >
            <option value="fixed_points">Target Points</option>
            <option value="reverse_only">Reverse Only</option>
          </select>

          {tpMode === "fixed_points" && (
            <label className="flex items-center gap-1 text-muted">
              TG
              <input
                type="number"
                min={1}
                step={5}
                value={tpPoints}
                onChange={(e) => setTpPoints(Number(e.target.value))}
                className="w-16 rounded border border-line bg-bg px-2 py-1 font-mono text-xs text-ink"
              />
            </label>
          )}

          <input
            type="text"
            value={sessionStart}
            onChange={(e) => setSessionStart(e.target.value)}
            className="w-14 rounded border border-line bg-bg px-1.5 py-1 font-mono text-xs text-ink"
            title="Session Start IST"
          />
          <span className="text-muted">–</span>
          <input
            type="text"
            value={sessionEnd}
            onChange={(e) => setSessionEnd(e.target.value)}
            className="w-14 rounded border border-line bg-bg px-1.5 py-1 font-mono text-xs text-ink"
            title="Session End IST"
          />

          <button
            type="button"
            onClick={() => void run()}
            disabled={loading}
            className="rounded bg-blue-600 px-3 py-1 text-xs font-medium text-white hover:bg-blue-500 disabled:opacity-50"
          >
            {loading ? "Running…" : "Run"}
          </button>
        </div>

        <button
          type="button"
          onClick={() => setHistoryOpen((v) => !v)}
          className="rounded border border-line bg-bg px-2.5 py-1 text-xs text-ink hover:bg-panel"
        >
          {historyOpen ? "Hide History" : "Trade History"}
        </button>
      </div>

      {error && (
        <div className="border-b border-rose-500/40 bg-rose-500/10 px-3 py-1.5 text-xs text-rose-300">{error}</div>
      )}

      <div className="flex min-h-0 flex-1 overflow-hidden">
        {/* Left: candlestick chart */}
        <div className="min-w-0 flex-1 overflow-hidden">
          {res && res.candles.length > 0 ? (
            <BacktestCandleChart candles={res.candles} symbol={res.symbol} timeframe={res.timeframe} />
          ) : (
            <div className="flex h-full items-center justify-center bg-bg text-sm text-muted">
              {loading ? "Loading MT5 history…" : "No candles for selected range."}
            </div>
          )}
        </div>

        {/* Right: Trade History panel (logic ported from moving trade startegy indigater) */}
        {historyOpen && (
          <div className="flex h-full w-[460px] shrink-0 flex-col border-l border-line bg-panel">
            <div className="flex items-center justify-between border-b border-line px-3 py-2.5">
              <div>
                <div className="text-sm font-semibold text-ink">Trade History</div>
                <div className="text-[11px] text-muted">
                  {res?.symbol ?? "XAUUSD"} · {timeframe} · {s.trades.length} trades · 0.01 lot
                </div>
              </div>
              <div className="flex items-center gap-1">
                <button
                  type="button"
                  disabled={!res || !res.trades.length}
                  onClick={() => {
                    if (!res) return;
                    downloadExcel(`${res.symbol}_${timeframe}_${monthFrom}_${monthTo}.xls`, [
                      {
                        name: "Summary",
                        rows: [
                          ["Symbol", res.symbol],
                          ["Timeframe", timeframe],
                          ["From", monthLabel(monthFrom)],
                          ["To", monthLabel(monthTo)],
                          ["Lot", 0.01],
                          ["Trades", s.trades.length],
                          ["Avg trades / day", Number(s.avgPerDay.toFixed(2))],
                          ["Days traded", s.tradeDays],
                          ["Net PnL ($)", Number(s.net.toFixed(2))],
                          ["Profit factor", Number(s.profitFactor.toFixed(2))],
                          ["Win rate %", Number(s.winRate.toFixed(2))],
                          ["Wins", s.wins],
                          ["Losses", s.losses],
                          ["Gross profit ($)", Number(s.grossProfit.toFixed(2))],
                          ["Gross loss ($)", Number(s.grossLoss.toFixed(2))],
                          ["Final equity ($)", Number(s.finalEquity.toFixed(2))],
                          ["Max drawdown ($)", Number(s.maxDd.toFixed(2))],
                          ["Best trade ($)", s.best ? Number(s.best.pnl_usd.toFixed(2)) : ""],
                          ["Worst trade ($)", s.worst ? Number(s.worst.pnl_usd.toFixed(2)) : ""],
                          ["Best month", s.bestMonth ? `${s.bestMonth.label} ${s.bestMonth.net.toFixed(2)}` : ""],
                          ["Worst month", s.worstMonth ? `${s.worstMonth.label} ${s.worstMonth.net.toFixed(2)}` : ""],
                          ["Win streak", s.winStreak.count, Number(s.winStreak.usd.toFixed(2))],
                          ["Loss streak", s.lossStreak.count, Number(s.lossStreak.usd.toFixed(2))],
                        ],
                      },
                      {
                        name: "Months",
                        rows: [
                          ["Month", "Trades", "Net ($)"],
                          ...s.months.map((m) => [m.label, m.trades, Number(m.net.toFixed(2))]),
                        ],
                      },
                      {
                        name: "Trades",
                        rows: [
                          ["#", "Side", "Entry time", "Exit time", "Entry", "Exit", "Points", "PnL ($)", "Equity", "Why"],
                          ...s.trades.map((t, i) => [
                            t.idx,
                            t.side,
                            t.entry_time,
                            t.exit_time,
                            t.entry,
                            t.exit,
                            Number(t.pnl_pts.toFixed(2)),
                            t.pnl_usd,
                            Number(s.curve[i].toFixed(2)),
                            t.reason,
                          ]),
                        ],
                      },
                    ]);
                  }}
                  className="rounded border border-line bg-bg px-2 py-1 text-xs text-ink hover:bg-bg/80 disabled:opacity-40"
                >
                  Excel
                </button>
                <button
                  type="button"
                  onClick={() => setHistoryOpen(false)}
                  className="rounded border border-line bg-bg px-2 py-1 text-xs text-muted hover:text-ink"
                >
                  Close
                </button>
              </div>
            </div>

            <div className="grid grid-cols-2 gap-2 border-b border-line px-3 py-2">
              <label className="block text-[10px] text-muted">
                From
                <select
                  className="mt-1 w-full rounded border border-line bg-bg px-2 py-1.5 text-sm text-ink"
                  value={monthFrom}
                  onChange={(e) => onFromChange(e.target.value)}
                >
                  {monthOptions.map((m) => (
                    <option key={m.value} value={m.value}>
                      {m.label}
                    </option>
                  ))}
                </select>
              </label>
              <label className="block text-[10px] text-muted">
                To
                <select
                  className="mt-1 w-full rounded border border-line bg-bg px-2 py-1.5 text-sm text-ink"
                  value={monthTo}
                  onChange={(e) => onToChange(e.target.value)}
                >
                  {monthOptions.map((m) => (
                    <option key={m.value} value={m.value}>
                      {m.label}
                    </option>
                  ))}
                </select>
              </label>
            </div>

            <div className="min-h-0 flex-1 overflow-y-auto p-3">
              <div className="mb-3 grid grid-cols-2 gap-2 text-xs">
                <Cell
                  label="Total trades"
                  value={String(s.trades.length)}
                  sub={`${s.tradeDays} active days`}
                />
                <Cell
                  label="Avg trades / day"
                  value={s.avgPerDay.toFixed(2)}
                  sub={`${s.trades.length} trades / ${s.tradeDays} days`}
                />
                <Cell
                  label="Net PnL (0.01 lot)"
                  value={signedUsd(s.net)}
                  tone={pnlTone}
                  sub={`Final equity ${money(s.finalEquity)}`}
                />
                <Cell label="Win rate" value={`${s.winRate.toFixed(1)}%`} sub={`${s.wins} wins · ${s.losses} losses`} />
                <Cell
                  label="Win / Loss"
                  value={`${s.wins} : ${s.losses}`}
                  sub={`Ratio ${ratioText(s.ratio)} · Payoff ${ratioText(s.payoff)}`}
                />
                <Cell label="Profit factor" value={s.profitFactor.toFixed(2)} sub={`Expectancy ${signedUsd(s.expectancy)}`} />
                <Cell label="Gross profit" value={signedUsd(s.grossProfit)} tone="up" sub={`Avg win ${signedUsd(s.avgWin)}`} />
                <Cell label="Gross loss" value={signedUsd(s.grossLoss)} tone="down" sub={`Avg loss ${signedUsd(s.avgLoss)}`} />
                <Cell
                  label="Best trade"
                  value={s.best ? signedUsd(s.best.pnl_usd) : "—"}
                  tone="up"
                  sub={s.best ? `${s.best.side} · ${shortWhen(s.best.entry_time)} → ${shortWhen(s.best.exit_time)}` : undefined}
                />
                <Cell
                  label="Worst trade"
                  value={s.worst ? signedUsd(s.worst.pnl_usd) : "—"}
                  tone="down"
                  sub={s.worst ? `${s.worst.side} · ${shortWhen(s.worst.entry_time)} → ${shortWhen(s.worst.exit_time)}` : undefined}
                />
                <Cell
                  label="Best month"
                  value={s.bestMonth ? signedUsd(s.bestMonth.net) : "—"}
                  tone="up"
                  sub={s.bestMonth ? `${s.bestMonth.label} · ${s.bestMonth.trades} trades` : undefined}
                />
                <Cell
                  label="Worst month"
                  value={s.worstMonth ? signedUsd(s.worstMonth.net) : "—"}
                  tone="down"
                  sub={s.worstMonth ? `${s.worstMonth.label} · ${s.worstMonth.trades} trades` : undefined}
                />
                <Cell
                  label="Best day"
                  value={s.bestDay ? signedUsd(s.bestDay.net) : "—"}
                  tone="up"
                  sub={s.bestDay ? `${s.bestDay.day} · ${s.bestDay.trades} trades` : undefined}
                />
                <Cell
                  label="Worst day"
                  value={s.worstDay ? signedUsd(s.worstDay.net) : "—"}
                  tone="down"
                  sub={s.worstDay ? `${s.worstDay.day} · ${s.worstDay.trades} trades` : undefined}
                />
                <Cell
                  label="Win streak"
                  value={s.winStreak.count ? `${s.winStreak.count} · ${signedUsd(s.winStreak.usd)}` : "0"}
                  tone="up"
                  sub={s.winStreak.label}
                />
                <Cell
                  label="Loss streak"
                  value={s.lossStreak.count ? `${s.lossStreak.count} · ${signedUsd(s.lossStreak.usd)}` : "0"}
                  tone="down"
                  sub={s.lossStreak.label}
                />
                <Cell
                  label="Max drawdown"
                  value={signedUsd(-s.maxDd)}
                  tone="down"
                  sub={`${s.maxDdPct.toFixed(2)}% · peak ${money(s.ddPeakAt)} → ${money(s.ddLowAt)}`}
                />
                <Cell
                  label="Long / Short"
                  value={`${s.longCount} / ${s.shortCount}`}
                  sub={`Long ${signedUsd(s.longNet)} · Short ${signedUsd(s.shortNet)}`}
                />
              </div>

              {s.months.length > 0 && (
                <div className="mb-3 overflow-hidden rounded border border-line">
                  <div className="bg-bg/70 px-2.5 py-1.5 text-[10px] font-medium uppercase tracking-wide text-muted">
                    Month wise
                  </div>
                  <table className="w-full text-left text-[11px]">
                    <thead className="text-muted">
                      <tr>
                        {["Month", "Trades", "Net"].map((h) => (
                          <th key={h} className="px-2.5 py-1 font-medium">
                            {h}
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {s.months.map((m) => {
                        const same = s.bestMonth?.key === s.worstMonth?.key;
                        const mark = same
                          ? ""
                          : m.key === s.bestMonth?.key
                            ? "Best"
                            : m.key === s.worstMonth?.key
                              ? "Worst"
                              : "";
                        return (
                          <tr
                            key={m.key}
                            className="cursor-pointer border-t border-line/50 hover:bg-bg/50"
                            onClick={() => onMonthClick(m.key)}
                            title={`Show ${m.label}`}
                          >
                            <td className="px-2.5 py-1 text-ink">
                              {m.label}
                              {mark ? <span className="ml-1 text-[10px] text-muted">{mark}</span> : null}
                            </td>
                            <td className="px-2.5 py-1 font-mono text-muted">{m.trades}</td>
                            <td className={clsx("px-2.5 py-1 font-mono font-medium", m.net >= 0 ? "text-emerald-400" : "text-rose-400")}>
                              {signedUsd(m.net)}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}

              {/* Month calendar above the trade table (requested earlier) */}
              {s.months.length > 0 && (
                <div className="mb-3">
                  <MonthlyPnLCalendar months={s.months} trades={s.trades} />
                </div>
              )}

              {/* Day-wise BUY vs SELL P/L */}
              {s.dayList.length > 0 && (
                <div className="mb-3 overflow-hidden rounded border border-line">
                  <div className="flex items-center justify-between bg-bg/70 px-2.5 py-1.5 text-[10px] font-medium uppercase tracking-wide text-muted">
                    <span>Day wise — BUY vs SELL P/L</span>
                    <span className="font-mono normal-case">
                      <span className={s.longNet >= 0 ? "text-emerald-400" : "text-rose-400"}>
                        B {signedUsd(s.longNet)}
                      </span>
                      <span className="mx-1.5 text-muted">·</span>
                      <span className={s.shortNet >= 0 ? "text-emerald-400" : "text-rose-400"}>
                        S {signedUsd(s.shortNet)}
                      </span>
                    </span>
                  </div>
                  <div className="max-h-64 overflow-y-auto">
                    <table className="w-full text-left text-[11px]">
                      <thead className="sticky top-0 bg-panel text-muted">
                        <tr>
                          <th className="px-2 py-1 font-medium">Date</th>
                          <th className="px-2 py-1 font-medium">BUY</th>
                          <th className="px-2 py-1 font-medium">SELL</th>
                          <th className="px-2 py-1 font-medium text-right">Net</th>
                        </tr>
                      </thead>
                      <tbody>
                        {s.dayList.map((d) => (
                          <tr key={d.day} className="border-t border-line/50 hover:bg-bg/50">
                            <td className="px-2 py-1 font-mono text-ink whitespace-nowrap">{d.day}</td>
                            <td className="px-2 py-1 font-mono whitespace-nowrap">
                              {d.buyCount > 0 ? (
                                <>
                                  <span className="text-muted mr-1">{d.buyCount}T</span>
                                  <span className={d.buyNet >= 0 ? "text-emerald-400" : "text-rose-400"}>
                                    {signedUsd(d.buyNet)}
                                  </span>
                                </>
                              ) : (
                                <span className="text-muted">—</span>
                              )}
                            </td>
                            <td className="px-2 py-1 font-mono whitespace-nowrap">
                              {d.sellCount > 0 ? (
                                <>
                                  <span className="text-muted mr-1">{d.sellCount}T</span>
                                  <span className={d.sellNet >= 0 ? "text-emerald-400" : "text-rose-400"}>
                                    {signedUsd(d.sellNet)}
                                  </span>
                                </>
                              ) : (
                                <span className="text-muted">—</span>
                              )}
                            </td>
                            <td
                              className={clsx(
                                "px-2 py-1 font-mono font-medium text-right whitespace-nowrap",
                                d.net >= 0 ? "text-emerald-400" : "text-rose-400"
                              )}
                            >
                              {signedUsd(d.net)}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}

              <div className="overflow-x-auto rounded border border-line">
                <table className="w-full text-left text-[11px]">
                  <thead className="sticky top-0 bg-bg/90 text-muted">
                    <tr>
                      {["#", "Side", "Entry", "Exit", "Points", "PnL", "Equity", "Why", "In", "Out"].map((h) => (
                        <th key={h} className="whitespace-nowrap px-1.5 py-1.5 font-medium">
                          {h}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {s.trades.map((t, i) => (
                      <tr key={t.idx} className="border-t border-line/50 hover:bg-bg/40">
                        <td className="px-1.5 py-1 text-muted">{t.idx}</td>
                        <td className={clsx("px-1.5 py-1 font-medium", t.side === "BUY" ? "text-emerald-400" : "text-rose-400")}>
                          {t.side}
                        </td>
                        <td className="px-1.5 py-1 font-mono">{t.entry.toFixed(2)}</td>
                        <td className="px-1.5 py-1 font-mono">{t.exit.toFixed(2)}</td>
                        <td className={clsx("px-1.5 py-1 font-mono", t.pnl_pts >= 0 ? "text-emerald-400" : "text-rose-400")}>
                          {signedPts(t.pnl_pts)}
                        </td>
                        <td className={clsx("px-1.5 py-1 font-mono", t.pnl_usd >= 0 ? "text-emerald-400" : "text-rose-400")}>
                          {signedUsd(t.pnl_usd)}
                        </td>
                        <td className="px-1.5 py-1 font-mono text-muted">{s.curve[i].toFixed(0)}</td>
                        <td className="px-1.5 py-1 text-muted">{t.reason}</td>
                        <td className="whitespace-nowrap px-1.5 py-1 text-muted">{shortWhen(t.entry_time)}</td>
                        <td className="whitespace-nowrap px-1.5 py-1 text-muted">{shortWhen(t.exit_time)}</td>
                      </tr>
                    ))}
                    {!s.trades.length && (
                      <tr>
                        <td colSpan={10} className="px-2 py-6 text-center text-muted">
                          {loading ? "Loading…" : "No trades yet"}
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
