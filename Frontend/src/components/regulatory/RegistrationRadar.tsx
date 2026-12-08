"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { Download, ExternalLink, Info, RefreshCw, Search } from "lucide-react";
import { Card } from "@/components/ui/Card";
import { clientApi } from "@/lib/client-api";
import { downloadCsv, toCsv } from "@/lib/csv";

// ── API shapes (GET /regulatory/radar, /regulatory/radar/check) ──────────────

type EventKind = "new" | "renewal" | "cancelled" | "transferred" | "removed";

type Active = { name: string; value: number | null; unit: string; strength: string | null };

type Filing = {
  id: string;
  country: string;
  reg_no: string;
  product: string;
  company: string;
  group: string | null;
  category: string | null;
  format: string | null;
  household: boolean | null;
  actives: Active[];
  other_names: string[];
  url: string | null;
  expires: string | null;
  filed_year: number | null;
  status: "active" | "cancelled";
  event: EventKind;
  event_label: string;
  event_date: string;
  date_basis: string;
  reason: string | null;
  found_at: string;
  baseline: boolean;
};

type SourceDoc = { title: string; url: string; as_of: string | null };
type Country = {
  code: string;
  name: string;
  regulator: string;
  live: boolean;
  reads: string | null;
  note: string;
  url: string;
  documents: SourceDoc[];
  checked_at: string | null;
};

type CountryRun = { status: string; error: string | null; registered: number | null; events: number | null; found: number | null };
type Run = {
  id: number;
  status: "running" | "done" | "partial" | "failed";
  countries: Record<string, CountryRun>;
  error: string | null;
  notified?: number;
  started_at: string;
  finished_at: string | null;
};

type RadarResponse = { countries: Country[]; groups: string[]; since: string; data: Filing[]; run: Run | null };

// ── Presentation ──────────────────────────────────────────────────────────────

const eventStyle: Record<EventKind, string> = {
  new: "bg-[#d5efe9] text-[#0F766E]",
  renewal: "bg-sky-50 text-sky-700",
  cancelled: "bg-red-50 text-red-700",
  transferred: "bg-amber-50 text-amber-700",
  removed: "bg-red-50 text-red-700",
};

type EventFilter = "all" | "new" | "renewal" | "ended";
const eventFilters: { key: EventFilter; label: string; kinds: EventKind[] }[] = [
  { key: "all", label: "All events", kinds: ["new", "renewal", "cancelled", "transferred", "removed"] },
  { key: "new", label: "New", kinds: ["new"] },
  { key: "renewal", label: "Renewals", kinds: ["renewal"] },
  { key: "ended", label: "Cancelled / transferred", kinds: ["cancelled", "transferred", "removed"] },
];

const periods = [
  { key: "90d", label: "90D", days: 90 },
  { key: "6m", label: "6M", days: 183 },
  { key: "1y", label: "1Y", days: 365 },
  { key: "3y", label: "3Y", days: 3 * 365 + 1 },
] as const;
type Period = (typeof periods)[number]["key"];

const PAGE = 60;

