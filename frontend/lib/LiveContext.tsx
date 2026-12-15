"use client";

import { createContext, useContext } from "react";
import type { LiveSnapshot } from "./types";

type LiveCtx = {
  snap: LiveSnapshot;
  connected: boolean;
  wsOk?: boolean;
  restOk?: boolean;
  control: (action: string) => Promise<void>;
  toast: string | null;
  setToast: (m: string | null) => void;
  clearToast?: () => void;
};

const Ctx = createContext<LiveCtx | null>(null);

export function LiveProvider({
  value,
  children,
}: {
  value: LiveCtx;
  children: React.ReactNode;
}) {
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useLiveContext() {
  const v = useContext(Ctx);
  if (!v) throw new Error("LiveProvider missing");
  return v;
}
