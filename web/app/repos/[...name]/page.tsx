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
import { wsApi } from "@/lib/apiWorkspace";
import { sameRepo } from "@/lib/repoName";
import { useRuns } from "@/lib/sse";
import { useMe } from "@/lib/useMe";
import type { Repo } from "@/lib/types";

export default function RepoDetailPage() {
  const params = useParams<{ name: string | string[] }>();
  const parts = Array.isArray(params.name) ? params.name : [params.name];
  const name = parts.map(decodeURIComponent).join("/");
  const me = useMe();
  const [repo, setRepo] = useState<Repo | null>(null);
  const team = useRuns("team");

  useEffect(() => {
    const url = new URLSearchParams(window.location.search).get("url");
    wsApi.repos().then((l) => {
      const named = l.filter((r) => r.name === name);
      setRepo((url ? named.find((r) => r.url === url) : undefined) ?? named[0] ?? null);
    });
  }, [name]);

  if (!me) return null;
  const runs = team.runs.filter((r) => sameRepo(r.repo, repo, name));
  return (
    <AppShell me={me}>
      <VStack gap={4}>
        <HStack gap={3} justify="between" align="center">
          <Heading level={1}>{name}</Heading>
          <Button
            label="New run here"
            variant="primary"
            href={`/runs/new?repo=${encodeURIComponent(repo?.url ?? name)}`}
          />
        </HStack>
        {repo && <Text color="secondary">Default branch {repo.default_branch ?? "unknown"}</Text>}
        <RunsTable runs={runs} />
      </VStack>
    </AppShell>
  );
}
