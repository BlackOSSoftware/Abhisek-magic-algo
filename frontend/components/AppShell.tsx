"use client";

import { useEffect, useState } from "react";
import { Sidebar, MobileBottomNav } from "./Sidebar";
import { HeaderBar } from "./HeaderBar";
import { Toast } from "./Toast";
import { useLive } from "@/lib/useLive";
import { LiveProvider } from "@/lib/LiveContext";

export function AppShell({ children }: { children: React.ReactNode }) {
  const live = useLive();
  const [menuOpen, setMenuOpen] = useState(false);

  useEffect(() => {
    const theme = localStorage.getItem("tm-theme") || "light";
    document.documentElement.classList.toggle("dark", theme === "dark");
  }, []);

  function toggleAlgo() {
    if (live.snap.engine === "RUNNING") {
      if (confirm("Turn Algo OFF? Behaviour follows System Settings.")) {
        live.control("stop");
      }
    } else if (live.snap.engine !== "CONNECTING") {
      live.control("start");
    }
  }

  return (
    <LiveProvider value={live}>
      <div className="h-screen flex overflow-hidden bg-bg">
        <Sidebar open={menuOpen} onClose={() => setMenuOpen(false)} />
        <div className="flex-1 flex flex-col min-w-0">
          <HeaderBar
            snap={live.snap}
            liveOk={live.connected}
            wsOk={live.wsOk}
            onToggle={toggleAlgo}
            onMenu={() => setMenuOpen(true)}
          />
          <main className="flex-1 min-h-0 overflow-auto p-3 sm:p-4 pb-28 md:pb-4 relative">
            {children}
          </main>
        </div>
        <MobileBottomNav />
        <Toast message={live.toast} onClose={live.clearToast} />
      </div>
    </LiveProvider>
  );
}
