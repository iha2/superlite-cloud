"use client";

import { useCallback, useEffect, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Link } from "@astryxdesign/core/Link";
import { Table } from "@astryxdesign/core/Table";
import { Empty } from "@/components/Empty";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import { AppShell } from "@/components/AppShell";
import cells from "@/components/Cells.module.css";
import { Confirm } from "@/components/Confirm";
import { relTime } from "@/components/RunsTable";
import styles from "@/components/StatusBadge.module.css";
import { wsApi } from "@/lib/apiWorkspace";
import { useMe } from "@/lib/useMe";
import type { Repo, RepoCheck, Status } from "@/lib/types";
import { repoHref } from "@/lib/repoHref";
import { canonicalRepo, sameRepo } from "@/lib/repoName";
import { useRuns } from "@/lib/sse";

const FINAL: Status[] = ["done", "failed", "cancelled"];
const NO_PUSH = "Runs cannot push here. Connect a git host in Settings.";

function Access({ repo }: { repo: Repo }) {
  const label = (name: string, value: boolean | null) => `${name} ${value === null ? "unknown" : value ? "ok" : "no"}`;
  return (
    <VStack gap={1}>
      {repo.error ? (
        <Badge label={repo.error} variant="error" className={styles.square} />
      ) : (
        <HStack gap={1}>
          <Badge label={label("read", repo.read)} variant={repo.read ? "success" : "neutral"} className={styles.square} />
          <Badge label={label("push", repo.push)} variant={repo.push ? "success" : "neutral"} className={styles.square} />
        </HStack>
      )}
      {repo.push === false && (
        <Text color="secondary">
          {NO_PUSH} <Link href="/settings">Open Settings</Link>
        </Text>
      )}
    </VStack>
  );
}

export default function ReposPage() {
  const me = useMe();
  const [repos, setRepos] = useState<Repo[]>([]);
  const [url, setUrl] = useState("");
  const [check, setCheck] = useState<RepoCheck | null>(null);
  const [checkedUrl, setCheckedUrl] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [addError, setAddError] = useState<string | null>(null);

  // What a check in this page said about your own runs' pushes, by repo URL: it depends on your token, so the list has no answer.
  const [pushes, setPushes] = useState<Record<string, boolean | null>>({});
  const [removing, setRemoving] = useState<Repo | null>(null);
  const team = useRuns("team");

  const load = useCallback(() => wsApi.repos().then(setRepos), []);
  useEffect(() => {
    load();
  }, [load]);

  async function runCheck() {
    setError(null);
    setAddError(null);
    setCheck(await wsApi.checkRepo(url.trim()));
    setCheckedUrl(url.trim());
  }
  async function add() {
    setAddError(null);
    const r = await wsApi.addRepo(checkedUrl);
    if (r.error) {
      setAddError(r.error);
      return;
    }
    const added = r.repo?.url;
    if (added && check) setPushes((p) => ({ ...p, [added]: check.push }));
    setUrl("");
    setCheck(null);
    await load();
  }
  async function recheck(url: string) {
    const r = await wsApi.recheckRepo(url);
    if (r.error) setError(r.error);
    else setPushes((p) => ({ ...p, [url]: r.push ?? null }));
    await load();
  }
  async function remove(url: string) {
    const r = await wsApi.removeRepo(url);
    if (r.error) setError(r.error);
    else setError(null);
    await load();
  }

  // The server's count stands until the team's runs arrive; after that the live stream decides.
  const liveRuns = (repo: Repo) =>
    team.loaded
      ? team.runs.filter((r) => !FINAL.includes(r.status) && sameRepo(r.repo, repo, repo.name)).length
      : repo.live_runs;

  if (!me) return null;
  const isAdmin = me.role === "admin";
  const canAdd = !!check && check.read && !check.error && checkedUrl === url.trim() && !!url.trim();

  return (
    <AppShell me={me}>
      <VStack gap={4}>
        <Heading level={1}>Repos</Heading>
        {error && <Banner status="error" title={error} />}
        <div className={cells.wide}>
          <Table
            data={repos}
            idKey="url"
            columns={[
              {
                key: "name",
                header: "Repo",
                renderCell: (r: Repo) => (
                  <HStack gap={2} align="center">
                    <Link href={repoHref(r.name, r.url)}>{r.name}</Link>
                    {r.source === "history" && (
                      <Badge label="used by runs" variant="neutral" className={styles.square} />
                    )}
                  </HStack>
                ),
              },
              { key: "default_branch", header: "Default" },
              { key: "live_runs", header: "Live runs", renderCell: (r: Repo) => <Text>{liveRuns(r)}</Text> },
              {
                key: "last_run",
                header: "Last run",
                renderCell: (r: Repo) => <Text>{r.last_run ? relTime(r.last_run) : "never"}</Text>,
              },
              { key: "read", header: "Access", renderCell: (r: Repo) => <Access repo={{ ...r, push: r.push ?? pushes[r.url] ?? null }} /> },
              {
                key: "url",
                header: "",
                renderCell: (r: Repo) => (
                  isAdmin && r.source !== "history" && (
                    <HStack gap={2}>
                      <Button label="Recheck" size="sm" clickAction={() => recheck(r.url)} />
                      <Button label="Remove" size="sm" variant="destructive" onClick={() => setRemoving(r)} />
                    </HStack>
                  )
                ),
              },
            ]}
            emptyState={<Empty>No repos yet</Empty>}
          />
        </div>
        <Confirm
          title={removing ? "Remove repo?" : null}
          message={removing ? `${canonicalRepo(removing.url)} leaves the repo list. Past runs stay.` : ""}
          confirmLabel="Remove"
          onClose={() => setRemoving(null)}
          onConfirm={() => {
            const url = removing?.url;
            setRemoving(null);
            if (url) void remove(url);
          }}
        />
        <Heading level={2}>Add a repo</Heading>
        <HStack gap={2} align="end" wrap="wrap">
          <TextInput width="20rem" label="Repo URL" value={url} onChange={setUrl} />
          <Button label="Check access" clickAction={runCheck} isDisabled={!url.trim()} />
          <Button label="Add" variant="primary" isDisabled={!canAdd} clickAction={add} />
        </HStack>
        {addError && <Banner status="error" title={addError} />}
        {check && (
          <Text color="secondary">
            {check.error
              ? check.error
              : `read ${check.read ? "ok" : "no"}, push ${check.push === null ? "unknown" : check.push ? "ok" : "no"}${
                  check.default_branch ? `, default branch ${check.default_branch}` : ""
                }`}
          </Text>
        )}
        {check && !check.error && check.push === false && <Text color="secondary">{NO_PUSH}</Text>}
      </VStack>
    </AppShell>
  );
}
