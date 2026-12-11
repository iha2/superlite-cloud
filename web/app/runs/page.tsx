"use client";

import { useEffect, useState } from "react";
import { Heading } from "@astryxdesign/core/Heading";
import { Button } from "@astryxdesign/core/Button";
import { HStack } from "@astryxdesign/core/HStack";
import { Selector } from "@astryxdesign/core/Selector";
import { Tab, TabList } from "@astryxdesign/core/TabList";
import { Text } from "@astryxdesign/core/Text";
import { VStack } from "@astryxdesign/core/VStack";
import { AppShell } from "@/components/AppShell";
import { RunsTable } from "@/components/RunsTable";
import { api } from "@/lib/api";
import { useRuns } from "@/lib/sse";
import type { Me } from "@/lib/types";

type Scope = "team" | "mine" | "shared";
const STATUSES = ["all", "queued", "running", "waiting", "done", "failed", "cancelled"];

export default function RunsPage() {
  const [me, setMe] = useState<Me | null>(null);
  const [scope, setScope] = useState<Scope>("team");
  const [status, setStatus] = useState("all");
  const team = useRuns("team");

  useEffect(() => {
    api.me().then(setMe);
  }, []);

  if (!me) return null;
  const mine = { ...team, runs: team.runs.filter((r) => r.owner_handle === me.handle) };
  const shared = {
    ...team,
    runs: team.runs.filter(
      (r) => (r.access === "view" || r.access === "edit") && r.owner_handle !== me.handle,
    ),
  };
  const cur = { team, mine, shared }[scope];
  const runs = status === "all" ? cur.runs : cur.runs.filter((r) => r.status === status);

  return (
    <AppShell me={me}>
      <VStack gap={4}>
        <HStack gap={3} justify="between" align="center">
          <Heading level={1}>Runs</Heading>
          <HStack gap={3} align="center">
            {cur.live && <Text color="secondary">live</Text>}
            <Button label="New run" variant="primary" href="/runs/new" />
          </HStack>
        </HStack>
        <HStack gap={4} justify="between" align="center">
          <TabList value={scope} onChange={(v) => setScope(v as Scope)} hasDivider>
            <Tab value="team" label={`Team (${team.runs.length})`} />
            <Tab value="mine" label={`Mine (${mine.runs.length})`} />
            <Tab value="shared" label={`Shared with me (${shared.runs.length})`} />
          </TabList>
          <Selector
            label="Status"
            value={status}
            onChange={(v) => setStatus(v ?? "all")}
            options={STATUSES.map((s) => ({ value: s, label: s === "all" ? "All statuses" : s }))}
          />
        </HStack>
        <RunsTable runs={runs} />
      </VStack>
    </AppShell>
  );
}
