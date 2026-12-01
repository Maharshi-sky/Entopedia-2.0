import type { Metadata } from "next";
import { DeliverableGenerator } from "@/components/deliverables/DeliverableGenerator";
import { api } from "@/lib/api";

export const metadata: Metadata = {
  title: "Deliverable Generator · Entopedia",
};

export default async function DeliverablesPage() {
  const [patents, papers, products, actives, articles, deals] = await Promise.all([
    api.patents(),
    api.papers(),
    api.products(),
    api.actives(),
    api.news(),
    api.deals(),
  ]);
  return (
    <>
      <div>
        <h1 className="text-2xl font-semibold text-ink">Deliverable Generator</h1>
        <p className="mt-1 text-sm text-gray-500">
          Select a template, preview the auto-populated output and export to PPT or PDF
        </p>
      </div>
      <DeliverableGenerator data={{ patents, papers, products, actives, articles, deals }} />
    </>
  );
}
