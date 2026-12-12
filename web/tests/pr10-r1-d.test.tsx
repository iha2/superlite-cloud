// PR #10 round 1, group D: live-feed kinds, run-list refresh, give ref, repo matching.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { RunSummary } from "@/lib/types";

vi.mock("@/lib/api", () => ({ api: { runs: vi.fn(), me: vi.fn() } }));

import { api } from "@/lib/api";
import { runsApi } from "@/lib/apiRuns";
import { canonicalRepo, repoName, sameRepo } from "@/lib/repoName";
import { KINDS, REFRESH_MS, useRunFeed, useRuns } from "@/lib/sse";

const runs = api.runs as unknown as ReturnType<typeof vi.fn>;

class StubES {
  static all: StubES[] = [];
  url: string;
  readyState = 1;
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  ls: Record<string, ((e: Event) => void)[]> = {};
  constructor(url: string) {
    this.url = url;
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
  id: "r1", name: "cache_bug", ref: "sam/cache_bug", owner_handle: "sam", started_by: "sam", repo: "acme/web",
  agent: "claude", status: "queued", step: "", doing: "", created: "2026-12-11T10:00:00Z",
  updated: "2026-12-11T10:00:00Z", access: "owner", shared_with_me: false, ...o,
});

beforeEach(() => {
  StubES.all = [];
  vi.stubGlobal("EventSource", StubES);
  runs.mockReset();
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("run feed event kinds (c4893987225)", () => {
  const SERVER = [
    "status", "text", "thinking", "tool", "file", "agent", // Capture
    "plan", "published", "nudge", "notice", "result", "question", "rename", "handback", // worker
  ];

  it("lists_every_kind_the_server_emits", () => {
    for (const k of SERVER) expect(KINDS).toContain(k);
  });

  it("delivers_named_events_to_the_feed", () => {
    const { result } = renderHook(() => useRunFeed("sam/cache_bug", true));
    const es = StubES.all[0];
    SERVER.forEach((k, i) => {
      expect(es.ls[k], k).toBeTruthy();
      act(() => es.emit(k, { text: `t-${k}` }, i + 1));
    });
    expect(result.current.events.map((e) => e.kind)).toEqual(SERVER);
  });
});

describe("run list refresh (c4893987293)", () => {
  it("refreshes on stream open and reconnect without replayed events", async () => {
    const real = globalThis.setTimeout;
    let reconnect: (() => void) | undefined;
    vi.stubGlobal("setTimeout", ((fn: () => void, ms?: number) => {
      if (ms === 2000) {
        reconnect = fn;
        return 0 as unknown as ReturnType<typeof setTimeout>;
      }
      return real(fn, ms);
    }) as typeof setTimeout);
    runs.mockResolvedValue([row({ status: "queued" })]);
    const { result } = renderHook(() => useRuns("team"));
    await waitFor(() => expect(result.current.runs[0]?.status).toBe("queued"));
    runs.mockResolvedValue([row({ status: "running" })]);
    act(() => StubES.all[0].onopen?.());
    await waitFor(() => expect(result.current.runs[0]?.status).toBe("running"));
    act(() => StubES.all[0].onerror?.());
    runs.mockResolvedValue([row({ status: "done" })]);
    act(() => reconnect?.());
    expect(StubES.all).toHaveLength(2);
    act(() => StubES.all[1].onopen?.());
    await waitFor(() => expect(result.current.runs[0]?.status).toBe("done"));
  });

  it("does not apply an ambiguous status to duplicate refs", async () => {
    const list = [row({ id: "t_old", status: "done" }), row({ id: "t_new", status: "queued" })];
    runs.mockResolvedValueOnce(list);
    const { result } = renderHook(() => useRuns("team"));
    await waitFor(() => expect(result.current.runs).toHaveLength(2));
    runs.mockImplementation(() => new Promise(() => {}));
    act(() => StubES.all[0].emit("status", { ref: "sam/cache_bug", to: "running" }));
    expect(result.current.runs.map((r) => r.status)).toEqual(["done", "queued"]);
  });

  it("status_event_reloads_the_whole_row", async () => {
    runs.mockResolvedValueOnce([row()]);
    const { result } = renderHook(() => useRuns("team"));
    await waitFor(() => expect(result.current.runs).toHaveLength(1));
    runs.mockResolvedValue([row({ status: "done", step: "T4", doing: "merged", updated: "2026-12-11T11:00:00Z" })]);
    act(() => StubES.all[0].emit("status", { run: "cache_bug", ref: "sam/cache_bug", owner_handle: "sam", to: "done" }));
    await waitFor(() => expect(result.current.runs[0]).toMatchObject({
      status: "done", step: "T4", doing: "merged", updated: "2026-12-11T11:00:00Z",
    }));
  });

  it("reloads_on_a_timer_while_a_run_is_active_and_stops_when_all_are_final", async () => {
    // Capture only the hook's own interval; waitFor needs the real timers.
    const real = globalThis.setInterval;
    let tick: (() => void) | undefined;
    vi.stubGlobal("setInterval", ((fn: () => void, ms?: number) => {
      if (ms === REFRESH_MS) {
        tick = fn;
        return 0 as unknown as ReturnType<typeof setInterval>;
      }
      return real(fn, ms);
    }) as typeof setInterval);
    runs.mockResolvedValue([row({ status: "running", step: "T1" })]);
    const { result } = renderHook(() => useRuns("team"));
    await waitFor(() => expect(result.current.runs[0]?.step).toBe("T1"));
    expect(runs).toHaveBeenCalledTimes(1);
    runs.mockResolvedValue([row({ status: "done", step: "T3", doing: "all green" })]);
    act(() => tick?.());
    await waitFor(() => expect(result.current.runs[0]).toMatchObject({ status: "done", step: "T3", doing: "all green" }));
    const n = runs.mock.calls.length;
    act(() => tick?.());
    await act(async () => {});
    expect(runs).toHaveBeenCalledTimes(n); // everything final: no more polling
  });

  it("exposes_refresh", async () => {
    runs.mockResolvedValue([row()]);
    const { result } = renderHook(() => useRuns("team"));
    await waitFor(() => expect(result.current.runs).toHaveLength(1));
    runs.mockResolvedValue([row({ doing: "later" })]);
    act(() => result.current.refresh());
    await waitFor(() => expect(result.current.runs[0].doing).toBe("later"));
  });
});

describe("give returns the new ref (c4893987175)", () => {
  it("runsApi_give_passes_the_new_ref_through", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ ref: "pat/csv_export" }), { status: 200 })));
    expect(await runsApi.give("chris/csv_export", "pat")).toEqual({ ref: "pat/csv_export" });
  });
});

