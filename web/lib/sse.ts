"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import type { RunEvent, RunSummary, Status, StatusEvent } from "./types";

const FINAL: Status[] = ["done", "failed", "cancelled"];
// EventSource delivers a named event only to a listener registered for that name, so every kind the
// server emits must be listed: Capture (text, thinking, tool, file, status, agent), the worker (plan,
// published, nudge, notice, result, question, rename, handback) and runs.give (given).
export const KINDS = [
  "status", "text", "thinking", "tool", "file", "agent",
  "plan", "published", "nudge", "notice", "result", "question", "rename", "handback", "given",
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
  refresh: () => void;
} {
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [live, setLive] = useState(false);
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
        const list = await api.runs(scope);
        if (dead) return;
        known = new Set(list.map((r) => r.ref));
        active = list.some((r) => !FINAL.includes(r.status));
        setRuns(list);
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
  return { runs, live, refresh };
}

export function useRunFeed(
  ref: string,
  enabled: boolean,
  ws?: string,
): { events: RunEvent[]; open: boolean } {
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [open, setOpen] = useState(false);
  const seen = useRef(new Set<number>());

  useEffect(() => {
    if (!enabled) return;
    seen.current = new Set();
    setEvents([]);
    // An operator reads runs of any workspace through the operator path.
    const base = ws ? `/web/api/operator/workspaces/${encodeURIComponent(ws)}/run-events` : "/web/api/run-events";
    const es = new EventSource(`${base}?ref=${encodeURIComponent(ref)}`);
    es.onopen = () => setOpen(true);
    const onEv = (kind: string) => (m: Event) => {
      const me = m as MessageEvent;
      let data: Record<string, unknown> = {};
      try {
        data = JSON.parse(me.data) as Record<string, unknown>;
      } catch {
        data = { text: String(me.data) };
      }
      const id = Number(me.lastEventId);
      if (seen.current.has(id)) return;
      seen.current.add(id);
      const at = typeof data.at === "string" ? data.at : new Date().toISOString();
      setEvents((cur) => [...cur, { id, kind, data, at }]);
      if (kind === "status" && FINAL.includes(data.to as Status)) {
        es.close();
        setOpen(false);
      }
    };
    for (const k of KINDS) es.addEventListener(k, onEv(k));
    es.onerror = () => {
      if (es.readyState === 2) setOpen(false);
    };
    return () => es.close();
  }, [ref, enabled, ws]);

  return { events, open: enabled && open };
}
