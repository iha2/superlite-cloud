// PR #46 P12: the open run page follows a run through later attempts without a reload.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, render, renderHook, screen } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
import type { RunDetail, Status } from "@/lib/types";

vi.mock("next/navigation", () => ({
  useParams: () => ({ ref: ["chris", "login_fix"] }),
  useRouter: () => ({ push: vi.fn() }),
}));
vi.mock("@/components/AppShell", () => ({
  AppShell: ({ children }: { children: React.ReactNode }) => <main>{children}</main>,
}));
vi.mock("@/lib/api", () => ({ api: { me: vi.fn(), run: vi.fn(), plans: vi.fn() } }));

import { api } from "@/lib/api";
import { RunView } from "@/components/RunView";
import { REFRESH_MS, useRunFeed } from "@/lib/sse";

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
  status(to: Status, id: number) {
    const e = new MessageEvent("status", { data: JSON.stringify({ to }), lastEventId: String(id) });
    (this.ls.status || []).forEach((f) => f(e));
  }
  emit(kind: string, id: number) {
    const e = new MessageEvent(kind, { data: JSON.stringify({ text: kind }), lastEventId: String(id) });
    (this.ls[kind] || []).forEach((f) => f(e));
  }
  // The server ended the response: the browser fires error and would reconnect by itself.
  end() {
    if (this.readyState === 2) return;
    this.readyState = 0;
    this.onerror?.();
  }
}

const m = (f: unknown) => f as ReturnType<typeof vi.fn<(...a: unknown[]) => unknown>>;
const row = (status: Status, updated = status as string) => ({ status, updated });
const detail = (status: Status): RunDetail => ({
  id: "1", name: "login_fix", ref: "chris/login_fix", owner_handle: "chris", started_by: "chris",
  repo: "app", agent: "claude", status, step: "", doing: "", created: "", updated: status,
  access: "owner", shares: [], shared_with_me: false,
});
const tick = (ms = 0) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
let visibility = "visible";

beforeEach(() => {
  vi.clearAllMocks();
  vi.useFakeTimers();
  StubES.all = [];
  visibility = "visible";
  vi.stubGlobal("EventSource", StubES);
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => visibility });
  m(api.me).mockResolvedValue({ handle: "chris", email: "", role: "member", workspace: "demo" });
  m(api.plans).mockResolvedValue([]);
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("useRunFeed across attempts", () => {
  it("replay_goes_past_a_historical_terminal_status", () => {
    const { result } = renderHook(() => useRunFeed("chris/x", true, undefined, row("done")));
    const es = StubES.all[0];
    act(() => es.status("failed", 1));
    expect(es.readyState).not.toBe(2);
    act(() => es.status("queued", 2));
    act(() => es.status("done", 3));
    act(() => es.end());
    expect(es.readyState).toBe(2);
    expect(result.current.open).toBe(false);
    expect(result.current.events.map((e) => e.id)).toEqual([1, 2, 3]);
  });

  it("stream_drop_on_an_unfinished_run_keeps_reconnecting", () => {
    renderHook(() => useRunFeed("chris/x", true, undefined, row("running")));
    act(() => StubES.all[0].status("failed", 1));
    act(() => StubES.all[0].end());
    expect(StubES.all[0].readyState).toBe(0);
    expect(StubES.all).toHaveLength(1);
  });

  it("reopen_subscribes_again_from_the_last_id_without_duplicates", () => {
    const { result, rerender } = renderHook(({ r }) => useRunFeed("chris/x", true, undefined, r), {
      initialProps: { r: row("failed") },
    });
    act(() => StubES.all[0].status("failed", 4));
    act(() => StubES.all[0].end());
    rerender({ r: row("failed") });
    expect(StubES.all).toHaveLength(1); // a finished run stays unsubscribed
    rerender({ r: row("queued") });
    expect(StubES.all).toHaveLength(2);
    expect(StubES.all[1].url).toBe("/web/api/run-events?ref=chris%2Fx&after=4");
    act(() => StubES.all[1].status("failed", 4));
    act(() => StubES.all[1].status("queued", 5));
    expect(result.current.events.map((e) => e.id)).toEqual([4, 5]);
  });
});

