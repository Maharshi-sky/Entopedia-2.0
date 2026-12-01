"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { ArrowUpRight, Check, Copy, ExternalLink, Loader2, Pencil, Plus, RefreshCw, ThumbsDown, X } from "lucide-react";
import { Badge } from "@/components/ui/Badge";
import { Card } from "@/components/ui/Card";
import { SegmentedControl } from "@/components/ui/SegmentedControl";
import { downloadCsv, toCsv } from "@/lib/csv";
import { getMe } from "@/lib/profile-actions";
import { dismissDeal, getDealsPanel, showLatestDeals, startDealsRefresh, type DealsRun, type DealsStats } from "@/lib/deals-actions";
import { FX_SOURCE } from "@/data/fx";
import { DealEditor } from "./DealEditor";
import {
  amountIn,
  counted,
  currencies,
  dealTypes,
  disclosed,
  formatDate,
  inWindow,
  money,
  periods,
  statusLabel,
  typeStyle,
  windows,
  type Currency,
  type Deal,
  type Period,
} from "./deals";

// Deal cards shown per tab before "See all".
const VISIBLE = 6;
const TOP_PARTIES = 5;
const POLL_MS = 5000;

const periodLabel: Record<Period, string> = {
  "30D": "last 30 days",
  "90D": "last 90 days",
  YTD: "year to date",
  "1Y": "last 12 months",
  All: "whole record",
};

const tabs = ["All", ...dealTypes] as const;
type Tab = (typeof tabs)[number];

const tabLabel: Record<Tab, string> = {
  All: "All deals",
  Funding: "Funding rounds",
  Acquisition: "Acquisitions",
  Investment: "Investments",
  IPO: "IPOs",
};

/** A buyer or investor, built from the deals they appear in. */
type Party = { name: string; initials: string; kind: string };

// Acquirers and investors both count as deal activity; an IPO has no counterparty.
const involved = (list: Deal[], name: string) => list.filter((d) => d.investors.includes(name));

function initialsOf(name: string) {
  const words = name.replace(/[^\p{L}\p{N} ]/gu, " ").split(/\s+/).filter(Boolean);
  return (words.length > 1 ? words.slice(0, 3).map((w) => w[0]) : [name.slice(0, 2)]).join("").toUpperCase();
}

function partiesOf(deals: Deal[]): Party[] {
  const roles = new Map<string, Set<string>>();
  for (const d of deals) {
    for (const name of d.investors) {
      const set = roles.get(name) ?? new Set<string>();
      set.add(d.type === "Acquisition" ? "Acquirer" : "Investor");
      roles.set(name, set);
    }
  }
  return [...roles].map(([name, set]) => ({
    name,
    initials: initialsOf(name),
    kind: set.size > 1 ? "Acquirer & investor" : [...set][0],
  }));
}

function countOf<T>(items: T[]) {
  const counts = new Map<T, number>();
  for (const item of items) counts.set(item, (counts.get(item) ?? 0) + 1);
  return [...counts].sort((a, b) => b[1] - a[1]);
}

function amountText(deal: Deal, cur: Currency) {
  const v = amountIn(deal, cur);
  return v === null ? "Undisclosed" : money(v, cur);
}

function listInsight(tab: Tab, items: Deal[], period: Period, cur: Currency) {
  const noun = tabLabel[tab].toLowerCase();
  if (items.length === 0) return `No ${noun} in the ${periodLabel[period]}.`;
  const value = disclosed(items, cur);
  const real = items.filter(counted);
  const largest = real.slice().sort((a, b) => (amountIn(b, cur) ?? 0) - (amountIn(a, cur) ?? 0))[0];
  const largestValue = largest ? amountIn(largest, cur) : null;
  const undisclosed = real.filter((d) => amountIn(d, cur) === null).length;
  const notCounted = items.length - real.length;
  const head =
    value === 0
      ? `${items.length} ${noun} in the ${periodLabel[period]}, all with undisclosed value.`
      : `${items.length} ${noun} worth ${money(value, cur)} in the ${periodLabel[period]}.`;
  const tail = [
    value > 0 && largestValue && `Largest: ${largest.company} at ${money(largestValue, cur)}.`,
    undisclosed > 0 && value > 0 && `${undisclosed} undisclosed.`,
    notCounted > 0 && `${notCounted} planned, delayed or cancelled not counted.`,
  ]
    .filter(Boolean)
    .join(" ");
  return tail ? `${head} ${tail}` : head;
}

