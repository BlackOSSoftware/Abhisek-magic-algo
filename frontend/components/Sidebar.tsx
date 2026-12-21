"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  BarChart3,
  ChartCandlestick,
  LayoutDashboard,
  Settings,
  SlidersHorizontal,
  X,
} from "lucide-react";
import clsx from "clsx";

const items = [
  { href: "/", label: "Dashboard", icon: LayoutDashboard },
  { href: "/strategy", label: "Strategy", icon: SlidersHorizontal },
  { href: "/backtest", label: "Backtest", icon: BarChart3 },
  { href: "/system", label: "System Settings", icon: Settings },
];

export function Sidebar({
  open,
  onClose,
}: {
  open?: boolean;
  onClose?: () => void;
}) {
  const path = usePathname();

  return (
    <>
      {/* Mobile overlay */}
      <div
        className={clsx(
          "fixed inset-0 z-40 bg-black/40 transition-opacity md:hidden",
          open ? "opacity-100 pointer-events-auto" : "opacity-0 pointer-events-none"
        )}
        onClick={onClose}
        aria-hidden={!open}
      />

      <aside
        className={clsx(
          "z-50 flex flex-col border-r border-border bg-panel",
          "fixed inset-y-0 left-0 w-64 transition-transform duration-200 md:static md:translate-x-0 md:w-56 md:shrink-0",
          open ? "translate-x-0" : "-translate-x-full md:translate-x-0"
        )}
      >
        <div className="px-4 py-4 border-b border-border flex items-start justify-between gap-2">
          <div>
            <div className="flex items-center gap-2">
              <span className="inline-flex h-8 w-8 items-center justify-center rounded-md bg-accent/15 text-accent">
                <ChartCandlestick size={18} strokeWidth={2} />
              </span>
              <div>
                <div className="text-[10px] uppercase tracking-widest text-muted leading-none">
                  Trend Magic
                </div>
                <div className="text-sm font-semibold mt-0.5">Live Algo</div>
              </div>
            </div>
          </div>
          <button
            type="button"
            className="md:hidden p-1.5 rounded-md text-muted hover:bg-black/5 dark:hover:bg-white/5"
            onClick={onClose}
            aria-label="Close menu"
          >
            <X size={18} />
          </button>
        </div>

        <nav className="p-2 space-y-1 flex-1">
          {items.map(({ href, label, icon: Icon }) => {
            const active = path === href;
            return (
              <Link
                key={href}
                href={href}
                onClick={onClose}
                className={clsx(
                  "flex items-center gap-3 rounded-md px-3 py-2.5 text-sm font-medium transition",
                  active
                    ? "bg-accent/15 text-accent"
                    : "text-muted hover:bg-black/5 hover:text-[var(--text)] dark:hover:bg-white/5"
                )}
              >
                <Icon size={18} strokeWidth={active ? 2.25 : 1.75} />
                <span>{label}</span>
              </Link>
            );
          })}
        </nav>

        <div className="p-3 border-t border-border text-[11px] text-muted">
          Monitor only · orders on engine
        </div>
      </aside>
    </>
  );
}

export function MobileBottomNav() {
  const path = usePathname();
  return (
    <nav className="md:hidden fixed bottom-0 inset-x-0 z-30 border-t border-border bg-panel safe-bottom">
      <div className="grid grid-cols-3 h-14">
        {items.map(({ href, label, icon: Icon }) => {
          const active = path === href;
          return (
            <Link
              key={href}
              href={href}
              className={clsx(
                "flex flex-col items-center justify-center gap-0.5 text-[10px] font-medium",
                active ? "text-accent" : "text-muted"
              )}
            >
              <Icon size={20} strokeWidth={active ? 2.25 : 1.75} />
              <span>{label === "System Settings" ? "System" : label}</span>
            </Link>
          );
        })}
      </div>
    </nav>
  );
}
