// PR #10 round 6: an older response must never overwrite a newer one.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, render, renderHook, screen, waitFor, fireEvent, cleanup, configure } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
import type { RunDetail, RunEvent, RunSummary } from "@/lib/types";

configure({ asyncUtilTimeout: 4000 }); // the first render of a file is slow on a busy machine

let refParts = ["chris", "csv_export"];
vi.mock("next/navigation", () => ({
  useParams: () => ({ ref: refParts }),
  useRouter: () => ({ push: vi.fn() }),
}));
vi.mock("@/components/AppShell", () => ({
  AppShell: ({ children }: { children: React.ReactNode }) => <main>{children}</main>,
}));
vi.mock("@/lib/api", () => ({
  api: { me: vi.fn(), run: vi.fn(), plans: vi.fn(), runs: vi.fn() },
}));
let feed: RunEvent[] = [];
vi.mock("@/lib/apiRuns", () => ({
  runsApi: {
    give: vi.fn(), remove: vi.fn(), files: vi.fn(), diff: vi.fn(),
    bundleUrl: (ref: string) => `/web/api/runs/${encodeURIComponent(ref)}/bundle`,
  },
}));
vi.mock("@/lib/sse", async (orig) => ({
  ...(await orig<typeof import("@/lib/sse")>()),
  useRunFeed: () => ({ events: feed, open: true }),
}));

import { api } from "@/lib/api";
import { runsApi } from "@/lib/apiRuns";
import { FilesPanel } from "@/components/FilesPanel";
import { RunView } from "@/components/RunView";
import { useRuns } from "@/lib/sse";

const m = <T,>(f: unknown) => f as ReturnType<typeof vi.fn<(...a: unknown[]) => T>>;
const wrap = (ui: React.ReactElement) => <Theme theme={themes.neutral}>{ui}</Theme>;
const detail = (o: Partial<RunDetail>): RunDetail => ({
  id: "1", name: "csv_export", ref: "chris/csv_export", owner_handle: "chris", started_by: "chris",
  repo: "app", agent: "claude", status: "running", step: "", doing: "", created: "", updated: "",
  access: "owner", shares: [], shared_with_me: false, ...o,
});
const deferred = <T,>() => {
  let resolve!: (v: T) => void;
  const promise = new Promise<T>((r) => (resolve = r));
  return { promise, resolve };
};
const tick = () => act(async () => { await new Promise((r) => setTimeout(r, 10)); });

beforeEach(() => {
  vi.clearAllMocks();
  refParts = ["chris", "csv_export"];
  feed = [];
  m(api.me).mockResolvedValue({ handle: "chris", email: "c@x.io", role: "admin", workspace: "demo" });
  m(api.plans).mockResolvedValue([]);
});
afterEach(cleanup);

describe("c4896747864 RunView ignores an older load", () => {
  it("an overlapping, slower load cannot restore an obsolete status", async () => {
    const slow = deferred<RunDetail>();
    m(api.run).mockImplementationOnce(() => slow.promise); // first load: slow, says running
    m(api.run).mockResolvedValue(detail({ status: "done" })); // second load: fast, says done
    const { rerender } = render(wrap(<RunView />));
    feed = [{ id: 1, kind: "status", data: { to: "done" }, at: "" }];
    rerender(wrap(<RunView />)); // a status event triggers the second load
    expect(await screen.findByText("done")).toBeTruthy();
    slow.resolve(detail({ status: "running" }));
    await tick();
    expect(screen.queryByText("running")).toBeNull();
    expect(screen.getByText("done")).toBeTruthy();
  });

  it("a load for the previous ref cannot overwrite the current ref", async () => {
    const slow = deferred<RunDetail>();
    m(api.run).mockImplementation((r) =>
      r === "chris/old_run" ? slow.promise : Promise.resolve(detail({ name: "new_run", ref: "chris/new_run" })),
    );
    refParts = ["chris", "old_run"];
    const { rerender } = render(wrap(<RunView />));
    refParts = ["chris", "new_run"];
    rerender(wrap(<RunView />));
    expect(await screen.findByRole("heading", { name: "new_run" })).toBeTruthy();
    slow.resolve(detail({ name: "old_run", ref: "chris/old_run" }));
    await tick();
    expect(screen.queryByRole("heading", { name: "old_run" })).toBeNull();
    expect(screen.getByRole("heading", { name: "new_run" })).toBeTruthy();
  });

  it("plans of an older load are not applied after a newer one", async () => {
    const slowPlans = deferred<unknown[]>();
    m(api.run).mockResolvedValue(detail({ status: "running" }));
    m(api.plans).mockImplementationOnce(() => slowPlans.promise);
    m(api.plans).mockResolvedValue([{ path: "plans/new.md", kind: "feature", markdown: "fresh" }]);
    const { rerender } = render(wrap(<RunView />));
    await waitFor(() => expect(api.plans).toHaveBeenCalledTimes(1)); // load 1 is now waiting on its plans
    feed = [{ id: 1, kind: "status", data: { to: "running" }, at: "" }];
    rerender(wrap(<RunView />));
    fireEvent.click(await screen.findByRole("tab", { name: "Plan" }));
    expect(await screen.findByText("fresh")).toBeTruthy();
    slowPlans.resolve([{ path: "plans/old.md", kind: "feature", markdown: "stale" }]);
    await tick();
    expect(screen.queryByText("stale")).toBeNull();
  });
});

