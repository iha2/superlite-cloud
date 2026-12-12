import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { runsApi } from "@/lib/apiRuns";

beforeEach(() => vi.stubGlobal("fetch", vi.fn()));
afterEach(() => vi.unstubAllGlobals());

describe("run files API failures", () => {
  it("returns empty values when file and diff requests fail on the network", async () => {
    vi.mocked(fetch).mockRejectedValue(new TypeError("Failed to fetch"));

    await expect(runsApi.files("chris/run")).resolves.toEqual([]);
    await expect(runsApi.diff("chris/run", "src/a.ts")).resolves.toBe("");
  });

  it("returns empty values when reading file and diff response bodies fails", async () => {
    vi.mocked(fetch)
      .mockResolvedValueOnce({
        ok: true,
        json: () => Promise.reject(new TypeError("body unavailable")),
      } as Response)
      .mockResolvedValueOnce({
        ok: true,
        text: () => Promise.reject(new TypeError("body unavailable")),
      } as Response);

    await expect(runsApi.files("chris/run")).resolves.toEqual([]);
    await expect(runsApi.diff("chris/run", "src/a.ts")).resolves.toBe("");
  });
});
