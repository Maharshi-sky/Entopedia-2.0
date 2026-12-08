"use client";

import { Fragment, useCallback, useEffect, useMemo, useState } from "react";
import { ChevronDown, ChevronRight, Download, ExternalLink, Home, RefreshCw, Search } from "lucide-react";
import { Card } from "@/components/ui/Card";
import { clientApi } from "@/lib/client-api";
import { downloadCsv, toCsv } from "@/lib/csv";

// ── API shapes (GET /regulatory/ingredients, /regulatory/ingredients/{id}, /regulatory/ingredients/check) ──

type Status =
  | "approved"
  | "approved_other"
  | "exempt"
  | "under_review"
  | "restricted"
  | "not_approved"
  | "banned"
  | "not_listed"
  | "error";

/** legal_limit: the law's maximum (Brazil). highest_registered: the strongest registered product (IN, US, AU).
 *  not_published: concentrations are not open data (EU, UK). none_found: approved but no strength stated. */
type StrengthKind = "legal_limit" | "highest_registered" | "not_published" | "none_found";

type Strength = {
  kind: StrengthKind;
  max: {
    value: number | null;
    unit: string;
    basis: string | null;
    strength: string;
    format: string;
    audience: string | null;
    combination: boolean;
  } | null;
  formats: string[];
  household_scope: boolean;
  note: string | null;
};

type Formulation = {
  format: string;
  value: number | null;
  unit: string;
  basis: string | null;
  strength: string;
  audience: string | null;
  household: boolean | null;
  original: string | null;
  products: number | null;
  combination: boolean;
  url: string | null;
};

type FindingSummary = {
  status: Status;
  label: string;
  summary: string;
  household: boolean | null;
  previous_status: Status | null;
  changed_at: string | null;
  checked_at: string;
  strength: Strength | null;
};

type Evidence = { text: string; where: string; url: string | null };
type SourceDoc = { title: string; url: string; as_of: string | null; via: string };

type Finding = FindingSummary & {
  country: string;
  evidence: Evidence[];
  documents: SourceDoc[];
  matched: string[];
  formulations: Formulation[];
};

type RegionSummary = {
  active: number;
  status_unknown: number;
  families_found: number;
  next_expiry: string | null;
  last_expiry: string | null;
  verdict: string;
};

type PatentSummary = {
  verdict?: string;
  checked_at?: string;
  error: string | null;
  regions?: Record<string, RegionSummary>;
  worldwide?: {
    active: number;
    families_found: number;
    next_expiry: string | null;
    last_expiry: string | null;
    active_outside_regions: number;
    top_countries: [string, number][];
  };
};

type PatentFamily = {
  number: string;
  title: string;
  assignee: string | null;
  priority_date: string | null;
  filing_date: string | null;
  grant_date: string | null;
  granted: boolean;
  expiry_estimate: string | null;
  state: "ACTIVE" | "NOT_ACTIVE" | "UNKNOWN";
  via: string | null;
  countries: string[];
  url: string;
};

type Cliff = { year: number; families: number }[];

type PatentRegion = RegionSummary & {
  code: string;
  office: string;
  office_name: string;
  families_read: number;
  active_granted: number;
  active_pending: number;
  not_in_force: number;
  cliff: Cliff;
  families: PatentFamily[];
  search_url: string | null;
  note: string | null;
};

type PatentDoc = {
  ingredient: string;
  terms: string[];
  verdict: string;
  checked_at: string;
  error: string | null;
  regions?: Record<string, PatentRegion>;
  worldwide?: {
    families_found: number;
    families_read: number;
    active: number;
    active_outside_regions: number;
    top_countries: [string, number][];
    next_expiry: string | null;
    last_expiry: string | null;
    cliff: Cliff;
    families: PatentFamily[];
    search_url: string;
  };
};

type Ingredient = {
  id: string;
  name: string;
  kind: string | null;
  origin: string;
  product_count: number;
  brands: string[];
  findings: Record<string, FindingSummary>;
  patents: PatentSummary | null;
};

type Country = {
  code: string;
  name: string;
  authority: string;
  register: string;
  url: string;
  documents: SourceDoc[];
  checked_at: string | null;
};

type CountryRun = { status: string; checked: number; total: number | null; error: string | null; failed?: number };
type PatentRun = { status: string; checked: number; total: number | null; error: string | null; counts: Record<string, number> | null };
type Run = {
  id: number;
  status: "running" | "done" | "partial" | "failed";
  countries: Record<string, CountryRun>;
  patents?: PatentRun;
  error: string | null;
  changes: { ingredient: string; country: string; from: string; to: string }[];
  started_at: string;
  finished_at: string | null;
};

type ListResponse = { countries: Country[]; data: Ingredient[]; run: Run | null };
type DetailResponse = {
  ingredient: Ingredient & { searched_names: string[] };
  findings: Finding[];
  patents: PatentDoc | null;
};

// ── Presentation ──────────────────────────────────────────────────────────────

