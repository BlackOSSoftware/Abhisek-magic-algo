export type EngineStatus =
  | "RUNNING"
  | "PAUSED"
  | "STOPPED"
  | "CONNECTING"
  | "INITIALIZING"
  | "SYNCING"
  | "FLATTENING"
  | "ERROR"
  | "DISCONNECTED";

export type PendingLevel = {
  side: "BUY" | "SELL";
  level: number;
  bar_ts: number;
};

export type GapLevel = {
  side: "BUY" | "SELL";
  level: number;
  ref: number;
  kind: string;
};

export type BreakoutLevel = {
  side: "BUY" | "SELL";
  level: number;
  kind: string; // armed | watch
};

export type OpenLeg = {
  ticket: number;
  side: "BUY" | "SELL";
  lot: number;
  entry: number;
  sl: number;
  tp: number;
  current?: number | null;
  floating_pnl: number;
  entry_ts?: number | null;
  signal_bar_ts?: number | null;
};

export type LiveSnapshot = {
  engine: EngineStatus;
  symbol: string;
  magic: number;
  bid?: number | null;
  ask?: number | null;
  session_active: boolean;
  day_key?: string | null;
  magic_trend?: number | null;
  is_bull?: boolean | null;
  leg_dir: number;
  day_high?: number | null;
  day_low?: number | null;
  pending: PendingLevel[];
  gap_levels?: GapLevel[];
  breakout_levels?: BreakoutLevel[];
  open_legs: OpenLeg[];
  today_pnl: number;
  floating_pnl: number;
  tp_count: number;
  sl_count: number;
  step_count: number;
  signals_today: number;
  feed_age_ms?: number | null;
  last_m1_lag_ms?: number | null;
  decision_ms?: number | null;
  order_rtt_ms?: number | null;
  mt5_connected: boolean;
  broker_connected: boolean;
  account_login?: number | null;
  error?: string | null;
  settings: Record<string, unknown>;
  updated_at?: number | null;
};

export type StrategyMode = "trend_break";

export type StrategySettings = {
  strategy_name: string;
  /** Live Magic + arms timeframe (M1 / M15) */
  timeframe: string;
  /** trend_break = colour candle on Magic side → bar break */
  strategy_mode: StrategyMode;
  symbol: string;
  lot: number;
  buy_lot: number;
  sell_lot: number;
  buy_enable: boolean;
  sell_enable: boolean;
  buy_sl_mode: string;
  sell_sl_mode: string;
  buy_sl_manual?: number | null;
  sell_sl_manual?: number | null;
  tp_mode: string;
  profit_target: number;
  daily_profit_target?: number;
  tp_manual_price?: number | null;
  reentry_gap: number;
  max_buy_legs: number;
  max_sell_legs: number;
  session_mode?: "auto" | "manual";
  session_start: string;
  session_end: string;
  off_cancel_pending: boolean;
  off_close_positions: boolean;
  auto_reconnect_mt5: boolean;
  auto_restart_engine: boolean;
  start_on_boot: boolean;
  [key: string]: unknown;
};

export type Candle = {
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
  magic_trend?: number | null;
  is_bull?: boolean | null;
  buy_signal?: boolean;
  sell_signal?: boolean;
  /** Logic1: BUY flattened (STEP DOWN or SELL arm) */
  exit_buy?: boolean;
  /** Logic1: SELL flattened (STEP UP or BUY arm) */
  exit_sell?: boolean;
  /** Profit target hit on BUY leg */
  tp_buy?: boolean;
  /** Profit target hit on SELL leg */
  tp_sell?: boolean;
};
