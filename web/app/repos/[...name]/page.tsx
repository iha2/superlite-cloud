"use client";

import { useCallback, useEffect, useState } from "react";
import { useParams } from "next/navigation";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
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
  const name = parts.join("/");
  const me = useMe();
  const [repo, setRepo] = useState<Repo | null>(null);
  const [branch, setBranch] = useState("");
  const [error, setError] = useState<string | null>(null);
  const team = useRuns("team");

  const load = useCallback(() => {
    const url = new URLSearchParams(window.location.search).get("url");
    return wsApi.repos().then((l) => {
      const named = l.filter((r) => r.name === name);
      const found = (url ? named.find((r) => r.url === url) : undefined) ?? named[0] ?? null;
      setRepo(found);
      setBranch(found?.start_branch ?? "");
    });
  }, [name]);
  useEffect(() => {
    load();
  }, [load]);

  async function saveBranch(url: string) {
    const r = await wsApi.setStartBranch(url, branch.trim() || null);
    setError(r.error ?? null);
    if (!r.error) await load();
  }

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
        {error && <Banner status="error" title={error} />}
        {repo && repo.source !== "history" && me.role === "admin" && (
          <HStack gap={3} align="end">
            <TextInput
              width="28rem"
              label="Starting branch"
              description={`Runs start here and their PR goes here. Empty: the default branch (${repo.default_branch ?? "unknown"})`}
              value={branch}
              onChange={setBranch}
            />
            <Button label="Save" clickAction={() => saveBranch(repo.url)} />
          </HStack>
        )}
        {repo?.start_branch && me.role !== "admin" && (
          <Text color="secondary">Starting branch {repo.start_branch}</Text>
        )}
        <RunsTable runs={runs} />
      </VStack>
    </AppShell>
  );
}