const statusStyle: Record<Status, string> = {
  approved: "bg-[#d5efe9] text-[#0F766E]",
  approved_other: "bg-sky-50 text-sky-700",
  exempt: "bg-emerald-50 text-emerald-700",
  under_review: "bg-amber-50 text-amber-700",
  restricted: "bg-orange-100 text-orange-700",
  not_approved: "bg-red-100 text-red-700",
  banned: "bg-red-600 text-white",
  not_listed: "bg-gray-100 text-gray-500",
  error: "border border-dashed border-gray-300 text-gray-400",
};

const legend: { status: Status; label: string; meaning: string }[] = [
  { status: "approved", label: "Approved", meaning: "Registered / approved for insecticide or household use" },
  { status: "approved_other", label: "Other uses", meaning: "Approved, but not for household or insecticide use" },
  { status: "exempt", label: "Exempt", meaning: "May be sold without registration (US minimum-risk list)" },
  { status: "under_review", label: "Under review", meaning: "Being evaluated by the regulator" },
  { status: "restricted", label: "Restricted", meaning: "Allowed with restrictions" },
  { status: "not_approved", label: "Not approved", meaning: "Refused, expired, excluded or all registrations cancelled" },
  { status: "banned", label: "Banned", meaning: "Banned or withdrawn" },
  { status: "not_listed", label: "Not listed", meaning: "Not in this register" },
];

const kindLabel: Record<StrengthKind, { label: string; meaning: string }> = {
  legal_limit: { label: "Legal limit", meaning: "The maximum the regulation allows" },
  highest_registered: { label: "Highest registered", meaning: "The strongest product registered; not a legal limit" },
  not_published: { label: "Not published", meaning: "Concentrations are in product authorisations that are not open data" },
  none_found: { label: "Not stated", meaning: "The register names no strength for this ingredient" },
};

const attention: Status[] = ["under_review", "restricted", "not_approved", "banned"];

type View = "all" | "household" | "attention" | "changed" | "patented";
const views: { key: View; label: string }[] = [
  { key: "all", label: "All" },
  { key: "attention", label: "Needs attention" },
  { key: "household", label: "Household-approved" },
  { key: "changed", label: "Changed" },
  { key: "patented", label: "Patents in force" },
];

type Mode = "status" | "strength" | "patents";
const modes: { key: Mode; label: string }[] = [
  { key: "status", label: "Status" },
  { key: "strength", label: "Max strength & formats" },
  { key: "patents", label: "Patents" },
];

const shortName: Record<string, string> = { GB: "UK", EU: "EU", US: "US" };

function day(iso: string | null | undefined) {
  if (!iso) return "—";
  const d = new Date(iso.length === 10 ? `${iso}T00:00:00` : iso);
  return Number.isNaN(d.getTime())
    ? iso
    : d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
}

const year = (iso: string | null | undefined) => (iso ? iso.slice(0, 4) : "—");

function StatusChip({ f }: { f?: FindingSummary }) {
  if (!f) return <span className="text-xs text-gray-300">not checked</span>;
  return (
    <span className="inline-flex items-center gap-1">
      <span className={`rounded-md px-2 py-0.5 text-[0.8125rem] whitespace-nowrap ${statusStyle[f.status]}`}>{f.label}</span>
      {f.household && <Home className="size-3.5 text-[#0F766E]" aria-label="household use" />}
      {f.changed_at && <span className="size-1.5 rounded-full bg-amber-500" title={`Changed ${day(f.changed_at)}`} />}
    </span>
  );
}

function strengthText(s: Strength | null | undefined) {
  if (!s) return "";
  if (s.max) return `${s.max.strength} (${s.max.format}, ${kindLabel[s.kind].label.toLowerCase()})`;
  return kindLabel[s.kind].label;
}

function StrengthCell({ f }: { f?: FindingSummary }) {
  if (!f) return <span className="text-xs text-gray-300">not checked</span>;
  const s = f.strength;
  if (!s) return <span className="text-xs text-gray-400">{f.status === "not_listed" ? "not listed" : "—"}</span>;
  const kind = kindLabel[s.kind];
  if (!s.max) {
    return (
      <span className="text-xs text-gray-500" title={s.note ?? kind.meaning}>
        {kind.label}
        {s.formats.length > 0 && <span className="block text-gray-400">{s.formats.slice(0, 3).join(", ")}</span>}
      </span>
    );
  }
  return (
    <span className="block leading-tight" title={`${kind.meaning}${s.note ? `. ${s.note}` : ""}`}>
      <span className="font-semibold text-ink tabular-nums">{s.max.strength}</span>
      <span className="block text-xs text-gray-600">{s.max.format}</span>
      <span className="block text-[0.6875rem] text-gray-400">
        {kind.label}
        {s.formats.length > 1 && ` · ${s.formats.length} formats`}
      </span>
    </span>
  );
}

function PatentCell({ r }: { r?: RegionSummary }) {
  if (!r) return <span className="text-xs text-gray-300">not searched</span>;
  if (r.active > 0)
    return (
      <span className="block leading-tight">
        <span className="rounded-md bg-amber-50 px-2 py-0.5 text-[0.8125rem] whitespace-nowrap text-amber-800">
          {r.active} in force
        </span>
        <span className="mt-1 block text-[0.6875rem] text-gray-500">
          expire {year(r.next_expiry)}
          {r.last_expiry && r.last_expiry.slice(0, 4) !== r.next_expiry?.slice(0, 4) && `–${year(r.last_expiry)}`}
        </span>
      </span>
    );
  if (r.status_unknown > 0)
    return <span className="text-xs text-gray-600">{r.status_unknown} filed, status unknown</span>;
  if (r.families_found > 0) return <span className="text-xs text-gray-500">none in force</span>;
  return <span className="text-xs text-gray-400">No patent available</span>;
}

