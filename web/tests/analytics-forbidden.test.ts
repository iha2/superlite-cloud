import { afterEach, describe, expect, it, vi } from "vitest";
import { analyticsApi } from "@/lib/apiAnalytics";

afterEach(() => vi.unstubAllGlobals());

describe("analytics client", () => {
  it("marks a 403 as an error instead of an empty result", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: false, status: 403, json: async () => ({}) }));
    const r = await analyticsApi.query({ group_by: "agent", workspace: "all" });
    expect(r.groups).toEqual([]);
    expect(r.error).toMatch(/do not have access/);
  });
  it("keeps other failures as plain empty results", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: false, status: 500, json: async () => ({}) }));
    const r = await analyticsApi.query({ group_by: "agent" });
    expect(r.error).toBeUndefined();
    expect(r.failed).toBe(true);
  });
});
