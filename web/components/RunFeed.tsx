"use client";
import { useEffect, useRef } from "react";
import { Stack } from "@astryxdesign/core/Stack";
import { Text } from "@astryxdesign/core/Text";
import { Timestamp } from "@astryxdesign/core/Timestamp";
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

const str = (v: unknown) => (typeof v === "string" ? v : "");
function agentLine(d: Record<string, unknown>): string | null {
  const who = str(d.type) || "agent";
  const task = str(d.task);
  const tier = str(d.tier) && d.tier !== "?" ? `(${str(d.tier)})` : "";
  const parts =
    d.state === "start"
      ? ["\u25b6", who, tier, "started", task]
      : d.state === "done"
        ? ["\u25a0", who, "finished", task]
        : d.state === "failed"
          ? ["\u25a0", who, "failed", task]
          : null;
  return parts && parts.filter(Boolean).join(" ");
}

const MAX_ODD = 120;
// What an unknown event says: its text, else its data as short JSON without the run, the time, member ids and emails.
function odd(d: Record<string, unknown>): string {
  if (str(d.text)) return str(d.text);
  const rest = Object.entries(d).filter(
    ([k, v]) => !["run", "at", "text"].includes(k) && !/\bm_[0-9a-f]{6,}|@/.test(JSON.stringify(v) ?? ""),
  );
  if (rest.length === 0) return "";
  const json = JSON.stringify(Object.fromEntries(rest));
  return json.length > MAX_ODD ? `${json.slice(0, MAX_ODD)}\u2026` : json;
}

/** The text of one feed line; null shows nothing. Every kind the server writes reads as words, never as its data. */
function line(ev: RunEvent): string | null {
  const d = ev.data;
  const join = (...parts: string[]) => parts.filter(Boolean).join(" ");
  const text = str(d.text);
  switch (ev.kind) {
    case "agent":
      if (d.state === "update") return null;
      return agentLine(d) ?? join(ev.kind, odd(d));
    case "status":
      return join(ev.kind, str(d.to) || str(d.status) || text);
    case "reopened":
      return str(d.by) ? `reopened by ${str(d.by)}` : "reopened";
    case "nudge":
      return `${join("nudge", str(d.by) && `from ${str(d.by)}`)}: ${text}`;
    case "tool":
      if (!str(d.tool)) return join(ev.kind, text);
      return join(ev.kind, typeof d.step === "number" ? String(d.step) : str(d.step), str(d.tool), str(d.target));
    case "question":
      return join(ev.kind, text || str(d.message) || str(d.question));
    case "file":
      return join(ev.kind, str(d.path));
    case "given":
      // `to` is the new owner's handle; `from` is a member id and `to_email` an address: neither is shown.
      return str(d.to) ? `Given to ${str(d.to)}` : "Given to another member";
    case "plan":
      return "Plan ready for review";
    case "published":
      return join(d.pushed === false ? "Branch not pushed" : "Published branch", str(d.branch));
    case "rename": {
      const change = str(d.from) && str(d.to) ? `Renamed ${str(d.from)} to ${str(d.to)}` : "Renamed";
      return str(d.why) ? `${change}: ${str(d.why)}` : change;
    }
    // Reached only when the URL is not one to link to (see the feed below).
    case "pr":
      return typeof d.number === "number" ? `Pull request #${d.number}` : "Pull request";
    case "preview":
      return join("Preview:", str(d.label) || (typeof d.port === "number" ? String(d.port) : ""));
    case "text":
    case "thinking":
    case "notice":
    case "result":
    case "handback":
    case "error":
    case "answer":
    case "approve":
    case "share":
    case "message":
      return join(ev.kind, text);
    default:
      return join(ev.kind, odd(d));
  }
}

// Every line starts with the event's time; an event without a readable one has none.
function Line({ at, isError, children }: { at: string; isError?: boolean; children: React.ReactNode }) {
  return (
    <Text type="code" data-line="" style={isError ? { color: "var(--color-error)" } : undefined}>
      {!Number.isNaN(Date.parse(at)) && (
        <>
          <Timestamp value={at} format="time" type="inherit" color="inherit" />{" "}
        </>
      )}
      {children}
    </Text>
  );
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
                <Line key={ev.id} at={ev.at}>
                  <PrLink href={url}>{n != null ? `Pull request #${n}` : "Pull request"}</PrLink>
                </Line>
              );
            }
          }
          const pv = ev.kind === "preview" ? previewOf(ev) : null;
          if (pv) {
            return (
              <Line key={ev.id} at={ev.at}>
                {`Preview: ${pv.label || pv.port} \u2192 `}
                <a href={pv.url} target="_blank" rel="noopener">
                  {pv.url}
                </a>
              </Line>
            );
          }
          const text = line(ev);
          if (text === null) return null;
          return (
            <Line key={ev.id} at={ev.at} isError={ev.kind === "agent" && ev.data.state === "failed"}>
              {text}
            </Line>
          );
        })}
      </Stack>
    </Stack>
  );
}
