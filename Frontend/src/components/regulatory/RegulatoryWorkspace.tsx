"use client";

import { useState } from "react";
import { TabBar } from "@/components/ui/TabBar";
import type { Active, Registration } from "@/data/regulatory";
import { ActivesWatch } from "./ActivesWatch";
import { IngredientsWatch } from "./IngredientsWatch";
import { RegistrationMonitor } from "./RegistrationMonitor";
import { RegistrationRadar } from "./RegistrationRadar";

const tabs = ["Actives Watch", "Registration Monitor", "Ingredients Watch", "Registration Radar"] as const;
type Tab = (typeof tabs)[number];

/** ?tab= values that open a tab directly (notification links use ?tab=radar). */
const tabParam: Record<string, Tab> = {
  actives: "Actives Watch",
  monitor: "Registration Monitor",
  ingredients: "Ingredients Watch",
  radar: "Registration Radar",
};

export function RegulatoryWorkspace({
  actives,
  registrations,
  initialTab,
}: {
  actives: Active[];
  registrations: Registration[];
  initialTab?: string;
}) {
  const [tab, setTab] = useState<Tab>(tabParam[initialTab ?? ""] ?? "Actives Watch");

  return (
    <>
      <TabBar tabs={tabs} value={tab} onChange={setTab} label="Regulatory views" />
      {tab === "Actives Watch" && <ActivesWatch actives={actives} />}
      {tab === "Registration Monitor" && <RegistrationMonitor filings={registrations} />}
      {tab === "Ingredients Watch" && <IngredientsWatch />}
      {tab === "Registration Radar" && <RegistrationRadar />}
    </>
  );
}
