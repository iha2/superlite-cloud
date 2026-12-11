"use client";

import { useEffect, useState } from "react";
import { useParams } from "next/navigation";
import { Button } from "@astryxdesign/core/Button";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Text } from "@astryxdesign/core/Text";
import { VStack } from "@astryxdesign/core/VStack";
import { AppShell } from "@/components/AppShell";
import { RunsTable } from "@/components/RunsTable";
import { api } from "@/lib/api";
import { wsApi } from "@/lib/apiWorkspace";
import { useRuns } from "@/lib/sse";
import type { Me, Repo } from "@/lib/types";

export default function RepoDetailPage() {
  const params = useParams<{ name: string | string[] }>();
  const parts = Array.isArray(params.name) ? params.name : [params.name];
  const name = parts.map(decodeURIComponent).join("/");
  const [me, setMe] = useState<Me | null>(null);
  const [repo, setRepo] = useState<Repo | null>(null);
  const team = useRuns("team");

  useEffect(() => {
    api.me().then(setMe);
    wsApi.repos().then((l) => setRepo(l.find((r) => r.name === name) ?? null));
  }, [name]);

  if (!me) return null;
  const runs = team.runs.filter((r) => r.repo === name);
  return (
    <AppShell me={me}>
      <VStack gap={4}>
        <HStack gap={3} justify="between" align="center">
          <Heading level={1}>{name}</Heading>
          <Button
            label="New run here"
            variant="primary"
            href={`/runs/new?repo=${encodeURIComponent(name)}`}
          />
        </HStack>
        {repo && <Text color="secondary">Default branch {repo.default_branch}</Text>}
        <RunsTable runs={runs} />
      </VStack>
    </AppShell>
  );
}