function runSummary(run: DealsRun) {
  const when = new Date(run.finished_at ?? run.started_at).toLocaleString("en-GB", {
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
  if (run.status === "running") {
    return run.found == null
      ? "Searching Google News…"
      : `Found ${run.found} headlines. AI has read ${run.checked ?? 0} new ones: ${run.deals_new ?? 0} new deals so far…`;
  }
  if (run.status === "failed") return `Last refresh ${when} failed: ${run.error ?? "unknown error"}`;
  return `Last refresh ${when}: ${run.found ?? 0} headlines found, ${run.checked ?? 0} new ones read by AI, ${run.deals_new ?? 0} new deals, ${run.deals_updated ?? 0} more sources for known deals.`;
}

/** Admin-only: search Google News for new deals and let the AI read the new headlines. */
function DealsRefresh({ onAdd }: { onAdd: () => void }) {
  const router = useRouter();
  const [run, setRun] = useState<DealsRun | null>(null);
  const [stats, setStats] = useState<DealsStats | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [years, setYears] = useState(2);
  const [starting, setStarting] = useState(false);
  const watching = useRef<number | null>(null);

  const load = useCallback(async () => {
    const state = await getDealsPanel();
    if (!state.ok) {
      setError(state.error);
      return null;
    }
    setError(null);
    setRun(state.run);
    setStats(state.stats);
    return state.run;
  }, []);

  // Poll only while a refresh runs; when it ends, reload the page data so the new deals show.
  useEffect(() => {
    let cancelled = false;
    async function tick() {
      const latest = await load();
      if (cancelled) return;
      if (latest?.status === "running") {
        watching.current = latest.id;
        window.setTimeout(tick, POLL_MS);
      } else if (latest && watching.current === latest.id) {
        watching.current = null;
        await showLatestDeals();
        router.refresh();
      }
    }
    tick();
    return () => {
      cancelled = true;
    };
  }, [load, router, run?.id, run?.status]);

  async function refresh() {
    setStarting(true);
    const res = await startDealsRefresh(years);
    setStarting(false);
    if (!res.ok) {
      setError(res.error);
      return;
    }
    setError(null);
    setRun(res.run);
  }

  const running = run?.status === "running";
  return (
    <Card className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
      <div className="min-w-0 text-sm text-gray-600">
        {stats && (
          <p className="font-medium text-ink">
            {stats.listed} deals listed · {stats.headlines_read} headlines read by AI · {stats.dismissed} marked not relevant
          </p>
        )}
        {run && <p className="mt-0.5">{runSummary(run)}</p>}
        {run?.note && <p className="mt-0.5 text-amber-700">{run.note}</p>}
        {!run && !error && <p className="mt-0.5">Deals come from Google News; the AI reads each headline. Refreshes daily at 6:30.</p>}
        {error && <p className="mt-0.5 text-red-600">{error}</p>}
      </div>
      <div className="flex shrink-0 flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={onAdd}
          className="flex items-center gap-1.5 rounded-lg border border-line bg-white px-3 py-2 text-sm font-semibold text-ink transition-colors hover:bg-gray-50"
        >
          <Plus className="size-4" /> Add deal
        </button>
        <select
          value={years}
          onChange={(e) => setYears(Number(e.target.value))}
          disabled={running}
          aria-label="Search the last"
          className="cursor-pointer rounded-lg border border-line bg-white px-3 py-2 text-sm text-ink outline-none focus:border-brand"
        >
          <option value={1}>Last 1 year</option>
          <option value={2}>Last 2 years</option>
          <option value={3}>Last 3 years</option>
        </select>
        <button
          type="button"
          onClick={refresh}
          disabled={running || starting}
          className="flex items-center gap-2 rounded-lg bg-brand px-4 py-2 text-sm font-semibold text-white transition-colors hover:bg-brand/90 disabled:opacity-60"
        >
          {running || starting ? <Loader2 className="size-4 animate-spin" /> : <RefreshCw className="size-4" />}
          {running ? "Refreshing…" : "Refresh deals"}
        </button>
      </div>
    </Card>
  );
}

function PartyDrawer({
  party,
  deals,
  cur,
  onClose,
}: {
  party: Party;
  deals: Deal[];
  cur: Currency;
  onClose: () => void;
}) {
  const { name } = party;
  const portfolio = involved(deals, name);
  const focus = countOf(portfolio.map((d) => d.segment))[0]?.[0];
  const stages = [...new Set(portfolio.map((d) => d.stage).filter((s) => s && s !== "—"))].join(", ");
  const coInvestors = countOf(portfolio.flatMap((d) => d.investors.filter((i) => i !== name)));

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  return (
    <div className="fixed inset-0 z-50 flex justify-end">
      <div aria-hidden onClick={onClose} className="chart-fade absolute inset-0 bg-black/30" />
      <aside
        role="dialog"
        aria-modal="true"
        aria-label={`${party.name} profile`}
        className="drawer-in relative flex h-full w-full flex-col overflow-y-auto bg-white shadow-2xl sm:max-w-md"
      >
        <div className="flex items-start justify-between gap-3 border-b border-line px-5 py-4">
          <div className="flex items-center gap-3">
            <span className="grid size-11 place-items-center rounded-lg bg-brand-soft text-[0.8125rem] font-bold text-brand">
              {party.initials}
            </span>
            <div>
              <h2 className="text-lg font-semibold text-ink">{party.name}</h2>
              <p className="text-xs text-gray-500">{party.kind}</p>
            </div>
          </div>
          <button
            type="button"
            aria-label="Close profile"
            onClick={onClose}
            className="grid size-9 place-items-center rounded-lg text-gray-400 transition-colors hover:bg-gray-100 hover:text-ink"
          >
            <X className="size-4" />
          </button>
        </div>

        <div className="px-5 py-4">
          <p className="text-[0.9375rem] text-ink">
            {`${party.name} was in ${portfolio.length} tracked ${portfolio.length === 1 ? "deal" : "deals"}${focus ? `, mostly in ${focus}` : ""}.`}
          </p>

          <dl className="mt-4 grid grid-cols-2 gap-2">
            {[
              ["Deals", String(portfolio.length)],
              ["Disclosed value", disclosed(portfolio, cur) ? money(disclosed(portfolio, cur), cur) : "—"],
              ["Focus", focus ?? "—"],
              ["Stages", stages || "—"],
            ].map(([k, v]) => (
              <div key={k} className="rounded-lg border border-line bg-[#fafbfa] px-3 py-2.5">
                <dt className="text-[0.75rem] font-semibold tracking-wider text-gray-500 uppercase">{k}</dt>
                <dd className="mt-0.5 truncate text-[0.9375rem] font-semibold text-ink tabular-nums" title={v}>
                  {v}
                </dd>
              </div>
            ))}
          </dl>

          {portfolio.length > 0 && (
            <>
              <h3 className="mt-6 text-[0.8125rem] font-semibold tracking-wider text-gray-500 uppercase">Deals</h3>
              <ol className="mt-2">
                {portfolio.map((d, i) => (
                  <li key={d.id} className="relative flex gap-3 pb-4 last:pb-0">
                    {i < portfolio.length - 1 && (
                      <span aria-hidden className="absolute top-4 bottom-0 left-[0.3125rem] w-px bg-line" />
                    )}
                    <span
                      aria-hidden
                      className="relative mt-1.5 size-2.5 shrink-0 rounded-full"
                      style={{ backgroundColor: typeStyle[d.type].color }}
                    />
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-[0.8125rem] text-gray-500 tabular-nums">{formatDate(d.date)}</span>
                        <Badge tone={typeStyle[d.type].tone} size="sm">{d.type}</Badge>
                      </div>
                      <p className="mt-0.5 text-[0.9375rem] text-ink">{d.headline}</p>
                      <p className="text-[0.8125rem] text-gray-500">
                        Source:{" "}
                        {d.url ? (
                          <a href={d.url} target="_blank" rel="noopener noreferrer" className="hover:text-brand hover:underline">
                            {d.source}
                          </a>
                        ) : (
                          d.source
                        )}
                      </p>
                    </div>
                    <span className="shrink-0 text-[0.875rem] font-semibold text-ink tabular-nums">{amountText(d, cur)}</span>
                  </li>
                ))}
              </ol>
            </>
          )}

          {coInvestors.length > 0 && (
            <>
              <h3 className="mt-6 text-[0.8125rem] font-semibold tracking-wider text-gray-500 uppercase">Alongside</h3>
              <div className="mt-2 flex flex-wrap gap-1.5">
                {coInvestors.map(([n, c]) => (
                  <span key={n} className="rounded-md border border-line bg-[#f5f6f5] px-2 py-1 text-[0.8125rem] text-ink">
                    {n} <span className="text-gray-500 tabular-nums">×{c}</span>
                  </span>
                ))}
              </div>
            </>
          )}
        </div>
      </aside>
    </div>
  );
}

function PartyCard({
  party,
  view,
  cur,
  active,
  onOpen,
}: {
  party: Party;
  view: Deal[];
  cur: Currency;
  active: boolean;
  onOpen: () => void;
}) {
  const own = involved(view, party.name);
  const focus = countOf(own.map((d) => d.segment))[0]?.[0];
  const value = disclosed(own, cur);

  return (
    <Card className={`flex flex-col ${active ? "ring-2 ring-brand" : ""}`}>
      <div className="flex items-center gap-3">
        <span className="grid size-10 shrink-0 place-items-center rounded-lg bg-brand-soft text-[0.8125rem] font-bold text-brand">
          {party.initials}
        </span>
        <div className="min-w-0">
          <p className="truncate text-[0.9375rem] font-semibold text-ink" title={party.name}>{party.name}</p>
          <p className="truncate text-[0.8125rem] text-gray-500">{party.kind}</p>
        </div>
      </div>

      <dl className="mt-4 grid grid-cols-2 gap-2 border-t border-line pt-3">
        <div>
          <dt className="text-[0.75rem] font-semibold tracking-wider text-gray-500 uppercase">Deals</dt>
          <dd className="font-heading text-lg font-semibold text-ink tabular-nums">{own.length}</dd>
        </div>
        <div>
          <dt className="text-[0.75rem] font-semibold tracking-wider text-gray-500 uppercase">Value</dt>
          <dd className="font-heading text-lg font-semibold text-ink tabular-nums">{value ? money(value, cur) : "—"}</dd>
        </div>
      </dl>
      <p className="mt-1 truncate text-[0.8125rem] text-gray-500">{focus ? `Focus: ${focus}` : "No deals in this period"}</p>

      <button
        type="button"
        aria-pressed={active}
        onClick={onOpen}
        className="mt-3 flex items-center justify-center gap-1 rounded-lg bg-brand-soft px-3 py-2 text-[0.8125rem] font-semibold text-brand transition-colors hover:bg-brand hover:text-white"
      >
        Activities
        <ArrowUpRight className="size-3.5" />
      </button>
    </Card>
  );
}

function DealCard({
  deal,
  index,
  cur,
  onParty,
  onDismiss,
  onEdit,
}: {
  deal: Deal;
  index: number;
  cur: Currency;
  onParty: (name: string) => void;
  onDismiss?: (deal: Deal) => void;
  onEdit?: (deal: Deal) => void;
}) {
  const [copied, setCopied] = useState(false);
  const more = (deal.sources?.length ?? 1) - 1;

  async function copy() {
    const text = `${deal.headline} (${formatDate(deal.date)}; ${amountText(deal, cur).toLowerCase()}). Source: ${deal.source}${deal.url ? ` ${deal.url}` : ""}.`;
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      // Clipboard can be blocked; the button simply doesn't confirm.
    }
  }

  const tags = [
    deal.stage,
    deal.stakePercent ? `${deal.stakePercent}% stake` : null,
    deal.segment,
    deal.region,
  ].filter((t): t is string => !!t && t !== "—");

  return (
    <article
      className="chart-fade flex flex-col rounded-xl border border-line bg-white p-4 transition-colors hover:border-brand/30"
      style={{ animationDelay: `${index * 50}ms` }}
    >
      <div className="flex items-start justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone={typeStyle[deal.type].tone} size="sm">{deal.type}</Badge>
          {deal.status && (
            <span
              className={`rounded px-1.5 py-0.5 text-[0.75rem] font-semibold ${
                deal.status === "completed"
                  ? "bg-emerald-50 text-emerald-700"
                  : counted(deal)
                    ? "bg-sky-50 text-sky-700"
                    : "bg-amber-50 text-amber-800"
              }`}
              title={
                deal.status === "completed" ? "Closed, or the IPO has listed" : counted(deal) ? "Agreed, still to close" : "Not added to totals"
              }
            >
              {statusLabel[deal.status]}
            </span>
          )}
          <span className="text-[0.8125rem] text-gray-500 tabular-nums">{formatDate(deal.date)}</span>
        </div>
        <span
          className={`shrink-0 font-heading font-semibold tabular-nums ${
            amountIn(deal, cur) === null ? "text-[0.875rem] text-gray-500" : counted(deal) ? "text-lg text-ink" : "text-lg text-gray-400 line-through decoration-1"
          }`}
          title={counted(deal) ? undefined : "Not added to totals: the deal is planned, delayed or cancelled"}
        >
          {amountText(deal, cur)}
        </span>
      </div>

      <h3 className="mt-2 text-[0.9375rem] leading-snug font-semibold text-ink">{deal.headline}</h3>

      <div className="mt-2 flex flex-wrap gap-1.5">
        {tags.map((tag) => (
          <span key={tag} className="rounded-md bg-[#f5f6f5] px-2 py-0.5 text-[0.8125rem] text-gray-600">
            {tag}
          </span>
        ))}
      </div>

      {deal.investors.length > 0 && (
        <p className="mt-3 text-[0.8125rem] text-gray-500">
          {deal.type === "Acquisition" ? "Acquirer" : "Investors"}:{" "}
          {deal.investors.map((name, i) => (
            <span key={name}>
              {i > 0 && ", "}
              <button type="button" onClick={() => onParty(name)} className="font-semibold text-brand hover:underline">
                {name}
              </button>
            </span>
          ))}
        </p>
      )}

      {/* Pins the footer to the bottom so cards in a row line up. */}
      <div aria-hidden className="min-h-3 flex-1" />
      <div className="flex items-center justify-between gap-2 border-t border-line pt-3">
        {/* Plain inline link (not flex) so a long outlet name is cut with "…" instead of vanishing. */}
        <span className="min-w-0 truncate text-[0.8125rem] text-gray-500" title={deal.source}>
          Source:{" "}
          {deal.url ? (
            <a href={deal.url} target="_blank" rel="noopener noreferrer" className="font-semibold text-brand hover:underline">
              {deal.source}
              <ExternalLink className="ml-1 inline size-3 align-[-2px]" />
            </a>
          ) : (
            deal.source
          )}
          {more > 0 && <span title={deal.sources?.slice(1).map((s) => s.source).join(", ")}> +{more} more</span>}
        </span>
        <div className="flex shrink-0 gap-1.5">
          {onEdit && (
            <button
              type="button"
              onClick={() => onEdit(deal)}
              title="Edit this deal"
              aria-label="Edit deal"
              className="flex items-center rounded-md border border-line px-2 py-1 text-gray-600 transition-colors hover:bg-gray-50"
            >
              <Pencil className="size-3.5" />
            </button>
          )}
          {onDismiss && (
            <button
              type="button"
              onClick={() => onDismiss(deal)}
              title="Not relevant: remove this deal"
              className="flex items-center gap-1 rounded-md border border-line px-2 py-1 text-[0.8125rem] font-semibold text-gray-600 transition-colors hover:bg-gray-50"
            >
              <ThumbsDown className="size-3.5" />
            </button>
          )}
          <button
            type="button"
            onClick={copy}
            className="flex items-center gap-1.5 rounded-md border border-line px-2.5 py-1 text-[0.8125rem] font-semibold text-ink transition-colors hover:bg-gray-50"
          >
            {copied ? <Check className="size-3.5 text-brand" /> : <Copy className="size-3.5" />}
            {copied ? "Copied" : "Copy"}
          </button>
        </div>
      </div>
    </article>
  );
}

function DealBrowser({
  view,
  period,
  cur,
  onParty,
  onDismiss,
  onEdit,
}: {
  view: Deal[];
  period: Period;
  cur: Currency;
  onParty: (name: string) => void;
  onDismiss?: (deal: Deal) => void;
  onEdit?: (deal: Deal) => void;
}) {
  const [tab, setTab] = useState<Tab>("All");
  const [expanded, setExpanded] = useState(false);
  const items = tab === "All" ? view : view.filter((d) => d.type === tab);
  const shown = expanded ? items : items.slice(0, VISIBLE);

  function choose(next: Tab) {
    setTab(next);
    setExpanded(false);
  }

  return (
    <section className="space-y-3">
      <div>
        <h2 className="text-lg font-semibold text-ink">Deals</h2>
        <p className="mt-0.5 text-xs text-gray-600">{listInsight(tab, items, period, cur)}</p>
      </div>

      <div
        role="tablist"
        aria-label="Deal type"
        className="scrollbar-none flex w-fit max-w-full gap-1 overflow-x-auto rounded-xl border border-line bg-white p-1.5"
      >
        {tabs.map((t) => {
          const count = t === "All" ? view.length : view.filter((d) => d.type === t).length;
          const active = t === tab;
          return (
            <button
              key={t}
              type="button"
              role="tab"
              aria-selected={active}
              onClick={() => choose(t)}
              className={`flex shrink-0 items-center gap-2 rounded-lg px-3.5 py-2 text-[0.9375rem] transition-colors ${
                active ? "bg-brand font-semibold text-white" : "text-gray-600 hover:text-ink"
              }`}
            >
              {t !== "All" && (
                <span aria-hidden className="size-2 rounded-sm" style={{ backgroundColor: active ? "#fff" : typeStyle[t].color }} />
              )}
              {tabLabel[t]}
              <span className={`rounded-md px-1.5 text-[0.8125rem] tabular-nums ${active ? "bg-white/20" : "bg-[#f1f3f2] text-gray-600"}`}>
                {count}
              </span>
            </button>
          );
        })}
      </div>

      {items.length === 0 ? (
        <p className="rounded-xl border border-dashed border-line bg-white py-12 text-center text-[0.9375rem] text-gray-500">
          No {tabLabel[tab].toLowerCase()} in the {periodLabel[period]}. Try a longer period.
        </p>
      ) : (
        <div key={`${tab}-${period}`} className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
          {shown.map((d, i) => (
            <DealCard key={d.id} deal={d} index={i} cur={cur} onParty={onParty} onDismiss={onDismiss} onEdit={onEdit} />
          ))}
        </div>
      )}

      {items.length > VISIBLE && (
        <div className="flex justify-center">
          <button
            type="button"
            onClick={() => setExpanded((v) => !v)}
            className="rounded-lg border border-line bg-white px-4 py-2 text-[0.875rem] font-semibold text-brand transition-colors hover:bg-gray-50"
          >
            {expanded ? "Show less" : `See all ${items.length}`}
          </button>
        </div>
      )}
    </section>
  );
}

function Timeline({ items, cur }: { items: Deal[]; cur: Currency }) {
  return (
    <Card>
      <h2 className="text-[1.0625rem] font-semibold text-ink">Deal timeline</h2>
      <p className="mt-1 text-xs text-gray-600">
        {items.length ? `${items.length} dated events, newest first.` : "No deals in this view."}
      </p>
      {items.length > 0 && (
        <ol className="mt-4 max-h-[28rem] overflow-y-auto pr-1">
          {items.map((d, i) => {
            const v = amountIn(d, cur);
            return (
              <li key={d.id} className="relative flex gap-3 pb-4 last:pb-0">
                {/* Connector line down to the next event. */}
                {i < items.length - 1 && (
                  <span aria-hidden className="absolute top-4 bottom-0 left-[0.3125rem] w-px bg-line" />
                )}
                <span
                  aria-hidden
                  className="relative mt-1.5 size-2.5 shrink-0 rounded-full"
                  style={{ backgroundColor: typeStyle[d.type].color }}
                />
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-[0.8125rem] font-semibold text-gray-500 tabular-nums">{formatDate(d.date)}</span>
                    <Badge tone={typeStyle[d.type].tone} size="sm">{d.type}</Badge>
                  </div>
                  <p className="mt-0.5 text-[0.9375rem] text-ink">{d.headline}</p>
                </div>
                <span className="shrink-0 text-[0.875rem] font-semibold text-ink tabular-nums">{v === null ? "—" : money(v, cur)}</span>
              </li>
            );
          })}
        </ol>
      )}
    </Card>
  );
}

export function DealsOverview({ deals, asOf, apiConnected }: { deals: Deal[]; asOf: string; apiConnected: boolean }) {
  const router = useRouter();
  // undefined = closed, null = adding a new deal, a deal = editing it
  const [editing, setEditing] = useState<Deal | null | undefined>(undefined);
  // API deals carry their sources; the samples in src/data/deals.ts don't.
  const live = deals.some((d) => d.sources);
  const [period, setPeriod] = useState<Period>("1Y");
  const [cur, setCur] = useState<Currency>("INR");
  const [selected, setSelected] = useState<string | null>(null);
  const [allParties, setAllParties] = useState(false);
  const [isAdmin, setIsAdmin] = useState(false);
  const [hidden, setHidden] = useState<Set<string>>(new Set());
  const [dismissError, setDismissError] = useState<string | null>(null);

  useEffect(() => {
    let current = true;
    getMe().then((me) => {
      if (current) setIsAdmin(me?.role === "admin");
    });
    return () => {
      current = false;
    };
  }, []);

  const shownDeals = deals.filter((d) => !hidden.has(d.id));
  const view = shownDeals.filter((d) => inWindow(d, windows(period, asOf).current));
  const parties = partiesOf(shownDeals);
  const selectedParty = parties.find((p) => p.name === selected);

  const ranked = parties
    .map((p) => ({ ...p, count: involved(view, p.name).length }))
    .filter((p) => p.count > 0)
    .sort((a, b) => b.count - a.count || a.name.localeCompare(b.name));
  const partiesShown = allParties ? ranked : ranked.slice(0, TOP_PARTIES);
  const leaders = ranked.filter((i) => i.count === ranked[0]?.count);
  const partyInsight =
    leaders.length === 0
      ? `No buyer or investor in a tracked deal in the ${periodLabel[period]}.`
      : `${leaders.slice(0, 3).map((l) => l.name).join(", ")}${leaders.length > 3 ? ` and ${leaders.length - 3} more` : ""} ${
          leaders.length === 1 ? "led" : "led jointly"
        } in the ${periodLabel[period]} with ${leaders[0].count} ${leaders[0].count === 1 ? "deal" : "deals"}${
          leaders.length > 1 ? " each" : ""
        }.`;

  async function dismiss(deal: Deal) {
    if (!window.confirm(`Remove "${deal.headline}" as not relevant?`)) return;
    setHidden((prev) => new Set(prev).add(deal.id));
    const res = await dismissDeal(deal.id);
    if (!res.ok) {
      setDismissError(res.error);
      setHidden((prev) => {
        const next = new Set(prev);
        next.delete(deal.id);
        return next;
      });
    }
  }

  function exportCsv() {
    const unit = cur === "USD" ? "Amount (US$ M)" : "Amount (₹ Cr)";
    downloadCsv(
      `deals-${period.toLowerCase()}.csv`,
      toCsv([
        ["Date", "Type", "Company", "Headline", unit, "Stake %", "Stage", "Segment", "Acquirer / investors", "Region", "Source", "Link"],
        ...view.map((d) => [
          d.date, d.type, d.company, d.headline, amountIn(d, cur)?.toFixed(2) ?? "Undisclosed", d.stakePercent ?? "",
          d.stage, d.segment, d.investors.join("; "), d.region, d.source, d.url ?? "",
        ]),
      ]),
    );
  }

  return (
    <>
      {isAdmin && <DealsRefresh onAdd={() => setEditing(null)} />}

      {!live && deals.length > 0 && (
        <p className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
          {apiConnected
            ? "Sample deals: the deals API answered with an error, so these are made-up examples, not real deals. The real deals are safe; reload in a few minutes or check the backend log."
            : "Sample deals: the deals API is not connected, so these are made-up examples, not real deals."}
        </p>
      )}
      {dismissError && <p className="text-sm text-red-600">{dismissError}</p>}

      <div className="flex flex-wrap items-center justify-between gap-3">
        <SegmentedControl
          options={[...periods]}
          label="Period"
          value={period}
          onChange={(v) => setPeriod(v as Period)}
        />
        <button
          type="button"
          onClick={exportCsv}
          disabled={view.length === 0}
          className="rounded-lg border border-line bg-white px-3 py-2 text-xs font-semibold text-ink transition-colors hover:bg-gray-50 disabled:opacity-50"
        >
          Export CSV
        </button>
      </div>

      {deals.length === 0 ? (
        <Card>
          <p className="text-sm text-gray-600">
            No deals yet.{" "}
            {isAdmin
              ? "Use Refresh deals to search Google News; the AI reads each headline and keeps the deals in scope."
              : "They appear after the next refresh (daily)."}
          </p>
        </Card>
      ) : (
        <>
          <section className="space-y-3">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <h2 className="text-lg font-semibold text-ink">Most active buyers &amp; investors</h2>
                <p className="mt-0.5 text-xs text-gray-600">{partyInsight}</p>
              </div>
              <div className="flex shrink-0 items-center gap-2">
                <div
                  role="radiogroup"
                  aria-label="Currency"
                  title={`Converted with yearly average USD/INR rates (${FX_SOURCE})`}
                  className="inline-flex rounded-lg border border-line bg-white p-0.5"
                >
                  {currencies.map((c) => (
                    <button
                      key={c}
                      type="button"
                      role="radio"
                      aria-checked={cur === c}
                      onClick={() => setCur(c)}
                      className={`rounded-md px-2.5 py-1.5 text-xs font-semibold transition-colors ${
                        cur === c ? "bg-brand text-white" : "text-gray-600 hover:text-ink"
                      }`}
                    >
                      {c === "USD" ? "$ USD" : "₹ INR"}
                    </button>
                  ))}
                </div>
                {ranked.length > TOP_PARTIES && (
                  <button
                    type="button"
                    onClick={() => setAllParties((v) => !v)}
                    className="rounded-lg bg-brand px-3 py-2 text-xs font-semibold text-white transition-colors hover:bg-brand/90"
                  >
                    {allParties ? "Show top 5" : "View all"}
                  </button>
                )}
              </div>
            </div>

            {partiesShown.length > 0 && (
              <div className="grid grid-cols-1 gap-3 min-[420px]:grid-cols-2 md:grid-cols-3 xl:grid-cols-5">
                {partiesShown.map((p) => (
                  <PartyCard
                    key={p.name}
                    party={p}
                    view={view}
                    cur={cur}
                    active={selected === p.name}
                    onOpen={() => setSelected(p.name)}
                  />
                ))}
              </div>
            )}
          </section>

          <DealBrowser
            view={view}
            period={period}
            cur={cur}
            onParty={setSelected}
            onDismiss={isAdmin && live ? (d) => void dismiss(d) : undefined}
            onEdit={isAdmin && live ? (d) => setEditing(d) : undefined}
          />

          <Timeline items={view} cur={cur} />

          <p className="text-xs text-gray-500">
            Amounts are shown as reported in US$ or rupees; the other currency uses the yearly average USD/INR rate of
            the deal&apos;s year ({FX_SOURCE}). Deals reported in EUR, GBP, CHF, CNY, CAD, AUD, BRL or JPY are shown in US$ at
            that year&apos;s average rate.
          </p>
        </>
      )}

      {editing !== undefined && (
        <DealEditor
          key={editing?.id ?? "new"}
          deal={editing}
          onClose={() => setEditing(undefined)}
          onSaved={() => {
            setEditing(undefined);
            router.refresh();
          }}
        />
      )}

      {selectedParty && (
        <PartyDrawer key={selectedParty.name} party={selectedParty} deals={shownDeals} cur={cur} onClose={() => setSelected(null)} />
      )}
    </>
  );
}
