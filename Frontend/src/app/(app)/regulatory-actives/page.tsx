import type { Metadata } from "next";
import { Suspense } from "react";
import { RegulatoryWorkspace } from "@/components/regulatory/RegulatoryWorkspace";
import type { Active, Registration } from "@/data/regulatory";
import { api } from "@/lib/api";

export const metadata: Metadata = {
  title: "Regulatory & Actives · Entopedia",
};

type SearchParams = Promise<{ [key: string]: string | string[] | undefined }>;

// ?tab= (notification links open a tab directly) is only known per request, so the workspace streams in under
// <Suspense> and the rest of the page stays prerendered.
async function Workspace({
  actives,
  registrations,
  searchParams,
}: {
  actives: Active[];
  registrations: Registration[];
  searchParams: SearchParams;
}) {
  const query = await searchParams;
  const tab = typeof query.tab === "string" ? query.tab : undefined;
  return <RegulatoryWorkspace actives={actives} registrations={registrations} initialTab={tab} />;
}

export default async function RegulatoryActivesPage({ searchParams }: { searchParams: SearchParams }) {
  const [actives, registrations] = await Promise.all([api.actives(), api.registrations()]);
  return (
    <>
      <div>
        <h1 className="text-2xl font-semibold text-ink">Regulatory &amp; Actives</h1>
        <p className="mt-1 text-sm text-gray-500">
          Actives watch, registration monitor, ingredients watch and registration radar
        </p>
      </div>
      <Suspense fallback={null}>
        <Workspace actives={actives} registrations={registrations} searchParams={searchParams} />
      </Suspense>
    </>
  );
}