describe("c4896747817 FilesPanel ignores an older diff", () => {
  const files = [{ path: "a.py", added: 1, removed: 0 }, { path: "b.py", added: 1, removed: 0 }];

  it("same filename picked again: the earlier request cannot win", async () => {
    const first = deferred<string>();
    m(runsApi.diff).mockImplementationOnce(() => first.promise); // a.py, slow
    m(runsApi.diff).mockResolvedValueOnce("+b-diff");
    m(runsApi.diff).mockResolvedValueOnce("+fresh-a");
    render(wrap(<FilesPanel runRef="chris/r1" files={files} />));
    fireEvent.click(await screen.findByRole("button", { name: "a.py" }));
    fireEvent.click(screen.getByRole("button", { name: "b.py" }));
    fireEvent.click(screen.getByRole("button", { name: "a.py" }));
    await screen.findByText(/fresh-a/);
    first.resolve("+stale-a");
    await tick();
    expect(screen.queryByText(/stale-a/)).toBeNull();
    expect(screen.getByText(/fresh-a/)).toBeTruthy();
  });

  it("run changes: the old run's diff of the same filename is dropped", async () => {
    const old = deferred<string>();
    m(runsApi.diff).mockImplementationOnce(() => old.promise);
    m(runsApi.diff).mockResolvedValueOnce("+fresh-r2");
    const { rerender } = render(wrap(<FilesPanel runRef="chris/r1" files={files} />));
    fireEvent.click(await screen.findByRole("button", { name: "a.py" }));
    rerender(wrap(<FilesPanel runRef="chris/r2" files={files} />));
    fireEvent.click(await screen.findByRole("button", { name: "a.py" }));
    await screen.findByText(/fresh-r2/);
    old.resolve("+stale-r1");
    await tick();
    expect(screen.queryByText(/stale-r1/)).toBeNull();
  });

  it("run changes with nothing picked again: the old diff does not appear", async () => {
    const old = deferred<string>();
    m(runsApi.diff).mockImplementationOnce(() => old.promise);
    const { rerender } = render(wrap(<FilesPanel runRef="chris/r1" files={files} />));
    fireEvent.click(await screen.findByRole("button", { name: "a.py" }));
    rerender(wrap(<FilesPanel runRef="chris/r2" files={files} />));
    await screen.findByRole("button", { name: "a.py" });
    m(runsApi.diff).mockResolvedValue("+fresh-r2");
    fireEvent.click(screen.getByRole("button", { name: "a.py" }));
    old.resolve("+stale-r1");
    await tick();
    expect(screen.queryByText(/stale-r1/)).toBeNull();
  });

  it("a failed diff says so, and never replaces one on screen", async () => {
    const fail = async (...a: unknown[]) => { (a[2] as () => void)(); return ""; };
    m(runsApi.diff).mockImplementationOnce(fail);
    const { rerender } = render(wrap(<FilesPanel runRef="chris/r1" files={files} />));
    fireEvent.click(await screen.findByRole("button", { name: "a.py" }));
    await screen.findByText("This diff could not be loaded");
    m(runsApi.diff).mockResolvedValueOnce("+one");
    fireEvent.click(screen.getByRole("button", { name: "a.py" }));
    await screen.findByText(/one/);
    m(runsApi.diff).mockImplementationOnce(fail);
    rerender(wrap(<FilesPanel runRef="chris/r1" files={[...files]} />));
    await tick();
    expect(screen.getByText(/one/)).toBeTruthy();
  });

  it("a new list keeps the open diff and asks it again, unless its file is gone", async () => {
    m(runsApi.diff).mockResolvedValueOnce("+one");
    const again = deferred<string>();
    m(runsApi.diff).mockImplementationOnce(() => again.promise);
    const { rerender } = render(wrap(<FilesPanel runRef="chris/r1" files={files} />));
    fireEvent.click(await screen.findByRole("button", { name: "a.py" }));
    await screen.findByText(/one/);
    rerender(wrap(<FilesPanel runRef="chris/r1" files={[...files]} />));
    await tick();
    expect(screen.getByText(/one/)).toBeTruthy();
    again.resolve("+two");
    await screen.findByText(/two/);
    rerender(wrap(<FilesPanel runRef="chris/r1" files={[files[1]]} />));
    await waitFor(() => expect(screen.queryByText(/two/)).toBeNull());
  });
});

