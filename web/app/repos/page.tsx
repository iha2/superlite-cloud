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
import { relTime } from "@/components/RunsTable";
import styles from "@/components/StatusBadge.module.css";
import { wsApi } from "@/lib/apiWorkspace";
import { useMe } from "@/lib/useMe";
import type { Repo, RepoCheck } from "@/lib/types";
import { repoHref } from "@/lib/repoHref";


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

export default function ReposPage() {
  const me = useMe();
  const [repos, setRepos] = useState<Repo[]>([]);
  const [url, setUrl] = useState("");
  const [check, setCheck] = useState<RepoCheck | null>(null);
  const [checkedUrl, setCheckedUrl] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [addError, setAddError] = useState<string | null>(null);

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
    setUrl("");
    setCheck(null);
    await load();
  }
  async function recheck(url: string) {
    const r = await wsApi.recheckRepo(url);
    if (r.error) setError(r.error);
    await load();
  }
  async function remove(url: string) {
    const r = await wsApi.removeRepo(url);
    if (r.error) setError(r.error);
    else setError(null);
    await load();
  }

  if (!me) return null;
  const isAdmin = me.role === "admin";
  const canAdd = !!check && check.read && !check.error && checkedUrl === url.trim() && !!url.trim();

  return (
    <AppShell me={me}>
      <VStack gap={4}>
        <Heading level={1}>Repos</Heading>
        {error && <Banner status="error" title={error} />}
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
            { key: "live_runs", header: "Live runs" },
            {
              key: "last_run",
              header: "Last run",
              renderCell: (r: Repo) => <Text>{r.last_run ? relTime(r.last_run) : "never"}</Text>,
            },
            { key: "read", header: "Access", renderCell: (r: Repo) => <Access repo={r} /> },
            {
              key: "url",
              header: "",
              renderCell: (r: Repo) => (
                <HStack gap={2}>
                  <Button label="Recheck" size="sm" clickAction={() => recheck(r.url)} />
                  {isAdmin && r.source !== "history" && (
                    <Button label="Remove" size="sm" variant="destructive" clickAction={() => remove(r.url)} />
                  )}
                </HStack>
              ),
            },
          ]}
          emptyState={<Empty>No repos yet</Empty>}
        />
        <Heading level={2}>Add a repo</Heading>
        <HStack gap={2} align="end">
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
      </VStack>
    </AppShell>
  );
}
