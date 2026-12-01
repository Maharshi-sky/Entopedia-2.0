"use client";

import { useEffect, useState, type FormEvent } from "react";
import { Loader2, X } from "lucide-react";
import { saveDeal, type DealInput } from "@/lib/deals-actions";
import { dealStatuses } from "@/data/deals";
import { dealTypes, segments, statusLabel, todayIso, type Deal } from "./deals";

const inputClass =
  "w-full rounded-lg border border-line bg-white px-3 py-2 text-sm text-ink outline-none placeholder:text-gray-400 focus:border-brand";
const labelClass = "flex flex-col gap-1 text-xs font-semibold text-gray-600";

/** Admin form: correct a deal (deal given) or add one the search missed (deal null). */
export function DealEditor({ deal, onClose, onSaved }: { deal: Deal | null; onClose: () => void; onSaved: () => void }) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // The amount is edited in the currency it was reported in.
  const reportedInr = deal?.amountInr != null;
  const startAmount = reportedInr ? deal?.amountInr : deal?.amount;

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const f = new FormData(event.currentTarget);
    const text = (k: string) => String(f.get(k) ?? "").trim();
    const num = (k: string) => (text(k) === "" ? null : Number(text(k)));
    const amount = num("amount");
    const input: DealInput = {
      deal_type: text("deal_type"),
      segment: text("segment"),
      status: text("status"),
      deal_date: text("deal_date"),
      company: text("company"),
      headline: text("headline"),
      counterparties: text("counterparties").split(",").map((s) => s.trim()).filter(Boolean),
      amount,
      currency: amount === null ? null : (text("currency") as "USD" | "INR"),
      stake_percent: num("stake_percent"),
      stage: text("stage") || null,
      region: text("region") || null,
      ...(deal ? {} : { source_url: text("source_url"), source: text("source") || undefined }),
    };
    setSaving(true);
    const res = await saveDeal(deal?.id ?? null, input);
    setSaving(false);
    if (!res.ok) {
      setError(res.error);
      return;
    }
    onSaved();
  }

  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto p-4 sm:items-center">
      <div aria-hidden onClick={onClose} className="chart-fade fixed inset-0 bg-black/30" />
      <form
        onSubmit={submit}
        role="dialog"
        aria-modal="true"
        aria-label={deal ? "Edit deal" : "Add deal"}
        className="relative w-full max-w-2xl rounded-xl bg-white p-5 shadow-2xl"
      >
        <div className="flex items-start justify-between gap-3">
          <div>
            <h2 className="text-lg font-semibold text-ink">{deal ? "Edit deal" : "Add a deal"}</h2>
            <p className="mt-0.5 text-xs text-gray-500">
              {deal
                ? "Your values are kept when later refreshes report this deal again (they only add sources)."
                : "For a deal the search missed. A link to the article is required so anyone can check it."}
            </p>
          </div>
          <button type="button" aria-label="Close" onClick={onClose} className="grid size-8 place-items-center rounded-lg text-gray-400 hover:bg-gray-100 hover:text-ink">
            <X className="size-4" />
          </button>
        </div>

        <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2">
          <label className={`${labelClass} sm:col-span-2`}>
            Headline
            <input name="headline" required maxLength={300} defaultValue={deal?.headline} className={inputClass} />
          </label>
          <label className={labelClass}>
            Type
            <select name="deal_type" defaultValue={deal?.type ?? "Acquisition"} className={inputClass}>
              {dealTypes.map((t) => <option key={t}>{t}</option>)}
            </select>
          </label>
          <label className={labelClass}>
            Status
            <select name="status" defaultValue={deal?.status ?? "announced"} className={inputClass}>
              {dealStatuses.map((s) => <option key={s} value={s}>{statusLabel[s]}</option>)}
            </select>
          </label>
          <label className={labelClass}>
            Company (acquired, funded or listing)
            <input name="company" required maxLength={255} defaultValue={deal?.company} className={inputClass} />
          </label>
          <label className={labelClass}>
            Buyers / investors (comma separated)
            <input name="counterparties" defaultValue={deal?.investors.join(", ")} placeholder="e.g. Godrej Consumer Products" className={inputClass} />
          </label>
          <label className={labelClass}>
            Segment
            <select name="segment" defaultValue={deal?.segment ?? segments[0]} className={inputClass}>
              {segments.map((s) => <option key={s}>{s}</option>)}
            </select>
          </label>
          <label className={labelClass}>
            Date announced
            <input name="deal_date" type="date" required max={todayIso()} defaultValue={deal?.date ?? todayIso()} className={inputClass} />
          </label>
          <div className="grid grid-cols-[1fr_auto] gap-2">
            <label className={labelClass}>
              Amount (blank = undisclosed)
              <input name="amount" type="number" min="0" step="any" defaultValue={startAmount ?? ""} className={inputClass} />
            </label>
            <label className={labelClass}>
              Unit
              <select name="currency" defaultValue={reportedInr ? "INR" : "USD"} className={inputClass}>
                <option value="USD">US$ million</option>
                <option value="INR">₹ crore</option>
              </select>
            </label>
          </div>
          <label className={labelClass}>
            Stake %
            <input name="stake_percent" type="number" min="0" max="100" step="any" defaultValue={deal?.stakePercent ?? ""} className={inputClass} />
          </label>
          <label className={labelClass}>
            Stage
            <input name="stage" maxLength={100} defaultValue={deal && deal.stage !== "—" ? deal.stage : ""} placeholder="e.g. Full acquisition, Series A" className={inputClass} />
          </label>
          <label className={labelClass}>
            Country
            <input name="region" maxLength={100} defaultValue={deal && deal.region !== "—" ? deal.region : ""} className={inputClass} />
          </label>
          {!deal && (
            <>
              <label className={labelClass}>
                Article link
                <input name="source_url" type="url" required placeholder="https://…" className={inputClass} />
              </label>
              <label className={labelClass}>
                Outlet
                <input name="source" maxLength={255} placeholder="e.g. Economic Times" className={inputClass} />
              </label>
            </>
          )}
        </div>

        {error && <p className="mt-3 text-sm text-red-600">{error}</p>}
        <div className="mt-5 flex justify-end gap-2">
          <button type="button" onClick={onClose} className="rounded-lg border border-line px-4 py-2 text-sm font-semibold text-ink hover:bg-gray-50">
            Cancel
          </button>
          <button
            type="submit"
            disabled={saving}
            className="flex items-center gap-2 rounded-lg bg-brand px-4 py-2 text-sm font-semibold text-white hover:bg-brand/90 disabled:opacity-60"
          >
            {saving && <Loader2 className="size-4 animate-spin" />}
            {deal ? "Save changes" : "Add deal"}
          </button>
        </div>
      </form>
    </div>
  );
}