describe("c4896747895 the list keeps refreshing while idle", () => {
  class StubES {
    onopen: (() => void) | null = null;
    onerror: (() => void) | null = null;
    addEventListener() {}
    close() {}
  }
  const row = (o: Partial<RunSummary> = {}): RunSummary => ({
    id: "r1", name: "a", ref: "sam/a", owner_handle: "sam", started_by: "sam", repo: "acme/web", agent: "claude",
    status: "done", step: "", doing: "", created: "", updated: "", access: "owner", shared_with_me: false, ...o,
  });

  it("a failed load still runs the one asked for meanwhile, and keeps the last list", async () => {
    let es: StubES | null = null;
    vi.stubGlobal("EventSource", class extends StubES { constructor() { super(); es = this; } });
    try {
      let fail: () => void = () => {};
      m(api.runs).mockImplementationOnce((...a: unknown[]) => new Promise((r) => (fail = () => { (a[1] as () => void)(); r([]); })));
      m(api.runs).mockResolvedValueOnce([row()]);
      const { result } = renderHook(() => useRuns("team"));
      await waitFor(() => expect(api.runs).toHaveBeenCalledTimes(1));
      act(() => es!.onopen!()); // asks again while the first is under way
      await act(async () => fail());
      await waitFor(() => expect(result.current.runs).toHaveLength(1));
      expect(result.current.loaded).toBe(true);
      m(api.runs).mockImplementationOnce(async (...a: unknown[]) => { (a[1] as () => void)(); return []; });
      await act(async () => result.current.refresh());
      expect(result.current.runs).toHaveLength(1);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("a slow timer reloads even when every run is final", async () => {
    vi.stubGlobal("EventSource", StubES);
    const real = globalThis.setInterval;
    const ticks: { fn: () => void; ms: number }[] = [];
    vi.stubGlobal("setInterval", ((fn: () => void, ms?: number) => {
      if (ms !== undefined && ms >= 5_000) {
        ticks.push({ fn, ms });
        return 0 as unknown as ReturnType<typeof setInterval>;
      }
      return real(fn, ms);
    }) as typeof setInterval);
    try {
      m(api.runs).mockResolvedValue([row({ status: "done" })]);
      const { result } = renderHook(() => useRuns("team"));
      await waitFor(() => expect(result.current.runs).toHaveLength(1));
      const before = m(api.runs).mock.calls.length;
      m(api.runs).mockResolvedValue([row({ status: "done" }), row({ id: "r2", ref: "sam/b", name: "b" })]);
      act(() => ticks.forEach((t) => t.fn()));
      await waitFor(() => expect(result.current.runs).toHaveLength(2));
      expect(m(api.runs).mock.calls.length).toBeGreaterThan(before);
      const idle = ticks.filter((t) => t.ms > 10_000);
      expect(idle.length).toBeGreaterThan(0);
      expect(Math.max(...idle.map((t) => t.ms))).toBeLessThanOrEqual(60_000);
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
