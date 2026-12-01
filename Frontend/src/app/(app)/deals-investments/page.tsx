import type { Metadata } from "next";
import { cacheLife } from "next/cache";
import { DealsOverview } from "@/components/deals/DealsOverview";
import { api, dataSource } from "@/lib/api";

export const metadata: Metadata = {
  title: "Deals & Investments · Entopedia",
};

/** Today (YYYY-MM-DD) for the period windows. Cached for an hour so the page can still be prerendered. */
async function today(): Promise<string> {
  "use cache";
  cacheLife("hours");
  return new Date().toISOString().slice(0, 10);
}

export default async function DealsInvestmentsPage() {
  const [deals, asOf] = await Promise.all([api.deals(), today()]);
  return (
    <>
      <div>
        <h1 className="text-2xl font-semibold text-ink">Deals &amp; Investments</h1>
        <p className="mt-1 text-sm text-gray-500">
          Acquisitions, stakes, funding rounds and IPOs in household insecticides, repellents, crop protection and
          bio actives
        </p>
      </div>
      <DealsOverview deals={deals} asOf={asOf} apiConnected={dataSource("deals") === "api"} />
    </>
  );
}
