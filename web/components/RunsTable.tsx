"use client";

import { Badge } from "@astryxdesign/core/Badge";
import styles from "@/components/StatusBadge.module.css";
import cells from "@/components/Cells.module.css";
import { Link } from "@astryxdesign/core/Link";
import { Table, pixel, proportional } from "@astryxdesign/core/Table";
import { useMediaQuery } from "@astryxdesign/core/hooks";
import { VStack } from "@astryxdesign/core/VStack";
import { safePrUrl } from "@/components/RunFeed";
import { Empty } from "@/components/Empty";
import { Text } from "@astryxdesign/core/Text";
import type { RunSummary, Status } from "@/lib/types";

const VARIANTS: Record<Status, "neutral" | "info" | "success" | "warning" | "error"> = {
  queued: "neutral",
  running: "info",
  waiting: "warning",
  done: "success",
  failed: "error",
  cancelled: "neutral",
};

/** The badge colour of a run status. */
export function statusVariant(status: Status) {
  return VARIANTS[status];
}

/** The words shown for a run. A server without `phase` gets the status as it is. */
export function runLabel(run: { status: Status; phase?: string | null; needs_you?: number }): string {
  if (run.status === "running" && (run.phase === "building" || run.phase === "complete")) return run.phase;
  if (run.status === "done" && run.needs_you) return `done, needs you (${run.needs_you})`;
  return run.status;
}

/** Hover text that says what "complete" means. */
export function runHint(run: { status: Status; phase?: string | null }): string | undefined {
  return run.status === "running" && run.phase === "complete" ? "PR open, adversary working" : undefined;
}

export function relTime(iso: string, now = Date.now()): string {
  const s = Math.max(0, Math.round((now - Date.parse(iso)) / 1000));
  if (Number.isNaN(s)) return "";
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

/** `hrefFor` overrides the link of each run (the operator drill-down opens runs under /operator/<ws>/runs). */
export function RunsTable({ runs, hrefFor }: { runs: RunSummary[]; hrefFor?: (r: RunSummary) => string }) {
  const narrow = useMediaQuery("(max-width: 639px)");
  const needsYou = runs.some((r) => r.status === "done" && r.needs_you);
  const columns = [
    {
      key: "name",
      header: "Run",
      width: proportional(1, { minWidth: narrow ? 80 : 120 }),
      renderCell: (r: RunSummary) => {
        const pr = safePrUrl((r as RunSummary & { result?: { pr_url?: string } | null }).result?.pr_url);
        return (
          <span className={cells.name}>
            <Link href={hrefFor ? hrefFor(r) : `/runs/${encodeURIComponent(r.id)}`}>{r.name}</Link>
            {pr && (
              <>
                {" "}
                <a href={pr} target="_blank" rel="noopener noreferrer">
                  PR
                </a>
              </>
            )}
          </span>
        );
      },
    },
    {
      key: "started_by",
      header: "Started by",
      width: narrow ? pixel(72) : proportional(1, { minWidth: 120 }),
      renderCell: (r: RunSummary) => (
        <VStack>
          <Text>{r.started_by}</Text>
          {r.owner_handle !== r.started_by && <Text color="secondary">{`→ ${r.owner_handle}`}</Text>}
        </VStack>
      ),
    },
    {
      key: "repo",
      header: "Repo",
      width: narrow ? pixel(88) : proportional(1, { minWidth: 120 }),
      renderCell: (r: RunSummary) => <span className={cells.name}>{r.repo}</span>,
    },
    {
      key: "agent",
      header: "Agent",
      width: pixel(88),
      renderCell: (r: RunSummary) => <span className={cells.name}>{r.agent}</span>,
    },
    {
      key: "status",
      header: <div className={styles.center}>Status</div>,
      width: pixel(needsYou ? 176 : narrow ? 112 : 120),
      renderCell: (r: RunSummary) => (
        <div className={styles.center} title={runHint(r)}>
          <Badge label={runLabel(r)} variant={statusVariant(r.status)} className={`${styles.square} ${styles.nowrap}`} />
        </div>
      ),
    },
    {
      key: "doing",
      header: "Doing",
      width: proportional(1, { minWidth: 120 }),
      renderCell: (r: RunSummary) => {
        const doing = r.doing || (r.status === "waiting" ? "waiting" : "");
        return (
          <span className={cells.name} title={doing || undefined}>
            {doing}
          </span>
        );
      },
    },
    {
      key: "started",
      header: "Started",
      width: pixel(96),
      renderCell: (r: RunSummary) => <Text>{relTime(r.created)}</Text>,
    },
    {
      key: "updated",
      header: "Updated",
      // Wider than Started: the last column's end padding is larger.
      width: pixel(120),
      renderCell: (r: RunSummary) => <Text>{relTime(r.updated)}</Text>,
    },
  ].filter((c) => !(narrow && ["agent", "doing", "started", "updated"].includes(c.key)));
  return (
    <div className={cells.scrollX}>
      <Table
        data={runs}
        idKey="id"
        hasHover
        columns={columns}
        emptyState={<Empty>No runs yet</Empty>}
      />
    </div>
  );
}
