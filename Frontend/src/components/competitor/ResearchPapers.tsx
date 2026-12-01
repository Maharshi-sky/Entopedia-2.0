"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { ExternalLink, FileText, Loader2, RefreshCw, Search, Unlock } from "lucide-react";
import { Card } from "@/components/ui/Card";
import { getMe } from "@/lib/profile-actions";
import {
  getPapersPanel,
  showLatestPapers,
  startPapersRefresh,
  type PapersRun,
  type PapersStats,
} from "@/lib/papers-actions";
import type { Paper } from "@/data/competitors";

// The AI sorts each paper into one of these (Backend/py/app/papers/review.py THEMES).
const themeDots: Record<string, string> = {
  Resistance: "bg-red-500",
  "New actives": "bg-indigo-500",
  "Natural repellents": "bg-emerald-500",
  "Formulation & devices": "bg-amber-500",
  "Safety & toxicology": "bg-pink-500",
  "Disease & vectors": "bg-sky-500",
};
const dotFor = (theme: string) => themeDots[theme] ?? "bg-gray-400";

type Sort = "newest" | "relevance" | "cited";
const POLL_MS = 5000;
const PAGE_SIZE = 15;

/** Page numbers to show: always the first and last, the current one and its neighbours, gaps as "…". */
function pageList(page: number, count: number): (number | "gap")[] {
  const keep = new Set([1, count, page - 1, page, page + 1].filter((n) => n >= 1 && n <= count));
  const out: (number | "gap")[] = [];
  let prev = 0;
  for (const n of [...keep].sort((a, b) => a - b)) {
    if (n - prev > 1) out.push("gap");
    out.push(n);
    prev = n;
  }
  return out;
}

function Pagination({
  page,
  pageCount,
  first,
  last,
  total,
  onPage,
}: {
  page: number;
  pageCount: number;
  first: number;
  last: number;
  total: number;
  onPage: (n: number) => void;
}) {
  const btn =
    "min-w-9 rounded-lg border px-3 py-1.5 text-sm font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-40";
  return (
    <nav aria-label="Papers pages" className="flex flex-col items-center gap-3 sm:flex-row sm:justify-between">
      <p className="text-sm text-gray-500">
        Showing {first}–{last} of {total} papers
      </p>
      {pageCount > 1 && (
        <div className="flex flex-wrap items-center justify-center gap-1.5">
          <button
            type="button"
            onClick={() => onPage(page - 1)}
            disabled={page === 1}
            className={`${btn} border-line bg-white text-ink hover:border-brand hover:text-brand`}
          >
            Previous
          </button>
          {pageList(page, pageCount).map((n, i) =>
            n === "gap" ? (
              <span key={`gap-${i}`} className="px-1 text-gray-400">
                …
              </span>
            ) : (
              <button
                key={n}
                type="button"
                onClick={() => onPage(n)}
                aria-current={n === page ? "page" : undefined}
                className={`${btn} ${
                  n === page
                    ? "border-brand bg-brand text-white"
                    : "border-line bg-white text-ink hover:border-brand hover:text-brand"
                }`}
              >
                {n}
              </button>
            )
          )}
          <button
            type="button"
            onClick={() => onPage(page + 1)}
            disabled={page === pageCount}
            className={`${btn} border-line bg-white text-ink hover:border-brand hover:text-brand`}
          >
            Next
          </button>
        </div>
      )}
    </nav>
  );
}

const selectClass =
  "cursor-pointer rounded-lg border border-line bg-white px-3 py-2 text-sm text-ink outline-none focus:border-brand";

function formatDate(p: Paper) {
  if (!p.publishedDate) return String(p.year || "");
  const d = new Date(p.publishedDate);
  return Number.isNaN(d.getTime())
    ? String(p.year)
    : d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
}

/** The most frequent names in a list field, for the overview. */
function topNames(papers: Paper[], field: "actives" | "pests", n = 6) {
  const counts = new Map<string, { name: string; count: number }>();
  for (const p of papers) {
    for (const raw of new Set((p[field] ?? []).map((x) => x.trim()).filter(Boolean))) {
      const key = raw.toLowerCase();
      const entry = counts.get(key) ?? { name: raw, count: 0 };
      entry.count += 1;
      counts.set(key, entry);
    }
  }
  return [...counts.values()].sort((a, b) => b.count - a.count).slice(0, n);
}

