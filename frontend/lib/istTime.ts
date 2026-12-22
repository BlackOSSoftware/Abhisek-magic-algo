/** Display times in MT5 server clock (raw MT5 unix timestamps formatted in UTC). */

export const IST_TZ = "UTC";

function toUnixSec(time: number | { year: number; month: number; day: number }): number {
  if (typeof time === "number") return Math.floor(time);
  // BusinessDay — treat as UTC midnight then format in IST (rare for our M1 chart)
  return Math.floor(Date.UTC(time.year, time.month - 1, time.day) / 1000);
}

function parts(unixSec: number) {
  const dtf = new Intl.DateTimeFormat("en-GB", {
    timeZone: IST_TZ,
    year: "numeric",
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
  const out: Record<string, string> = {};
  for (const p of dtf.formatToParts(new Date(unixSec * 1000))) {
    if (p.type !== "literal") out[p.type] = p.value;
  }
  return out;
}

/** Crosshair / labels: `15 Dec 17:42 MT5` */
export function formatIst(time: number | { year: number; month: number; day: number }): string {
  const p = parts(toUnixSec(time));
  return `${p.day} ${p.month} ${p.hour}:${p.minute} MT5`;
}

/** Axis tick labels for lightweight-charts TickMarkType */
export function formatIstTick(
  time: number | { year: number; month: number; day: number },
  tickMarkType: number
): string {
  const p = parts(toUnixSec(time));
  // TickMarkType: Year=0, Month=1, DayOfMonth=2, Time=3, TimeWithSeconds=4
  switch (tickMarkType) {
    case 0:
      return p.year;
    case 1:
      return `${p.month} ${p.year}`;
    case 2:
      return `${p.day} ${p.month}`;
    case 4:
      return `${p.hour}:${p.minute}:${p.second}`;
    case 3:
    default:
      return `${p.hour}:${p.minute}`;
  }
}

/** Tables: `17:42:00` IST clock */
export function formatIstClock(unixSec: number | null | undefined): string {
  if (unixSec == null || !Number.isFinite(Number(unixSec))) return "—";
  const p = parts(Math.floor(Number(unixSec)));
  return `${p.hour}:${p.minute}:${p.second}`;
}

/** Tables: full `2026-12-15 17:42 IST` */
export function formatIstDateTime(unixSec: number | null | undefined): string {
  if (unixSec == null || !Number.isFinite(Number(unixSec))) return "—";
  const p = parts(Math.floor(Number(unixSec)));
  const monthNum = new Date(Math.floor(Number(unixSec)) * 1000).toLocaleString("en-CA", {
    timeZone: IST_TZ,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  });
  return `${monthNum} ${p.hour}:${p.minute} MT5`;
}
