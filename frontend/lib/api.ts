const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers || {}),
    },
    cache: "no-store",
  });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(text || res.statusText);
  }
  return res.json();
}

export const api = {
  status: () => req<Record<string, unknown>>("/live/status"),
  settings: () => req<Record<string, unknown>>("/live/settings"),
  saveSettings: (data: Record<string, unknown>) =>
    req<{ ok: boolean; updated_at: string; settings: Record<string, unknown> }>("/live/settings", {
      method: "PUT",
      body: JSON.stringify(data),
    }),
  control: (action: string) =>
    req<{ ok: boolean; action: string }>(`/live/control/${action}`, { method: "POST" }),
  trades: (dayKey?: string) =>
    req<{ trades: unknown[] }>(`/live/trades${dayKey ? `?day_key=${dayKey}` : ""}`),
  chartTail: (bars = 300, timeframe = "M1") =>
    req<{ candles: unknown[] }>(`/live/chart/tail?bars=${bars}&timeframe=${timeframe}`),
  dayExtremes: () =>
    req<{ day_key: string | null; day_high: number | null; day_low: number | null }>("/live/day"),
  signals: () => req<{ signals: unknown[] }>("/live/signals"),
  tradeCheck: (bars = 800) =>
    req<{
      ok: boolean;
      bars: number;
      errors: number;
      warns: number;
      issues: unknown[];
      arms_buy: number;
      arms_sell: number;
      exits_buy: number;
      exits_sell: number;
    }>(`/live/trade-check?bars=${bars}`),
  events: (limit = 200, kind?: string) =>
    req<{ events: { id: number; ts: number; kind: string; created_at?: string; payload?: Record<string, unknown> }[] }>(
      `/live/events?limit=${limit}${kind ? `&kind=${encodeURIComponent(kind)}` : ""}`
    ),
  symbols: (q = "", limit = 40) =>
    req<{
      symbols: { symbol: string; description?: string; path?: string; visible?: boolean }[];
      count: number;
      query: string;
    }>(`/live/symbols?q=${encodeURIComponent(q)}&limit=${limit}`),
  clearDb: () =>
    req<{ ok: boolean; deleted: Record<string, number>; drained_queue: number }>(
      "/live/db/clear?confirm=true",
      { method: "POST" }
    ),
  runBacktest: (body: {
    start_date: string;
    end_date: string;
    timeframe: string;
    tp_mode: "fixed_points" | "reverse_only";
    profit_target: number;
    lot: number;
    session_start: string;
    session_end: string;
  }) =>
    req<{
      start_date: string;
      end_date: string;
      symbol: string;
      timeframe: string;
      tp_mode: string;
      profit_target: number;
      lot: number;
      bars_analyzed: number;
      total_trades: number;
      wins: number;
      losses: number;
      win_rate_pct: number;
      tp_count: number;
      sl_count: number;
      reverse_count: number;
      total_pnl_pts: number;
      total_pnl_usd: number;
      avg_pnl_pts: number;
      avg_win_pts: number;
      avg_loss_pts: number;
      profit_factor: number;
      max_drawdown_pts: number;
      max_drawdown_usd: number;
      max_consec_wins: number;
      max_consec_losses: number;
      largest_win_usd: number;
      largest_win_time: string | null;
      largest_loss_usd: number;
      largest_loss_time: string | null;
      monthly: {
        month: string;
        trades: number;
        wins: number;
        losses: number;
        win_rate_pct: number;
        net_usd: number;
        net_pts: number;
        max_drawdown_usd: number;
        largest_win_usd: number;
        largest_win_time: string | null;
        largest_loss_usd: number;
        largest_loss_time: string | null;
        tp_count: number;
        sl_count: number;
        reverse_count: number;
      }[];
      equity_curve: { time: string; cum_pnl_pts: number; cum_pnl_usd: number }[];
      candles: {
        time: number;
        open: number;
        high: number;
        low: number;
        close: number;
        magic_trend: number | null;
        is_bull: boolean | null;
        buy_signal: boolean;
        sell_signal: boolean;
        exit_buy: boolean;
        exit_sell: boolean;
        tp_buy: boolean;
        tp_sell: boolean;
      }[];
      trades: {
        idx: number;
        side: "BUY" | "SELL";
        setup_time: string;
        entry_time: string;
        exit_time: string;
        entry: number;
        exit: number;
        reason: string;
        pnl_pts: number;
        pnl_usd: number;
      }[];
    }>("/live/backtest/trend-break", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  wsUrl: () => {
    const u = new URL(API_BASE);
    u.protocol = u.protocol === "https:" ? "wss:" : "ws:";
    u.pathname = "/live/stream";
    return u.toString();
  },
};
