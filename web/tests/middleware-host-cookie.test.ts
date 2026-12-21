import { afterEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";
import { middleware } from "../middleware";
import { serverMe } from "../lib/server";

const req = (path: string, cookie?: string) =>
  new NextRequest(`http://web.test${path}`, cookie ? { headers: { cookie } } : undefined);
const signedIn = (cookie?: string) => middleware(req("/runs", cookie)).headers.get("x-middleware-rewrite") === null;

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

describe("session cookie names", () => {
  it("accepts __Host-sid and sid, rejects neither or empty", () => {
    expect(signedIn("__Host-sid=abc")).toBe(true);
    expect(signedIn("sid=abc")).toBe(true);
    expect(signedIn("other=1")).toBe(false);
    expect(signedIn("__Host-sid=")).toBe(false);
    expect(signedIn(undefined)).toBe(false);
  });

  it("serverMe forwards the cookie under its own name, __Host-sid first", async () => {
    vi.stubEnv("SLCLOUD_INTERNAL_URL", "http://server:8787");
    const seen: string[] = [];
    vi.stubGlobal("fetch", async (_u: string, init: { headers: { cookie: string } }) => {
      seen.push(init.headers.cookie);
      return new Response(JSON.stringify({}), { status: 200 });
    });
    await serverMe("theme=dark; sid=old; __Host-sid=new");
    await serverMe("a=1; sid=old");
    await serverMe("__Host-sid=only");
    expect(seen).toEqual(["__Host-sid=new", "sid=old", "__Host-sid=only"]);
    expect(await serverMe("x=1")).toBeNull();
  });
});
