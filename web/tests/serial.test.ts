import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { renderHook } from "@testing-library/react";
import { useSerial } from "@/lib/serial";

beforeEach(() => void vi.useFakeTimers());
afterEach(() => void vi.useRealTimers());

it("runs in order, and a failed action does not stop the next", async () => {
  const serial = renderHook(() => useSerial()).result.current;
  const first = serial(() => Promise.reject(new Error("no")));
  const second = serial(async () => "yes");
  await expect(first).rejects.toThrow("no");
  await expect(second).resolves.toBe("yes");
});

it("the next one waits however long the first takes: its request may still arrive", async () => {
  const serial = renderHook(() => useSerial()).result.current;
  const next = vi.fn(async () => {});
  let end: () => void = () => {};
  void serial(() => new Promise<void>((r) => (end = r)));
  void serial(next);
  await vi.advanceTimersByTimeAsync(600_000);
  expect(next).not.toHaveBeenCalled();
  end();
  await vi.advanceTimersByTimeAsync(0);
  expect(next).toHaveBeenCalledTimes(1);
});