describe("run page across attempts", () => {
  const page = () => render(<Theme theme={themes.neutral}><RunView /></Theme>);

  it("finished_run_page_learns_of_a_reopen_and_follows_it", async () => {
    m(api.run).mockResolvedValue(detail("failed"));
    page();
    await tick();
    act(() => StubES.all[0].status("failed", 1));
    act(() => StubES.all[0].end());
    await tick();

    visibility = "hidden";
    const before = m(api.run).mock.calls.length;
    await tick(REFRESH_MS);
    expect(m(api.run).mock.calls.length).toBe(before); // no poll while hidden

    visibility = "visible";
    m(api.run).mockResolvedValue(null);
    await tick(REFRESH_MS);
    expect(screen.queryByText("Run not found")).toBeNull(); // a failed poll keeps the page
    expect(StubES.all).toHaveLength(1);

    m(api.run).mockResolvedValue(detail("running"));
    await tick(REFRESH_MS);
    expect(screen.getByText("running")).toBeTruthy();
    expect(StubES.all).toHaveLength(2);
    expect(StubES.all[1].url).toContain("&after=1");
  });

  it("notice_added_to_a_finished_run_reaches_the_open_page", async () => {
    m(api.run).mockResolvedValue({ ...detail("done"), last_event: 1 });
    page();
    await tick();
    act(() => StubES.all[0].status("done", 1));
    act(() => StubES.all[0].end());
    await tick();
    await tick(REFRESH_MS);
    expect(StubES.all).toHaveLength(1); // nothing new, nothing read again

    m(api.run).mockResolvedValue({ ...detail("done"), last_event: 2 }); // `updated` stays
    await tick(REFRESH_MS);
    expect(StubES.all).toHaveLength(2);
    expect(StubES.all[1].url).toContain("&after=1");
    act(() => StubES.all[1].emit("notice", 2));
    act(() => StubES.all[1].end());
    expect(StubES.all[1].readyState).toBe(2);
    expect(screen.getByText("done")).toBeTruthy(); // the run does not look active
    await tick(REFRESH_MS);
    expect(StubES.all).toHaveLength(2);
  });

  it("slow_poll_is_not_overlapped_by_the_next_one", async () => {
    m(api.run).mockResolvedValue(detail("failed"));
    page();
    await tick();
    const before = m(api.run).mock.calls.length;
    let late: (r: RunDetail) => void = () => {};
    m(api.run)
      .mockReturnValueOnce(new Promise<RunDetail>((res) => (late = res)))
      .mockResolvedValue(detail("running"));
    await tick(REFRESH_MS);
    await tick(REFRESH_MS);
    expect(m(api.run).mock.calls.length).toBe(before + 1);
    await act(async () => late(detail("failed")));
    await tick(REFRESH_MS);
    expect(m(api.run).mock.calls.length).toBe(before + 2); // the second poll; its changed row is not fetched again
    expect(screen.getByText("running")).toBeTruthy();
  });

  it("older_load_never_overwrites_the_reopen_the_poll_showed", async () => {
    m(api.run).mockResolvedValue(detail("done"));
    page();
    await tick();
    let late: (r: RunDetail) => void = () => {};
    m(api.run)
      .mockReturnValueOnce(new Promise<RunDetail>((res) => (late = res)))
      .mockResolvedValue(detail("running"));
    act(() => StubES.all[0].status("done", 1)); // starts a load() that stays in flight
    await tick(REFRESH_MS);
    expect(screen.getByText("running")).toBeTruthy();
    await act(async () => late(detail("done")));
    expect(screen.getByText("running")).toBeTruthy();
    expect(screen.queryByText("done")).toBeNull();
  });

  it("unchanged_poll_keeps_a_load_in_flight", async () => {
    m(api.run).mockResolvedValue(detail("done"));
    page();
    await tick();
    let late: (r: RunDetail) => void = () => {};
    m(api.run)
      .mockReturnValueOnce(new Promise<RunDetail>((res) => (late = res)))
      .mockResolvedValue(detail("done"));
    act(() => StubES.all[0].status("done", 1));
    await tick(REFRESH_MS);
    await act(async () => late(detail("running")));
    expect(screen.getByText("running")).toBeTruthy();
  });

  it("row_reloads_when_a_status_event_is_followed_by_another_in_one_batch", async () => {
    m(api.run).mockResolvedValue(detail("running"));
    page();
    await tick();
    m(api.run).mockResolvedValue(detail("failed"));
    act(() => {
      StubES.all[0].status("failed", 1);
      StubES.all[0].emit("notice", 2);
    });
    await tick();
    expect(screen.getByText("failed")).toBeTruthy();
    act(() => StubES.all[0].end());
    expect(StubES.all[0].readyState).toBe(2);
  });
});
