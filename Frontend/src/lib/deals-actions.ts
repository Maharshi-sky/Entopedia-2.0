"use server";

import { cookies } from "next/headers";
import { updateTag } from "next/cache";
import { backendUrl } from "./backend";
import { DEMO_SESSION, SESSION_COOKIE } from "./session";

// Server actions for the Deals refresh and "Not relevant" (admins only). They call the Entopedia API with
// the signed-in user's own token, so the API's admin check applies.

export type DealsRun = {
  id: number;
  status: "running" | "done" | "failed";
  years: number | null;
  found: number | null;
  checked: number | null;
  deals_new: number | null;
  deals_updated: number | null;
  note: string | null;
  error: string | null;
  started_at: string;
  finished_at: string | null;
};

export type DealsStats = { listed: number; dismissed: number; headlines_read: number };

export type DealsPanelState = { ok: true; run: DealsRun | null; stats: DealsStats } | { ok: false; error: string };

async function call<T>(path: string, init?: RequestInit): Promise<{ status: number; body: T }> {
  const base = backendUrl();
  if (!base) throw new Error("ENTOPEDIA_API_URL is not set.");
  const token = (await cookies()).get(SESSION_COOKIE)?.value;
  if (!token || token === DEMO_SESSION) throw new Error("Sign in again to manage deals.");
  const res = await fetch(`${base}/${path}`, {
    ...init,
    headers: {
      Accept: "application/json",
      Authorization: `Bearer ${token}`,
      ...(init?.body ? { "Content-Type": "application/json" } : {}),
    },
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

/** The latest refresh run and how many deals are listed. */
export async function getDealsPanel(): Promise<DealsPanelState> {
  try {
    const res = await call<{ run: DealsRun | null; stats: DealsStats }>("deals/refresh");
    if (res.status !== 200) return { ok: false, error: errorOf(res.body, res.status) };
    const s = res.body.stats ?? { listed: 0, dismissed: 0, headlines_read: 0 };
    return {
      ok: true,
      run: res.body.run ?? null,
      stats: { listed: Number(s.listed) || 0, dismissed: Number(s.dismissed) || 0, headlines_read: Number(s.headlines_read) || 0 },
    };
  } catch (error) {
    return { ok: false, error: error instanceof Error ? error.message : String(error) };
  }
}

/** Starts a refresh (Google News, then the AI reads new headlines). One already running is returned as is. */
export async function startDealsRefresh(years: number): Promise<{ ok: true; run: DealsRun } | { ok: false; error: string }> {
  const y = Number.isInteger(years) && years >= 1 && years <= 5 ? years : 2;
  try {
    const res = await call<DealsRun & { error?: string; run?: DealsRun }>(`deals/refresh?years=${y}`, { method: "POST" });
    if (res.status === 202) return { ok: true, run: res.body };
    if (res.status === 409 && res.body.run) return { ok: true, run: res.body.run };
    return { ok: false, error: errorOf(res.body, res.status) };
  } catch (error) {
    return { ok: false, error: error instanceof Error ? error.message : String(error) };
  }
}

/** An admin marks a deal not relevant: it leaves the list (and Deliverables). */
export async function dismissDeal(id: string): Promise<{ ok: true } | { ok: false; error: string }> {
  if (typeof id !== "string" || !/^[0-9a-f-]{36}$/i.test(id)) return { ok: false, error: "Unknown deal." };
  try {
    const res = await call<{ error?: string }>(`deals/${id}/dismiss`, { method: "POST" });
    if (res.status !== 200) return { ok: false, error: errorOf(res.body, res.status) };
    updateTag("deals");
    return { ok: true };
  } catch (error) {
    return { ok: false, error: error instanceof Error ? error.message : String(error) };
  }
}

/** After a refresh: the Deals page and Deliverables show the new deals on the next load. */
export async function showLatestDeals(): Promise<void> {
  updateTag("deals");
}

/** The fields an admin can set on a deal (amount: US$ millions or rupees crore). */
export type DealInput = {
  deal_type: string;
  segment: string;
  status: string;
  deal_date: string;
  company: string;
  headline: string;
  counterparties: string[];
  amount: number | null;
  currency: "USD" | "INR" | null;
  stake_percent: number | null;
  stage: string | null;
  region: string | null;
  // Add only: the article it comes from.
  source_url?: string;
  source?: string;
};

/** Adds a deal (id null) or saves an admin's corrections. Refreshes keep edited values. */
export async function saveDeal(id: string | null, input: DealInput): Promise<{ ok: true } | { ok: false; error: string }> {
  if (id !== null && (typeof id !== "string" || !/^[0-9a-f-]{36}$/i.test(id))) return { ok: false, error: "Unknown deal." };
  try {
    const res = await call<{ error?: string }>(id ? `deals/${id}` : "deals", {
      method: id ? "PATCH" : "POST",
      body: JSON.stringify(input),
    });
    if (res.status !== 200 && res.status !== 201) return { ok: false, error: errorOf(res.body, res.status) };
    updateTag("deals");
    return { ok: true };
  } catch (error) {
    return { ok: false, error: error instanceof Error ? error.message : String(error) };
  }
}
