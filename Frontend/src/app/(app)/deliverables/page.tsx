import type { Metadata } from "next";
import { cacheLife } from "next/cache";
import { DeliverableGenerator } from "@/components/deliverables/DeliverableGenerator";
import { api } from "@/lib/api";

export const metadata: Metadata = {
  title: "Deliverable Generator · Entopedia",
};

/** Today (YYYY-MM-DD) for the quarterly window. Cached for an hour so the page can still be prerendered. */
async function today(): Promise<string> {
  "use cache";
  cacheLife("hours");
  return new Date().toISOString().slice(0, 10);
}

export default async function DeliverablesPage() {
  const [patents, papers, products, actives, articles, deals, asOf] = await Promise.all([
    api.patents(),
    api.papers(),
    api.products(),
    api.actives(),
    api.news(),
    api.deals(),
    today(),
  ]);
  return (
    <>
      <div>
        <h1 className="text-2xl font-semibold text-ink">Deliverable Generator</h1>
        <p className="mt-1 text-sm text-gray-500">
          Select a template, preview the auto-populated output and export to PPT or PDF
        </p>
      </div>
      <DeliverableGenerator data={{ patents, papers, products, actives, articles, deals, asOf }} />
    </>
  );
}
