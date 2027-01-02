"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import type { RunDetail, RunEvent, RunSummary, Status, StatusEvent } from "./types";

const FINAL: Status[] = ["done", "failed", "cancelled"];
// EventSource delivers a named event only to a listener registered for that name, so every kind the
// server emits must be listed: Capture (text, thinking, tool, file, status, agent), the worker (plan,
// published, nudge, notice, result, question, rename, handback), runs.give (given) and Engine.reopen
// (reopened).
export const KINDS = [
  "status", "text", "thinking", "tool", "file", "agent",
  "plan", "published", "nudge", "notice", "result", "question", "rename", "handback", "given", "reopened",
  "answer", "approve", "error", "share", "message", "preview", "pr",
];

// The workspace stream only announces status changes, so progress inside a running run (step, doing,
// updated) is picked up by reloading the summaries on this interval while any run is still active.
export const REFRESH_MS = 10_000;
// The stream also says nothing about sharing, giving or deleting a finished run, so when every run is
// final the list is still reloaded on this slower interval.
export const IDLE_REFRESH_MS = 30_000;

export function useRuns(scope: "team" | "mine" | "shared"): {
  runs: RunSummary[];
  live: boolean;
  /** A list has arrived, so an empty one means no runs. */
  loaded: boolean;
  refresh: () => void;
} {
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [live, setLive] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const reload = useRef<() => void>(() => {});

  useEffect(() => {
    let es: EventSource | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let dead = false;
    let known = new Set<string>();
    let active = false;
    let loading = false;
    let again = false;

    // One load at a time; a request made meanwhile runs once more after it, so the last answer wins.
    const load = async (): Promise<void> => {
      if (loading) {
        again = true;
        return;
      }
      loading = true;
      try {
        let failed = false;
        const list = await api.runs(scope, () => (failed = true));
        if (dead) return;
        if (!failed) {
          setLoaded(true);
          known = new Set(list.map((r) => r.ref));
          active = list.some((r) => !FINAL.includes(r.status));
          setRuns(list);
        } // else what was loaded before still stands
      } finally {
        loading = false;
      }
      if (again && !dead) {
        again = false;
        await load();
      }
    };
    reload.current = () => void load();

    const connect = () => {
      es = new EventSource("/web/api/events");
      es.onopen = () => {
        setLive(true);
        void load();
      };
      es.addEventListener("status", (m) => {
        let ev: StatusEvent;
        try {
          ev = JSON.parse((m as MessageEvent).data) as StatusEvent;
        } catch {
          return;
        }
        if (known.has(ev.ref)) {
          // Show the new status at once, then replace the whole row: updated, step and doing changed too.
          // An older server sends no phase or needs_you; the row then keeps what it has.
          const change: Partial<RunSummary> = { status: ev.to };
          if (ev.phase !== undefined) change.phase = ev.phase;
          if (ev.needs_you !== undefined) change.needs_you = ev.needs_you;
          setRuns((cur) =>
            cur.filter((r) => r.ref === ev.ref).length === 1
              ? cur.map((r) => (r.ref === ev.ref ? { ...r, ...change } : r))
              : cur,
          );
        }
        void load();
      });
      es.onerror = () => {
        setLive(false);
        es?.close();
        es = null;
        if (!dead) timer = setTimeout(connect, 2000);
      };
    };

    void load();
    connect();
    const tick = setInterval(() => {
      if (active) void load();
    }, REFRESH_MS);
    const idleTick = setInterval(() => {
      if (!active) void load();
    }, IDLE_REFRESH_MS);
    return () => {
      dead = true;
      reload.current = () => {};
      if (timer) clearTimeout(timer);
      clearInterval(tick);
      clearInterval(idleTick);
      es?.close();
    };
  }, [scope]);

  const refresh = useCallback(() => reload.current(), []);
  return { runs, live, loaded, refresh };
}

// A run can end more than once (the server's own retry, a PR comment), so a terminal status in the
// events does not end the feed by itself. `row` is the run as the page loaded it.
export function useRunFeed(
  ref: string,
  enabled: boolean,
  ws?: string,
  row?: Pick<RunDetail, "status" | "updated" | "last_event">,
): { events: RunEvent[]; open: boolean } {
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [open, setOpen] = useState(false);
  const [attempt, setAttempt] = useState(0);
  // What is kept when a run's feed is subscribed again.
  const feed = useRef({ key: "", lastId: 0, status: undefined as Status | undefined, ended: false, seen: new Set<number>() });
  // Read by the stream's handlers, so a change of the row does not reconnect a live stream.
  const unfinished = useRef(false);
  unfinished.current = !!row && !FINAL.includes(row.status);
  const state = row ? `${row.status} ${row.updated} ${row.last_event ?? ""}` : "";

  useEffect(() => {
    if (!enabled) return;
    const key = `${ws ?? ""} ${ref}`;
    if (feed.current.key !== key) {
      feed.current = { key, lastId: 0, status: undefined, ended: false, seen: new Set() };
      setEvents([]);
    }
    const f = feed.current;
    f.ended = false;
    // An operator reads runs of any workspace through the operator path.
    const base = ws ? `/web/api/operator/workspaces/${encodeURIComponent(ws)}/run-events` : "/web/api/run-events";
    const after = f.lastId ? `&after=${f.lastId}` : "";
    const es = new EventSource(`${base}?ref=${encodeURIComponent(ref)}${after}`);
    es.onopen = () => setOpen(true);
    const onEv = (kind: string) => (m: Event) => {
      const me = m as MessageEvent;
      // EventSource reports a dropped connection as an "error" event too; that one carries no data.
      if (typeof me.data !== "string") return;
      let data: Record<string, unknown> = { text: me.data };
      try {
        const parsed: unknown = JSON.parse(me.data);
        if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) data = parsed as Record<string, unknown>;
      } catch {
        // not JSON: shown as text
      }
      const id = Number(me.lastEventId);
      if (f.seen.has(id)) return;
      f.seen.add(id);
      f.lastId = Math.max(f.lastId, id);
      if (kind === "status") f.status = data.to as Status;
      const at = typeof data.at === "string" ? data.at : new Date().toISOString();
      setEvents((cur) => [...cur, { id, kind, data, at }]);
    };
    for (const k of KINDS) es.addEventListener(k, onEv(k));
    es.onerror = () => {
      // The server ends the stream when a terminal status is still current; EventSource would then
      // reconnect for ever, so close it. While the row says the run is going on, let it reconnect.
      if (f.status && FINAL.includes(f.status) && !unfinished.current) es.close();
      if (es.readyState === 2) {
        f.ended = true;
        setOpen(false);
      }
    };
    return () => es.close();
  }, [ref, enabled, ws, attempt]);

  // A feed that has ended is subscribed again when the row changes: the run was reopened, or got a notice.
  useEffect(() => {
    if (!feed.current.ended) return;
    feed.current.ended = false;
    setAttempt((n) => n + 1);
  }, [state]);

  return { events, open: enabled && open };
}
