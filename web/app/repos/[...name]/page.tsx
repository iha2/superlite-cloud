"use client";

import { useCallback, useEffect, useState, useRef } from "react";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Link } from "@astryxdesign/core/Link";
import { Table } from "@astryxdesign/core/Table";
import { Text } from "@astryxdesign/core/Text";
import { Timestamp } from "@astryxdesign/core/Timestamp";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import { AppShell } from "@/components/AppShell";
import cells from "@/components/Cells.module.css";
import { Confirm } from "@/components/Confirm";
import { Empty } from "@/components/Empty";
import { RunsTable } from "@/components/RunsTable";
import styles from "@/components/StatusBadge.module.css";
import { wsApi, type RepoBranch } from "@/lib/apiWorkspace";
import { canonicalRepo, sameRepo } from "@/lib/repoName";
import { useRuns } from "@/lib/sse";
import { useMe } from "@/lib/useMe";
import type { Repo } from "@/lib/types";

function Access({ repo }: { repo: Repo }) {
  if (repo.error) return <Badge label={repo.error} variant="error" className={styles.square} />;
  const label = (name: string, value: boolean | null) => `${name} ${value === null ? "unknown" : value ? "ok" : "no"}`;
  return (
    <HStack gap={1}>
      <Badge label={label("read", repo.read)} variant={repo.read ? "success" : "neutral"} className={styles.square} />
      <Badge label={label("push", repo.push)} variant={repo.push ? "success" : "neutral"} className={styles.square} />
    </HStack>
  );
}

export default function RepoDetailPage() {
  const params = useParams<{ name: string | string[] }>();
  const parts = Array.isArray(params.name) ? params.name : [params.name];
  const name = parts.join("/");
  const me = useMe();
  const [repo, setRepo] = useState<Repo | null>(null);
  const [branch, setBranch] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [pushed, setPushed] = useState<{ url: string; list: RepoBranch[] } | null>(null);
  const [removing, setRemoving] = useState(false);
  const router = useRouter();
  const team = useRuns("team");

  const saved = useRef<{ url?: string; start: string }>({ start: "" });
  const url = useSearchParams().get("url");
  const wanted = useRef(0); // bumped by another address: a list asked for the last one is not this one's
  const load = useCallback(() => {
    const mine = wanted.current;
    return wsApi.repos().then((l) => {
      if (mine !== wanted.current) return;
      const named = l.filter((r) => r.name === name);
      // An address that names a URL means that repo only, never one of the same name on another host.
      const found = (url ? named.find((r) => r.url === url) : named[0]) ?? null;
      setRepo(found);
      const was = saved.current;
      const now = { url: found?.url, start: found?.start_branch ?? "" };
      saved.current = now;
      // A branch typed but not saved yet outlives a recheck.
      setBranch((cur) => (cur === was.start || was.url !== now.url ? now.start : cur));
    });
  }, [name, url]);
  useEffect(() => {
    load();
    return () => {
      wanted.current += 1;
      setRepo(null); // no Recheck or Remove of the last repo under the new address
      setRemoving(false);
    };
  }, [load]);

  const repoUrl = repo?.url;
  useEffect(() => {
    if (!repoUrl) return;
    let live = true;
    Promise.resolve()
      .then(() => wsApi.repoBranches(repoUrl))
      .then(
        (list) => live && setPushed({ url: repoUrl, list }),
        () => {}, // the section stays away when the list cannot be read
      );
    return () => {
      live = false;
    };
  }, [repoUrl]);

  // Whether your own runs could push here; it depends on your token, so the repo itself does not say.
  const [canPush, setCanPush] = useState<{ url: string; push: boolean | null } | null>(null);
  const answers = useRef(0); // rechecks answered: a question asked before one must not overwrite it
  useEffect(() => {
    if (!repoUrl) return;
    let live = true;
    const asked = answers.current;
    Promise.resolve()
      .then(() => wsApi.repoPush(repoUrl))
      .then(
        (push) => live && asked === answers.current && setCanPush({ url: repoUrl, push }),
        () => {}, // unknown, as before
      );
    return () => {
      live = false;
    };
  }, [repoUrl]);
  const push = repo?.push ?? (canPush && canPush.url === repoUrl ? canPush.push : null);

  async function recheck(url: string) {
    const r = await wsApi.recheckRepo(url);
    setError(r.error ?? null);
    if (!r.error) {
      answers.current += 1;
      setCanPush({ url, push: r.push ?? null });
    }
    await load();
  }
  async function remove(url: string) {
    const r = await wsApi.removeRepo(url);
    if (r.error) setError(r.error);
    else router.push("/repos");
  }

  async function saveBranch(url: string) {
    const sent = branch;
    const start = sent.trim();
    const r = await wsApi.setStartBranch(url, start || null);
    setError(r.error ?? null);
    if (r.error) return;
    // What was typed during the save stays, also when it is the old name again.
    saved.current = { url, start };
    setBranch((cur) => (cur === sent ? start : cur));
    await load();
  }

  if (!me) return null;
  const runs = team.runs.filter((r) => sameRepo(r.repo, repo, name));
  return (
    <AppShell me={me}>
      <VStack gap={4}>
        <HStack>
          <Link href="/repos">‹ Repos</Link>
        </HStack>
        <HStack gap={3} justify="between" align="center">
          <Heading level={1}>{name}</Heading>
          <HStack gap={2}>
            {repo && repo.source !== "history" && me.role === "admin" && (
              <>
                <Button label="Recheck" clickAction={() => recheck(repo.url)} />
                <Button label="Remove" variant="destructive" onClick={() => setRemoving(true)} />
              </>
            )}
            {/* only for a known repo: the New run page takes a bare name for the first repo that has it */}
            {repo && (
              <Button label="New run here" variant="primary" href={`/runs/new?repo=${encodeURIComponent(repo.url)}`} />
            )}
          </HStack>
        </HStack>
        {repo && <Access repo={{ ...repo, push }} />}
        {repo && push === false && (
          <Text color="secondary">
            Runs cannot push here. Connect a git host in Settings. <Link href="/settings">Open Settings</Link>
          </Text>
        )}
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
        {pushed && pushed.url === repoUrl && (
          <>
            <Heading level={2}>Pushed branches</Heading>
            <div className={cells.wide}>
              <Table
                data={pushed.list}
                idKey={(b: RepoBranch) => `${b.run_id} ${b.branch}`}
                columns={[
                  {
                    key: "branch",
                    header: "Branch",
                    renderCell: (b: RepoBranch) => <Link href={`/runs/${encodeURIComponent(b.run_id)}`}>{b.branch}</Link>,
                  },
                  { key: "run", header: "Run" },
                  { key: "at", header: "Pushed", renderCell: (b: RepoBranch) => (b.at ? <Timestamp value={b.at} format="relative" /> : <Text>unknown</Text>) },
                ]}
                emptyState={<Empty>No pushed branches yet</Empty>}
              />
            </div>
          </>
        )}
        {repo && (
          <Confirm
            title={removing ? "Remove repo?" : null}
            message={`${canonicalRepo(repo.url)} leaves the repo list. Past runs stay.`}
            confirmLabel="Remove"
            onClose={() => setRemoving(false)}
            onConfirm={() => {
              setRemoving(false);
              void remove(repo.url);
            }}
          />
        )}
      </VStack>
    </AppShell>
  );
}
