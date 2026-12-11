"use client";
import { useEffect, useRef } from "react";
import { Stack } from "@astryxdesign/core/Stack";
import { Text } from "@astryxdesign/core/Text";
import type { RunEvent } from "@/lib/types";

function line(ev: RunEvent): string {
  const d = ev.data;
  const s = (v: unknown) => (typeof v === "string" ? v : v == null ? "" : JSON.stringify(v));
  switch (ev.kind) {
    case "status":
      return `status: ${s(d.to)}`;
    case "tool":
      return `${s(d.step)} ${s(d.tool)} ${s(d.target)}`.trim();
    case "text":
    case "nudge":
    case "question":
      return s(d.text ?? d.message ?? d.question ?? d);
    default:
      return s(d.text ?? d);
  }
}

export function RunFeed({ events, open }: { events: RunEvent[]; open: boolean }) {
  const box = useRef<HTMLElement | null>(null);
  const pinned = useRef(true);

  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const onScroll = () => {
      pinned.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
    };
    el.addEventListener("scroll", onScroll);
    return () => el.removeEventListener("scroll", onScroll);
  }, []);

  useEffect(() => {
    const el = box.current;
    if (el && pinned.current) el.scrollTop = el.scrollHeight;
  }, [events]);

  return (
    <Stack gap={1}>
      <Text type="supporting">{open ? "Live" : "Feed closed"}</Text>
      <Stack ref={box} gap={1} isScrollable maxWidth="100%" height={360}>
        {events.map((ev) => (
          <Text key={ev.id} type="code">
            {`${ev.kind} ${line(ev)}`}
          </Text>
        ))}
      </Stack>
    </Stack>
  );
}
