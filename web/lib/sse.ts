"use client";
import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import type { RunEvent, RunSummary, Status, StatusEvent } from "./types";

const FINAL: Status[] = ["done", "failed", "cancelled"];
const KINDS = [
  "status", "text", "tool", "nudge", "question", "plan", "answer",
  "approve", "result", "error", "share", "message",
];

export function useRuns(scope: "team" | "mine" | "shared"): {
  runs: RunSummary[];
  live: boolean;
} {
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [live, setLive] = useState(false);

  useEffect(() => {
    let es: EventSource | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let dead = false;
    let known = new Set<string>();

    const load = async () => {
      const list = await api.runs(scope);
      if (dead) return;
      known = new Set(list.map((r) => r.ref));
      setRuns(list);
    };

    const connect = () => {
      es = new EventSource("/web/api/events");
      es.onopen = () => setLive(true);
      es.addEventListener("status", (m) => {
        let ev: StatusEvent;
        try {
          ev = JSON.parse((m as MessageEvent).data) as StatusEvent;
        } catch {
          return;
        }
        if (known.has(ev.ref)) {
          setRuns((cur) =>
            cur.map((r) => (r.ref === ev.ref ? { ...r, status: ev.to } : r)),
          );
        } else {
          void load();
        }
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
    return () => {
      dead = true;
      if (timer) clearTimeout(timer);
      es?.close();
    };
  }, [scope]);

  return { runs, live };
}

export function useRunFeed(
  ref: string,
  enabled: boolean,
): { events: RunEvent[]; open: boolean } {
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [open, setOpen] = useState(false);
  const seen = useRef(new Set<number>());

  useEffect(() => {
    if (!enabled) return;
    seen.current = new Set();
    setEvents([]);
    const es = new EventSource(`/web/api/run-events?ref=${encodeURIComponent(ref)}`);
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
  }, [ref, enabled]);

  return { events, open: enabled && open };
}