describe("repo matching (c4893987019)", () => {
  it("canonical_forms_agree", () => {
    const same = [
      "https://github.com/acme/web", "https://github.com/acme/web.git", "https://GitHub.com/acme/web/",
      "git@github.com:acme/web.git", "github.com/acme/web",
    ];
    for (const u of same) expect(canonicalRepo(u), u).toBe("github.com/acme/web");
    expect(canonicalRepo("https://gitlab.com/acme/web")).not.toBe(canonicalRepo("https://github.com/acme/web"));
    expect(repoName("git@github.com:acme/web.git")).toBe("acme/web");
  });

  it("a_run_stored_with_a_git_url_belongs_to_its_repo", () => {
    const repo = { url: "https://github.com/acme/web", name: "acme/web" };
    expect(sameRepo("git@github.com:acme/web.git", repo, "acme/web")).toBe(true);
    expect(sameRepo("https://github.com/acme/web.git", repo, "acme/web")).toBe(true);
    expect(sameRepo("acme/web", repo, "acme/web")).toBe(true); // older runs stored the display name
    expect(sameRepo("https://github.com/acme/other", repo, "acme/web")).toBe(false);
    expect(sameRepo("https://gitlab.com/acme/web", repo, "acme/web")).toBe(false);
    expect(sameRepo("git@gitlab.com:acme/web.git", repo, "acme/web")).toBe(false);
    expect(sameRepo("gitlab.com/acme/web", repo, "acme/web")).toBe(false);
    expect(sameRepo("https://github.com/acme/web.git", null, "acme/web")).toBe(true);
    expect(sameRepo("acme/web", null, "acme/web")).toBe(true);
  });

  it("matches dotted legacy owners and URLs while repos are loading", () => {
    const repo = { url: "https://github.com/acme.inc/web.git", name: "acme.inc/web" };
    expect(sameRepo("acme.inc/web", repo, repo.name)).toBe(true);
    expect(sameRepo("acme.inc/web", null, repo.name)).toBe(true);
    expect(sameRepo("git@github.com:acme.inc/web.git", null, repo.name)).toBe(true);
    expect(sameRepo("github.com/acme.inc/web.git", null, repo.name)).toBe(true);
    expect(sameRepo("https://github.com/acme.inc/other", null, repo.name)).toBe(false);
    expect(sameRepo("https://gitlab.com/acme.inc/web", repo, repo.name)).toBe(false);
    expect(sameRepo("gitlab.com/acme.inc/web", repo, repo.name)).toBe(false);
  });
});