// ── Component ─────────────────────────────────────────────────────────────────

export function IngredientsWatch() {
  const [list, setList] = useState<ListResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [run, setRun] = useState<Run | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [view, setView] = useState<View>("all");
  const [mode, setMode] = useState<Mode>("status");
  const [refreshPatents, setRefreshPatents] = useState(false);
  const [open, setOpen] = useState<string | null>(null);
  const [detail, setDetail] = useState<Record<string, DetailResponse | "loading" | "error">>({});

  const [version, setVersion] = useState(0); // bump to reload the list
  const reload = useCallback(() => setVersion((v) => v + 1), []);

  useEffect(() => {
    let alive = true;
    clientApi<ListResponse>("/regulatory/ingredients")
      .then((res) => {
        if (!alive) return;
        setList(res);
        setRun(res.run);
        setDetail({});
        setError(null);
      })
      .catch((err) => alive && setError(err instanceof Error ? err.message : "Could not load the ingredients"));
    return () => {
      alive = false;
    };
  }, [version]);

  // While a check runs, follow its progress and reload when it ends.
  useEffect(() => {
    if (run?.status !== "running") return;
    const timer = setInterval(async () => {
      try {
        const { run: latest } = await clientApi<{ run: Run | null }>("/regulatory/ingredients/check");
        setRun(latest);
        if (latest && latest.status !== "running") {
          clearInterval(timer);
          reload();
          setNotice(
            latest.status === "done" && !latest.error
              ? `Check finished: ${latest.changes.length} status change(s).`
              : latest.error ?? "The check ended with problems.",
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
      setRun(
        await clientApi<Run>("/regulatory/ingredients/check", {
          method: "POST",
          body: JSON.stringify({ refresh_patents: refreshPatents }),
        }),
      );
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

  async function toggle(id: string) {
    if (open === id) return setOpen(null);
    setOpen(id);
    if (detail[id] && detail[id] !== "error") return;
    setDetail((d) => ({ ...d, [id]: "loading" }));
    try {
      const res = await clientApi<DetailResponse>(`/regulatory/ingredients/${id}`);
      setDetail((d) => ({ ...d, [id]: res }));
    } catch {
      setDetail((d) => ({ ...d, [id]: "error" }));
    }
  }

  const countries = useMemo(() => list?.countries ?? [], [list]);
  const q = query.trim().toLowerCase();
  const shown = useMemo(
    () =>
      (list?.data ?? []).filter((i) => {
        const fs = Object.values(i.findings);
        if (q && !i.name.toLowerCase().includes(q) && !i.brands.some((b) => b.toLowerCase().includes(q))) return false;
        if (view === "household") return fs.some((f) => f.household);
        if (view === "attention") return fs.some((f) => attention.includes(f.status));
        if (view === "changed") return fs.some((f) => f.changed_at);
        if (view === "patented") return Object.values(i.patents?.regions ?? {}).some((r) => r.active > 0);
        return true;
      }),
    [list, q, view],
  );

  const lastChecked = useMemo(() => {
    const dates = countries.map((c) => c.checked_at).filter(Boolean) as string[];
    return dates.sort().at(-1) ?? null;
  }, [countries]);

  function exportCsv() {
    const header = [
      "Ingredient",
      "Products in library",
      ...countries.flatMap((c) => [
        `${c.name} status`,
        `${c.name} detail`,
        `${c.name} max strength`,
        `${c.name} formats`,
        `${c.name} patents`,
      ]),
      "Worldwide patents in force",
      "Patent verdict",
    ];
    const rows = shown.map((i) => [
      i.name,
      i.product_count,
      ...countries.flatMap((c) => {
        const f = i.findings[c.code];
        const r = i.patents?.regions?.[c.code];
        return [
          f?.label ?? "",
          f?.summary ?? "",
          strengthText(f?.strength),
          f?.strength?.formats.join("; ") ?? "",
          r ? `${r.verdict}${r.active ? ` (expiry ${year(r.next_expiry)}–${year(r.last_expiry)}, estimated)` : ""}` : "",
        ];
      }),
      i.patents?.worldwide?.active ?? "",
      i.patents?.verdict ?? i.patents?.error ?? "",
    ]);
    downloadCsv("ingredients-watch.csv", toCsv([header, ...rows]));
  }

  const running = run?.status === "running";
  const columns = countries.length + 2 + (mode === "patents" ? 1 : 0);

  return (
    <div className="flex flex-col gap-4">
      <Card>
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="max-w-2xl">
            <h2 className="text-lg font-semibold text-ink">Ingredients Watch</h2>
            <p className="mt-1 text-sm text-gray-500">
              Every active ingredient in the Product Library, checked against each country&apos;s official register:
              status, the maximum strength and the product formats, and patents region by region and worldwide. Click
              an ingredient to see the register&apos;s own words and the document it came from.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <span className="text-xs text-gray-500">Last checked {day(lastChecked)}</span>
            <label
              className="inline-flex items-center gap-1.5 text-xs text-gray-600"
              title="Patents are searched at most once a week per ingredient. Tick to search them again now."
            >
              <input
                type="checkbox"
                checked={refreshPatents}
                onChange={(e) => setRefreshPatents(e.target.checked)}
                disabled={running}
                className="accent-brand"
              />
              Re-search patents
            </label>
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
              <ProgressChip
                key={code}
                label={shortName[code] ?? code}
                status={c.status}
                text={c.status === "checking" ? `${c.checked}/${c.total}` : c.status === "loading" ? "downloading…" : c.status}
              />
            ))}
            {run.patents && (
              <ProgressChip
                label="Patents"
                status={run.patents.status}
                text={run.patents.status === "searching" ? `${run.patents.checked}/${run.patents.total}` : run.patents.status}
              />
            )}
          </div>
        )}
        {notice && <p className="mt-3 text-sm text-gray-600">{notice}</p>}
        {!running && run && run.status !== "running" && run.error && !notice && (
          <p className="mt-3 text-sm text-amber-700">Last check: {run.error}. Those show their previous results.</p>
        )}
      </Card>

      <Card>
        <div className="flex flex-wrap items-center gap-3 rounded-xl bg-[#f1f3f2] p-2.5">
          <label className="flex w-full items-center gap-2 rounded-lg border border-line bg-white px-3 py-2 focus-within:border-brand sm:w-72">
            <Search className="size-4 shrink-0 text-gray-500" />
            <input
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              aria-label="Search ingredients or brands"
              placeholder="Search ingredient or brand"
              className="min-w-0 flex-1 bg-transparent text-[0.9375rem] text-ink outline-none placeholder:text-gray-400"
            />
          </label>
          <div className="flex flex-wrap gap-1.5" role="group" aria-label="Show">
            {views.map((v) => (
              <button
                key={v.key}
                type="button"
                aria-pressed={view === v.key}
                onClick={() => setView(v.key)}
                className={`rounded-md border px-2.5 py-1 text-[0.8125rem] transition-colors ${
                  view === v.key ? "border-brand bg-brand text-white" : "border-line bg-white text-gray-600 hover:text-ink"
                }`}
              >
                {v.label}
              </button>
            ))}
          </div>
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

        <div className="mt-3 inline-flex rounded-lg border border-line bg-white p-0.5" role="tablist" aria-label="Columns show">
          {modes.map((m) => (
            <button
              key={m.key}
              type="button"
              role="tab"
              aria-selected={mode === m.key}
              onClick={() => setMode(m.key)}
              className={`rounded-md px-3 py-1.5 text-[0.8125rem] transition-colors ${
                mode === m.key ? "bg-[#E5E8E3] font-semibold text-ink" : "text-gray-600 hover:text-ink"
              }`}
            >
              {m.label}
            </button>
          ))}
        </div>

        {error && <p className="mt-4 text-sm text-red-600">{error}</p>}
        {!list && !error && <p className="mt-6 text-center text-sm text-gray-500">Loading…</p>}

        {list && (
          <div className="mt-3 overflow-hidden rounded-xl">
            <div className="overflow-x-auto">
              <table className="w-full min-w-4xl text-[0.9375rem]">
                <thead className="bg-[#E5E8E3]">
                  <tr>
                    <th scope="col" className="px-4 py-3 text-left text-[0.875rem] font-semibold text-ink">
                      Ingredient
                    </th>
                    <th scope="col" className="px-3 py-3 text-left text-[0.875rem] font-semibold text-ink">
                      Products
                    </th>
                    {countries.map((c) => (
                      <th key={c.code} scope="col" className="px-3 py-3 text-left text-[0.875rem] font-semibold text-ink">
                        <span className="block">{c.name === "United Kingdom" ? "UK" : c.name}</span>
                        <span className="block text-xs font-normal text-gray-500">
                          {mode === "patents" ? "patent families" : c.authority}
                        </span>
                      </th>
                    ))}
                    {mode === "patents" && (
                      <th scope="col" className="px-3 py-3 text-left text-[0.875rem] font-semibold text-ink">
                        <span className="block">Worldwide</span>
                        <span className="block text-xs font-normal text-gray-500">families in force</span>
                      </th>
                    )}
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {list.data.length === 0 && (
                    <tr>
                      <td colSpan={columns} className="px-4 py-12 text-center text-gray-500">
                        No ingredients checked yet. Click <span className="font-semibold">Check registers now</span>: the
                        ingredients are read from the Product Library.
                      </td>
                    </tr>
                  )}
                  {list.data.length > 0 && shown.length === 0 && (
                    <tr>
                      <td colSpan={columns} className="px-4 py-12 text-center text-gray-500">
                        No ingredients match.
                      </td>
                    </tr>
                  )}
                  {shown.map((i) => {
                    const isOpen = open === i.id;
                    const d = detail[i.id];
                    return (
                      <Fragment key={i.id}>
                        <tr className={`cursor-pointer align-top transition-colors hover:bg-[#fafbfa] ${isOpen ? "bg-[#fafbfa]" : ""}`} onClick={() => toggle(i.id)}>
                          <td className="px-4 py-3">
                            <button
                              type="button"
                              aria-expanded={isOpen}
                              className="flex items-center gap-1.5 text-left font-semibold text-brand"
                              onClick={(e) => {
                                e.stopPropagation();
                                toggle(i.id);
                              }}
                            >
                              {isOpen ? <ChevronDown className="size-4" /> : <ChevronRight className="size-4" />}
                              {i.name}
                            </button>
                            {i.kind && <span className="ml-6 text-xs text-gray-500">{i.kind}</span>}
                            {mode === "patents" && (
                              <span className="mt-1 ml-6 block max-w-56 text-xs text-gray-500">
                                {i.patents?.verdict ?? (i.patents?.error ? "Patent search failed" : "Not searched yet")}
                              </span>
                            )}
                          </td>
                          <td className="px-3 py-3 text-gray-600" title={i.brands.join(", ")}>
                            {i.product_count || (i.origin === "manual" ? "added" : 0)}
                          </td>
                          {countries.map((c) => (
                            <td key={c.code} className="px-3 py-3">
                              {mode === "status" && <StatusChip f={i.findings[c.code]} />}
                              {mode === "strength" && <StrengthCell f={i.findings[c.code]} />}
                              {mode === "patents" && <PatentCell r={i.patents?.regions?.[c.code]} />}
                            </td>
                          ))}
                          {mode === "patents" && (
                            <td className="px-3 py-3">
                              {!i.patents?.worldwide ? (
                                <span className="text-xs text-gray-300">not searched</span>
                              ) : i.patents.worldwide.active > 0 ? (
                                <span className="block text-xs leading-tight text-gray-700">
                                  <span className="font-semibold text-ink">{i.patents.worldwide.active}</span> in force
                                  <span className="block text-gray-400">
                                    {i.patents.worldwide.top_countries.slice(0, 4).map(([c]) => c).join(", ")}
                                  </span>
                                </span>
                              ) : (
                                <span className="text-xs text-gray-400">No patent available</span>
                              )}
                            </td>
                          )}
                        </tr>
                        {isOpen && (
                          <tr>
                            <td colSpan={columns} className="bg-[#fafbfa] px-4 pt-1 pb-5">
                              {d === "loading" && <p className="py-4 text-sm text-gray-500">Loading…</p>}
                              {d === "error" && <p className="py-4 text-sm text-red-600">Could not load the details.</p>}
                              {d && typeof d === "object" && <Detail data={d} countries={countries} />}
                            </td>
                          </tr>
                        )}
                      </Fragment>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        )}

        <div className="mt-4 flex flex-wrap gap-x-4 gap-y-2">
          {mode === "status" && (
            <>
              {legend.map((l) => (
                <span key={l.status} className="inline-flex items-center gap-1.5 text-xs text-gray-600" title={l.meaning}>
                  <span className={`rounded-md px-1.5 py-0.5 ${statusStyle[l.status]}`}>{l.label}</span>
                </span>
              ))}
              <span className="inline-flex items-center gap-1 text-xs text-gray-600">
                <Home className="size-3.5 text-[#0F766E]" /> household use approved
              </span>
              <span className="inline-flex items-center gap-1.5 text-xs text-gray-600">
                <span className="size-1.5 rounded-full bg-amber-500" /> changed since the previous check
              </span>
            </>
          )}
          {mode === "strength" &&
            (Object.keys(kindLabel) as StrengthKind[]).map((k) => (
              <span key={k} className="text-xs text-gray-600">
                <span className="font-semibold">{kindLabel[k].label}</span>: {kindLabel[k].meaning}
              </span>
            ))}
          {mode === "patents" && (
            <span className="text-xs text-gray-600">
              Patent families from Google Patents, searched region by region (India via patent families), then
              worldwide. Expiry is estimated as filing + 20 years. This is not a freedom-to-operate opinion.
            </span>
          )}
        </div>
      </Card>

      <Card>
        <h3 className="text-[0.9375rem] font-semibold text-ink">Official sources</h3>
        <ul className="mt-3 grid gap-3 md:grid-cols-2 xl:grid-cols-3">
          {countries.map((c) => (
            <li key={c.code} className="rounded-lg border border-line p-3">
              <p className="text-sm font-semibold text-ink">
                {c.name} · <span className="font-normal text-gray-600">{c.authority}</span>
              </p>
              <p className="mt-0.5 text-xs text-gray-500">{c.register}</p>
              <ul className="mt-2 space-y-1">
                {(c.documents.length ? c.documents : [{ title: "Register", url: c.url, as_of: null, via: "" }]).map((doc) => (
                  <li key={doc.url + doc.title} className="text-xs">
                    <a href={doc.url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-brand hover:underline">
                      {doc.title} <ExternalLink className="size-3" />
                    </a>
                    {doc.as_of && <span className="text-gray-500"> · data as of {day(doc.as_of)}</span>}
                  </li>
                ))}
              </ul>
              <p className="mt-2 text-xs text-gray-400">Checked {day(c.checked_at)}</p>
            </li>
          ))}
          <li className="rounded-lg border border-line p-3">
            <p className="text-sm font-semibold text-ink">
              Patents · <span className="font-normal text-gray-600">Google Patents</span>
            </p>
            <p className="mt-0.5 text-xs text-gray-500">
              Patent families with their legal status per country, searched by the ingredient&apos;s names together with
              insect and pest-control words. Refreshed at most weekly.
            </p>
            <a
              href="https://patents.google.com/"
              target="_blank"
              rel="noreferrer"
              className="mt-2 inline-flex items-center gap-1 text-xs text-brand hover:underline"
            >
              patents.google.com <ExternalLink className="size-3" />
            </a>
          </li>
        </ul>
        <p className="mt-4 text-xs text-gray-500">
          Statuses and strengths are read automatically from the official registers and can lag their publication.
          Brazil&apos;s strengths are legal limits; India&apos;s, the US&apos;s and Australia&apos;s are the strongest registered
          products; the EU and UK do not publish concentrations as open data. Patent results are a screening aid, not
          legal advice. Final regulatory decisions remain with the regulatory team.
        </p>
      </Card>
    </div>
  );
}

function ProgressChip({ label, status, text }: { label: string; status: string; text: string }) {
  return (
    <span
      className={`rounded-md border px-2.5 py-1 text-xs ${
        status === "done"
          ? "border-[#0F766E]/30 bg-[#d5efe9] text-[#0F766E]"
          : status === "failed"
            ? "border-red-200 bg-red-50 text-red-700"
            : "border-line text-gray-600"
      }`}
    >
      {label}: {text}
    </span>
  );
}

function Detail({ data, countries }: { data: DetailResponse; countries: Country[] }) {
  const byCode = Object.fromEntries(data.findings.map((f) => [f.country, f]));
  return (
    <div className="pt-2">
      <p className="text-xs text-gray-500">
        Names searched: {data.ingredient.searched_names.join(", ")}
        {data.ingredient.brands.length > 0 && <> · Used by: {data.ingredient.brands.join(", ")}</>}
      </p>
      <div className="mt-3 grid gap-3 lg:grid-cols-2 2xl:grid-cols-3">
        {countries.map((c) => {
          const f = byCode[c.code];
          return (
            <div key={c.code} className="rounded-lg border border-line bg-white p-3.5">
              <div className="flex items-center justify-between gap-2">
                <p className="text-sm font-semibold text-ink">
                  {c.name} <span className="font-normal text-gray-500">· {c.authority}</span>
                </p>
                <StatusChip f={f} />
              </div>
              {!f ? (
                <p className="mt-2 text-sm text-gray-500">Not checked yet.</p>
              ) : (
                <>
                  <p className="mt-2 text-sm text-ink">{f.summary}</p>
                  {f.changed_at && f.previous_status && (
                    <p className="mt-1 text-xs text-amber-700">
                      Changed {day(f.changed_at)} (was {f.previous_status.replace("_", " ")})
                    </p>
                  )}
                  <Strengths strength={f.strength} rows={f.formulations ?? []} />
                  {f.evidence.length > 0 && (
                    <ul className="mt-2.5 space-y-2 border-l-2 border-line pl-3">
                      {f.evidence.slice(0, 5).map((e, n) => (
                        <li key={n} className="text-[0.8125rem]">
                          <span className="block text-gray-700">{e.text}</span>
                          <span className="text-xs text-gray-400">
                            {e.where}
                            {e.url && (
                              <>
                                {" · "}
                                <a href={e.url} target="_blank" rel="noreferrer" className="text-brand hover:underline">
                                  source
                                </a>
                              </>
                            )}
                          </span>
                        </li>
                      ))}
                    </ul>
                  )}
                  <p className="mt-2.5 text-xs text-gray-400">
                    {f.documents.map((d) => `${d.title}${d.as_of ? ` (${day(d.as_of)})` : ""}`).join(" · ")}
                  </p>
                </>
              )}
            </div>
          );
        })}
      </div>
      <Patents doc={data.patents} countries={countries} />
    </div>
  );
}

const ROWS_SHOWN = 8;

function Strengths({ strength, rows }: { strength: Strength | null; rows: Formulation[] }) {
  const [all, setAll] = useState(false);
  if (!strength) return null;
  const kind = kindLabel[strength.kind];
  const visible = all ? rows : rows.slice(0, ROWS_SHOWN);
  return (
    <div className="mt-3 rounded-md bg-[#f6f7f6] p-2.5">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <p className="text-xs font-semibold tracking-wide text-gray-600 uppercase">Formats & strengths</p>
        <span className="rounded bg-white px-1.5 py-0.5 text-[0.6875rem] text-gray-600" title={kind.meaning}>
          {kind.label}
        </span>
      </div>
      {strength.max && (
        <p className="mt-1.5 text-sm text-ink">
          Max <span className="font-semibold tabular-nums">{strength.max.strength}</span> in {strength.max.format}
          {strength.max.audience && <span className="text-gray-500"> · {strength.max.audience}</span>}
          {strength.max.combination && <span className="text-gray-500"> · in a combination</span>}
          {!strength.household_scope && rows.some((r) => r.household === false) && (
            <span className="text-gray-500"> · not a household product</span>
          )}
        </p>
      )}
      {rows.length > 0 && (
        <table className="mt-2 w-full text-[0.8125rem]">
          <thead>
            <tr className="text-left text-[0.6875rem] text-gray-500">
              <th scope="col" className="pb-1 font-normal">Format</th>
              <th scope="col" className="pb-1 font-normal">Strength</th>
              <th scope="col" className="pb-1 font-normal">Use</th>
              <th scope="col" className="pb-1 text-right font-normal">Products</th>
            </tr>
          </thead>
          <tbody>
            {visible.map((r, n) => (
              <tr key={n} className="border-t border-line/70 align-top" title={r.original ?? undefined}>
                <td className="py-1 pr-2 text-gray-800">
                  {r.url ? (
                    <a href={r.url} target="_blank" rel="noreferrer" className="hover:underline">
                      {r.format}
                    </a>
                  ) : (
                    r.format
                  )}
                  {r.combination && <span className="text-gray-400"> +</span>}
                </td>
                <td className="py-1 pr-2 whitespace-nowrap text-ink tabular-nums">{r.strength}</td>
                <td className="py-1 pr-2 text-gray-500">
                  {r.household && <Home className="mr-1 inline size-3 text-[#0F766E]" aria-label="household" />}
                  {r.audience ?? (r.household ? "Household" : r.household === false ? "Other" : "")}
                </td>
                <td className="py-1 text-right text-gray-500 tabular-nums">{r.products ?? ""}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {rows.length > ROWS_SHOWN && (
        <button type="button" onClick={() => setAll((a) => !a)} className="mt-1 text-xs text-brand hover:underline">
          {all ? "Show fewer" : `Show all ${rows.length}`}
        </button>
      )}
      {strength.note && <p className="mt-1.5 text-[0.6875rem] text-gray-500">{strength.note}</p>}
    </div>
  );
}

// ── Patents ───────────────────────────────────────────────────────────────────

const REGION_ORDER = ["IN", "EU", "GB", "US", "BR", "AU"];

function Patents({ doc, countries }: { doc: PatentDoc | null; countries: Country[] }) {
  if (!doc || !doc.regions) {
    return (
      <div className="mt-4 rounded-lg border border-line bg-white p-3.5">
        <p className="text-sm font-semibold text-ink">Patents</p>
        <p className="mt-1 text-sm text-gray-500">
          {doc?.error ? `The patent search failed: ${doc.error}` : "Not searched yet: patents are searched with the next check."}
        </p>
      </div>
    );
  }
  const names = Object.fromEntries(countries.map((c) => [c.code, c.name]));
  const w = doc.worldwide;
  return (
    <div className="mt-4 rounded-lg border border-line bg-white p-3.5">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <p className="text-sm font-semibold text-ink">Patents</p>
        <span className="text-xs text-gray-400">
          Searched {day(doc.checked_at)} for {doc.terms.join(", ")}
          {doc.error && <span className="text-amber-700"> · last search failed, showing previous result</span>}
        </span>
      </div>
      <p className={`mt-1 text-sm ${doc.verdict === "No patent available" ? "text-gray-600" : "font-semibold text-ink"}`}>
        {doc.verdict}
      </p>

      <p className="mt-3 text-xs font-semibold tracking-wide text-gray-600 uppercase">Region by region</p>
      <div className="mt-1.5 divide-y divide-line rounded-md border border-line">
        {REGION_ORDER.filter((code) => doc.regions?.[code]).map((code) => (
          <PatentBlock key={code} title={names[code] ?? code} subtitle={doc.regions![code].office_name} region={doc.regions![code]} />
        ))}
      </div>

      {w && (
        <>
          <p className="mt-4 text-xs font-semibold tracking-wide text-gray-600 uppercase">Worldwide</p>
          <div className="mt-1.5 rounded-md border border-line">
            <PatentBlock
              title="All patent offices"
              subtitle={`${w.families_found.toLocaleString()} families found · ${w.families_read} most relevant read`}
              region={{
                verdict:
                  w.active > 0
                    ? `${w.active} famil${w.active === 1 ? "y" : "ies"} in force${
                        w.active_outside_regions ? ` (${w.active_outside_regions} only outside the six regions)` : ""
                      }`
                    : "No patent available",
                active: w.active,
                next_expiry: w.next_expiry,
                last_expiry: w.last_expiry,
                cliff: w.cliff,
                families: w.families,
                search_url: w.search_url,
                note: w.top_countries.length
                  ? `In force in: ${w.top_countries.map(([c, n]) => `${c} (${n})`).join(", ")}`
                  : null,
              }}
            />
          </div>
        </>
      )}
      <p className="mt-3 text-[0.6875rem] text-gray-500">
        Families are found by the ingredient&apos;s names in the title or abstract together with insect and pest-control
        words, so a family may claim a formulation or device that uses the ingredient rather than the ingredient itself.
        Expiry is estimated as filing date + 20 years (extensions and lapses are not counted). This is a screening aid,
        not a freedom-to-operate opinion.
      </p>
    </div>
  );
}

type BlockData = {
  verdict: string;
  active: number;
  active_granted?: number;
  active_pending?: number;
  status_unknown?: number;
  not_in_force?: number;
  next_expiry: string | null;
  last_expiry: string | null;
  cliff: Cliff;
  families: PatentFamily[];
  search_url: string | null;
  note: string | null;
};

function PatentBlock({ title, subtitle, region }: { title: string; subtitle: string; region: BlockData }) {
  const [open, setOpen] = useState(false);
  const none = region.verdict === "No patent found" || region.verdict === "No patent available";
  return (
    <div className="p-3">
      <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-1">
        <div className="min-w-48">
          <p className="text-sm font-semibold text-ink">
            {title} <span className="font-normal text-gray-500">· {subtitle}</span>
          </p>
          <p className={`text-sm ${none ? "text-gray-500" : "text-ink"}`}>{none ? "No patent available" : region.verdict}</p>
          {region.active > 0 && (
            <p className="mt-0.5 text-xs text-gray-500">
              {region.active_granted !== undefined && `${region.active_granted} granted, ${region.active_pending} pending · `}
              expiring {day(region.next_expiry)} to {day(region.last_expiry)} (estimated)
            </p>
          )}
          {region.note && <p className="mt-0.5 max-w-xl text-xs text-gray-500">{region.note}</p>}
        </div>
        {region.cliff.length > 0 && <CliffChart cliff={region.cliff} />}
      </div>
      <div className="mt-1.5 flex flex-wrap gap-3 text-xs">
        {region.families.length > 0 && (
          <button type="button" onClick={() => setOpen((o) => !o)} className="text-brand hover:underline" aria-expanded={open}>
            {open ? "Hide families" : `Show ${region.families.length} famil${region.families.length === 1 ? "y" : "ies"}`}
          </button>
        )}
        {region.search_url && (
          <a href={region.search_url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-brand hover:underline">
            Open the search <ExternalLink className="size-3" />
          </a>
        )}
      </div>
      {open && (
        <table className="mt-2 w-full text-[0.8125rem]">
          <thead>
            <tr className="text-left text-[0.6875rem] text-gray-500">
              <th scope="col" className="pb-1 font-normal">Patent</th>
              <th scope="col" className="pb-1 font-normal">Title · owner</th>
              <th scope="col" className="pb-1 font-normal">Status</th>
              <th scope="col" className="pb-1 font-normal">Filed</th>
              <th scope="col" className="pb-1 font-normal">Expiry (est.)</th>
            </tr>
          </thead>
          <tbody>
            {region.families.map((f) => (
              <tr key={f.number} className="border-t border-line/70 align-top">
                <td className="py-1 pr-2 whitespace-nowrap">
                  <a href={f.url} target="_blank" rel="noreferrer" className="text-brand hover:underline">
                    {f.number}
                  </a>
                  {f.via && <span className="block text-[0.6875rem] text-gray-400">via {f.via}</span>}
                </td>
                <td className="py-1 pr-2 text-gray-800">
                  {f.title}
                  {f.assignee && <span className="block text-xs text-gray-500">{f.assignee}</span>}
                </td>
                <td className="py-1 pr-2 whitespace-nowrap text-gray-600">
                  {f.state === "ACTIVE" ? (f.granted ? "In force, granted" : "In force, pending") : f.state === "UNKNOWN" ? "Unknown" : "Not in force"}
                </td>
                <td className="py-1 pr-2 whitespace-nowrap text-gray-600 tabular-nums">{day(f.filing_date)}</td>
                <td className="py-1 whitespace-nowrap text-gray-600 tabular-nums">{day(f.expiry_estimate)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

/** The patent cliff: families in force expiring per year (one series, so no legend; the peak is labelled). */
function CliffChart({ cliff }: { cliff: Cliff }) {
  const first = cliff[0].year;
  const last = cliff[cliff.length - 1].year;
  const byYear = Object.fromEntries(cliff.map((c) => [c.year, c.families]));
  const years = Array.from({ length: last - first + 1 }, (_, n) => first + n);
  const peak = Math.max(...cliff.map((c) => c.families));
  const H = 44;
  return (
    <figure className="shrink-0" aria-label={`Patent expiries by year: ${cliff.map((c) => `${c.year}: ${c.families}`).join(", ")}`}>
      <figcaption className="text-[0.6875rem] text-gray-500">Patent cliff · families expiring per year</figcaption>
      <div className="mt-3 flex items-end gap-0.5 border-b border-gray-300" style={{ height: H }}>
        {years.map((y) => {
          const n = byYear[y] ?? 0;
          return (
            <div key={y} className="group relative flex w-3.5 flex-col items-center justify-end self-stretch">
              {n === peak && <span className="absolute -top-3.5 text-[0.625rem] text-gray-600 tabular-nums">{n}</span>}
              {n > 0 && (
                <span className="w-2 rounded-t bg-[#0F766E]" style={{ height: Math.max(3, (n / peak) * (H - 2)) }} />
              )}
              <span className="pointer-events-none absolute bottom-full z-10 mb-4 hidden rounded bg-ink px-1.5 py-0.5 text-[0.6875rem] whitespace-nowrap text-white group-hover:block">
                {y}: {n} famil{n === 1 ? "y" : "ies"}
              </span>
            </div>
          );
        })}
      </div>
      <div className="mt-0.5 flex justify-between text-[0.625rem] text-gray-500 tabular-nums">
        <span>{first}</span>
        {last !== first && <span>{last}</span>}
      </div>
    </figure>
  );
}
