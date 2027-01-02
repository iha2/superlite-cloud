// UI audit G9: the live feed reads as plain lines.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, render, renderHook, configure } from "@testing-library/react";
import { RunFeed } from "../components/RunFeed";
import { KINDS, useRunFeed } from "../lib/sse";

configure({ asyncUtilTimeout: 4000 }); // the first render of a file is slow on a busy machine

const AT = "2026-12-28T14:05:09+00:00";
const feed = (...evs: [string, Record<string, unknown>][]) => {
  const { container } = render(
    <RunFeed open events={evs.map(([kind, data], i) => ({ id: i + 1, kind, data, at: AT }))} />,
  );
  return container;
};
// The text of each feed line without its leading time.
const lines = (c: HTMLElement) =>
  Array.from(c.querySelectorAll("time")).map((t) => {
    const whole = (t.closest("[data-line]") as HTMLElement).textContent ?? "";
    return whole.slice(whole.indexOf(t.textContent ?? "") + (t.textContent ?? "").length).trim();
  });
const agent = (state: string, extra: Record<string, unknown> = {}) =>
  ["agent", { step: 1, id: "a", parent: null, type: "implementer", tier: "sonnet", task: "T7", state, tokens: 0, at: AT, ...extra }] as [
    string,
    Record<string, unknown>,
  ];

class StubES {
  static all: StubES[] = [];
  readyState = 0;
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  ls: Record<string, ((e: Event) => void)[]> = {};
  constructor(public url: string) {
    StubES.all.push(this);
  }
  addEventListener(k: string, f: (e: Event) => void) {
    (this.ls[k] ||= []).push(f);
  }
  close() {
    this.readyState = 2;
  }
  fire(k: string, e: Event) {
    (this.ls[k] || []).forEach((f) => f(e));
  }
}

beforeEach(() => {
  StubES.all = [];
  vi.stubGlobal("EventSource", StubES);
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("live feed", () => {
  it("agent lines", () => {
    const c = feed(agent("start"), agent("update"), agent("done"), agent("failed"));
    expect(lines(c)).toEqual(["▶ implementer (sonnet) started T7", "■ implementer finished T7", "■ implementer failed T7"]);
    const failed = Array.from(c.querySelectorAll<HTMLElement>("[data-line]")).pop()!;
    expect(failed.getAttribute("style")).toContain("var(--color-error)");
  });

  it("agent lines with missing type, tier or task", () => {
    const c = feed(agent("start", { type: "", task: "", tier: "?" }), agent("done", { type: "" }), agent("failed", { task: null }));
    expect(lines(c)).toEqual(["▶ agent started", "■ agent finished T7", "■ implementer failed"]);
  });

  it("status line", () => {
    const c = feed(["status", { to: "running", at: AT }], ["status", { step: 2, status: "done" }]);
    expect(lines(c)).toEqual(["status running", "status done"]);
  });

  it("reopened", () => {
    expect(KINDS).toContain("reopened");
    const c = feed(["reopened", { from: "done", by: "pat", text: "again" }], ["reopened", { from: "done" }]);
    expect(lines(c)).toEqual(["reopened by pat", "reopened"]);
  });

  it("nudge sender", () => {
    const c = feed(["nudge", { by: "pat", text: "try again" }], ["nudge", { text: "try again" }]);
    expect(lines(c)).toEqual(["nudge from pat: try again", "nudge: try again"]);
  });

  it("times", () => {
    const c = feed(["notice", { text: "hi" }]);
    expect(c.querySelector("time")?.getAttribute("datetime")).toContain("2026-12-28T14:05:09");
  });

  it("odd data", () => {
    const c = feed(
      ["handback", { text: "handed back on x" }],
      ["mystery", { run: "r", step: 3, at: AT, a: 1 }],
      ["mystery", { text: "in words", a: 1 }],
      ["mystery", { run: "r", at: AT, by: "m_630bb481", list: ["pat@example.com"] }],
      ["mystery", { long: "x".repeat(500) }],
      ["notice", { run: "r", at: AT }],
      ["agent", { state: "weird", at: AT }],
    );
    expect(lines(c)).toEqual([
      "handback handed back on x",
      'mystery {"step":3,"a":1}',
      "mystery in words",
      "mystery",
      expect.stringMatching(/^mystery \{"long":"x+\u2026$/),
      "notice",
      'agent {"state":"weird"}',
    ]);
    expect(lines(c)[4].length).toBeLessThan(140);
  });

  // F-T5-1: no event kind the server writes may print its data as JSON, ids or emails.
  it("known kinds read as text, never raw data", () => {
    const c = feed(
      ["given", { from: "m_630bb481", to: "pat", to_email: "pat@example.com", name: "done_run" }],
      ["plan", { plans: ["docs/plans/a.md"] }],
      ["published", { branch: "superlite/a", sha: "abc123", pushed: true }],
      ["published", { branch: "superlite/a", sha: "abc123", pushed: false }],
      ["rename", { from: "a", to: "a_2", why: "branch taken on origin" }],
      ["file", { step: 4, path: "api.py" }],
      ["pr", { host: "github", url: "http://x/1", number: 7 }],
      ["preview", { port: 3000, label: "web", url: "javascript:alert(1)" }],
    );
    expect(lines(c)).toEqual([
      "Given to pat",
      "Plan ready for review",
      "Published branch superlite/a",
      "Branch not pushed superlite/a",
      "Renamed a to a_2: branch taken on origin",
      "file api.py",
      "Pull request #7",
      "Preview: web",
    ]);
    expect(c.textContent).not.toMatch(/[{}]|m_630bb481|@example/);
  });

  it("no bogus error", () => {
    const { result } = renderHook(() => useRunFeed("chris/x", true));
    const es = StubES.all[0];
    act(() => es.fire("error", new Event("error")));
    expect(result.current.events).toEqual([]);
    act(() => es.fire("error", new MessageEvent("error", { data: '{"text":"boom"}', lastEventId: "1" })));
    expect(result.current.events.map((e) => e.data.text)).toEqual(["boom"]);
  });

  it("uses the server time, and odd frames do not break the feed", () => {
    const { result } = renderHook(() => useRunFeed("chris/x", true));
    const es = StubES.all[0];
    act(() => es.fire("notice", new MessageEvent("notice", { data: JSON.stringify({ text: "a", at: AT }), lastEventId: "1" })));
    act(() => es.fire("notice", new MessageEvent("notice", { data: "null", lastEventId: "2" })));
    expect(result.current.events[0].at).toBe(AT);
    expect(result.current.events[1].data).toEqual({ text: "null" });
    expect(Date.parse(result.current.events[1].at)).not.toBeNaN();
  });
});
