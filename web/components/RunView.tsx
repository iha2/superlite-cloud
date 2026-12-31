"use client";
import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { useParams, useRouter } from "next/navigation";
import { Stack } from "@astryxdesign/core/Stack";
import { Text } from "@astryxdesign/core/Text";
import { Heading } from "@astryxdesign/core/Heading";
import { Badge } from "@astryxdesign/core/Badge";
import styles from "@/components/StatusBadge.module.css";
import { Button } from "@astryxdesign/core/Button";
import { TextInput } from "@astryxdesign/core/TextInput";
import { TextArea } from "@astryxdesign/core/TextArea";
import { Banner } from "@astryxdesign/core/Banner";
import { Card } from "@astryxdesign/core/Card";
import { Dialog } from "@astryxdesign/core/Dialog";
import { Link } from "@astryxdesign/core/Link";
import { Markdown } from "@astryxdesign/core/Markdown";
import { Tab, TabList } from "@astryxdesign/core/TabList";
import { AppShell } from "@/components/AppShell";
import { RunFeed, safePrUrl } from "@/components/RunFeed";
import { runHint, runLabel } from "@/components/RunsTable";
import { SharingPanel } from "@/components/SharingPanel";
import { FilesPanel } from "@/components/FilesPanel";
import { GiveDialog } from "@/components/GiveDialog";
import { api } from "@/lib/api";
import { opRunClient, userRunClient, type RunClient } from "@/lib/runClient";
import { useRunFeed } from "@/lib/sse";
import { useMe } from "@/lib/useMe";
import type { PlanDoc, RunDetail } from "@/lib/types";

type TabId = "overview" | "plan" | "files" | "feed" | "sharing";
const TAB_LABEL: Record<TabId, string> = {
  overview: "Overview",
  plan: "Plan",
  files: "Files",
  feed: "Feed",
  sharing: "Sharing",
};

const FINAL = ["done", "failed", "cancelled"];
const POLL_MS = 10_000;

function decodeRef(parts: string | string[] | undefined): string {
  const list = Array.isArray(parts) ? parts : parts ? [parts] : [];
  return list
    .map((p) => {
      try {
        return decodeURIComponent(p);
      } catch {
        return p;
      }
    })
    .join("/");
}

const baseName = (path: string) => path.split("/").pop() || path;

const KIND_ORDER: Record<PlanDoc["kind"], number> = { review: 0, feature: 1, machine: 2, other: 3 };
const KIND_LABEL: Partial<Record<PlanDoc["kind"], string>> = {
  review: "Review plan",
  feature: "Feature plan",
  machine: "Machine plan",
};
const tabLabel = (p: PlanDoc) => KIND_LABEL[p.kind] ?? baseName(p.path);

// Review, feature, machine, then other files by name.
function sortPlans(plans: PlanDoc[]): PlanDoc[] {
  return [...plans].sort(
    (a, b) =>
      KIND_ORDER[a.kind] - KIND_ORDER[b.kind] || baseName(a.path).localeCompare(baseName(b.path)),
  );
}

// Plan files rendered as markdown. Astryx Markdown renders raw HTML as text,
// so no HTML option is passed. Mermaid blocks stay shown as code.
function PlanReader({ plans, tall }: { plans: PlanDoc[]; tall?: boolean }) {
  const [sel, setSel] = useState(plans[0]?.path ?? "");
  const cur = plans.find((p) => p.path === sel) ?? plans[0];
  const panelId = useId();
  if (!cur) return null;
  return (
    <Stack gap={2}>
      <TabList value={cur.path} onChange={setSel} hasDivider role="tablist">
        {plans.map((p) => (
          <Tab key={p.path} value={p.path} label={tabLabel(p)} panelId={panelId} />
        ))}
      </TabList>
      <Text type="supporting">{cur.path}</Text>
      <div
        id={panelId}
        role="tabpanel"
        data-testid={tall ? "plan-reader-full" : "plan-reader"}
        style={{ maxHeight: tall ? "calc(90vh - 10rem)" : "60vh", overflow: "auto" }}
      >
        <Markdown headingLevelStart={3} contentWidth="100%">
          {cur.markdown}
        </Markdown>
      </div>
    </Stack>
  );
}

