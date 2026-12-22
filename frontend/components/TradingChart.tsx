"use client";

import { useEffect, useRef, useState } from "react";
import {
  createChart,
  LineStyle,
  LineType,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type CandlestickData,
  type LineData,
  type LogicalRange,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import { Minus, Plus } from "lucide-react";
import { Loader } from "@/components/Loader";
import { api } from "@/lib/api";
import { formatIst, formatIstTick } from "@/lib/istTime";
import type { Candle } from "@/lib/types";
import { useLiveContext } from "@/lib/LiveContext";

const TFS = ["M1", "M15"] as const;

/** Same colors as backtest chart (`trend_magic_mtf._line`). */
const MAGIC_BULL = "#2962FF";
const MAGIC_BEAR = "#FF5252";
const CANDLE_UP = "#1a7f4b";
const CANDLE_DOWN = "#c62828";

function asUtc(t: number): UTCTimestamp {
  return Math.floor(Number(t)) as UTCTimestamp;
}

/**
 * One Magic step line with per-point color (bull=blue, bear=red).
 */
function magicLineFromRows(rows: Candle[]): { data: LineData[]; lastBuy: boolean } {
  const data: LineData[] = [];
  let prev: number | null = null;
  let side = true;

  for (const r of rows) {
    if (r.magic_trend == null || !Number.isFinite(Number(r.magic_trend))) continue;
    const value = Number(r.magic_trend);
    if (typeof r.is_bull === "boolean") {
      side = r.is_bull;
    } else if (prev != null) {
      if (value > prev) side = true;
      else if (value < prev) side = false;
    }
    data.push({
      time: asUtc(r.time),
      value,
      color: side ? MAGIC_BULL : MAGIC_BEAR,
    });
    prev = value;
  }
  // Lightweight Charts colors each segment (i-1 -> i) using point i-1's color,
  // whereas TradingView colors it with point i's color. Shift per-point colors
  // left by 1 so every color flip (including the live bar) matches TradingView.
  for (let i = 0; i < data.length - 1; i++) {
    data[i] = { ...data[i], color: data[i + 1].color };
  }
  return { data, lastBuy: side };
}

type ChartMark = {
  time: Time;
  position: "belowBar" | "aboveBar";
  color: string;
  shape: "arrowUp" | "arrowDown" | "square" | "circle";
  text: string;
};

/**
 * Chart markers = strategy ARM + EXIT + TG (no MT5 orderbook / pending lines).
 * Do NOT re-filter with close>magic / is_bull — that hid valid FLAT-case arms.
 */
function strategyArmMarkers(rows: Candle[]): ChartMark[] {
  const marks: ChartMark[] = [];
  for (const r of rows) {
    if (r.buy_signal) {
      marks.push({
        time: asUtc(r.time) as Time,
        position: "belowBar",
        color: CANDLE_UP,
        shape: "arrowUp",
        text: "BUY",
      });
    }
    if (r.sell_signal) {
      marks.push({
        time: asUtc(r.time) as Time,
        position: "aboveBar",
        color: CANDLE_DOWN,
        shape: "arrowDown",
        text: "SELL",
      });
    }
    if (r.exit_buy) {
      marks.push({
        time: asUtc(r.time) as Time,
        position: "belowBar",
        color: "#FF9800",
        shape: "square",
        text: "EXIT B",
      });
    }
    if (r.exit_sell) {
      marks.push({
        time: asUtc(r.time) as Time,
        position: "aboveBar",
        color: "#FF9800",
        shape: "square",
        text: "EXIT S",
      });
    }
    if (r.tp_buy) {
      marks.push({
        time: asUtc(r.time) as Time,
        position: "aboveBar",
        color: CANDLE_UP,
        shape: "circle",
        text: "B TG",
      });
    }
    if (r.tp_sell) {
      marks.push({
        time: asUtc(r.time) as Time,
        position: "belowBar",
        color: CANDLE_DOWN,
        shape: "circle",
        text: "S TG",
      });
    }
  }
  marks.sort((a, b) => Number(a.time) - Number(b.time));
  return marks;
}

export function TradingChart(_props?: { refreshKey?: number }) {
  const { snap } = useLiveContext();
  const wrapRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const candleRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const magicRef = useRef<ISeriesApi<"Line"> | null>(null);
  const buySlLineRef = useRef<IPriceLine | null>(null);
  const sellSlLineRef = useRef<IPriceLine | null>(null);
  const autoScrollRef = useRef(true);
  const rangeRef = useRef<LogicalRange | null>(null);
  /** After user scales right price axis — keep this window when live price updates */
  const priceLockRef = useRef<{ min: number; max: number } | null>(null);
  /** Last applied chart pixel size (avoid resize thrash) */
  const sizeRef = useRef<{ w: number; h: number } | null>(null);
  /** Pointer started on right price scale — only then lock price on release */
  const priceScaleDragRef = useRef(false);
  /** Mouse/touch held on chart — LWC throws "Value is null" if price scale resets mid-drag */
  const draggingRef = useRef(false);
  /** Forming bar — patched from live bid (MT5 rates are bid OHLC) */
  const lastBarRef = useRef<{
    time: number;
    open: number;
    high: number;
    low: number;
    close: number;
    magic?: number | null;
  } | null>(null);
  /** True while crosshair is on a bar — freeze OHLC readout from tick overwrites */
  const ohlcHoverRef = useRef(false);
  const strategyTf = String(
    (snap.settings as { timeframe?: string } | undefined)?.timeframe || "M1"
  )
    .toUpperCase()
    .trim();
  const strategyTfSafe = (TFS as readonly string[]).includes(strategyTf)
    ? (strategyTf as (typeof TFS)[number])
    : "M1";
  const [tf, setTf] = useState<(typeof TFS)[number]>(strategyTfSafe);
  const [autoScroll, setAutoScroll] = useState(true);
  const [barCount, setBarCount] = useState(0);
  const [buySide, setBuySide] = useState(true);
  const [chartReady, setChartReady] = useState(false);
  const [ohlc, setOhlc] = useState<{
    o: number;
    h: number;
    l: number;
    c: number;
    m?: number | null;
  } | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  function resizeChart() {
    if (!wrapRef.current || !chartRef.current) return;
    const w = Math.max(wrapRef.current.clientWidth, 200);
    const h = Math.max(wrapRef.current.clientHeight, 280);
    // Skip no-op resizes — repeated applyOptions during scroll/poll was shrinking the pane
    const prev = sizeRef.current;
    if (prev && prev.w === w && prev.h === h) return;
    sizeRef.current = { w, h };
    chartRef.current.applyOptions({ width: w, height: h });
  }

  function paintOhlc(
    bar: { open: number; high: number; low: number; close: number; magic?: number | null },
    opts?: { force?: boolean }
  ) {
    if (ohlcHoverRef.current && !opts?.force) return;
    const magic =
      bar.magic != null && Number.isFinite(Number(bar.magic)) ? Number(bar.magic) : null;
    setOhlc({
      o: Number(bar.open),
      h: Number(bar.high),
      l: Number(bar.low),
      c: Number(bar.close),
      m: magic,
    });
  }

  function applyPriceLock() {
    const lock = priceLockRef.current;
    const provider = lock
      ? () => ({ priceRange: { minValue: lock.min, maxValue: lock.max } })
      : undefined;
    try {
      candleRef.current?.applyOptions({ autoscaleInfoProvider: provider });
      magicRef.current?.applyOptions({ autoscaleInfoProvider: provider });
    } catch {
      /* ignore */
    }
  }

  function capturePriceLock() {
    // After native LWC scale gesture finishes — remember visible price window
    requestAnimationFrame(() => {
      const chart = chartRef.current;
      const series = candleRef.current;
      if (!chart || !series) return;
      try {
        const h = Math.max(1, chart.paneSize().height);
        // Autoscale re-adds scale margins around the locked range — read the
        // inner (margin-free) window so repeated locks don't keep widening it
        const margins = series.priceScale().options().scaleMargins;
        const top = series.coordinateToPrice(h * (margins?.top ?? 0));
        const bottom = series.coordinateToPrice(h * (1 - (margins?.bottom ?? 0)) - 1);
        if (top == null || bottom == null) return;
        const min = Math.min(Number(top), Number(bottom));
        const max = Math.max(Number(top), Number(bottom));
        if (!Number.isFinite(min) || !Number.isFinite(max) || max <= min) return;
        priceLockRef.current = { min, max };
        applyPriceLock();
      } catch {
        /* ignore */
      }
    });
  }

  function clearPriceLock() {
    priceLockRef.current = null;
    applyPriceLock();
    try {
      candleRef.current?.priceScale().applyOptions({ autoScale: true });
    } catch {
      /* ignore */
    }
  }

  function fitPriceScale() {
    // Live refresh: if user locked scale, keep it; else normal auto-fit
    if (priceLockRef.current) {
      applyPriceLock();
      return;
    }
    try {
      candleRef.current?.priceScale().applyOptions({ autoScale: true });
    } catch {
      /* ignore */
    }
  }

  useEffect(() => {
    autoScrollRef.current = autoScroll;
  }, [autoScroll]);

  useEffect(() => {
    if (!wrapRef.current) return;
    const el = wrapRef.current;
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
      // Force Asia/Kolkata — do not use browser local TZ (often UTC on this PC)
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
      // Wheel = pan history (not zoom). Zoom via +/- buttons or axis drag — prevents
      // chart shrinking while scrolling back/forward through candles.
      handleScroll: {
        mouseWheel: true,
        pressedMouseMove: true,
        horzTouchDrag: true,
        vertTouchDrag: true,
      },
      handleScale: {
        mouseWheel: false,
        pinch: true,
        axisPressedMouseMove: { time: true, price: true },
        axisDoubleClickReset: { time: true, price: true },
      },
      height: Math.max(el.clientHeight || 420, 320),
      width: Math.max(el.clientWidth || 600, 200),
    });
    sizeRef.current = {
      w: Math.max(el.clientWidth || 600, 200),
      h: Math.max(el.clientHeight || 420, 320),
    };
    const candles = chart.addCandlestickSeries({
      upColor: CANDLE_UP,
      downColor: CANDLE_DOWN,
      borderVisible: false,
      wickUpColor: CANDLE_UP,
      wickDownColor: CANDLE_DOWN,
      priceLineVisible: true,
      lastValueVisible: true,
    });
    const magic = chart.addLineSeries({
      lineWidth: 2,
      lineType: LineType.WithSteps,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
      color: MAGIC_BULL,
      title: "1M Magic",
    });
    chartRef.current = chart;
    candleRef.current = candles;
    magicRef.current = magic;
    // Defer ready until layout has real size (0×0 first paint breaks setData visibility)
    requestAnimationFrame(() => {
      resizeChart();
      setChartReady(true);
    });

    chart.timeScale().subscribeVisibleLogicalRangeChange((range) => {
      if (range) rangeRef.current = range;
    });

    chart.subscribeCrosshairMove((param) => {
      const series = candleRef.current;
      const magicSeries = magicRef.current;
      if (!series || !param?.time || !param.seriesData) {
        // Left chart / no bar — unlock readout and show forming candle again
        if (ohlcHoverRef.current) {
          ohlcHoverRef.current = false;
          const last = lastBarRef.current;
          if (last) paintOhlc(last, { force: true });
        }
        return;
      }
      const bar = param.seriesData.get(series) as
        | { open?: number; high?: number; low?: number; close?: number }
        | undefined;
      const magicPt = magicSeries
        ? (param.seriesData.get(magicSeries) as { value?: number } | undefined)
        : undefined;
      const magicVal =
        magicPt?.value != null && Number.isFinite(Number(magicPt.value))
          ? Number(magicPt.value)
          : null;
      if (
        bar &&
        Number.isFinite(bar.open) &&
        Number.isFinite(bar.high) &&
        Number.isFinite(bar.low) &&
        Number.isFinite(bar.close)
      ) {
        ohlcHoverRef.current = true;
        paintOhlc(
          {
            open: Number(bar.open),
            high: Number(bar.high),
            low: Number(bar.low),
            close: Number(bar.close),
            magic: magicVal,
          },
          { force: true }
        );
      }
    });

    const stopFollow = () => {
      if (!autoScrollRef.current) return;
      autoScrollRef.current = false;
      setAutoScroll(false);
    };
    const onPointerDown = (e: PointerEvent) => {
      stopFollow();
      draggingRef.current = true;
      const rect = el.getBoundingClientRect();
      // Right ~70px = price axis — only then capture vertical lock on release
      priceScaleDragRef.current = e.clientX >= rect.right - 70;
    };
    const onPointerUp = () => {
      if (!draggingRef.current) return;
      draggingRef.current = false;
      if (priceScaleDragRef.current) {
        capturePriceLock();
      }
      priceScaleDragRef.current = false;
    };
    el.addEventListener("wheel", stopFollow, { passive: true });
    el.addEventListener("pointerdown", onPointerDown);
    window.addEventListener("pointerup", onPointerUp);
    window.addEventListener("pointercancel", onPointerUp);

    const ro = new ResizeObserver(() => resizeChart());
    ro.observe(el);

    return () => {
      el.removeEventListener("wheel", stopFollow);
      el.removeEventListener("pointerdown", onPointerDown);
      window.removeEventListener("pointerup", onPointerUp);
      window.removeEventListener("pointercancel", onPointerUp);
      ro.disconnect();
      setChartReady(false);
      chart.remove();
      chartRef.current = null;
      candleRef.current = null;
      magicRef.current = null;
      buySlLineRef.current = null;
      sellSlLineRef.current = null;
      priceLockRef.current = null;
      sizeRef.current = null;
      priceScaleDragRef.current = false;
      draggingRef.current = false;
      lastBarRef.current = null;
    };
  }, []);

  // Follow strategy timeframe when settings change (Strategy page Save)
  useEffect(() => {
    setTf(strategyTfSafe);
  }, [strategyTfSafe]);

  // Live tick → patch forming candle from BID only (MT5 copy_rates OHLC is bid-based).
  // Mid/ask was expanding H/L above real wicks, then the 2s poll snapped them back = flicker.
  useEffect(() => {
    if (!chartReady || !candleRef.current) return;
    const bid = snap.bid;
    const px = bid != null ? Number(bid) : NaN;
    if (!Number.isFinite(px)) return;
    const last = lastBarRef.current;
    if (!last) return;
    const high = Math.max(last.high, px);
    const low = Math.min(last.low, px);
    const next = { ...last, high, low, close: px };
    lastBarRef.current = next;
    try {
      candleRef.current.update({
        time: asUtc(last.time),
        open: last.open,
        high,
        low,
        close: px,
      });
      paintOhlc(next);
    } catch {
      /* ignore — bar may have rolled */
    }
  }, [snap.bid, chartReady, tf]);

  useEffect(() => {
    let alive = true;
    let loading = false;
    let lastLoadAt = 0;

    async function load() {
      // Do not cancel in-flight loads on every WS snapshot — that left the chart
      // stuck on "Loading chart from MT5…" forever (refreshKey thrashed the effect).
      if (loading || draggingRef.current) return;
      if (!chartReady || !candleRef.current || !chartRef.current) return;
      loading = true;
      lastLoadAt = Date.now();
      try {
        // Strategy TF gets more history; Magic+arms come from server for every TF
        const res = await api.chartTail(tf === "M1" ? 1500 : 800, tf);
        if (!alive || !candleRef.current || !chartRef.current) return;

        // Ascending unique times required by lightweight-charts
        const byTime = new Map<number, Candle>();
        for (const r of (res.candles || []) as Candle[]) {
          if (!r || !Number.isFinite(r.time) || !Number.isFinite(r.open)) continue;
          if (!Number.isFinite(r.high) || !Number.isFinite(r.low) || !Number.isFinite(r.close)) {
            continue;
          }
          byTime.set(Math.floor(Number(r.time)), r);
        }
        const rows = [...byTime.entries()]
          .sort((a, b) => a[0] - b[0])
          .map(([, r]) => r);

        setBarCount(rows.length);
        if (!rows.length) {
          candleRef.current.setData([]);
          magicRef.current?.setData([]);
          candleRef.current.setMarkers([]);
          setOhlc(null);
          return;
        }

        const prevRange = chartRef.current.timeScale().getVisibleLogicalRange();

        const prevLocal = lastBarRef.current;
        const cdata: CandlestickData[] = rows.map((r, idx) => {
          const t = Math.floor(Number(r.time));
          let open = Number(r.open);
          let high = Number(r.high);
          let low = Number(r.low);
          let close = Number(r.close);
          // Forming bar only: merge local bid extremes so poll cannot shrink wicks
          if (idx === rows.length - 1 && prevLocal && prevLocal.time === t) {
            high = Math.max(high, prevLocal.high);
            low = Math.min(low, prevLocal.low);
            // Prefer fresher live close if still on same minute
            if (Number.isFinite(prevLocal.close)) {
              close = prevLocal.close;
              high = Math.max(high, close);
              low = Math.min(low, close);
            }
            open = Number.isFinite(prevLocal.open) ? prevLocal.open : open;
          }
          return { time: asUtc(t), open, high, low, close };
        });
        resizeChart();
        candleRef.current.setData(cdata);
        const last = cdata[cdata.length - 1];
        const lastRow = rows[rows.length - 1];
        const lastMagic =
          lastRow?.magic_trend != null && Number.isFinite(Number(lastRow.magic_trend))
            ? Number(lastRow.magic_trend)
            : null;
        lastBarRef.current = {
          time: Math.floor(Number(last.time)),
          open: Number(last.open),
          high: Number(last.high),
          low: Number(last.low),
          close: Number(last.close),
          magic: lastMagic,
        };
        paintOhlc({
          open: Number(last.open),
          high: Number(last.high),
          low: Number(last.low),
          close: Number(last.close),
          magic: lastMagic,
        });
        setLoadError(null);

        // Keep user price zoom if locked; otherwise normal auto-fit
        fitPriceScale();
        if (autoScrollRef.current) {
          chartRef.current.timeScale().fitContent();
          const n = cdata.length;
          chartRef.current.timeScale().setVisibleLogicalRange({
            // ~4h on M1 so afternoon EXIT B/S stay in view (was 80 ≈ 1.3h)
            from: Math.max(0, n - 250),
            to: n + 2,
          });
        } else if (prevRange) {
          chartRef.current.timeScale().setVisibleLogicalRange(prevRange);
        } else {
          chartRef.current.timeScale().fitContent();
        }

        if (magicRef.current) {
          try {
            const { data, lastBuy } = magicLineFromRows(rows);
            // Per-point color: bull=#2962FF blue, bear=#FF5252 red (same as backtest)
            magicRef.current.setData(data);
            setBuySide(lastBuy);
            candleRef.current.setMarkers(strategyArmMarkers(rows));
          } catch (e) {
            console.error("magic/markers failed", e);
          }
        }

        // Second frame: size can settle after flex layout — redraw + keep lock
        requestAnimationFrame(() => {
          if (!alive || !chartRef.current || !candleRef.current) return;
          resizeChart();
          fitPriceScale();
          if (autoScrollRef.current) {
            const n = cdata.length;
            chartRef.current.timeScale().setVisibleLogicalRange({
              from: Math.max(0, n - 250),
              to: n + 2,
            });
          }
        });
      } catch (err) {
        console.error("chart load failed", err);
        if (alive) setLoadError(err instanceof Error ? err.message : "Chart load failed");
      } finally {
        loading = false;
      }
    }

    // Wait one frame so chart refs exist after mount / Strict Mode remount
    const boot = window.setTimeout(load, 50);
    const pollMs = 2000;
    // Full reload re-draws every bar; while the user browses history or the tab is
    // hidden, refresh rarely so pan/zoom stays smooth (live tick still patches last bar).
    const browsePollMs = 10000;
    const id = window.setInterval(() => {
      const browsing = !autoScrollRef.current || document.hidden;
      if (browsing && Date.now() - lastLoadAt < browsePollMs) return;
      load();
    }, pollMs);
    return () => {
      alive = false;
      window.clearTimeout(boot);
      window.clearInterval(id);
    };
  }, [tf, chartReady, snap.settings?.profit_target]); // refreshKey intentionally NOT here — polling updates the chart

  // Live BUY SL / SELL SL horizontal price lines for enabled side(s) or open legs
  const slSettings = (snap.settings ?? {}) as {
    buy_enable?: boolean;
    sell_enable?: boolean;
    buy_sl_mode?: string;
    sell_sl_mode?: string;
    buy_sl_manual?: number | null;
    sell_sl_manual?: number | null;
  };
  const slLegs = Array.isArray(snap.open_legs) ? snap.open_legs : [];
  const openBuy = slLegs.find((l) => l.side === "BUY" && Number(l.sl) > 0);
  const openSell = slLegs.find((l) => l.side === "SELL" && Number(l.sl) > 0);

  let buySlPrice: number | null = null;
  let buySlTitle = "BUY SL";
  if (openBuy && Number.isFinite(Number(openBuy.sl))) {
    buySlPrice = Number(openBuy.sl);
  } else if (slSettings.buy_enable !== false) {
    const m = Number(slSettings.buy_sl_manual);
    if (slSettings.buy_sl_mode === "manual" && Number.isFinite(m) && m > 0 && snap.ask != null) {
      buySlPrice = Number(snap.ask) - m;
      buySlTitle = `BUY SL (-${m})`;
    } else if (snap.day_low != null && Number.isFinite(Number(snap.day_low))) {
      buySlPrice = Number(snap.day_low);
      buySlTitle = "BUY SL (Day Low)";
    }
  }

  let sellSlPrice: number | null = null;
  let sellSlTitle = "SELL SL";
  if (openSell && Number.isFinite(Number(openSell.sl))) {
    sellSlPrice = Number(openSell.sl);
  } else if (slSettings.sell_enable !== false) {
    const m = Number(slSettings.sell_sl_manual);
    if (slSettings.sell_sl_mode === "manual" && Number.isFinite(m) && m > 0 && snap.bid != null) {
      sellSlPrice = Number(snap.bid) + m;
      sellSlTitle = `SELL SL (+${m})`;
    } else if (snap.day_high != null && Number.isFinite(Number(snap.day_high))) {
      sellSlPrice = Number(snap.day_high);
      sellSlTitle = "SELL SL (Day High)";
    }
  }

  // Snapshots arrive many times a second — only touch the chart when the SL value changes,
  // and move the existing line instead of re-creating it.
  useEffect(() => {
    const series = candleRef.current;
    if (!chartReady || !series) return;
    const sync = (
      ref: { current: IPriceLine | null },
      price: number | null,
      title: string,
      color: string
    ) => {
      if (price === null || !(price > 0)) {
        if (ref.current) {
          try {
            series.removePriceLine(ref.current);
          } catch {}
          ref.current = null;
        }
        return;
      }
      if (ref.current) {
        ref.current.applyOptions({ price, title });
        return;
      }
      ref.current = series.createPriceLine({
        price,
        color,
        lineWidth: 1,
        lineStyle: LineStyle.Dashed,
        axisLabelVisible: true,
        title,
      });
    };
    sync(buySlLineRef, buySlPrice, buySlTitle, "#FF9800");
    sync(sellSlLineRef, sellSlPrice, sellSlTitle, "#FF5252");
  }, [chartReady, buySlPrice, buySlTitle, sellSlPrice, sellSlTitle]);

  function zoomBy(factor: number) {
    const chart = chartRef.current;
    if (!chart) return;
    const ts = chart.timeScale();
    const range = ts.getVisibleLogicalRange();
    if (!range) return;
    const mid = (range.from + range.to) / 2;
    const half = ((range.to - range.from) / 2) * factor;
    ts.setVisibleLogicalRange({ from: mid - half, to: mid + half });
    // Time zoom only — price auto-fits the visible bars (or keeps a manual axis lock)
    fitPriceScale();
    autoScrollRef.current = false;
    setAutoScroll(false);
  }

  return (
    <div className="flex flex-col h-full min-h-[420px] bg-panel border border-border rounded">
      <div className="flex flex-wrap items-center gap-1.5 sm:gap-2 px-2 sm:px-3 py-2 border-b border-border text-xs">
        <div className="flex items-center gap-1 overflow-x-auto max-w-full">
          {TFS.map((t) => (
            <button
              key={t}
              onClick={() => setTf(t)}
              className={`px-2 py-1 rounded shrink-0 ${
                tf === t ? "bg-accent/20 text-accent" : "text-muted"
              }`}
              title={t === strategyTfSafe ? "Strategy TF" : undefined}
            >
              {t}
              {t === strategyTfSafe ? " ★" : ""}
            </button>
          ))}
        </div>
        <span className="px-2 py-0.5 rounded bg-border/60 text-muted font-medium">
          MT5 Time
        </span>
        <span
          className={`px-2 py-0.5 rounded font-medium ${
            buySide ? "bg-up/15 text-up" : "bg-down/15 text-down"
          }`}
        >
          Magic {tf}: {buySide ? "bull / BUY" : "bear / SELL"}
        </span>
        {tf === strategyTfSafe ? (
          <span className="px-2 py-0.5 rounded bg-accent/15 text-accent font-medium">
            Live TF
          </span>
        ) : (
          <span className="px-2 py-0.5 rounded text-muted bg-black/5 dark:bg-white/5">
            View only · live={strategyTfSafe}
          </span>
        )}
        <span className="px-2 py-0.5 rounded bg-black/5 dark:bg-white/5 text-muted">
          MT5
        </span>
        <span className="text-muted ml-1 tabular">
          {snap.bid != null && snap.ask != null
            ? `${snap.bid.toFixed(2)} / ${snap.ask.toFixed(2)}`
            : "No tick"}
          {barCount > 0 ? ` · ${barCount} bars` : ""}
        </span>
        {ohlc ? (
          <span className="ml-2 tabular text-[11px] sm:text-xs font-medium text-[var(--text)]">
            O <span className="text-muted">{ohlc.o.toFixed(2)}</span>
            {" · "}H <span className="text-muted">{ohlc.h.toFixed(2)}</span>
            {" · "}L <span className="text-muted">{ohlc.l.toFixed(2)}</span>
            {" · "}C{" "}
            <span className={ohlc.c >= ohlc.o ? "text-up" : "text-down"}>{ohlc.c.toFixed(2)}</span>
            {" · "}M{" "}
            <span className={buySide ? "text-[#2962FF]" : "text-[#FF5252]"}>
              {ohlc.m != null ? ohlc.m.toFixed(2) : "—"}
            </span>
          </span>
        ) : (
          <span className="ml-2 text-muted text-[11px]">OHLC —</span>
        )}
        <div className="ml-auto flex gap-2 shrink-0">
          <button
            className="text-muted"
            onClick={() => {
              resizeChart();
              clearPriceLock();
              chartRef.current?.timeScale().fitContent();
              chartRef.current?.timeScale().scrollToRealTime();
              autoScrollRef.current = true;
              setAutoScroll(true);
            }}
          >
            Reset
          </button>
          <button
            className="text-muted"
            onClick={() => {
              const next = !autoScroll;
              autoScrollRef.current = next;
              setAutoScroll(next);
              if (next) chartRef.current?.timeScale().scrollToRealTime();
            }}
          >
            Auto {autoScroll ? "ON" : "OFF"}
          </button>
        </div>
      </div>

      <div className="relative flex-1 w-full min-h-[360px]">
        <div ref={wrapRef} className="absolute inset-0" />

        {barCount === 0 && !loadError && (
          <div className="absolute inset-0 z-[5] flex items-center justify-center pointer-events-none">
            <Loader size={0.85} label="Loading chart…" />
          </div>
        )}
        {loadError && barCount === 0 && (
          <div className="absolute inset-0 z-[5] flex items-center justify-center">
            <div className="text-sm text-down max-w-md text-center px-4">{loadError}</div>
          </div>
        )}

        <div className="pointer-events-none absolute inset-x-0 bottom-10 z-10 flex justify-center">
          <div className="pointer-events-auto inline-flex items-center gap-1 rounded-full border border-border bg-panel/95 shadow-md backdrop-blur-sm px-1 py-1">
            <button
              type="button"
              aria-label="Zoom out"
              title="Zoom out"
              onClick={() => zoomBy(1.25)}
              className="inline-flex h-8 w-8 items-center justify-center rounded-full text-[var(--text)] hover:bg-black/5 dark:hover:bg-white/10"
            >
              <Minus size={16} strokeWidth={2.25} />
            </button>
            <button
              type="button"
              aria-label="Zoom in"
              title="Zoom in"
              onClick={() => zoomBy(0.8)}
              className="inline-flex h-8 w-8 items-center justify-center rounded-full text-[var(--text)] hover:bg-black/5 dark:hover:bg-white/10"
            >
              <Plus size={16} strokeWidth={2.25} />
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
