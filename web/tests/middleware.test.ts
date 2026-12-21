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
    expect(res.headers.get("location")).toBeNull();
    const to = new URL(res.headers.get("x-middleware-rewrite")!);
    expect(to.pathname).toBe("/auth-redirect");
    expect(to.searchParams.get("to")).toBe("/signin?next=/runs");
  });
  it("redirect_root_relative", () => {
    const to = new URL(middleware(req("/")).headers.get("x-middleware-rewrite")!);
    expect(to.searchParams.get("to")).toBe("/runs");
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

describe("auth-redirect route", () => {
  it("answers with a relative Location and never an off-site one", async () => {
    const { GET } = await import("../app/auth-redirect/route");
    const ask = (to: string) => GET(new Request(`http://web:3000/auth-redirect?to=${encodeURIComponent(to)}`));
    const ok = ask("/signin?next=/runs");
    expect(ok.status).toBe(307);
    expect(ok.headers.get("location")).toBe("/signin?next=/runs");
    expect(ask("//evil.com").headers.get("location")).toBe("/runs");
    expect(ask("https://evil.com").headers.get("location")).toBe("/runs");
  });
});

/** Request headers the middleware hands to the rewrite target (Next applies x-middleware-request-*). */
function forwarded(res: Response): Headers {
  const out = new Headers();
  const names = (res.headers.get("x-middleware-override-headers") ?? "").split(",").filter(Boolean);
  for (const n of names) {
    const v = res.headers.get(`x-middleware-request-${n}`);
    if (v !== null) out.set(n, v);
  }
  return out;
}

describe("auth-redirect header", () => {
  it("passes the target as a request header and keeps ?to=", () => {
    const res = middleware(req("/settings?x=1"));
    const to = new URL(res.headers.get("x-middleware-rewrite")!, "http://web.test");
    expect(to.searchParams.get("to")).toBe("/signin?next=/settings%3Fx%3D1");
    expect(forwarded(res).get("x-auth-redirect-to")).toBe("/signin?next=/settings%3Fx%3D1");
    expect(forwarded(middleware(req("/"))).get("x-auth-redirect-to")).toBe("/runs");
  });
  it("overwrites a client-sent header", () => {
    const sneaky = new NextRequest("http://web.test/runs", { headers: { "x-auth-redirect-to": "/admin" } });
    expect(forwarded(middleware(sneaky)).get("x-auth-redirect-to")).toBe("/signin?next=/runs");
  });
  it("route prefers the header, falls back to ?to=, and always runs safeNext", async () => {
    const { GET } = await import("../app/auth-redirect/route");
    const at = (url: string, header?: string) =>
      GET(new Request(url, header ? { headers: { "x-auth-redirect-to": header } } : undefined))
        .headers.get("location");
    expect(at("http://web:3000/auth-redirect", "/signin?next=/runs")).toBe("/signin?next=/runs");
    expect(at("http://web:3000/auth-redirect?to=%2Fother", "/signin?next=/runs")).toBe("/signin?next=/runs");
    expect(at("http://web:3000/auth-redirect?to=%2Fother")).toBe("/other");
    expect(at("http://web:3000/auth-redirect", "//evil.com")).toBe("/runs");
    expect(at("http://web:3000/auth-redirect", "https://evil.com")).toBe("/runs");
  });
  it("never redirects a page to itself after an internal rewrite that drops ?to=", async () => {
    // Next 15.5 standalone (HOSTNAME=0.0.0.0) hands the route the original URL, without the rewrite's query.
    const { GET } = await import("../app/auth-redirect/route");
    for (const path of ["/runs", "/settings?x=1", "/runs/abc"]) {
      const res = middleware(req(path));
      const loc = GET(new Request(`http://web:3000${path}`, { headers: forwarded(res) })).headers.get("location");
      expect(loc).not.toBe(path);
      expect(loc!.startsWith("/signin?next=")).toBe(true);
    }
  });
});

describe("auth-redirect adversary cases", () => {
  it("leaves every public path alone", () => {
    for (const p of ["/signin", "/register", "/auth-redirect", "/brand/logo.svg", "/_next/static/a.js", "/web/api/me"]) {
      expect(middleware(req(p)).headers.get("x-middleware-rewrite")).toBeNull();
    }
  });
  it("signed in, / still goes to /runs", () => {
    const res = middleware(req("/", "sid=abc"));
    expect(new URL(res.headers.get("x-middleware-rewrite")!).searchParams.get("to")).toBe("/runs");
    expect(forwarded(res).get("x-auth-redirect-to")).toBe("/runs");
    expect(middleware(req("/settings", "sid=abc")).headers.get("x-middleware-rewrite")).toBeNull();
  });
  it("a control character in the header or the query falls back to /runs", async () => {
    const { GET } = await import("../app/auth-redirect/route");
    expect(safeNext("/a\tb")).toBe("/runs");
    const viaHeader = GET(new Request("http://web:3000/auth-redirect", { headers: { "x-auth-redirect-to": "/runs\t/x" } }));
    expect(viaHeader.headers.get("location")).toBe("/runs");
    const viaQuery = GET(new Request("http://web:3000/auth-redirect?to=%2Fa%0Ab"));
    expect(viaQuery.headers.get("location")).toBe("/runs");
  });
  it("a direct request to /auth-redirect never forwards a client-sent header", () => {
    const direct = new NextRequest("http://web.test/auth-redirect?to=%2Fruns", {
      headers: { "x-auth-redirect-to": "/admin" },
    });
    const res = middleware(direct);
    expect(res.headers.get("x-middleware-rewrite")).toBeNull();
    const names = (res.headers.get("x-middleware-override-headers") ?? "").split(",");
    expect(names).not.toContain("x-auth-redirect-to");
    expect(res.headers.get("x-middleware-override-headers")).not.toBeNull();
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