function PlanCard({ plans, awaitingApproval }: { plans: PlanDoc[]; awaitingApproval: boolean }) {
  const [full, setFull] = useState(false);
  const sorted = sortPlans(plans);
  const hint = awaitingApproval && !sorted.some((p) => p.kind === "machine");
  return (
    <Card padding={4}>
      <Stack gap={3}>
        <Stack direction="horizontal" gap={2} align="center" justify="between">
          <Heading level={2}>Plan</Heading>
          <Button label="Open full plan" onClick={() => setFull(true)} />
        </Stack>
        <PlanReader plans={sorted} />
        {hint ? <Text type="supporting">Machine plan appears after approval</Text> : null}
      </Stack>
      <Dialog isOpen={full} onOpenChange={setFull} width="90vw" maxHeight="90vh">
        <Stack gap={3}>
          <Stack direction="horizontal" gap={2} align="center" justify="between">
            <Heading level={2}>Plan</Heading>
            <Button label="Close" onClick={() => setFull(false)} />
          </Stack>
          {full ? <PlanReader plans={sorted} tall /> : null}
        </Stack>
      </Dialog>
    </Card>
  );
}

function DeleteRun({ runRef, remove, onDeleted }: { runRef: string; remove: RunClient["remove"]; onDeleted: () => void }) {
  const [open, setOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const close = (v: boolean) => {
    setOpen(v);
    if (!v) setError(null);
  };
  const confirm = async () => {
    if (busy) return;
    setBusy(true);
    const r = await remove(runRef);
    setBusy(false);
    if (r.error) {
      setError(r.error);
      return;
    }
    close(false);
    onDeleted();
  };
  return (
    <>
      <Button label="Delete run" variant="destructive" size="sm" onClick={() => setOpen(true)} />
      <Dialog isOpen={open} onOpenChange={close}>
        <Stack gap={3}>
          <Heading level={2}>Delete run</Heading>
          <Text>The run and its feed are removed. Credit for who started it stays in Insights.</Text>
          {error ? <Banner status="error" title={error} /> : null}
          <Stack direction="horizontal" gap={2}>
            <Button label="Delete" variant="destructive" onClick={() => void confirm()} />
            <Button label="Cancel" onClick={() => close(false)} />
          </Stack>
        </Stack>
      </Dialog>
    </>
  );
}

/** The run detail view. With `ws` (a workspace id) it is an operator's view of a run in that workspace: no files, sharing or give. */
export function RunView({ ws }: { ws?: string }) {
  const router = useRouter();
  const params = useParams<{ ref: string[] }>();
  const ref = decodeRef(params?.ref);
  const client: RunClient = useMemo(() => (ws ? opRunClient(ws) : userRunClient), [ws]);
  const me = useMe();
  const [run, setRun] = useState<RunDetail | null>(null);
  const [plans, setPlans] = useState<PlanDoc[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [nudge, setNudge] = useState("");
  const [answer, setAnswer] = useState("");
  const [tab, setTab] = useState<TabId>("overview");
  const tabsId = useId();

  // Each load takes a generation; only the newest one may write state. A ref or client change and
  // unmount bump it too, so a response that arrives late is dropped.
  const generation = useRef(0);
  useEffect(
    () => () => {
      generation.current += 1;
    },
    [ref, client],
  );
  // `row`: the run as just fetched, so it is not asked for twice.
  const load = useCallback(async (row?: RunDetail) => {
    const mine = ++generation.current;
    const r = row ?? (await client.run(ref));
    if (mine !== generation.current) return;
    const p = r && r.access !== "none" ? await client.plans(ref) : [];
    if (mine !== generation.current) return;
    setPlans(p);
    setRun(r);
    setLoaded(true);
  }, [ref, client]);

  // An operator view fetches nothing until the session is known to be an operator's.
  const allowed = !ws || !!me?.operator;
  useEffect(() => {
    if (allowed) void load();
  }, [load, allowed]);

  const canSee = !!run && run.access !== "none";
  const { events, open } = useRunFeed(ref, canSee, ws, canSee ? run : undefined);

  // A status change or a preview announce (new or relabelled) changes the header, so either refetches the run.
  // Others may follow it in the same batch, so it is looked for from the end.
  const lastId = events.findLast((e) => e.kind === "status" || e.kind === "preview")?.id ?? null;
  useEffect(() => {
    if (lastId !== null) void load();
  }, [lastId, load]);

  // A finished run can be reopened, or get a notice, after its stream has ended, so its row is polled while the page is
  // visible. A changed row is loaded like any other, so an older load or poll still in flight is dropped and the plans
  // are refreshed too; an unchanged row or a failed poll leaves the page and any load in flight alone. One poll at a
  // time, and none loads once the effect is cleaned up.
  const finished = canSee && FINAL.includes(run.status);
  useEffect(() => {
    if (!finished) return;
    let busy = false;
    let gone = false;
    const poll = setInterval(async () => {
      if (busy || document.visibilityState === "hidden") return;
      busy = true;
      try {
        const mine = generation.current;
        const r = await client.run(ref);
        if (gone || mine !== generation.current || !r) return;
        if (r.status !== run?.status || r.updated !== run?.updated || r.last_event !== run?.last_event) await load(r);
      } finally {
        busy = false;
      }
    }, POLL_MS);
    return () => {
      gone = true;
      clearInterval(poll);
    };
  }, [finished, run?.status, run?.updated, run?.last_event, client, ref, load]);

  const given = useCallback(
    async () => {
      const id = run?.id;
      const next = id ? await api.run(id) : null;
      if (next && id && next.access !== "none") {
        setRun(next);
        router.push(`/runs/${encodeURIComponent(id)}`);
      } else {
        router.push("/runs");
      }
    },
    [router, run?.id],
  );

  const act = async (p: Promise<{ error?: string }>) => {
    const r = await p;
    setError(r.error ?? null);
    await load();
    return r;
  };

  const body = () => {
    if (!loaded) return <Text type="supporting">Loading…</Text>;
    if (!run) return <Banner status="error" title="Run not found" />;
    if (run.access === "none") {
      return (
        <Stack gap={2}>
          <Heading level={1}>{run.name}</Heading>
          <TabList value="overview" onChange={() => {}} hasDivider role="tablist">
            <Tab value="overview" label={TAB_LABEL.overview} panelId={`${tabsId}-overview`} />
          </TabList>
          <div id={`${tabsId}-overview`} role="tabpanel">
            <Stack gap={3}>
              <Text>{`Only ${run.owner_handle} and the people they share this run with can see its details.`}</Text>
              {me?.role === "admin" && !ws ? <GiveDialog runRef={ref} onDone={given} /> : null}
            </Stack>
          </div>
        </Stack>
      );
    }
    const active = !FINAL.includes(run.status);
    const canAct = run.access === "edit" || run.access === "owner";
    const canManage = run.access === "owner" || me?.role === "admin";
    const tabs: TabId[] = ws ? ["overview", "plan", "feed"] : ["overview", "plan", "files", "feed"];
    if (run.access === "owner" && !ws) tabs.push("sharing");
    const cur: TabId = tabs.includes(tab) ? tab : "overview";
    return (
      <Stack gap={4}>
        <Stack direction="horizontal" gap={2} align="center" justify="between" data-testid="run-header">
          <Stack direction="horizontal" gap={2} align="center">
            <Heading level={1}>{run.name}</Heading>
            <span title={runHint(run)}>
              <Badge label={runLabel(run)} className={styles.square} />
            </span>
          </Stack>
          {canManage ? (
            <Stack direction="horizontal" gap={2} align="center" data-testid="run-header-actions">
              {ws ? null : <GiveDialog runRef={ref} onDone={given} />}
              {!active ? <DeleteRun runRef={ref} remove={client.remove} onDeleted={() => router.push(ws ? `/operator/${encodeURIComponent(ws)}` : "/runs")} /> : null}
            </Stack>
          ) : null}
        </Stack>
        <Text type="supporting">
          {`Started by ${run.started_by} · owned by ${run.owner_handle} · ${run.repo} · ${run.agent}`}
        </Text>
        {(run.previews ?? []).length > 0 ? (
          <Stack gap={1} data-testid="run-previews">
            {(run.previews ?? []).map((pv) => (
              <Stack key={`${pv.port}-${pv.url}`} direction="horizontal" gap={2} align="center">
                <Text type="supporting">{`Preview: ${pv.label || pv.port}`}</Text>
                {/^https?:\/\//i.test(pv.url) ? (
                  <Link href={pv.url} target="_blank" rel="noopener">{pv.url}</Link>
                ) : null}
                <Badge label={pv.live ? "live" : "stopped"} className={styles.square} />
              </Stack>
            ))}
          </Stack>
        ) : null}
        <TabList value={cur} onChange={(v: string) => setTab(v as TabId)} hasDivider role="tablist">
          {tabs.map((t) => (
            <Tab key={t} value={t} label={TAB_LABEL[t]} panelId={`${tabsId}-${t}`} />
          ))}
        </TabList>
        <div id={`${tabsId}-${cur}`} role="tabpanel">
          {error ? <Banner status="error" title={error} /> : null}
          {cur === "overview" ? (
            <Stack gap={4}>
              {run.doing ? <Text>{run.doing}</Text> : null}
              {run.error ? <Banner status="error" title={run.error} /> : null}
              {safePrUrl(run.result?.pr_url) ? (
                <Link href={run.result?.pr_url} target="_blank" rel="noopener noreferrer">Pull request</Link>
              ) : null}
              {(run.status === "done" || run.status === "failed") && run.result?.fetch ? (
                <Stack gap={1}>
                  <Text type="label">Result</Text>
                  <Text type="code">{run.result.fetch}</Text>
                </Stack>
              ) : null}
              {run.status === "done" && run.result?.author ? (
                <Stack gap={1}>
                  <Text type="label">Credit</Text>
                  <Text>{`Author ${run.result.author} · committer ${run.result.committer ?? ""}`}</Text>
                  {run.result.pr_note ? <Text>{run.result.pr_note}</Text> : null}
                </Stack>
              ) : null}
              {canAct && active && run.waiting_on === "question" ? (
                <Stack gap={2}>
                  <Text>{run.question ?? "The agent has a question."}</Text>
                  <TextInput label="Answer" value={answer} onChange={setAnswer} />
                  <Button
                    label="Send answer"
                    variant="primary"
                    onClick={async () => {
                      const r = await act(client.respond(ref, answer));
                      if (!r.error) setAnswer("");
                    }}
                  />
                </Stack>
              ) : null}
              {canAct && active && run.waiting_on === "plan" ? (
                <Text>Plan awaiting approval: open the Plan tab to review and approve.</Text>
              ) : null}
              {canAct && active ? (
                <Stack direction="horizontal" gap={2}>
                  <Button label="Cancel run" variant="destructive" onClick={() => act(client.cancel(ref))} />
                </Stack>
              ) : null}
            </Stack>
          ) : null}
          {cur === "plan" ? (
            <Stack gap={4}>
              {plans.length > 0 ? (
                <PlanCard plans={plans} awaitingApproval={active && run.waiting_on === "plan"} />
              ) : (
                <Text type="supporting">No plan yet</Text>
              )}
              {canAct && active && run.waiting_on === "plan" ? (
                <Stack gap={2}>
                  <Text>
                    {plans.length > 0
                      ? "Review the plan above, then Approve"
                      : `Plan awaiting approval${run.plan ? `: ${run.plan}` : ""}`}
                  </Text>
                  <Button label="Approve" variant="primary" onClick={() => act(client.approve(ref))} />
                </Stack>
              ) : null}
            </Stack>
          ) : null}
          {cur === "files" ? <FilesPanel runRef={ref} status={run.status} /> : null}
          {cur === "feed" ? (
            <Stack gap={4}>
              <RunFeed events={events} open={open} />
              {canAct && active ? (
                <Stack gap={2}>
                  <TextArea label="Nudge text" value={nudge} onChange={setNudge} rows={2} />
                  <Stack direction="horizontal" gap={2}>
                    <Button
                      label="Send nudge"
                      onClick={async () => {
                        const r = await act(client.nudge(ref, nudge));
                        if (!r.error) setNudge("");
                      }}
                    />
                  </Stack>
                </Stack>
              ) : null}
            </Stack>
          ) : null}
          {cur === "sharing" ? (
            <SharingPanel runRef={ref} shares={run.shares ?? []} onChange={load} />
          ) : null}
        </div>
      </Stack>
    );
  };

  if (!me) return <Text type="supporting">Loading…</Text>;
  if (ws && !me.operator) {
    return (
      <AppShell me={me}>
        <Heading level={1}>Not found</Heading>
      </AppShell>
    );
  }
  return (
    <AppShell me={me}>
      {ws ? (
        <Stack gap={3}>
          <Link href={`/operator/${encodeURIComponent(ws)}`}>← Workspace</Link>
          {body()}
        </Stack>
      ) : (
        body()
      )}
    </AppShell>
  );
}
