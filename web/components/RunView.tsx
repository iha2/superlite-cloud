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
import { Timestamp } from "@astryxdesign/core/Timestamp";
import { Tab, TabList } from "@astryxdesign/core/TabList";
import { AppShell, CopyBlock } from "@/components/AppShell";
import { Confirm } from "@/components/Confirm";
import { RunFeed, safePrUrl } from "@/components/RunFeed";
import { runHint, runLabel, statusVariant } from "@/components/RunsTable";
import { SharingPanel } from "@/components/SharingPanel";
import { FilesPanel } from "@/components/FilesPanel";
import { GiveDialog } from "@/components/GiveDialog";
import { api } from "@/lib/api";
import { runsApi } from "@/lib/apiRuns";
import { opRunClient, userRunClient, type RunClient } from "@/lib/runClient";
import { useSerial } from "@/lib/serial";
import { useRunFeed } from "@/lib/sse";
import { useMe } from "@/lib/useMe";
import type { PlanDoc, RunDetail, RunEvent, RunFile } from "@/lib/types";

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

function RunTitle({ run }: { run: RunDetail }) {
  return (
    <Stack direction="horizontal" gap={2} align="center">
      <Heading level={1}>{run.name}</Heading>
      <span title={runHint(run)}>
        <Badge label={runLabel(run)} variant={statusVariant(run.status)} className={styles.square} />
      </span>
    </Stack>
  );
}

function RunMeta({ run }: { run: RunDetail }) {
  return (
    <>
      <Text type="supporting">
        {`Started by ${run.started_by} · owned by ${run.owner_handle} · ${run.repo} · ${run.agent}`}
      </Text>
      <Stack direction="horizontal" gap={2} align="center">
        {run.created ? (
          <>
            <Text type="supporting">Started</Text>
            <Timestamp value={run.created} />
          </>
        ) : null}
        {run.updated ? (
          <>
            <Text type="supporting">Updated</Text>
            <Timestamp value={run.updated} />
          </>
        ) : null}
      </Stack>
    </>
  );
}

// A nudge sent from this page; `after` is the newest event id known when it was sent.
type SentNudge = { key: number; text: string; after: number };

