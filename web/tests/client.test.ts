import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, renderHook, waitFor } from "@testing-library/react";
import { api } from "@/lib/api";
import { opApi } from "@/lib/apiOperator";
import { useRunFeed, useRuns } from "@/lib/sse";

function reply(status: number, body: unknown) {
  return vi.fn(async () => new Response(JSON.stringify(body), { status }));
}

class StubES {
  static all: StubES[] = [];
  url: string;
  readyState = 1;
  closed = false;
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
    this.closed = true;
    this.readyState = 2;
  }
  emit(kind: string, data: unknown, id = 1) {
    const e = new MessageEvent(kind, { data: JSON.stringify(data), lastEventId: String(id) });
    (this.ls[kind] || []).forEach((f) => f(e));
  }
}

beforeEach(() => {
  StubES.all = [];
  vi.stubGlobal("EventSource", StubES);
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("api", () => {
  it("ref_encoded", async () => {
    const f = reply(200, { name: "login_fix" });
    vi.stubGlobal("fetch", f);
    await api.run("chris/login_fix");
    const [url, init] = f.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/web/api/runs/chris%2Flogin_fix");
    expect(init.credentials).toBe("same-origin");
  });

  it("plans_client", async () => {
    const plans = [{ path: "docs/plans/a.review.md", markdown: "# A" }];
    const f = reply(200, { plans });
    vi.stubGlobal("fetch", f);
    expect(await api.plans("chris/plan_wait")).toEqual(plans);
    const [url] = f.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/web/api/runs/chris%2Fplan_wait/plan");
    vi.stubGlobal("fetch", reply(404, { error: "not found" }));
    expect(await api.plans("chris/login_fix")).toEqual([]);
  });

  it("error_body", async () => {
    vi.stubGlobal("fetch", reply(404, { error: "not found" }));
    expect(await api.cancel("chris/x")).toEqual({ error: "not found" });
    expect(await api.run("chris/x")).toBeNull();
  });

  it("creation_errors_include_server_and_fallback_messages", async () => {
    vi.stubGlobal("fetch", reply(400, { error: "invalid input" }));
    expect(await api.createToken("bad")).toEqual({ error: "invalid input" });
    expect(await api.createInvite("bad", "bad@example.com")).toEqual({ error: "invalid input" });
    expect(await opApi.invite("acme", "bad", "bad@example.com")).toEqual({ error: "invalid input" });
    vi.stubGlobal("fetch", reply(503, null));
    expect(await api.createToken("bad")).toEqual({ error: "request failed (503)" });
    expect(await api.createInvite("bad", "bad@example.com")).toEqual({ error: "request failed (503)" });
    expect(await opApi.invite("acme", "bad", "bad@example.com")).toEqual({ error: "request failed (503)" });
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("offline")));
    expect(await api.createToken("bad")).toEqual({ error: "request failed (network error)" });
    expect(await api.createInvite("bad", "bad@example.com")).toEqual({ error: "request failed (network error)" });
    expect(await opApi.invite("acme", "bad", "bad@example.com")).toEqual({ error: "request failed (network error)" });
  });

  it("invite_and_member_email_bodies", async () => {
    const f = reply(200, {});
    vi.stubGlobal("fetch", f);
    await api.createInvite("dana", "dana@example.com");
    await opApi.invite("w_1", "dana", "dana@example.com");
    await api.setMemberEmail("m_1", "dana@example.com");
    const calls = f.mock.calls as unknown as [string, RequestInit][];
    expect(calls[0][0]).toBe("/web/api/invites");
    expect(JSON.parse(calls[0][1].body as string)).toEqual({ member: "dana", email: "dana@example.com" });
    expect(JSON.parse(calls[1][1].body as string)).toEqual({ handle: "dana", email: "dana@example.com" });
    expect(calls[2][0]).toBe("/web/api/members/m_1/email");
    expect(calls[2][1].method).toBe("PUT");
    expect(JSON.parse(calls[2][1].body as string)).toEqual({ email: "dana@example.com" });
  });

  it("approve_is_respond", async () => {
    const f = reply(200, {});
    vi.stubGlobal("fetch", f);
    expect(await api.approve("chris/plan_wait")).toEqual({});
    const [url, init] = f.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/web/api/runs/chris%2Fplan_wait/respond");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual({ answer: "approve" });
  });

  it("write_shapes", async () => {
    const f = reply(200, {});
    vi.stubGlobal("fetch", f);
    await api.share("chris/login_fix", "pat", "edit");
    await api.unshare("chris/login_fix", "pat");
    await api.nudge("chris/login_fix", "run tests");
    await api.saveKey("openai", "sk-x");
    await api.signin("chris", "bad");
    const c = f.mock.calls as unknown as [string, RequestInit][];
    expect(c[0][0]).toBe("/web/api/runs/chris%2Flogin_fix/shares/pat");
    expect(c[0][1].method).toBe("PUT");
    expect(JSON.parse(c[0][1].body as string)).toEqual({ level: "edit" });
    expect(c[1][1].method).toBe("DELETE");
    expect(JSON.parse(c[2][1].body as string)).toEqual({ text: "run tests" });
    expect(c[3][0]).toBe("/web/api/keys/openai");
    expect(c[3][1].method).toBe("PUT");
    expect(JSON.parse(c[3][1].body as string)).toEqual({ key: "sk-x" });
    expect(c[4][0]).toBe("/web/api/signin");
  });

  it("reads_and_misc", async () => {
    const f = reply(200, []);
    vi.stubGlobal("fetch", f);
    await api.runs("mine");
    await api.connect("claude");
    await api.invite("c0de");
    const u = (f.mock.calls as unknown as [string][]).map((c) => c[0]);
    expect(u).toEqual([
      "/web/api/runs?scope=mine",
      "/web/api/connect?agent=claude",
      "/web/api/invites/c0de",
    ]);
  });

  it("me_null_on_401", async () => {
    vi.stubGlobal("fetch", reply(401, { error: "unauthorized" }));
    expect(await api.me()).toBeNull();
    expect(await api.signin("chris", "bad")).toEqual({ error: "unauthorized" });
  });

  it("signin_error_and_signout", async () => {
    vi.stubGlobal("fetch", reply(401, { error: "wrong handle or password" }));
    expect(await api.signin("chris", "bad")).toEqual({
      error: "wrong handle or password",
    });
    expect(await api.signout()).toBeUndefined();
  });
});