function day(iso: string | null | undefined) {
  if (!iso) return "—";
  const d = new Date(iso.length === 10 ? `${iso}T00:00:00` : iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
}

function month(iso: string) {
  const d = new Date(`${iso.slice(0, 7)}-01T00:00:00`);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleDateString("en-GB", { month: "short", year: "numeric" });
}

const estimated = (f: Filing) => f.date_basis.startsWith("estimated");
const when = (f: Filing) => (estimated(f) ? `≈ ${month(f.event_date)}` : day(f.event_date));

function daysAgo(n: number) {
  const d = new Date();
  d.setDate(d.getDate() - n);
  return d.toISOString().slice(0, 10);
}

/** Found by comparing two checks (not on the first check of that register), in the last two weeks. */
function isFresh(f: Filing) {
  return !f.baseline && Date.now() - new Date(f.found_at).getTime() < 14 * 86400_000;
}

const activesText = (f: Filing) => f.actives.map((a) => `${a.name}${a.strength ? ` ${a.strength}` : ""}`).join(" + ");

// ── Component ─────────────────────────────────────────────────────────────────

export function RegistrationRadar() {
  const [data, setData] = useState<RadarResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [run, setRun] = useState<Run | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [query, setQuery] = useState("");
  const [period, setPeriod] = useState<Period>("1y");
  const [competitorsOnly, setCompetitorsOnly] = useState(true);
  const [group, setGroup] = useState<string | null>(null);
  const [country, setCountry] = useState<string | null>(null);
  const [events, setEvents] = useState<EventFilter>("all");
  const [shownRows, setShownRows] = useState(PAGE);

  const [version, setVersion] = useState(0); // bump to reload
  const reload = useCallback(() => setVersion((v) => v + 1), []);

  useEffect(() => {
    let alive = true;
    clientApi<RadarResponse>("/regulatory/radar")
      .then((res) => {
        if (!alive) return;
        setData(res);
        setRun(res.run);
        setError(null);
      })
      .catch((err) => alive && setError(err instanceof Error ? err.message : "Could not load Registration Radar"));
    return () => {
      alive = false;
    };
  }, [version]);

  // While a check runs, follow it and reload when it ends.
  useEffect(() => {
    if (run?.status !== "running") return;
    const timer = setInterval(async () => {
      try {
        const { run: latest } = await clientApi<{ run: Run | null }>("/regulatory/radar/check");
        setRun(latest);
        if (latest && latest.status !== "running") {
          clearInterval(timer);
          reload();
          const found = Object.values(latest.countries).reduce((n, c) => n + (c.events ?? 0), 0);
          setNotice(
            latest.error
              ? `Check finished with problems: ${latest.error}. Those countries show their previous results.`
              : `Check finished: ${found} new or changed filing(s)${latest.notified ? `, ${latest.notified} competitor alert(s) sent` : ""}.`,
          );
        }
      } catch {
        /* keep polling */
      }
    }, 4000);
    return () => clearInterval(timer);
  }, [run?.status, reload]);

  async function startCheck() {
    setNotice(null);
    try {
      setRun(await clientApi<Run>("/regulatory/radar/check", { method: "POST", body: "{}" }));
    } catch (err) {
      const text = err instanceof Error ? err.message : "";
      setNotice(
        text.includes("403") || /permission|role|not allowed/i.test(text)
          ? "Only admins and regulatory specialists can run a check."
          : text.includes("already running")
            ? "A check is already running."
            : "The check could not start. Is the API running?",
      );
    }
  }

  const countries = useMemo(() => data?.countries ?? [], [data]);
  const live = useMemo(() => countries.filter((c) => c.live), [countries]);
  const countryName = useMemo(() => Object.fromEntries(countries.map((c) => [c.code, c])), [countries]);
  const cutoff = daysAgo(periods.find((p) => p.key === period)!.days);

  // Filings in the period (before the other filters): the tiles and competitor cards count these.
  const inPeriod = useMemo(() => (data?.data ?? []).filter((f) => f.event_date >= cutoff), [data, cutoff]);

  const q = query.trim().toLowerCase();
  const kinds = eventFilters.find((e) => e.key === events)!.kinds;
  const shown = useMemo(
    () =>
      inPeriod.filter(
        (f) =>
          (!competitorsOnly || f.group) &&
          (!group || f.group === group) &&
          (!country || f.country === country) &&
          kinds.includes(f.event) &&
          (!q ||
            [f.product, f.company, f.group ?? "", f.reg_no, activesText(f), f.format ?? "", ...f.other_names].some((v) =>
              v.toLowerCase().includes(q),
            )),
      ),
    [inPeriod, competitorsOnly, group, country, kinds, q],
  );

  const tiles = useMemo(() => {
    const scope = competitorsOnly ? inPeriod.filter((f) => f.group) : inPeriod;
    return {
      competitor: inPeriod.filter((f) => f.group).length,
      new: scope.filter((f) => f.event === "new").length,
      renewal: scope.filter((f) => f.event === "renewal").length,
      ended: scope.filter((f) => ["cancelled", "transferred", "removed"].includes(f.event)).length,
    };
  }, [inPeriod, competitorsOnly]);

  const activity = useMemo(() => {
    const byGroup = new Map<string, Filing[]>();
    for (const f of inPeriod) if (f.group) byGroup.set(f.group, [...(byGroup.get(f.group) ?? []), f]);
    return (data?.groups ?? [])
      .map((g) => ({ group: g, filings: byGroup.get(g) ?? [] }))
      .sort((a, b) => b.filings.length - a.filings.length);
  }, [inPeriod, data]);

  const lastChecked = useMemo(
    () => (live.map((c) => c.checked_at).filter(Boolean) as string[]).sort().at(-1) ?? null,
    [live],
  );

  function exportCsv() {
    downloadCsv(
      "registration-radar.csv",
      toCsv([
        ["Date", "Date basis", "Country", "Regulator", "Event", "Competitor", "Company", "Product", "Other names",
         "Registration no.", "Actives", "Format", "Category", "Reason", "Official record"],
        ...shown.map((f) => [
          f.event_date, f.date_basis, countryName[f.country]?.name ?? f.country, countryName[f.country]?.regulator ?? "",
          f.event_label, f.group ?? "", f.company, f.product, f.other_names.join("; "), f.reg_no, activesText(f),
          f.format ?? "", f.category ?? "", f.reason ?? "", f.url ?? "",
        ]),
      ]),
    );
  }

  function resetPage<T>(set: (v: T) => void) {
    return (v: T) => {
      set(v);
      setShownRows(PAGE);
    };
  }

  const running = run?.status === "running";
  const competitorView = competitorsOnly || group;

  return (
    <div className="flex flex-col gap-4">
      <Card>
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="max-w-2xl">
            <h2 className="text-lg font-semibold text-ink">Registration Radar</h2>
            <p className="mt-1 text-sm text-gray-500">
              New product registrations, renewals and cancellations in the official registers, with competitors&apos;
              filings picked out. A registration usually comes months before a launch, so this is an early signal of
              what competitors are about to sell.
            </p>
          </div>
          <div className="flex items-center gap-3">
            <span className="text-xs text-gray-500">Last checked {day(lastChecked)}</span>
            <button
              type="button"
              onClick={startCheck}
              disabled={running}
              className="inline-flex items-center gap-2 rounded-lg bg-brand px-3.5 py-2 text-sm font-semibold text-white transition-opacity hover:opacity-90 disabled:opacity-60"
            >
              <RefreshCw className={`size-4 ${running ? "animate-spin" : ""}`} />
              {running ? "Checking registers…" : "Check registers now"}
            </button>
          </div>
        </div>
        {running && run && (
          <div className="mt-4 flex flex-wrap gap-2" aria-live="polite">
            {Object.entries(run.countries).map(([code, c]) => (
              <span
                key={code}
                className={`rounded-md border px-2.5 py-1 text-xs ${
                  c.status === "done"
                    ? "border-[#0F766E]/30 bg-[#d5efe9] text-[#0F766E]"
                    : c.status === "failed"
                      ? "border-red-200 bg-red-50 text-red-700"
                      : "border-line text-gray-600"
                }`}
              >
                {countryName[code]?.regulator ?? code}:{" "}
                {c.status === "loading" ? "downloading…" : c.status === "comparing" ? "comparing…" : c.status}
              </span>
            ))}
          </div>
        )}
        {notice && <p className="mt-3 text-sm text-gray-600">{notice}</p>}
        {!running && !notice && run?.status === "partial" && run.error && (
          <p className="mt-3 text-sm text-amber-700">Last check: {run.error}. Those countries show their previous results.</p>
        )}
      </Card>

      {error && <p className="text-sm text-red-600">{error}</p>}
      {!data && !error && <p className="py-6 text-center text-sm text-gray-500">Loading…</p>}

      {data && (
        <>
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <Tile
              value={tiles.competitor}
              label="Competitor filings"
              hint="Filings by the watched competitors in the period"
              active={competitorsOnly && events === "all" && !group}
              onClick={() => {
                setCompetitorsOnly(true);
                setGroup(null);
                setEvents("all");
                setShownRows(PAGE);
              }}
            />
            <Tile
              value={tiles.new}
              label={competitorView ? "New (competitors)" : "New registrations"}
              hint="New product registrations"
              active={events === "new"}
              onClick={() => resetPage(setEvents)(events === "new" ? "all" : "new")}
            />
            <Tile
              value={tiles.renewal}
              label={competitorView ? "Renewals (competitors)" : "Renewals"}
              hint="Registrations renewed (Brazil)"
              active={events === "renewal"}
              onClick={() => resetPage(setEvents)(events === "renewal" ? "all" : "renewal")}
            />
            <Tile
              value={tiles.ended}
              label={competitorView ? "Cancelled (competitors)" : "Cancelled / transferred"}
              hint="Registrations cancelled, transferred or gone from the register"
              active={events === "ended"}
              onClick={() => resetPage(setEvents)(events === "ended" ? "all" : "ended")}
            />
          </div>

          <Card>
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <h3 className="text-[0.9375rem] font-semibold text-ink">Competitor activity</h3>
              <span className="text-xs text-gray-500">
                {periods.find((p) => p.key === period)!.label} · click a competitor to see its filings
              </span>
            </div>
            <div className="mt-3 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
              {activity.map(({ group: g, filings }) => {
                const latest = filings[0];
                const selected = group === g;
                return (
                  <button
                    key={g}
                    type="button"
                    aria-pressed={selected}
                    onClick={() => {
                      setGroup(selected ? null : g);
                      setShownRows(PAGE);
                    }}
                    className={`rounded-lg border p-3 text-left transition-colors ${
                      selected ? "border-brand ring-2 ring-brand/20" : "border-line hover:border-gray-300"
                    } ${filings.length ? "bg-white" : "bg-[#fafbfa]"}`}
                  >
                    <span className="flex items-baseline justify-between gap-2">
                      <span className={`text-sm font-semibold ${filings.length ? "text-ink" : "text-gray-400"}`}>{g}</span>
                      <span className={`font-heading text-lg font-semibold tabular-nums ${filings.length ? "text-ink" : "text-gray-300"}`}>
                        {filings.length}
                      </span>
                    </span>
                    {latest ? (
                      <span className="mt-1 block text-xs text-gray-600">
                        Latest: <span className="text-ink">{latest.product}</span>
                        <span className="block text-gray-400">
                          {latest.event_label} · {countryName[latest.country]?.name} · {when(latest)}
                        </span>
                      </span>
                    ) : (
                      <span className="mt-1 block text-xs text-gray-400">No filings in this period</span>
                    )}
                  </button>
                );
              })}
            </div>
          </Card>

          <Card>
            <div className="flex flex-wrap items-center gap-3 rounded-xl bg-[#f1f3f2] p-2.5">
              <label className="flex w-full items-center gap-2 rounded-lg border border-line bg-white px-3 py-2 focus-within:border-brand sm:w-72">
                <Search className="size-4 shrink-0 text-gray-500" />
                <input
                  type="search"
                  value={query}
                  onChange={(e) => resetPage(setQuery)(e.target.value)}
                  aria-label="Search filings"
                  placeholder="Search product, company, active"
                  className="min-w-0 flex-1 bg-transparent text-[0.9375rem] text-ink outline-none placeholder:text-gray-400"
                />
              </label>
              <Segmented
                label="Period"
                options={periods.map((p) => ({ key: p.key, label: p.label }))}
                value={period}
                onChange={(v) => resetPage(setPeriod)(v as Period)}
              />
              <Segmented
                label="Show"
                options={[
                  { key: "competitors", label: "Competitors" },
                  { key: "all", label: "All companies" },
                ]}
                value={competitorsOnly ? "competitors" : "all"}
                onChange={(v) => resetPage(setCompetitorsOnly)(v === "competitors")}
              />
              <button
                type="button"
                aria-label="Download as CSV"
                title="Download CSV"
                onClick={exportCsv}
                className="ml-auto grid size-9 place-items-center rounded-lg border border-line bg-white text-ink transition-colors hover:bg-gray-50"
              >
                <Download className="size-4" strokeWidth={1.75} />
              </button>
            </div>

            <div className="mt-3 flex flex-wrap items-center gap-x-5 gap-y-2">
              <Chips
                label="Country"
                options={[{ key: "", label: "All" }, ...live.map((c) => ({ key: c.code, label: `${c.name} · ${c.regulator}` }))]}
                value={country ?? ""}
                onChange={(v) => resetPage(setCountry)(v || null)}
              />
              <Chips
                label="Event"
                options={eventFilters.map((e) => ({ key: e.key, label: e.label }))}
                value={events}
                onChange={(v) => resetPage(setEvents)(v as EventFilter)}
              />
              {group && (
                <button type="button" onClick={() => setGroup(null)} className="text-[0.8125rem] font-semibold text-brand hover:underline">
                  Clear competitor: {group} ×
                </button>
              )}
            </div>

            <div className="mt-3 overflow-hidden rounded-xl">
              <div className="overflow-x-auto">
                <table className="w-full min-w-4xl text-[0.9375rem]">
                  <thead className="bg-[#E5E8E3]">
                    <tr>
                      {["Date", "Country", "Company", "Product", "Actives", "Format", "Event", ""].map((h) => (
                        <th key={h} scope="col" className="px-3 py-3 text-left text-[0.8125rem] font-semibold text-ink first:pl-4">
                          {h}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-line">
                    {shown.length === 0 && (
                      <tr>
                        <td colSpan={8} className="px-4 py-12 text-center text-gray-500">
                          {data.data.length === 0 ? (
                            <>
                              Nothing yet. Click <span className="font-semibold">Check registers now</span> to read the
                              registers.
                            </>
                          ) : competitorsOnly && !q ? (
                            <>
                              No competitor filings match in this period.{" "}
                              <button type="button" className="font-semibold text-brand hover:underline" onClick={() => setCompetitorsOnly(false)}>
                                Show all companies
                              </button>
                            </>
                          ) : (
                            "No filings match."
                          )}
                        </td>
                      </tr>
                    )}
                    {shown.slice(0, shownRows).map((f) => (
                      <tr key={f.id} className="align-top transition-colors hover:bg-[#fafbfa]">
                        <td className="py-3 pr-3 pl-4 whitespace-nowrap tabular-nums" title={`Date basis: ${f.date_basis}`}>
                          <span className="text-ink">{when(f)}</span>
                          {estimated(f) && <span className="block text-[0.6875rem] text-gray-400">estimated</span>}
                          {f.event_date === f.found_at?.slice(0, 10) && f.date_basis.startsWith("first seen") && (
                            <span className="block text-[0.6875rem] text-gray-400">found by check</span>
                          )}
                        </td>
                        <td className="px-3 py-3">
                          <span className="block font-semibold text-brand">{countryName[f.country]?.regulator ?? f.country}</span>
                          <span className="block text-[0.8125rem] text-gray-500">{countryName[f.country]?.name}</span>
                        </td>
                        <td className="px-3 py-3">
                          {f.group && (
                            <span className="mb-0.5 inline-block rounded bg-amber-50 px-1.5 py-0.5 text-[0.6875rem] font-semibold text-amber-800">
                              {f.group}
                            </span>
                          )}
                          <span className="block max-w-56 text-[0.8125rem] text-gray-600">{f.company}</span>
                        </td>
                        <td className="px-3 py-3">
                          <span className="flex items-center gap-1.5 font-semibold text-ink">
                            {isFresh(f) && <span className="size-1.5 shrink-0 rounded-full bg-amber-500" title="New since the previous check" />}
                            {f.product}
                          </span>
                          {f.other_names.length > 0 && (
                            <span className="mt-0.5 block max-w-72 text-xs text-gray-500" title={f.other_names.join(" · ")}>
                              Also sold as: {f.other_names.slice(0, 2).join(" · ")}
                              {f.other_names.length > 2 && ` +${f.other_names.length - 2}`}
                            </span>
                          )}
                          <span className="mt-0.5 block text-xs text-gray-400">
                            Reg. no. {f.reg_no}
                            {f.category && ` · ${f.category}`}
                            {f.filed_year && ` · filed ${f.filed_year}`}
                          </span>
                        </td>
                        <td className="px-3 py-3 text-[0.8125rem]">
                          {f.actives.length ? (
                            <ul className="space-y-0.5">
                              {f.actives.map((a) => (
                                <li key={a.name} className="whitespace-nowrap">
                                  <span className="text-ink">{a.name}</span>{" "}
                                  {a.strength && <span className="rounded bg-[#f1f3f2] px-1 text-xs text-gray-600 tabular-nums">{a.strength}</span>}
                                </li>
                              ))}
                            </ul>
                          ) : (
                            <span className="text-xs text-gray-400" title={f.country === "BR" ? "ANVISA's product list does not name the actives" : undefined}>
                              {f.country === "BR" ? "not published" : "—"}
                            </span>
                          )}
                        </td>
                        <td className="px-3 py-3 text-[0.8125rem] text-gray-600">{f.format ?? "—"}</td>
                        <td className="px-3 py-3">
                          <span className={`rounded-md px-2 py-0.5 text-[0.8125rem] whitespace-nowrap ${eventStyle[f.event]}`}>
                            {f.event_label}
                          </span>
                          {f.reason && <span className="mt-1 block max-w-44 text-[0.6875rem] text-gray-500">{f.reason}</span>}
                        </td>
                        <td className="px-3 py-3 text-right">
                          {f.url && (
                            <a
                              href={f.url}
                              target="_blank"
                              rel="noreferrer"
                              title={f.country === "US" ? "Open the EPA product record" : `Official register (search reg. no. ${f.reg_no})`}
                              aria-label={`Official record for ${f.product}`}
                              className="inline-grid size-8 place-items-center rounded-lg text-gray-600 transition-colors hover:bg-gray-100 hover:text-ink"
                            >
                              <ExternalLink className="size-4" strokeWidth={1.75} />
                            </a>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
            <div className="mt-3 flex flex-wrap items-center justify-between gap-2 text-xs text-gray-500">
              <span>
                Showing {Math.min(shownRows, shown.length)} of {shown.length} filing(s)
                <span className="ml-3 inline-flex items-center gap-1.5">
                  <span className="size-1.5 rounded-full bg-amber-500" /> new since the previous check
                </span>
              </span>
              {shown.length > shownRows && (
                <button type="button" onClick={() => setShownRows((n) => n + PAGE)} className="font-semibold text-brand hover:underline">
                  Show {Math.min(PAGE, shown.length - shownRows)} more
                </button>
              )}
            </div>
          </Card>

          <Card>
            <h3 className="text-[0.9375rem] font-semibold text-ink">Registers read</h3>
            <ul className="mt-3 grid gap-3 md:grid-cols-2 xl:grid-cols-3">
              {countries.map((c) => (
                <li key={c.code} className={`rounded-lg border border-line p-3 ${c.live ? "" : "bg-[#fafbfa]"}`}>
                  <p className="flex items-center justify-between gap-2 text-sm font-semibold text-ink">
                    <span>
                      {c.name} · <span className="font-normal text-gray-600">{c.regulator}</span>
                    </span>
                    <span
                      className={`rounded px-1.5 py-0.5 text-[0.6875rem] font-normal ${
                        c.live ? "bg-[#d5efe9] text-[#0F766E]" : "bg-gray-100 text-gray-500"
                      }`}
                    >
                      {c.live ? "Live" : "Not published"}
                    </span>
                  </p>
                  {c.reads && <p className="mt-1 text-xs text-gray-600">{c.reads}</p>}
                  <p className="mt-1 flex gap-1 text-xs text-gray-500">
                    <Info className="mt-0.5 size-3 shrink-0" /> {c.note}
                  </p>
                  <ul className="mt-2 space-y-1">
                    {(c.documents.length ? c.documents : [{ title: c.live ? "Register" : "Official site", url: c.url, as_of: null }]).map((doc) => (
                      <li key={doc.url + doc.title} className="text-xs">
                        <a href={doc.url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-brand hover:underline">
                          {doc.title} <ExternalLink className="size-3" />
                        </a>
                        {doc.as_of && <span className="text-gray-500"> · data as of {day(doc.as_of)}</span>}
                      </li>
                    ))}
                  </ul>
                  {c.live && <p className="mt-2 text-xs text-gray-400">Checked {day(c.checked_at)}</p>}
                </li>
              ))}
            </ul>
            <p className="mt-4 text-xs text-gray-500">
              Filings are read automatically from the official registers and can lag their publication. A competitor is
              recognised by its registrant or brand name; a licensed brand registered by another company is counted for
              the brand owner. Dates marked &quot;estimated&quot; are derived (Brazil: expiry minus 10 years). New
              competitor filings are also sent to the notification bell.
            </p>
          </Card>
        </>
      )}
    </div>
  );
}

function Tile({ value, label, hint, active, onClick }: { value: number; label: string; hint: string; active: boolean; onClick: () => void }) {
  return (
    <button
      type="button"
      aria-pressed={active}
      title={hint}
      onClick={onClick}
      className={`rounded-xl border bg-white px-4 py-4 text-center transition-colors ${
        active ? "border-brand ring-2 ring-brand/20" : "border-line hover:border-gray-300"
      }`}
    >
      <span className="block font-heading text-xl font-semibold text-ink tabular-nums">{value}</span>
      <span className="mt-1 block text-[0.8125rem] font-semibold tracking-wider text-gray-500 uppercase">{label}</span>
    </button>
  );
}

function Segmented({
  label,
  options,
  value,
  onChange,
}: {
  label: string;
  options: { key: string; label: string }[];
  value: string;
  onChange: (v: string) => void;
}) {
  return (
    <div className="inline-flex rounded-lg border border-line bg-white p-0.5" role="group" aria-label={label}>
      {options.map((o) => (
        <button
          key={o.key}
          type="button"
          aria-pressed={value === o.key}
          onClick={() => onChange(o.key)}
          className={`rounded-md px-2.5 py-1 text-[0.8125rem] transition-colors ${
            value === o.key ? "bg-brand text-white" : "text-gray-600 hover:text-ink"
          }`}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}

function Chips({
  label,
  options,
  value,
  onChange,
}: {
  label: string;
  options: { key: string; label: string }[];
  value: string;
  onChange: (v: string) => void;
}) {
  return (
    <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label={label}>
      <span className="mr-1 text-[0.75rem] font-semibold tracking-wider text-gray-500 uppercase">{label}</span>
      {options.map((o) => (
        <button
          key={o.key}
          type="button"
          aria-pressed={value === o.key}
          onClick={() => onChange(o.key)}
          className={`rounded-md border px-2.5 py-1 text-[0.8125rem] transition-colors ${
            value === o.key ? "border-brand bg-brand text-white" : "border-line bg-white text-gray-600 hover:text-ink"
          }`}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}
