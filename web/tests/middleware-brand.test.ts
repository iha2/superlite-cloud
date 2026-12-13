import { describe, expect, it } from "vitest";
import { NextRequest } from "next/server";
import { middleware } from "../middleware";

const req = (path: string, cookie?: string) =>
  new NextRequest(`http://web.test${path}`, cookie ? { headers: { cookie } } : undefined);

describe("middleware brand path", () => {
  it("middleware_brand_public", () => {
    const res = middleware(req("/brand/orchestration.svg"));
    expect(res.headers.get("location")).toBeNull();
    expect(res.headers.get("x-middleware-rewrite")).toBeNull();
  });
  it("middleware_brandx_private", () => {
    const res = middleware(req("/brandx"));
    expect(res.headers.get("location")).toBeNull();
    const to = new URL(res.headers.get("x-middleware-rewrite")!);
    expect(to.pathname).toBe("/auth-redirect");
    expect(to.searchParams.get("to")).toBe("/signin?next=/brandx");
  });
});
