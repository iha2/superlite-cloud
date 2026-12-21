"use client";
import { useEffect, useRef } from "react";
import { Stack } from "@astryxdesign/core/Stack";
import { Text } from "@astryxdesign/core/Text";
import type { PreviewEvent, RunEvent } from "@/lib/types";

const PR_ORIGINS = ["https://github.com", "https://bitbucket.org"];

/** Only https://github.com/ and https://bitbucket.org/ URLs become links; anything else renders as text. */
export function safePrUrl(u: unknown): string | null {
  if (typeof u !== "string") return null;
  const origin = PR_ORIGINS.find((o) => u.startsWith(o + "/"));
  if (!origin) return null;
  try {
    return new URL(u).origin === origin ? u : null;
  } catch {
    return null;
  }
}

function PrLink({ href, children }: { href: string; children: React.ReactNode }) {
  return (
    <a href={href} target="_blank" rel="noopener noreferrer">
      {children}
    </a>
  );
}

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

function previewOf(ev: RunEvent): PreviewEvent | null {
  const d = ev.data;
  if (typeof d.url !== "string" || !/^https?:\/\//i.test(d.url)) return null;
  const port = Number(d.port);
  return { port, label: typeof d.label === "string" ? d.label : "", url: d.url };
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
        {events.map((ev) => {
          if (ev.kind === "pr") {
            const url = safePrUrl(ev.data.url);
            const n = typeof ev.data.number === "number" ? ev.data.number : null;
            if (url) {
              return (
                <Text key={ev.id} type="code">
                  <PrLink href={url}>{n != null ? `Pull request #${n}` : "Pull request"}</PrLink>
                </Text>
              );
            }
          }
          const pv = ev.kind === "preview" ? previewOf(ev) : null;
          if (pv) {
            return (
              <Text key={ev.id} type="code">
                {`Preview: ${pv.label || pv.port} \u2192 `}
                <a href={pv.url} target="_blank" rel="noopener">
                  {pv.url}
                </a>
              </Text>
            );
          }
          return (
            <Text key={ev.id} type="code">
              {`${ev.kind} ${line(ev)}`}
            </Text>
          );
        })}
      </Stack>
    </Stack>
  );
}