describe("sse", () => {
  const run = (ref: string, status = "running") => ({ ref, status });

  it("useRuns_updates_row_and_refetches_unknown", async () => {
    const f = vi.fn(async () => new Response(JSON.stringify([run("sam/cache_bug", "queued")])));
    vi.stubGlobal("fetch", f);
    const { result } = renderHook(() => useRuns("team"));
    await waitFor(() => expect(result.current.runs).toHaveLength(1));
    const es = StubES.all[0];
    expect(es.url).toBe("/web/api/events");
    act(() => es.onopen?.());
    expect(result.current.live).toBe(true);
    act(() => es.emit("status", { run: "r", ref: "sam/cache_bug", owner_handle: "sam", to: "running" }));
    expect(result.current.runs[0].status).toBe("running");
    act(() => es.emit("status", { run: "r", ref: "new/one", owner_handle: "new", to: "queued" }));
    await waitFor(() => expect(f).toHaveBeenCalledTimes(2));
  });

  it("useRuns_reconnects_after_error", async () => {
    vi.stubGlobal("fetch", reply(200, []));
    const { result } = renderHook(() => useRuns("mine"));
    await waitFor(() => expect(StubES.all).toHaveLength(1));
    vi.useFakeTimers();
    act(() => StubES.all[0].onerror?.());
    expect(result.current.live).toBe(false);
    act(() => {
      vi.advanceTimersByTime(2000);
    });
    expect(StubES.all).toHaveLength(2);
  });

  it("feed_closes", () => {
    const { result } = renderHook(() => useRunFeed("chris/login_fix", true));
    const es = StubES.all[0];
    expect(es.url).toBe("/web/api/run-events?ref=chris%2Flogin_fix");
    act(() => es.onopen?.());
    act(() => es.emit("status", { to: "running" }, 1));
    expect(result.current.events[0]).toMatchObject({ id: 1, kind: "status", data: { to: "running" } });
    expect(result.current.open).toBe(true);
    act(() => es.emit("status", { to: "done" }, 2));
    act(() => es.onerror?.()); // the server ends the stream
    expect(es.closed).toBe(true);
    expect(result.current.open).toBe(false);
    expect(result.current.events).toHaveLength(2);
  });

  it("feed_disabled_no_connection", () => {
    const { result } = renderHook(() => useRunFeed("chris/x", false));
    expect(StubES.all).toHaveLength(0);
    expect(result.current).toEqual({ events: [], open: false });
  });
});
