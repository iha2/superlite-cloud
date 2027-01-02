import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { renderHook } from "@testing-library/react";
import { MAX_WAIT_MS, useSerial } from "@/lib/serial";

beforeEach(() => void vi.useFakeTimers());
afterEach(() => void vi.useRealTimers());

it("runs in order, and a failed action does not stop the next", async () => {
  const serial = renderHook(() => useSerial()).result.current;
  const first = serial(() => Promise.reject(new Error("no")));
  const second = serial(async () => "yes");
  await expect(first).rejects.toThrow("no");
  await expect(second).resolves.toBe("yes");
});

it("an action that never ends holds the next one back only so long", async () => {
  const serial = renderHook(() => useSerial()).result.current;
  const next = vi.fn(async () => {});
  void serial(() => new Promise(() => {}));
  void serial(next);
  await vi.advanceTimersByTimeAsync(MAX_WAIT_MS - 1);
  expect(next).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(1);
  expect(next).toHaveBeenCalledTimes(1);
});
