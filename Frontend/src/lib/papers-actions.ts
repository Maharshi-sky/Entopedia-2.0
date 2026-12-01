"use server";

import { cookies } from "next/headers";
import { updateTag } from "next/cache";
import { backendUrl } from "./backend";
import { DEMO_SESSION, SESSION_COOKIE } from "./session";

// Server actions for the Research papers refresh (admins only). They call the Entopedia API with the
// signed-in user's own token, so the API's admin check applies.

export type PapersRun = {
  id: number;
  status: "running" | "done" | "failed";
  /** search = an admin's refresh; review = the background job reviewing waiting papers. */
  kind: "search" | "review";
  years: number | null;
  found: number | null;
  saved: number | null;
  reviewed: number | null;
  kept: number | null;
  pending: number | null;
  note: string | null;
  error: string | null;
  started_at: string;
  finished_at: string | null;
};

export type PapersStats = { listed: number; pending: number; hidden: number };

export type PapersPanelState =
  | { ok: true; run: PapersRun | null; stats: PapersStats }
  | { ok: false; error: string };

async function call<T>(path: string, init?: RequestInit): Promise<{ status: number; body: T }> {
  const base = backendUrl();
  if (!base) throw new Error("ENTOPEDIA_API_URL is not set.");
  const token = (await cookies()).get(SESSION_COOKIE)?.value;
  if (!token || token === DEMO_SESSION) throw new Error("Sign in again to refresh papers.");
  const res = await fetch(`${base}/${path}`, {
    ...init,
    headers: { Accept: "application/json", Authorization: `Bearer ${token}` },
    cache: "no-store",
    signal: AbortSignal.timeout(15000),
  });
  const body = (await res.json().catch(() => ({}))) as T;
  return { status: res.status, body };
}

const errorOf = (body: unknown, status: number) => {
  const msg = (body as { error?: unknown })?.error;
  return typeof msg === "string" ? msg : `The API answered ${status}.`;
};

/** The latest refresh run and how many papers are listed, waiting for review, or hidden. */
export async function getPapersPanel(): Promise<PapersPanelState> {
  try {
    const res = await call<{ run: PapersRun | null; stats: PapersStats }>("papers/refresh");
    if (res.status !== 200) return { ok: false, error: errorOf(res.body, res.status) };
    const s = res.body.stats ?? { listed: 0, pending: 0, hidden: 0 };
    return {
      ok: true,
      run: res.body.run ?? null,
      stats: { listed: Number(s.listed) || 0, pending: Number(s.pending) || 0, hidden: Number(s.hidden) || 0 },
    };
  } catch (error) {
    return { ok: false, error: error instanceof Error ? error.message : String(error) };
  }
}

/** Starts a refresh (search OpenAlex, then AI review). One already running is returned as is. */
export async function startPapersRefresh(years: number): Promise<{ ok: true; run: PapersRun } | { ok: false; error: string }> {
  const y = Number.isInteger(years) && years >= 1 && years <= 10 ? years : 3;
  try {
    const res = await call<PapersRun & { error?: string; run?: PapersRun }>(`papers/refresh?years=${y}`, { method: "POST" });
    if (res.status === 202) return { ok: true, run: res.body };
    if (res.status === 409 && res.body.run) return { ok: true, run: res.body.run };
    return { ok: false, error: errorOf(res.body, res.status) };
  } catch (error) {
    return { ok: false, error: error instanceof Error ? error.message : String(error) };
  }
}

/** After a refresh: Competitor Intelligence and Deliverables show the new papers on the next load. */
export async function showLatestPapers(): Promise<void> {
  updateTag("papers");
}