function runSummary(run: PapersRun) {
  const when = new Date(run.finished_at ?? run.started_at).toLocaleString("en-GB", {
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
  const label = run.kind === "review" ? "Background AI review" : "Last refresh";
  if (run.status === "running") {
    if (run.kind === "review") return `AI is reviewing waiting papers: ${run.reviewed ?? 0} done, ${run.kept ?? 0} relevant so far…`;
    return run.found == null
      ? "Searching OpenAlex…"
      : `Found ${run.found} papers, ${run.saved ?? 0} new. AI review: ${run.reviewed ?? 0} done…`;
  }
  if (run.status === "failed") return `${label} ${when} failed: ${run.error ?? "unknown error"}`;
  if (run.kind === "review") return `${label} ${when}: ${run.reviewed ?? 0} reviewed, ${run.kept ?? 0} relevant.`;
  return `${label} ${when}: ${run.found ?? 0} found, ${run.saved ?? 0} new, ${run.reviewed ?? 0} reviewed by AI, ${run.kept ?? 0} relevant.`;
}

/** Admin-only: pull new papers from OpenAlex and have the AI review them. */
function PapersRefresh() {
  const router = useRouter();
  const [run, setRun] = useState<PapersRun | null>(null);
  const [stats, setStats] = useState<PapersStats | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [years, setYears] = useState(3);
  const [starting, setStarting] = useState(false);
  const watching = useRef<number | null>(null);

  const load = useCallback(async () => {
    const state = await getPapersPanel();
    if (!state.ok) {
      setError(state.error);
      return null;
    }
    setError(null);
    setRun(state.run);
    setStats(state.stats);
    return state.run;
  }, []);

  // Poll only while a refresh runs; when it ends, reload the page data so the new papers show.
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
        await showLatestPapers();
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
    const res = await startPapersRefresh(years);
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
            {stats.listed} papers listed · {stats.pending} waiting for AI review{stats.pending > 0 ? " (reviewed automatically in the background)" : ""} · {stats.hidden} hidden as not relevant
          </p>
        )}
        {run && <p className="mt-0.5">{runSummary(run)}</p>}
        {run?.note && <p className="mt-0.5 text-amber-700">{run.note}</p>}
        {!run && !error && <p className="mt-0.5">Papers come from OpenAlex (Elsevier, MDPI, Springer, Wiley and more).</p>}
        {error && <p className="mt-0.5 text-red-600">{error}</p>}
      </div>
      <div className="flex shrink-0 items-center gap-2">
        <select
          value={years}
          onChange={(e) => setYears(Number(e.target.value))}
          disabled={running}
          aria-label="Published in the last"
          className={selectClass}
        >
          <option value={1}>Last 1 year</option>
          <option value={3}>Last 3 years</option>
          <option value={5}>Last 5 years</option>
        </select>
        <button
          type="button"
          onClick={refresh}
          disabled={running || starting}
          className="flex items-center gap-2 rounded-lg bg-brand px-4 py-2 text-sm font-semibold text-white transition-colors hover:bg-brand/90 disabled:opacity-60"
        >
          {running || starting ? <Loader2 className="size-4 animate-spin" /> : <RefreshCw className="size-4" />}
          {running ? "Refreshing…" : "Refresh papers"}
        </button>
      </div>
    </Card>
  );
}

