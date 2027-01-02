"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Link } from "@astryxdesign/core/Link";
import { Selector } from "@astryxdesign/core/Selector";
import { Table } from "@astryxdesign/core/Table";
import { Empty } from "@/components/Empty";
import { Text } from "@astryxdesign/core/Text";
import { VStack } from "@astryxdesign/core/VStack";
import { CopyBlock, WithMe } from "@/components/AppShell";
import cells from "@/components/Cells.module.css";
import { analyticsApi, type Group } from "@/lib/apiAnalytics";
import { wsApi } from "@/lib/apiWorkspace";
import type { Lesson, Stats } from "@/lib/types";

type Range = "7d" | "30d" | "90d";
const RANGES: { value: Range; label: string }[] = [
  { value: "7d", label: "Last 7 days" },
  { value: "30d", label: "Last 30 days" },
  { value: "90d", label: "Last 90 days" },
];

type By = "person" | "agent" | "repo" | "week";
const BYS: { value: By; label: string }[] = [
  { value: "person", label: "Person" },
  { value: "agent", label: "Agent" },
  { value: "repo", label: "Repo" },
  { value: "week", label: "Week" },
];
const DAYS: Record<Range, number> = { "7d": 7, "30d": 30, "90d": 90 };
const ymd = (t: number) => new Date(t).toISOString().slice(0, 10);
const money = (c: number | null) => (c === null ? "\u2014" : `$${c.toFixed(2)}`);
const sum = (gs: Group[], f: (g: Group) => number) => gs.reduce((n, g) => n + f(g), 0);
const pct = (n: number) => `${Math.round(n * 100)}%`;
const minutes = (n: number | undefined) => (n === undefined ? "-" : `${Math.round(n * 10) / 10} min`);

