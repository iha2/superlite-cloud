import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, render, renderHook, screen, waitFor } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
import type { RunDetail, RunSummary } from "@/lib/types";

vi.mock("next/navigation", () => ({
  useParams: () => ({ ref: ["chris", "login_fix"] }),
  useRouter: () => ({ push: vi.fn() }),
}));
vi.mock("@/components/AppShell", () => ({
  AppShell: ({ children }: { children: React.ReactNode }) => <main>{children}</main>,
  CopyBlock: ({ text }: { text: string }) => <code>{text}</code>,
}));
vi.mock("@/lib/api", () => ({ api: { runs: vi.fn(), me: vi.fn(), run: vi.fn(), plans: vi.fn() } }));
vi.mock("@/lib/apiWorkspace", () => ({ wsApi: { webhooks: vi.fn(async () => []) } }));

import { api } from "@/lib/api";
import { KINDS, useRunFeed, useRuns } from "@/lib/sse";
import { RunFeed } from "@/components/RunFeed";
import { RunsTable, runLabel } from "@/components/RunsTable";
import { RunView } from "@/components/RunView";
import { Webhooks } from "@/components/Webhooks";

const m = (f: unknown) => f as ReturnType<typeof vi.fn>;
const wrap = (ui: React.ReactElement) => render(<Theme theme={themes.neutral}>{ui}</Theme>);

class StubES {
  static all: StubES[] = [];
  readyState = 1;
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
  emit(kind: string, data: unknown, id = 1) {
    const e = new MessageEvent(kind, { data: JSON.stringify(data), lastEventId: String(id) });
    (this.ls[kind] || []).forEach((f) => f(e));
  }
}

const row = (o: Partial<RunSummary> = {}): RunSummary => ({
  id: "r1", name: "login_fix", ref: "chris/login_fix", owner_handle: "chris", started_by: "chris", repo: "acme/web",
  agent: "claude", status: "running", step: "", doing: "", created: "2026-12-11T10:00:00Z",
  updated: "2026-12-11T10:00:00Z", access: "owner", shared_with_me: false, ...o,
});

beforeEach(() => {
  StubES.all = [];
  vi.stubGlobal("EventSource", StubES);
  vi.clearAllMocks();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("labels", () => {
  it("building, complete, done and done, needs you (2)", () => {
    expect(runLabel({ status: "running", phase: "building" })).toBe("building");
    expect(runLabel({ status: "running", phase: "complete" })).toBe("complete");
    expect(runLabel({ status: "done", phase: "done", needs_you: 0 })).toBe("done");
    expect(runLabel({ status: "done", phase: "done", needs_you: 2 })).toBe("done, needs you (2)");
    expect(runLabel({ status: "failed", phase: null })).toBe("failed");
    for (const status of ["queued", "waiting", "cancelled"] as const) {
      expect(runLabel({ status, phase: "building" })).toBe(status);
    }
  });

  it("an old server without phase still shows its status", () => {
    for (const status of ["queued", "running", "waiting", "done", "failed", "cancelled"] as const) {
      expect(runLabel({ status })).toBe(status);
    }
    wrap(<RunsTable runs={[row()]} />);
    expect(screen.getByText("running")).toBeTruthy();
  });

  it("the table shows the label, and complete says what is going on", () => {
    wrap(<RunsTable runs={[row({ phase: "complete" }), row({ id: "r2", status: "done", needs_you: 2 })]} />);
    expect(screen.getByText("complete").closest(`[title="PR open, adversary working"]`)).toBeTruthy();
    expect(screen.getByText("done, needs you (2)")).toBeTruthy();
  });
});

describe("live updates", () => {
  it("pr events reach the feed live", () => {
    expect(KINDS).toContain("pr");
    const { result } = renderHook(() => useRunFeed("chris/login_fix", true));
    act(() => StubES.all[0].emit("pr", { url: "https://github.com/o/r/pull/7", number: 7 }));
    wrap(<RunFeed open events={result.current.events} />);
    expect(screen.getByRole("link", { name: "Pull request #7" })).toBeTruthy();
  });

  it("a phase change updates the row without a reload", async () => {
    m(api.runs).mockResolvedValueOnce([row({ phase: "building" })]);
    const { result } = renderHook(() => useRuns("team"));
    await waitFor(() => expect(result.current.runs).toHaveLength(1));
    m(api.runs).mockImplementation(() => new Promise(() => {}));
    act(() => StubES.all[0].emit("status", { ref: "chris/login_fix", to: "running", phase: "complete", needs_you: 0 }));
    expect(result.current.runs[0]).toMatchObject({ status: "running", phase: "complete", needs_you: 0 });
  });

  it("an older server's status event leaves phase alone", async () => {
    m(api.runs).mockResolvedValueOnce([row()]);
    const { result } = renderHook(() => useRuns("team"));
    await waitFor(() => expect(result.current.runs).toHaveLength(1));
    m(api.runs).mockImplementation(() => new Promise(() => {}));
    act(() => StubES.all[0].emit("status", { ref: "chris/login_fix", to: "done" }));
    expect(result.current.runs[0].status).toBe("done");
    expect("phase" in result.current.runs[0]).toBe(false);
  });
});

describe("run page", () => {
  const show = (o: Partial<RunDetail>) => {
    m(api.me).mockResolvedValue({ handle: "chris", email: "", role: "member", workspace: "demo" });
    m(api.plans).mockResolvedValue([]);
    m(api.run).mockResolvedValue({ ...row(), shares: [], ...o });
    wrap(<RunView />);
  };

  it("a failed run shows its fetch command and PR link", async () => {
    show({
      status: "failed",
      phase: null,
      error: "push refused",
      result: { fetch: "git fetch origin x", pr_url: "https://github.com/o/r/pull/7" },
    });
    expect(await screen.findByText("git fetch origin x")).toBeTruthy();
    const a = screen.getByRole("link", { name: "Pull request" });
    expect(a.getAttribute("href")).toBe("https://github.com/o/r/pull/7");
    expect(a.getAttribute("rel")).toBe("noopener noreferrer");
    expect(screen.getByText("failed")).toBeTruthy();
  });

  it("the header shows the phase label", async () => {
    show({ phase: "complete" });
    expect(await screen.findByText("complete")).toBeTruthy();
  });

  it("an unsafe pr_url is not a link", async () => {
    show({ status: "done", result: { pr_url: "javascript:alert(1)" } });
    await screen.findByText("done");
    expect(screen.queryByRole("link", { name: "Pull request" })).toBeNull();
  });
});

describe("webhooks", () => {
  it("offers the complete event", () => {
    wrap(<Webhooks />);
    expect(screen.getByRole("checkbox", { name: "complete" })).toBeTruthy();
  });
});