function PaperCard({ paper }: { paper: Paper }) {
  const meta = [paper.journal, paper.publisher].filter((x) => x && x !== "—").join(" · ");
  const tags = [...(paper.actives ?? []), ...(paper.pests ?? [])].slice(0, 6);
  return (
    <Card className="flex flex-col">
      <div className="flex items-start gap-3">
        <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-[#f1f3f2] text-gray-600">
          <FileText className="size-4" strokeWidth={1.75} />
        </span>
        <div className="min-w-0">
          <h2 className="text-[0.9375rem] leading-snug font-semibold text-ink">
            {paper.url ? (
              <a href={paper.url} target="_blank" rel="noopener noreferrer" className="hover:text-brand hover:underline">
                {paper.title}
              </a>
            ) : (
              paper.title
            )}
          </h2>
          <p className="mt-1 flex flex-wrap items-center gap-x-1.5 text-xs text-gray-500">
            <span className={`size-1.5 shrink-0 rounded-full ${dotFor(paper.theme)}`} />
            <span>{paper.theme}</span>
            <span>·</span>
            <span>{meta || "Unknown journal"}</span>
            <span>·</span>
            <span>{formatDate(paper)}</span>
          </p>
        </div>
      </div>

      {paper.summary && <p className="mt-3 text-xs leading-relaxed text-gray-600">{paper.summary}</p>}

      {paper.insight && (
        <div className="mt-3 rounded-lg border border-emerald-200 bg-brand-soft/60 px-3 py-2.5">
          <p className="text-[0.75rem] font-bold tracking-wider text-brand uppercase">Key insight</p>
          <p className="mt-1 text-xs text-ink">{paper.insight}</p>
        </div>
      )}

      {tags.length > 0 && (
        <div className="mt-3 flex flex-wrap gap-1.5">
          {tags.map((t) => (
            <span key={t} className="rounded border border-line bg-[#f5f6f5] px-1.5 py-0.5 text-xs text-gray-700">
              {t}
            </span>
          ))}
        </div>
      )}

      <div className="mt-auto flex flex-wrap items-center justify-between gap-2 pt-3 text-xs text-gray-500">
        <div className="flex flex-wrap items-center gap-2">
          <span className="rounded bg-brand/10 px-1.5 py-0.5 font-semibold text-brand">
            Relevance {paper.confidence}%
          </span>
          {paper.openAccess && (
            <span className="inline-flex items-center gap-1 rounded bg-emerald-50 px-1.5 py-0.5 font-medium text-emerald-700">
              <Unlock className="size-3" /> Open access
            </span>
          )}
          {!!paper.citedBy && <span>Cited {paper.citedBy}×</span>}
        </div>
        {paper.url && (
          <a
            href={paper.url}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1 font-semibold text-brand hover:underline"
          >
            Open paper <ExternalLink className="size-3" />
          </a>
        )}
      </div>
    </Card>
  );
}

export function ResearchPapers({ papers }: { papers?: Paper[] }) {
  const list = useMemo(() => papers ?? [], [papers]);
  const live = list.some((p) => p.id);
  const [query, setQuery] = useState("");
  const [theme, setTheme] = useState<string | null>(null);
  const [publisher, setPublisher] = useState("all");
  const [openOnly, setOpenOnly] = useState(false);
  const [sort, setSort] = useState<Sort>("newest");
  const [page, setPage] = useState(1);
  const [isAdmin, setIsAdmin] = useState(false);
  const listTop = useRef<HTMLDivElement>(null);

  // Any filter, search or sort change starts again at page 1.
  function onFilter<T>(set: (value: T) => void) {
    return (value: T) => {
      set(value);
      setPage(1);
    };
  }

  function goTo(n: number) {
    setPage(n);
    listTop.current?.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  useEffect(() => {
    let current = true;
    getMe().then((me) => {
      if (current) setIsAdmin(me?.role === "admin");
    });
    return () => {
      current = false;
    };
  }, []);

  const themes = useMemo(() => {
    const counts = new Map<string, number>();
    for (const p of list) counts.set(p.theme, (counts.get(p.theme) ?? 0) + 1);
    return [...counts.entries()].sort((a, b) => b[1] - a[1]);
  }, [list]);
  const publishers = useMemo(
    () => [...new Set(list.map((p) => p.publisher).filter((x): x is string => !!x))].sort(),
    [list]
  );
  const actives = useMemo(() => topNames(list, "actives"), [list]);
  const pests = useMemo(() => topNames(list, "pests"), [list]);
  const openCount = list.filter((p) => p.openAccess).length;

  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    const out = list.filter(
      (p) =>
        (!theme || p.theme === theme) &&
        (publisher === "all" || p.publisher === publisher) &&
        (!openOnly || p.openAccess) &&
        (!q ||
          [p.title, p.summary, p.insight, p.journal, ...(p.actives ?? []), ...(p.pests ?? [])]
            .join(" ")
            .toLowerCase()
            .includes(q))
    );
    const dateOf = (p: Paper) => p.publishedDate ?? String(p.year);
    return out.sort((a, b) =>
      sort === "relevance"
        ? b.confidence - a.confidence
        : sort === "cited"
          ? (b.citedBy ?? 0) - (a.citedBy ?? 0)
          : dateOf(b).localeCompare(dateOf(a))
    );
  }, [list, query, theme, publisher, openOnly, sort]);

  const pageCount = Math.max(1, Math.ceil(shown.length / PAGE_SIZE));
  const current = Math.min(page, pageCount);
  const first = (current - 1) * PAGE_SIZE;
  const pageItems = shown.slice(first, first + PAGE_SIZE);

  return (
    <>
      {isAdmin && <PapersRefresh />}

      {!live && list.length > 0 && (
        <p className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
          Sample papers: the papers API is not connected, so these are examples, not live research.
        </p>
      )}

      {list.length === 0 ? (
        <Card>
          <p className="text-sm text-gray-600">
            No research papers yet.{" "}
            {isAdmin
              ? "Use Refresh papers to pull them from OpenAlex; the AI reviews each one and keeps the relevant ones."
              : "An admin can pull them from OpenAlex with Refresh papers."}
          </p>
        </Card>
      ) : (
        <>
          <Card className="flex flex-col gap-4">
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <h2 className="text-[0.9375rem] font-semibold text-ink">Research overview</h2>
              <p className="text-xs text-gray-500">
                {list.length} papers · {publishers.length} publishers · {openCount} open access
              </p>
            </div>
            <div className="flex flex-wrap gap-2">
              {themes.map(([name, count]) => {
                const active = theme === name;
                return (
                  <button
                    key={name}
                    type="button"
                    aria-pressed={active}
                    onClick={() => onFilter(setTheme)(active ? null : name)}
                    className={`inline-flex items-center gap-2 rounded-full border px-3 py-1.5 text-xs transition-colors ${
                      active
                        ? "border-brand bg-brand-soft font-semibold text-brand"
                        : "border-line bg-white text-ink hover:border-brand/40"
                    }`}
                  >
                    <span className={`size-1.5 shrink-0 rounded-full ${dotFor(name)}`} />
                    {name}
                    <span className="text-gray-400">{count}</span>
                  </button>
                );
              })}
            </div>
            {(actives.length > 0 || pests.length > 0) && (
              <div className="grid gap-3 text-xs sm:grid-cols-2">
                {actives.length > 0 && (
                  <p className="text-gray-600">
                    <span className="font-semibold text-ink">Most studied actives: </span>
                    {actives.map((a) => `${a.name} (${a.count})`).join(", ")}
                  </p>
                )}
                {pests.length > 0 && (
                  <p className="text-gray-600">
                    <span className="font-semibold text-ink">Most studied pests: </span>
                    {pests.map((a) => `${a.name} (${a.count})`).join(", ")}
                  </p>
                )}
              </div>
            )}
          </Card>

          <div ref={listTop} className="flex scroll-mt-4 flex-col gap-2 sm:flex-row sm:flex-wrap sm:items-center">
            <label className="relative min-w-0 flex-1 sm:min-w-64">
              <Search className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-gray-400" />
              <input
                type="search"
                value={query}
                onChange={(e) => onFilter(setQuery)(e.target.value)}
                placeholder="Search title, active, pest…"
                aria-label="Search papers"
                className="w-full rounded-lg border border-line bg-white py-2 pr-3 pl-9 text-sm text-ink outline-none placeholder:text-gray-400 focus:border-brand"
              />
            </label>
            {publishers.length > 1 && (
              <select value={publisher} onChange={(e) => onFilter(setPublisher)(e.target.value)} aria-label="Publisher" className={selectClass}>
                <option value="all">All publishers</option>
                {publishers.map((p) => (
                  <option key={p} value={p}>
                    {p}
                  </option>
                ))}
              </select>
            )}
            <select value={sort} onChange={(e) => onFilter(setSort)(e.target.value as Sort)} aria-label="Sort" className={selectClass}>
              <option value="newest">Newest first</option>
              <option value="relevance">Most relevant</option>
              <option value="cited">Most cited</option>
            </select>
            <label className="flex items-center gap-2 text-sm text-gray-600">
              <input type="checkbox" checked={openOnly} onChange={(e) => onFilter(setOpenOnly)(e.target.checked)} className="accent-brand" />
              Open access only
            </label>
          </div>

          {shown.length === 0 ? (
            <Card>
              <p className="text-sm text-gray-600">No papers match these filters.</p>
            </Card>
          ) : (
            <>
              <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
                {pageItems.map((p) => (
                  <PaperCard key={p.id ?? p.title} paper={p} />
                ))}
              </div>
              <Pagination
                page={current}
                pageCount={pageCount}
                first={first + 1}
                last={first + pageItems.length}
                total={shown.length}
                onPage={goTo}
              />
            </>
          )}
        </>
      )}
    </>
  );
}