function InsightsBody({ isAdmin, workspace }: { isAdmin: boolean; workspace: string }) {
  const [range, setRange] = useState<Range>("30d");
  const [by, setBy] = useState<By>("repo");
  // What is on the page, with the range it is for: the parts come from several requests and are never mixed.
  const [shown, setShown] = useState<{ range: object; stats: Stats | null; agents: Group[]; people: Group[]; failed: boolean } | null>(null);
  const [grouped, setGrouped] = useState<{ range: object; by: By; rows: Group[]; failed: boolean } | null>(null);
  const [lessons, setLessons] = useState<Lesson[]>([]);
  const [denied, setDenied] = useState<string | null>(null);

  const range_ = useMemo(() => ({ from: ymd(Date.now() - DAYS[range] * 86400000), to: ymd(Date.now()), workspace }), [range, workspace]);

  useEffect(() => {
    let live = true;
    setDenied(null);
    Promise.all([
      wsApi.stats(range).catch(() => null),
      analyticsApi.query({ ...range_, group_by: "agent" }),
      analyticsApi.query({ ...range_, group_by: "person" }),
    ]).then(([s, a, p]) => {
      if (!live) return;
      setDenied(a.error ?? null);
      setShown({ range: range_, stats: s, agents: a.groups, people: p.groups, failed: !!(a.failed || p.failed) });
    });
    return () => {
      live = false;
    };
  }, [range, range_]);
  useEffect(() => {
    let live = true;
    analyticsApi.query({ ...range_, group_by: by }).then((r) => {
      if (!live) return;
      if (r.error) setDenied(r.error);
      setGrouped({ range: range_, by, rows: r.groups, failed: !!r.failed });
    });
    return () => {
      live = false;
    };
  }, [by, range_]);
  const loadLessons = useCallback(() => wsApi.lessons().then(setLessons), []);
  useEffect(() => {
    loadLessons();
  }, [loadLessons]);

  async function act(fn: () => Promise<{ error?: string }>) {
    await fn();
    await loadLessons();
  }

  const { stats = null, agents = null, people = [] } = shown ?? {};
  const rows = shown && grouped?.range === shown.range && grouped.by === by ? grouped : null;
  const costs = (agents ?? []).map((g) => g.cost_usd).filter((c): c is number => c !== null);
  const totals: [string, string][] = agents
    ? [
        ["Runs", String(sum(agents, (g) => g.runs))],
        ["Done", String(sum(agents, (g) => g.done))],
        ["Failed", String(sum(agents, (g) => g.failed))],
        ["Cancelled", String(sum(agents, (g) => g.cancelled))],
        ["Total minutes", String(Math.round(sum(agents, (g) => g.total_min)))],
        ["Median", minutes(stats?.median_min)],
        ["Cost", costs.length ? money(costs.reduce((n, c) => n + c, 0)) : "\u2014"],
      ]
    : [];
  const origin = typeof window === "undefined" ? "" : window.location.origin;

  return (
    <VStack gap={5}>
      <HStack justify="between" align="center">
        <Heading level={1}>Insights</Heading>
        <HStack gap={3} align="center">
          <Selector
            label="Group by"
            value={by}
            onChange={(v) => setBy((v as By) ?? "repo")}
            options={BYS}
          />
          <Selector
            label="Range"
            value={range}
            onChange={(v) => setRange((v as Range) ?? "30d")}
            options={RANGES}
          />
        </HStack>
      </HStack>
      {denied && <Banner status="error" title={denied} />}
      {shown?.failed && !denied && <Banner status="error" title="Insights could not be loaded" />}
      {agents && !shown?.failed && !denied && (
        <>
          {!stats && <Banner status="error" title="Medians and tiers could not be loaded" />}
          <HStack gap={6} wrap="wrap">
            {totals.map(([k, v]) => (
              <VStack key={k}>
                <Text color="secondary">{k}</Text>
                <Text weight="semibold">{v}</Text>
              </VStack>
            ))}
          </HStack>
          <Heading level={2}>By agent</Heading>
          <div className={cells.wide}>
            <Table
              data={agents}
              idKey="key"
              columns={[
                { key: "key", header: "Agent" },
                { key: "runs", header: "Runs" },
                { key: "done", header: "Done" },
                { key: "total_min", header: "Minutes" },
                {
                  key: "median",
                  header: "Median",
                  renderCell: (a: Group) => <Text>{minutes(stats?.by_agent.find((s) => s.agent === a.key)?.median_min)}</Text>,
                },
                { key: "cost_usd", header: "Cost", renderCell: (a: Group) => <Text>{money(a.cost_usd)}</Text> },
              ]}
              emptyState={<Empty>No agent runs in this range</Empty>}
            />
          </div>
          <Heading level={2}>{`By ${by}`}</Heading>
          <div className={cells.wide}>
            <Table
              data={rows?.rows ?? []}
              idKey="key"
              columns={[
                { key: "key", header: BYS.find((x) => x.value === by)!.label },
                { key: "runs", header: "Runs" },
                { key: "done", header: "Done" },
                { key: "done_rate", header: "Done rate", renderCell: (g: Group) => <Text>{pct(g.done_rate)}</Text> },
                { key: "total_min", header: "Minutes" },
                { key: "cost_usd", header: "Cost", renderCell: (g: Group) => <Text>{money(g.cost_usd)}</Text> },
              ]}
              emptyState={<Empty>{!rows ? "Loading" : rows.failed ? "Not loaded" : "No runs in this range"}</Empty>}
            />
          </div>
          {rows && !rows.failed && rows.range === range_ && (
            <>
              <HStack gap={3} align="center">
                <Link href={analyticsApi.csvUrl({ ...range_, group_by: by })}>Download CSV</Link>
              </HStack>
              <Heading level={2}>Pull this from a script</Heading>
              <CopyBlock text={analyticsApi.curl({ ...range_, group_by: by }, origin)} />
            </>
          )}
          <Heading level={2}>By tier</Heading>
          <Text color="secondary">First pass: finished by the first agent that took the task.</Text>
          <div className={cells.wide}>
            <Table
              data={stats?.by_tier ?? []}
              idKey="tier"
              columns={[
                { key: "tier", header: "Tier" },
                { key: "tasks", header: "Tasks" },
                {
                  key: "first_pass",
                  header: "First pass",
                  renderCell: (t) => <Text>{Math.round(t.first_pass * 100)}%</Text>,
                },
                { key: "avg_min", header: "Avg min", renderCell: (t) => <Text>{t.avg_min.toFixed(1)}</Text> },
              ]}
              emptyState={<Empty>{stats ? "No tiered tasks in this range" : "Not loaded"}</Empty>}
            />
          </div>
          <Heading level={2}>People</Heading>
          <div className={cells.wide}>
            <Table
              data={people}
              idKey="key"
              columns={[
                {
                  key: "key",
                  header: "Person",
                  renderCell: (p: Group) => <Text>{p.removed ? `${p.key} (removed)` : p.key}</Text>,
                },
                { key: "runs", header: "Started" },
                { key: "done", header: "Done" },
                { key: "done_rate", header: "Done rate", renderCell: (p: Group) => <Text>{pct(p.done_rate)}</Text> },
                { key: "total_min", header: "Time (min)" },
                { key: "pushed", header: "Pushed" },
              ]}
              emptyState={<Empty>No people yet</Empty>}
            />
          </div>
        </>
      )}
      <Heading level={2}>Lessons</Heading>
      <div className={cells.wide}>
        <Table
          data={lessons}
          idKey="id"
          columns={[
            { key: "text", header: "Lesson" },
            { key: "state", header: "State" },
            { key: "from_run", header: "From run", renderCell: (l: Lesson) => <Text>{l.from_run ?? ""}</Text> },
            {
              key: "id",
              header: "",
              renderCell: (l: Lesson) =>
                isAdmin ? (
                  <HStack gap={2}>
                    {l.state === "pending" && (
                      <Button label="Approve" size="sm" clickAction={() => act(() => wsApi.approveLesson(l.id))} />
                    )}
                    {l.state !== "withdrawn" && (
                      <Button
                        label="Withdraw"
                        size="sm"
                        variant="destructive"
                        clickAction={() => act(() => wsApi.withdrawLesson(l.id))}
                      />
                    )}
                  </HStack>
                ) : null,
            },
          ]}
          emptyState={<Empty>No lessons yet</Empty>}
        />
      </div>
    </VStack>
  );
}

export default function InsightsPage() {
  return <WithMe>{(me) => me.workspace_id
    ? <InsightsBody isAdmin={me.role === "admin"} workspace={me.workspace_id} />
    : null}</WithMe>;
}