// The sent nudges that no later nudge event answers; each event answers at most one, and a teammate's answers none.
// The server may change the text (redacted, cut), so an event with such a text answers the oldest when it matches none.
// Any other text that matches none was sent elsewhere, such as from your other tab.
const CHANGED = /\[redacted\]|\*\*\*|…$/;
function unanswered(sent: SentNudge[], events: RunEvent[], handle: string): SentNudge[] {
  let left = sent;
  for (const e of events) {
    // A nudge to a run that had just ended reopens it, and the server then says `reopened` instead.
    if (e.kind !== "nudge" && e.kind !== "reopened") continue;
    if (e.data.by && e.data.by !== handle) continue;
    const newer = left.filter((n) => e.id > n.after);
    const hit = newer.find((n) => n.text === e.data.text) ?? (CHANGED.test(String(e.data.text ?? "…")) ? newer[0] : undefined);
    if (hit) left = left.filter((n) => n !== hit);
  }
  return left;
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
  const serial = useSerial();
  const [answer, setAnswer] = useState("");
  const [sent, setSent] = useState<SentNudge[]>([]);
  const [asking, setAsking] = useState(false);
  const [files, setFiles] = useState<{ ref: string; status: string; list: RunFile[]; failed: boolean } | null>(null);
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
  // Bumped by a ref or client change: an action answered after it is not this page's any more.
  const sentFor = useRef(0);
  const sentKey = useRef(0);
  const openRef = useRef(ref);
  openRef.current = ref;
  useEffect(
    () => () => {
      sentFor.current += 1;
    },
    [ref, client],
  );
  // Another run in the same page: nothing of the previous one is shown, typed into it or asked about it. Done
  // while rendering, so no effect sees the old run's access under the new ref.
  const [shownRef, setShownRef] = useState(ref);
  if (shownRef !== ref) {
    setShownRef(ref);
    setRun(null);
    setPlans([]);
    setLoaded(false);
    setError(null);
    setNudge("");
    setAnswer("");
    setSent([]);
    setAsking(false);
  }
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

  // One file list for the Files tab and its count; an operator view has neither. Without the tab open it is asked
  // for only when the server says the run has files: otherwise it answers 404, which the browser logs as an error.
  // The count follows that answer too: a plan's files are gone once the plan is approved.
  const [filesAsk, setFilesAsk] = useState(0);
  // A plan's files and the finished build's are different lists: one never stands in for the other.
  const filesNow = files && files.ref === ref && files.status === run?.status ? files : null;
  const filesFailed = run?.has_files === true && !!filesNow?.failed;
  const openTab = (t: TabId) => {
    setTab(t);
    // Edits sent to a waiting run change its files and nothing else on it, so no event tells of them.
    if (t === "files" && (run?.status === "waiting" || filesFailed)) setFilesAsk((n) => n + 1);
  };
  const wantFiles = run?.has_files === true || tab === "files";
  useEffect(() => {
    if (ws || !canSee || !wantFiles) return;
    let live = true;
    let failed = false;
    const status = run?.status ?? "";
    void Promise.resolve(runsApi.files?.(ref, () => (failed = true))).then((f) => {
      if (live && Array.isArray(f)) setFiles({ ref, status, list: f, failed });
    });
    return () => {
      live = false;
    };
  }, [ref, ws, canSee, wantFiles, filesAsk, run?.status, run?.updated]);

  const ended = !!run && FINAL.includes(run.status);
  useEffect(() => {
    if (ended && sent.length > 0) setSent([]);
  }, [ended, sent]);

  // A run that ends takes its open question with it, so a reopen does not ask it again.
  useEffect(() => {
    if (ended) setAsking(false);
  }, [ended]);

  useEffect(() => {
    if (run?.name) document.title = `${run.name} · Superlite Cloud`;
  }, [run?.name]);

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
    const mine = sentFor.current;
    const r = await p;
    // `stale`: the page shows another run now, which this answer says nothing about.
    if (mine !== sentFor.current) return { ...r, stale: true };
    setError(r.error ?? null);
    await load();
    return { ...r, stale: mine !== sentFor.current }; // another run may have been opened during the load
  };

  const sendNudge = async () => {
    const mine = sentFor.current;
    const text = nudge.trim(); // the server strips it, so the event carries it this way
    const after = events.reduce((top, e) => Math.max(top, e.id), run?.last_event ?? 0);
    const r = await act(
      client.nudge(ref, nudge).then((res) => {
        if (!res.error && mine === sentFor.current) {
          setSent((cur) => [...cur, { key: ++sentKey.current, text, after }]);
        }
        return res;
      }),
    );
    if (!r.error && !r.stale) setNudge((cur) => (cur === nudge ? "" : cur)); // keep what was typed meanwhile
  };

  const body = () => {
    if (!loaded) return <Text type="supporting">Loading…</Text>;
    if (!run) return <Banner status="error" title="Run not found" />;
    if (run.access === "none") {
      return (
        <Stack gap={2}>
          <RunTitle run={run} />
          <RunMeta run={run} />
          <TabList value="overview" onChange={() => {}} hasDivider role="tablist">
            <Tab value="overview" label={TAB_LABEL.overview} panelId={`${tabsId}-overview`} />
          </TabList>
          <div id={`${tabsId}-overview`} role="tabpanel">
            <Stack gap={3}>
              {run.step ? <Text>{`Step: ${run.step}`}</Text> : null}
              {run.doing ? <Text>{run.doing}</Text> : null}
              <Text>{`Only ${run.owner_handle} and the people they share this run with can see its details.`}</Text>
              {me?.role === "admin" && !ws ? <GiveDialog runRef={ref} owner={run.owner_handle} onDone={given} /> : null}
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
    const fetchCommand =
      (run.status === "done" || run.status === "failed") && run.result?.fetch ? (
        <Stack gap={1}>
          <Text type="label">Result</Text>
          <CopyBlock text={run.result.fetch} />
        </Stack>
      ) : null;
    return (
      <Stack gap={4}>
        <Stack direction="horizontal" gap={2} align="center" justify="between" data-testid="run-header">
          <RunTitle run={run} />
          {canManage ? (
            <Stack direction="horizontal" gap={2} align="center" data-testid="run-header-actions">
              {ws ? null : <GiveDialog runRef={ref} owner={run.owner_handle} onDone={given} />}
              {!active ? <DeleteRun runRef={ref} remove={client.remove} onDeleted={() => router.push(ws ? `/operator/${encodeURIComponent(ws)}` : "/runs")} /> : null}
            </Stack>
          ) : null}
        </Stack>
        <RunMeta run={run} />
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
        <TabList value={cur} onChange={(v: string) => openTab(v as TabId)} hasDivider role="tablist">
          {tabs.map((t) => (
            <Tab
              key={t}
              value={t}
              label={t === "files" && run.has_files === true && filesNow && !filesNow.failed ? `${TAB_LABEL[t]} (${filesNow.list.length})` : TAB_LABEL[t]}
              panelId={`${tabsId}-${t}`}
            />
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
              {fetchCommand}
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
                    isDisabled={!answer.trim()}
                    onClick={async () => {
                      const r = await act(client.respond(ref, answer));
                      if (!r.error && !r.stale) setAnswer((cur) => (cur === answer ? "" : cur));
                    }}
                  />
                </Stack>
              ) : null}
              {canAct && active && run.waiting_on === "plan" ? (
                <Text>Plan awaiting approval: open the Plan tab to review and approve.</Text>
              ) : null}
              {canAct && active ? (
                <Stack direction="horizontal" gap={2}>
                  <Button label="Cancel run" variant="destructive" onClick={() => setAsking(true)} />
                  {asking ? (
                    <Confirm
                      title={`Cancel run ${run.name}?`}
                      message="The agent stops, and a cancelled run cannot be reopened."
                      confirmLabel="Stop run"
                      onConfirm={() => {
                        setAsking(false);
                        void act(client.cancel(ref));
                      }}
                      onClose={() => setAsking(false)}
                    />
                  ) : null}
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
                  <Stack direction="horizontal" gap={2}>
                    <Button label="Approve" variant="primary" onClick={() => act(client.approve(ref))} />
                  </Stack>
                </Stack>
              ) : null}
            </Stack>
          ) : null}
          {cur === "files" ? (
            <Stack gap={4}>
              {fetchCommand}
              <FilesPanel
                runRef={ref}
                files={filesNow ? filesNow.list : null}
                onRetry={filesFailed ? () => setFilesAsk((n) => n + 1) : undefined}
              />
            </Stack>
          ) : null}
          {cur === "feed" ? (
            <Stack gap={4}>
              <RunFeed events={events} open={open} />
              {active
                ? unanswered(sent, events, me?.handle ?? "").map((n) => (
                    <Text key={n.key} type="supporting">{`Sent, waiting for the agent: ${n.text}`}</Text>
                  ))
                : null}
              {canAct && active ? (
                <Stack gap={2}>
                  <TextArea label="Nudge text" value={nudge} onChange={setNudge} rows={2} />
                  <Stack direction="horizontal" gap={2}>
                    <Button label="Send nudge" isDisabled={!nudge.trim()} onClick={() => void sendNudge()} />
                  </Stack>
                </Stack>
              ) : null}
            </Stack>
          ) : null}
          {cur === "sharing" ? (
            <SharingPanel
              key={ref}
              runRef={ref}
              owner={run.owner_handle}
              shares={run.shares ?? []}
              onChange={() => {
                // A change that ends after another run was opened must not load this one over it.
                if (openRef.current === ref) void load();
              }}
              serial={serial}
            />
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
      <Stack gap={3}>
        {ws ? (
          <Link href={`/operator/${encodeURIComponent(ws)}`}>← Workspace</Link>
        ) : (
          <Link href="/runs">‹ Runs</Link>
        )}
        {body()}
      </Stack>
    </AppShell>
  );
}
