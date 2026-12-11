import { afterEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";
import { middleware } from "../middleware";
import { safeNext, serverMe } from "../lib/server";

const req = (path: string, cookie?: string) =>
  new NextRequest(`http://web.test${path}`, cookie ? { headers: { cookie } } : undefined);

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

describe("middleware", () => {
  it("redirect_no_cookie", () => {
    const res = middleware(req("/runs"));
    expect(res.status).toBe(307);
    expect(res.headers.get("location")).toBe("http://web.test/signin?next=/runs");
  });
  it("signin_open", () => {
    for (const p of ["/signin", "/register"]) {
      const res = middleware(req(p));
      expect(res.headers.get("location")).toBeNull();
    }
  });
  it("lets a session through", () => {
    expect(middleware(req("/runs", "sid=abc")).headers.get("location")).toBeNull();
  });
  it("next_param_safe", () => {
    for (const bad of ["https://evil.com", "//evil.com", "/\\evil.com", "", null]) {
      expect(safeNext(bad)).toBe("/runs");
    }
    expect(safeNext("/runs/a/b?x=1")).toBe("/runs/a/b?x=1");
  });
});

describe("serverMe", () => {
  it("server_me_internal_url", async () => {
    vi.stubEnv("SLCLOUD_INTERNAL_URL", "http://server:8787");
    const me = { handle: "chris" };
    const f = vi.fn().mockResolvedValue({ status: 200, json: async () => me });
    vi.stubGlobal("fetch", f);
    expect(await serverMe("theme=x; sid=abc; other=1")).toEqual(me);
    const [url, init] = f.mock.calls[0];
    expect(url).toBe("http://server:8787/web/api/me");
    expect(init.headers).toEqual({ cookie: "sid=abc" });
    expect(init.cache).toBe("no-store");
  });
  it("returns null without cookie, on 401 and on network error", async () => {
    vi.stubEnv("SLCLOUD_INTERNAL_URL", "http://server:8787");
    const f = vi.fn().mockResolvedValue({ status: 401, json: async () => ({}) });
    vi.stubGlobal("fetch", f);
    expect(await serverMe(undefined)).toBeNull();
    expect(f).not.toHaveBeenCalled();
    expect(await serverMe("sid=abc")).toBeNull();
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("down")));
    expect(await serverMe("sid=abc")).toBeNull();
  });
});
