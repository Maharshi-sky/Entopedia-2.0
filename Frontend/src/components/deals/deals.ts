import type { BadgeTone } from "@/components/ui/Badge";
import type { Deal, DealType } from "@/data/deals";
import { usdInrRate } from "@/data/fx";

// How deals look, the period windows, and money in US$ or rupees.
export { dealTypes, segments, type Deal, type DealType, type InvestorProfile, type Segment } from "@/data/deals";

// Every type has a fixed colour and is always shown with its label, never colour alone.
export const typeStyle: Record<DealType, { tone: BadgeTone; color: string }> = {
  Funding: { tone: "green", color: "#004736" },
  Acquisition: { tone: "amber", color: "#d97706" },
  Investment: { tone: "indigo", color: "#4f46e5" },
  IPO: { tone: "purple", color: "#9333ea" },
};

export const periods = ["30D", "90D", "YTD", "1Y", "All"] as const;
export type Period = (typeof periods)[number];

export const currencies = ["USD", "INR"] as const;
export type Currency = (typeof currencies)[number];

const DAY = 86_400_000;
const toTime = (date: string) => Date.parse(`${date}T00:00:00Z`);

/** Today as YYYY-MM-DD (UTC). */
export const todayIso = () => new Date().toISOString().slice(0, 10);

/** The selected window, up to and including `asOf` (YYYY-MM-DD). */
export function windows(period: Period, asOf: string = todayIso()) {
  const end = toTime(asOf) + DAY;
  const start =
    period === "All"
      ? 0
      : period === "YTD"
        ? toTime(`${asOf.slice(0, 4)}-01-01`)
        : period === "1Y"
          ? end - 365 * DAY
          : end - Number(period.replace("D", "")) * DAY;
  return { current: { start, end } };
}

export function inWindow(deal: Deal, w: { start: number; end: number }) {
  const t = toTime(deal.date);
  return t >= w.start && t < w.end;
}

/**
 * A deal's amount in US$ millions or rupees crore. A deal reported in the other currency is converted with
 * the yearly average USD/INR rate of the year it was announced (src/data/fx.ts). null = undisclosed.
 */
export function amountIn(deal: Deal, currency: Currency): number | null {
  const rate = usdInrRate(Number(deal.date.slice(0, 4)));
  if (currency === "USD") {
    if (deal.amount !== null) return deal.amount;
    return deal.amountInr != null ? (deal.amountInr * 10) / rate : null;
  }
  if (deal.amountInr != null) return deal.amountInr;
  return deal.amount !== null ? (deal.amount * rate) / 10 : null;
}

/** Only deals that happened or are agreed count towards totals; planned, delayed and cancelled ones don't. */
export const counted = (deal: Deal) => !deal.status || deal.status === "completed" || deal.status === "announced";

export const disclosed = (list: Deal[], currency: Currency = "USD") =>
  list.reduce((sum, d) => sum + (counted(d) ? (amountIn(d, currency) ?? 0) : 0), 0);

export const statusLabel: Record<string, string> = {
  completed: "Completed",
  announced: "Announced",
  planned: "Planned",
  delayed: "Delayed",
  cancelled: "Cancelled",
};

/** Indian digit grouping (12,34,567), by hand so server and browser render the same. */
function indianGrouping(n: number) {
  const s = String(Math.round(n));
  if (s.length <= 3) return s;
  const head = s.slice(0, -3).replace(/\B(?=(\d{2})+(?!\d))/g, ",");
  return `${head},${s.slice(-3)}`;
}

/** US$ millions → "$45M" / "$1.2B"; rupees crore → "₹380 Cr" / "₹1,250 Cr". */
export function money(value: number, currency: Currency = "USD") {
  if (currency === "INR") return value < 10 ? `₹${value.toFixed(1)} Cr` : `₹${indianGrouping(value)} Cr`;
  if (value >= 1000) return `$${(value / 1000).toFixed(1)}B`;
  return value < 10 ? `$${value.toFixed(1)}M` : `$${Math.round(value)}M`;
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

// Formatted by hand: toLocaleDateString can differ between the server's Node and
// the browser (e.g. "Sep" vs "Sept"), which breaks hydration.
export function formatDate(date: string) {
  const [year, month, day] = date.split("-").map(Number);
  return `${day} ${MONTHS[month - 1]} ${year}`;
}
