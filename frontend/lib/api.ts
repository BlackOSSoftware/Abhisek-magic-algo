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
  wsUrl: () => {
    const u = new URL(API_BASE);
    u.protocol = u.protocol === "https:" ? "wss:" : "ws:";
    u.pathname = "/live/stream";
    return u.toString();
  },
};
