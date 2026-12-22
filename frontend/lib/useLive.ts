"use client";

import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import type { LiveSnapshot } from "./types";

/** Pre-boot placeholder — never treat as real STOPPED until first status lands. */
const EMPTY: LiveSnapshot = {
  engine: "CONNECTING",
  symbol: "XAUUSD",
  magic: 0,
  session_active: false,
  leg_dir: 0,
  pending: [],
  gap_levels: [],
  breakout_levels: [],
  open_legs: [],
  today_pnl: 0,
  floating_pnl: 0,
  tp_count: 0,
  sl_count: 0,
  step_count: 0,
  signals_today: 0,
  mt5_connected: false,
  broker_connected: false,
  settings: {},
};

function mergeSnap(raw: Record<string, unknown>): LiveSnapshot {
  return { ...EMPTY, ...(raw as LiveSnapshot) };
}

export function useLive() {
  const [snap, setSnap] = useState<LiveSnapshot>(EMPTY);
  const [wsOk, setWsOk] = useState(false);
  const [restOk, setRestOk] = useState(false);
  const [toast, setToast] = useState<string | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const setToastRef = useRef(setToast);
  setToastRef.current = setToast;

  // Stable closer so Toast's auto-dismiss timer is not reset every poll re-render
  const clearToast = useRef(() => {
    setToastRef.current(null);
  }).current;

  useEffect(() => {
    let dead = false;
    let retry: ReturnType<typeof setTimeout> | null = null;
    let poll: ReturnType<typeof setInterval> | null = null;
    // Engine publishes ~20/s; re-rendering the whole dashboard that often makes the
    // chart janky on slower machines. Keep only the newest snapshot, flush ≤5/s.
    let pendingSnap: LiveSnapshot | null = null;
    let flushTimer: ReturnType<typeof setTimeout> | null = null;
    let lastFlush = 0;
    const SNAP_MIN_MS = 200;

    function pushSnap(next: LiveSnapshot) {
      pendingSnap = next;
      if (flushTimer) return;
      const wait = Math.max(0, SNAP_MIN_MS - (Date.now() - lastFlush));
      flushTimer = setTimeout(() => {
        flushTimer = null;
        lastFlush = Date.now();
        if (!dead && pendingSnap) {
          setSnap(pendingSnap);
          pendingSnap = null;
        }
      }, wait);
    }

    async function boot() {
      try {
        const s = (await api.status()) as LiveSnapshot;
        if (!dead) {
          pushSnap(mergeSnap(s as unknown as Record<string, unknown>));
          setRestOk(true);
        }
      } catch {
        if (!dead) setRestOk(false);
      }
    }

    function connect() {
      if (dead) return;
      const ws = new WebSocket(api.wsUrl());
      wsRef.current = ws;
      ws.onopen = () => setWsOk(true);
      ws.onclose = () => {
        setWsOk(false);
        retry = setTimeout(connect, 1500);
      };
      ws.onerror = () => ws.close();
      ws.onmessage = (ev) => {
        try {
          const data = JSON.parse(ev.data);
          if (data?.type === "ping" && data.snapshot) {
            pushSnap(mergeSnap(data.snapshot));
            return;
          }
          if (data?.bid != null || data?.ask != null || data?.engine) {
            pushSnap(mergeSnap(data));
          }
        } catch {
          /* ignore */
        }
      };
    }

    boot();
    connect();
    poll = setInterval(() => {
      if (dead) return;
      api
        .status()
        .then((s) => {
          if (dead) return;
          pushSnap(mergeSnap(s as unknown as Record<string, unknown>));
          setRestOk(true);
        })
        .catch(() => {
          if (!dead) setRestOk(false);
        });
    }, 1000);

    return () => {
      dead = true;
      if (retry) clearTimeout(retry);
      if (poll) clearInterval(poll);
      if (flushTimer) clearTimeout(flushTimer);
      wsRef.current?.close();
    };
  }, []);

  async function control(action: string) {
    try {
      await api.control(action);
      setToast(
        action === "start"
          ? "Algo Started Successfully"
          : action === "stop"
            ? "Algo Stopped"
            : action === "kill"
              ? "Flatten complete"
              : `OK: ${action}`
      );
    } catch (e) {
      setToast(e instanceof Error ? e.message : "Control failed");
    }
  }

  // Market chip: live if WS or REST is feeding
  const connected = wsOk || restOk;

  return { snap, connected, wsOk, restOk, control, toast, setToast, clearToast };
}
